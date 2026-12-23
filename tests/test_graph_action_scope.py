from nexo.conversation_scope import PermissionMode
from tests.test_file_mutation_workspace_fences import Env


def test_graph_read_can_require_current_project_without_changing_automatic_policy(tmp_path):
    env = Env(tmp_path, PermissionMode.AUTOMATIC)
    outside = tmp_path / "external.py"
    outside.write_text("outside source")
    general = env.registry.execute("read_file", path=str(outside), _source="composer")
    assert general.status == "ok", general
    inside = env.registry.execute("read_file", path="t.txt", workspace_only=True, _source="composer")
    assert inside.status == "ok", inside
    forbidden = env.registry.execute("read_file", path=str(outside), workspace_only=True, _source="composer")
    assert forbidden.status != "ok"
    assert "outside source" not in forbidden.output
