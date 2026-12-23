"""Sonda /api/tags del doctor lanzada antes de componer el runtime (F1.3).

Fija que el prefetch solo toca loopback, que las dos sondas Ollama comparten
una unica peticion (respuesta o excepcion) y que el resto delega en requests.
"""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests

from nexo.doctor import OLLAMA_TAGS_TIMEOUT_SECONDS, DoctorRunner, prefetch_ollama_tags


class PrefetchOllamaTagsTests(unittest.TestCase):
    def test_no_prefetch_contra_ollama_remoto(self) -> None:
        with patch("nexo.doctor.requests.get") as mocked_get:
            self.assertIsNone(prefetch_ollama_tags("http://ollama.example.com:11434"))
        mocked_get.assert_not_called()

    def test_no_diagnostico_remoto_si_no_hay_prefetch(self) -> None:
        runner = DoctorRunner(workspace=Path.cwd(), ollama_base_url="https://api.example.com")
        with patch("nexo.doctor.requests.get") as mocked_get:
            self.assertIn("remoto omitido", runner._check_ollama().message)
            self.assertIn("remoto omitido", runner._check_model().message)
        mocked_get.assert_not_called()

    def test_redireccion_loopback_no_se_sigue_ni_se_marca_disponible(self) -> None:
        response = MagicMock(status_code=302, headers={"Location": "https://api.example.com"})
        with patch("nexo.doctor.requests.get", return_value=response) as mocked_get:
            url = "http://127.0.0.1:11434"
            runner = DoctorRunner(workspace=Path.cwd(), ollama_base_url=url, requests_get=prefetch_ollama_tags(url))
            self.assertEqual(runner._check_ollama().status, "WARN")
            self.assertEqual(runner._check_model().status, "WARN")
        mocked_get.assert_called_once()
        self.assertFalse(mocked_get.call_args.kwargs["allow_redirects"])
        response.close.assert_called_once()

    def test_las_dos_sondas_comparten_una_sola_peticion(self) -> None:
        response = MagicMock(status_code=200)
        response.raise_for_status.return_value = None
        response.json.return_value = {"models": [{"name": "llama3:latest"}]}
        with patch("nexo.doctor.requests.get", return_value=response) as mocked_get:
            getter = prefetch_ollama_tags("http://127.0.0.1:11434/")
            self.assertIsNotNone(getter)
            runner = DoctorRunner(
                workspace=Path.cwd(),
                ollama_base_url="http://127.0.0.1:11434/",
                ollama_model="llama3",
                requests_get=getter,
            )
            ollama = runner._check_ollama()
            model = runner._check_model()
        mocked_get.assert_called_once_with(
            "http://127.0.0.1:11434/api/tags",
            timeout=OLLAMA_TAGS_TIMEOUT_SECONDS,
            allow_redirects=False,
            proxies={"no_proxy": "*"},
        )
        self.assertEqual(ollama.status, "OK")
        self.assertEqual(model.status, "OK")

    def test_el_fallo_de_red_se_relanza_en_cada_sonda(self) -> None:
        with patch("nexo.doctor.requests.get", side_effect=requests.ConnectTimeout("apagado")) as mocked_get:
            getter = prefetch_ollama_tags("http://localhost:11434")
            runner = DoctorRunner(
                workspace=Path.cwd(),
                ollama_base_url="http://localhost:11434",
                ollama_model="llama3",
                requests_get=getter,
            )
            ollama = runner._check_ollama()
            model = runner._check_model()
        mocked_get.assert_called_once()
        self.assertEqual(ollama.status, "WARN")
        self.assertIn("ConnectTimeout", ollama.detail)
        self.assertEqual(model.detail, "ConnectTimeout")

    def test_otras_peticiones_delegan_en_requests(self) -> None:
        with patch("nexo.doctor.requests.get", return_value=MagicMock()) as mocked_get:
            getter = prefetch_ollama_tags("http://localhost:11434")
            assert getter is not None
            getter("http://localhost:11434/api/version", timeout=3)
            getter._thread.join()  # type: ignore[attr-defined]
        self.assertEqual(mocked_get.call_count, 2)
        mocked_get.assert_any_call("http://localhost:11434/api/version", timeout=3)


if __name__ == "__main__":
    unittest.main()
