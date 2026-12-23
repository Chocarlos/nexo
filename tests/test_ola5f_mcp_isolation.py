"""Ola 5F (plan 1.0): servidores MCP externos bajo aislamiento v2 (Ola 6).

Cubre el cableado de McpClient con el perimetro de ejecucion: fail-closed en
untrusted sin tier real, host elegido por el usuario con
NEXO_SANDBOX_HOST_ON_APPROVAL, arranque envuelto con stdin abierto
(docker run -i) para el JSON-RPC y retiro del contenedor al cerrar.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from nexo.execution_isolation import ExecutionIsolation
from nexo.mcp_client import McpClient, McpClientError, McpServerConfig
from nexo.risk_policy import ProjectRiskPolicy


def _container_isolation() -> ExecutionIsolation:
    return ExecutionIsolation(
        kind="container",
        provider="docker",
        available=True,
        executable="docker",
        image="python:3.12-slim",
        fs_isolated=True,
        net_isolated=True,
        proc_limited=True,
    )


def _config(tmp_path: Path, *, timeout_seconds: float = 0.2) -> McpServerConfig:
    return McpServerConfig(
        name="echo",
        command="python",
        args=("-c", "print('mcp')"),
        disabled=False,
        timeout_seconds=timeout_seconds,
        working_directory=tmp_path,
    )


def _policy(tmp_path: Path, profile: str) -> ProjectRiskPolicy:
    return ProjectRiskPolicy(project_root=tmp_path, class_policies={}, risk_profile=profile)


def test_untrusted_sin_tier_falla_cerrado_antes_de_arrancar(tmp_path: Path) -> None:
    client = McpClient(
        _config(tmp_path),
        risk_policy=_policy(tmp_path, "untrusted_repo"),
        isolation=ExecutionIsolation(),
    )
    with patch("nexo.mcp_client.subprocess.Popen") as popen:
        with pytest.raises(McpClientError, match="fail-closed"):
            client.connect()
    popen.assert_not_called()


def test_strict_sin_workspace_falla_antes_de_resolver_credenciales(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("NEXO_SANDBOX_MODE", "strict")
    config = replace(_config(tmp_path), working_directory=None)
    client = McpClient(config, isolation=_container_isolation())

    with (
        patch.object(McpServerConfig, "child_environment") as child_environment,
        patch("nexo.mcp_client.subprocess.Popen") as popen,
        pytest.raises(McpClientError, match="falta workspace"),
    ):
        client.connect()

    child_environment.assert_not_called()
    popen.assert_not_called()


def test_host_on_approval_deja_elegir_el_host_al_usuario(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("NEXO_SANDBOX_HOST_ON_APPROVAL", "1")
    client = McpClient(
        _config(tmp_path),
        risk_policy=_policy(tmp_path, "untrusted_repo"),
        isolation=ExecutionIsolation(),
    )
    argv, container, _env = client._server_invocation(["python", "-c", "x"])
    assert argv == ["python", "-c", "x"]
    assert container == ""


def test_untrusted_con_tier_arranca_envuelto_con_stdin_abierto(tmp_path: Path) -> None:
    client = McpClient(
        _config(tmp_path),
        risk_policy=_policy(tmp_path, "untrusted_repo"),
        isolation=_container_isolation(),
        project_root=tmp_path,
    )
    with patch.object(McpServerConfig, "child_environment", return_value={"MCP_FLAG": "1"}):
        argv, container, _env = client._server_invocation(["python", "-c", "x"])
    assert container  # contenedor nombrado para poder retirarlo
    assert argv[:3] == ["docker", "run", "-i"]  # stdin abierto para el JSON-RPC
    assert container in argv
    assert "python:3.12-slim" in argv
    assert "MCP_FLAG=1" in argv  # env del .mcp.json via flags del tier (allowlist del sandbox)


def test_perfil_confiable_no_envuelve_ni_con_tier_disponible(tmp_path: Path) -> None:
    client = McpClient(
        _config(tmp_path),
        risk_policy=_policy(tmp_path, "trusted"),
        isolation=_container_isolation(),
        project_root=tmp_path,
    )
    argv, container, _env = client._server_invocation(["python", "-c", "x"])
    assert argv == ["python", "-c", "x"]
    assert container == ""


def test_sin_politica_de_riesgo_mantiene_el_comportamiento_historico(tmp_path: Path) -> None:
    client = McpClient(_config(tmp_path))
    argv, container, _env = client._server_invocation(["python", "-c", "x"])
    assert argv == ["python", "-c", "x"]
    assert container == ""


def test_connect_pasa_el_argv_envuelto_al_popen(tmp_path: Path) -> None:
    isolation = MagicMock(spec=ExecutionIsolation)
    isolation.can_execute_untrusted = True
    isolation.wrap_command.side_effect = lambda argv, **kw: [
        "docker",
        "run",
        "-i",
        "--rm",
        "--name",
        kw["name"],
        "python:3.12-slim",
        *argv,
    ]
    client = McpClient(
        _config(tmp_path),
        risk_policy=_policy(tmp_path, "untrusted_repo"),
        isolation=isolation,
        project_root=tmp_path,
    )
    process = MagicMock()
    process.poll.return_value = 1  # proceso muerto: el handshake falla al instante
    process.stdout.readline.return_value = b""  # EOF limpio para el hilo lector
    process.stderr.readline.return_value = b""
    with patch("nexo.mcp_client.subprocess.Popen", return_value=process) as popen:
        with pytest.raises(McpClientError):
            client.connect()  # el handshake con un proceso falso falla rapido; da igual el motivo
    argv = popen.call_args.args[0]
    assert argv[:3] == ["docker", "run", "-i"]
    assert isolation.wrap_command.call_args.kwargs["interactive"] is True
    client.close()
    isolation.force_remove.assert_called_once()


def test_close_retira_el_contenedor_del_servidor(tmp_path: Path) -> None:
    isolation = MagicMock(spec=ExecutionIsolation)
    isolation.can_execute_untrusted = True
    client = McpClient(
        _config(tmp_path),
        risk_policy=_policy(tmp_path, "untrusted_repo"),
        isolation=isolation,
        project_root=tmp_path,
    )
    client._container_name = "nexo-sandbox-mcp-echo"
    client.close()
    isolation.force_remove.assert_called_once_with("nexo-sandbox-mcp-echo")


def test_manager_propaga_riesgo_y_tier_a_cada_cliente(tmp_path: Path) -> None:
    from nexo.mcp_client import McpClientManager

    policy = _policy(tmp_path, "untrusted_repo")
    isolation = _container_isolation()
    manager = McpClientManager(
        {"echo": _config(tmp_path)},
        risk_policy=policy,
        isolation=isolation,
        project_root=tmp_path,
    )
    process = MagicMock()
    process.poll.return_value = 1  # handshake falla al instante
    process.stdout.readline.return_value = b""
    process.stderr.readline.return_value = b""
    with patch("nexo.mcp_client.subprocess.Popen", return_value=process) as popen:
        discovered = manager.connect_enabled()
    assert "echo" in manager.errors  # sin proceso real el handshake falla, pero llego a intentarlo
    assert discovered == {}
    argv = popen.call_args_list[0].args[0]
    assert argv[:3] == ["docker", "run", "-i"]
    assert any(call.args[0][:2] == ["docker", "rm"] for call in popen.call_args_list)  # cleanup al cerrar
    manager.close()
