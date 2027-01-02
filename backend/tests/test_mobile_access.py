import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from mobile_access import (  # noqa: E402
    is_mobile_protected_path,
    mobile_access_allowed,
    mobile_token_from_env,
    mobile_token_valid,
    needs_mobile_token,
)

MOBILE_HTML = BACKEND_DIR / "mobile.html"


class MobileAccessPolicyTests(unittest.TestCase):
    def test_no_token_env_means_open(self):
        with mock.patch.dict(os.environ, {"XIAOXING_MOBILE_TOKEN": ""}):
            self.assertEqual(mobile_token_from_env(), "")
            self.assertFalse(needs_mobile_token("/m", "192.168.1.20"))
            self.assertTrue(mobile_access_allowed("/api/health", "192.168.1.20", ""))

    def test_lan_requests_need_token_but_loopback_is_exempt(self):
        with mock.patch.dict(os.environ, {"XIAOXING_MOBILE_TOKEN": "s3cret"}):
            self.assertTrue(needs_mobile_token("/m", "192.168.1.20"))
            self.assertTrue(needs_mobile_token("/api/chat/stream", "192.168.1.20"))
            self.assertFalse(needs_mobile_token("/m", "127.0.0.1"))
            self.assertFalse(needs_mobile_token("/api/chat", "::1"))
            self.assertFalse(needs_mobile_token("/docs", "192.168.1.20"))
            self.assertTrue(mobile_access_allowed("/m", "192.168.1.20", "s3cret"))
            self.assertFalse(mobile_access_allowed("/m", "192.168.1.20", "wrong"))
            self.assertFalse(mobile_access_allowed("/api/chat", "192.168.1.20", ""))
            self.assertTrue(mobile_access_allowed("/api/chat", "127.0.0.1", ""))

    def test_token_validation_strips_whitespace(self):
        with mock.patch.dict(os.environ, {"XIAOXING_MOBILE_TOKEN": " s3cret "}):
            self.assertEqual(mobile_token_from_env(), "s3cret")
            self.assertTrue(mobile_token_valid(" s3cret "))
            self.assertFalse(mobile_token_valid(""))

    def test_protected_paths(self):
        self.assertTrue(is_mobile_protected_path("/m"))
        self.assertTrue(is_mobile_protected_path("/m/"))
        self.assertTrue(is_mobile_protected_path("/api/health"))
        self.assertFalse(is_mobile_protected_path("/docs"))
        self.assertFalse(is_mobile_protected_path("/openapi.json"))


class MobilePageAssetTests(unittest.TestCase):
    def test_mobile_page_is_self_contained_and_wired(self):
        html = MOBILE_HTML.read_text(encoding="utf-8")
        # 手机适配与核心交互
        self.assertIn('name="viewport"', html)
        self.assertIn("viewport-fit=cover", html)
        self.assertIn("/api/chat/stream", html)
        self.assertIn("/api/history/", html)
        self.assertIn("/api/memories/", html)
        self.assertIn("/api/greeting/", html)
        self.assertIn("/api/proactive/", html)
        self.assertIn("showProactiveMessage", html)
        self.assertIn("splitBubbleTexts", html)
        self.assertIn("X-Mobile-Token", html)
        self.assertIn("XIAOXING_MOBILE_TOKEN", html)
        # 默认用独立测试身份，不污染桌面端 default_user 的记录
        self.assertIn("mobile_test", html)
        # 不依赖外部 CDN，断网/局域网内也能打开
        self.assertNotIn("http://", html)
        self.assertNotIn("https://", html)


class MobileEndpointTests(unittest.TestCase):
    """通过 TestClient 验证 /m 与 /api 的口令中间件（使用临时数据目录）。"""

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="xiaoxing-mobile-test-")
        self.addCleanup(shutil.rmtree, self.tmp_dir, True)
        env = mock.patch.dict(
            os.environ,
            {
                "XIAOXING_DATA_DIR": self.tmp_dir,
                "XIAOXING_MOBILE_TOKEN": "s3cret",
                "XIAOXING_ENABLE_MEM0": "0",
            },
        )
        env.start()
        self.addCleanup(env.stop)

        import importlib
        import main as main_module
        importlib.reload(main_module)
        self.main = main_module
        from fastapi.testclient import TestClient
        self.TestClient = TestClient
        self.client = TestClient(main_module.app)

    def test_mobile_page_requires_token_for_lan_clients(self):
        denied = self.client.get("/m")
        self.assertEqual(denied.status_code, 401)
        self.assertIn("需要访问口令", denied.text)

        allowed = self.client.get("/m?token=s3cret")
        self.assertEqual(allowed.status_code, 200)
        self.assertIn("小星 · 手机版", allowed.text)

    def test_api_requires_token_for_lan_clients_and_accepts_header(self):
        self.assertEqual(self.client.get("/api/health").status_code, 401)
        self.assertEqual(
            self.client.get("/api/health", headers={"X-Mobile-Token": "wrong"}).status_code,
            401,
        )
        ok = self.client.get("/api/health", headers={"X-Mobile-Token": "s3cret"})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()["status"], "ok")

    def test_loopback_client_keeps_working_without_token(self):
        local = self.TestClient(self.main.app, client=("127.0.0.1", 50000))
        self.assertEqual(local.get("/api/health").status_code, 200)
        page = local.get("/m")
        self.assertEqual(page.status_code, 200)
        self.assertIn("小星 · 手机版", page.text)

    def test_stream_failure_reuses_turn_on_normal_endpoint(self):
        from acceptance.p1_continuity import make_engine
        engine = make_engine(Path(self.tmp_dir), False)
        self.addCleanup(engine.client.close)
        body = dict(user_id="offline", message="风吹过来了", turn_id="logical-1")
        local = self.TestClient(self.main.app, client=("127.0.0.1", 50000))
        with mock.patch.object(self.main, "engine", engine), mock.patch.object(self.main, "API_KEY", "offline"):
            with mock.patch.object(engine.client.chat.completions, "create", side_effect=TimeoutError):
                failed = local.post("/api/chat/stream", json=body)
            self.assertIn("model_unavailable", failed.text)
            body["retry"] = True
            self.assertTrue(local.post("/api/chat", json=body).json()["reply"])
            self.assertEqual(2, engine._turn_meta["offline"]["attempt"])
            self.assertEqual(409, local.post("/api/chat", json=body).status_code)
            self.assertIn("turn_unavailable", local.post("/api/chat/stream", json=body).text)
            self.assertEqual(2, len(engine._get_history("offline")))

    def test_root_redirects_to_mobile_page(self):
        local = self.TestClient(
            self.main.app, client=("127.0.0.1", 50000), follow_redirects=False
        )
        res = local.get("/")
        self.assertIn(res.status_code, (302, 307))
        self.assertEqual(res.headers.get("location"), "/m")

    def test_short_draft_failure_and_retry_across_transports(self):
        from acceptance.p1_continuity import make_engine
        engine = make_engine(Path(self.tmp_dir), False)
        self.addCleanup(engine.client.close)
        local = self.TestClient(self.main.app, client=("127.0.0.1", 50000))
        body = dict(user_id="limit", message="写一句标语，最多三个字。", turn_id="ad")
        with mock.patch.object(self.main, "engine", engine), mock.patch.object(self.main, "API_KEY", "offline"):
            failed = local.post("/api/chat/stream", json=body)
            self.assertIn("draft_rejected", failed.text)
            self.assertNotIn('"token"', failed.text)
            body["retry"] = True
            failed = local.post("/api/chat", json=body)
            self.assertEqual(502, failed.status_code)
            self.assertEqual("draft_rejected", failed.json()["code"])
            self.assertFalse(engine._get_history("limit"))
            engine.clear_history("limit")
            self.assertEqual(409, local.post("/api/chat", json=body).status_code)

    def test_memory_edit_requires_version_and_rejects_slot_change(self):
        client = self.TestClient(self.main.app, client=("127.0.0.1", 50000))
        db = self.main.engine.memory_manager
        db.store_facts("edit-user", [dict(role="user", content="我喜欢滑雪")])
        url = "/api/memories/edit-user"
        old = client.get(url).json()["memories"][0]
        path = url + "/" + old["id"]
        body = dict(kind="corrected", value="游泳", version=old["edit_version"])
        self.assertEqual(401, self.client.patch(path, json=body).status_code)
        self.assertEqual(422, client.patch(path, json=dict(body, slot="job")).status_code)
        self.assertEqual(422, client.patch(path, json=dict(body, value="密码示例")).status_code)
        self.assertEqual(200, client.patch(path, json=body).status_code)
        self.assertEqual(409, client.patch(path, json=body).status_code)
        new = client.get(url).json()["memories"][0]
        self.assertEqual(("hobby", "游泳", "corrected"), (new["slot"], new["value"], new["edit_kind"]))


if __name__ == "__main__":
    unittest.main()
