from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from nexo.network_policy import NetworkPolicy, _looks_like_official_docs
from nexo.web_tools import WEB_TOOLS, WebToolRunner


class WebToolPolicyTests(unittest.TestCase):
    def _runner(self, tmp: str, **kw) -> WebToolRunner:
        return WebToolRunner(data_dir=Path(tmp), **kw)

    def test_network_deny_by_default_needs_approval(self) -> None:
        with TemporaryDirectory() as tmp:
            r = self._runner(tmp)
            res = r.run("web_fetch", url="http://example.com")
            self.assertIn(res.status, {"needs_approval", "blocked"})
            self.assertFalse(res.ok)

    def test_arbitrary_web_is_ask_strict(self) -> None:
        with TemporaryDirectory() as tmp:
            r = self._runner(tmp)
            res = r.run("web_search", query="python asyncio")
            self.assertEqual(res.status, "needs_approval")
            self.assertTrue(res.requires_approval)

    def test_docs_fetch_requires_approval(self) -> None:
        with TemporaryDirectory() as tmp:
            r = self._runner(tmp)
            res = r.run("docs_fetch", url="https://docs.python.org/3/")
            self.assertEqual(res.status, "needs_approval")

    def test_package_metadata_requires_approval(self) -> None:
        with TemporaryDirectory() as tmp:
            r = self._runner(tmp)
            res = r.run("package_metadata_lookup", url="https://pypi.org/pypi/requests/json")
            self.assertEqual(res.status, "needs_approval")

    def test_unknown_tool_blocked(self) -> None:
        with TemporaryDirectory() as tmp:
            res = self._runner(tmp).run("rm_rf", url="x")
            self.assertEqual(res.status, "blocked")

    def test_privacy_strict_blocks_everything(self) -> None:
        with TemporaryDirectory() as tmp:
            r = self._runner(tmp, privacy_strict=True, fetcher=lambda u: "data")
            for tool in WEB_TOOLS:
                res = r.run(tool, url="https://docs.python.org", approved=True)
                self.assertEqual(res.status, "blocked")

    def test_approved_docs_fetch_executes_and_redacts(self) -> None:
        with TemporaryDirectory() as tmp:
            r = self._runner(
                tmp,
                fetcher=lambda u: "api_key=sk-abcdefghijklmnop1234567890 doc body",
            )
            res = r.run(
                "docs_fetch",
                url="https://docs.python.org/3/library/json.html",
                approved=True,
                purpose="json api",
                approval_id="appr-1",
            )
            self.assertEqual(res.status, "ok")
            self.assertTrue(res.audit_logged)
            self.assertNotIn("sk-abcdefghijklmnop1234567890", res.redacted_summary)
            self.assertNotIn("sk-abcdefghijklmnop1234567890", str(res.to_dict()))
            self.assertTrue(res.content_hash)
            self.assertEqual(res.citations, ("https://docs.python.org/3/library/json.html",))

    def test_no_fetcher_means_no_real_network(self) -> None:
        with TemporaryDirectory() as tmp:
            r = self._runner(tmp)  # default fetcher is None
            res = r.run("docs_fetch", url="https://docs.python.org", approved=True)
            self.assertEqual(res.status, "error")
            self.assertIn("sin red real", res.reason)

    def test_docs_fetch_requires_url_before_fetcher_runs(self) -> None:
        calls = []

        def fetcher(target: str) -> str:
            calls.append(target)
            return "body"

        with TemporaryDirectory() as tmp:
            r = self._runner(tmp, fetcher=fetcher)
            res = r.run("docs_fetch", query="https://docs.python.org/3/", approved=True)
            self.assertEqual(res.status, "blocked")
            self.assertIn("URL", res.reason)
            self.assertEqual(calls, [])

    def test_audit_log_records_only_executed_calls(self) -> None:
        with TemporaryDirectory() as tmp:
            r = self._runner(tmp, fetcher=lambda u: "ok body")
            r.run("docs_fetch", url="https://docs.python.org/a", approved=True, purpose="p")
            r.run("web_fetch", url="http://blocked.example")  # not approved
            log = r.audit_log()
            self.assertEqual(len(log), 1)
            self.assertEqual(log[0]["tool"], "docs_fetch")
            self.assertEqual(log[0]["source_type"], "official_docs")
            self.assertEqual(log[0]["citations"], ["https://docs.python.org/a"])

    def test_available_reports_disabled_under_privacy(self) -> None:
        with TemporaryDirectory() as tmp:
            self.assertTrue(self._runner(tmp).available()["enabled"])
            self.assertFalse(self._runner(tmp, privacy_strict=True).available()["enabled"])

    def test_official_docs_only_rejects_non_official_even_approved(self) -> None:
        with TemporaryDirectory() as tmp:
            r = WebToolRunner(
                data_dir=Path(tmp),
                policy=NetworkPolicy(allow_docs="ask", official_docs_only=True),
                fetcher=lambda u: "body",
            )
            res = r.run("docs_fetch", url="http://random-blog.example/post", approved=True)
            self.assertNotEqual(res.status, "ok")

    def test_official_docs_only_rejects_host_spoofing_vectors(self) -> None:
        rejected = (
            "https://docs.python.org@evil.example/a",
            "https://docs.evil.example/a",
            "https://evil.example/docs/python",
            "https://evilreadthedocs.io/a",
        )
        for url in rejected:
            with self.subTest(url=url):
                self.assertFalse(_looks_like_official_docs(url))

    def test_official_docs_only_allows_exact_and_suffix_hosts(self) -> None:
        self.assertTrue(_looks_like_official_docs("https://docs.python.org/3/"))
        self.assertTrue(_looks_like_official_docs("https://project.readthedocs.io/en/latest/"))


class WebToolEndpointTests(unittest.TestCase):
    def test_capabilities_and_audit_endpoints(self) -> None:
        import json
        import shutil
        import urllib.request
        from uuid import uuid4

        from nexo.agent_runtime import AgentRuntime
        from nexo.event_bus import EventBus
        from nexo.operational_memory import OperationalMemory
        from tests.http_test_utils import start_loopback_server

        root = Path(__file__).resolve().parents[1] / ".test_tmp" / f"web-{uuid4().hex}"
        root.mkdir(parents=True, exist_ok=True)
        try:
            data_dir = root / ".chatbot_data" / "test"
            runtime = AgentRuntime.for_project(
                project_root=root,
                data_dir=data_dir,
                event_bus=EventBus.for_data_dir(data_dir),
                operational_memory=OperationalMemory.for_data_dir(data_dir),
            )
            server, port = start_loopback_server(runtime)
            try:
                headers = {"X-Nexo-Token": str(getattr(server, "nexo_auth_token", ""))}
                with urllib.request.urlopen(
                    urllib.request.Request(f"http://127.0.0.1:{port}/capabilities", headers=headers),
                    timeout=5,
                ) as resp:
                    caps = json.loads(resp.read())
                self.assertIn("web_tools", caps)
                self.assertEqual(sorted(caps["web_tools"]["tools"]), sorted(WEB_TOOLS))
                with urllib.request.urlopen(
                    urllib.request.Request(f"http://127.0.0.1:{port}/web/audit", headers=headers),
                    timeout=5,
                ) as resp:
                    audit = json.loads(resp.read())
                self.assertIn("entries", audit)
                self.assertEqual(audit["count"], 0)
            finally:
                server.shutdown()
                server.server_close()
        finally:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
