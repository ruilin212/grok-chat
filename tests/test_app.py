"""grok-chat 后端测试：用 Flask test client，xAI 调用全部 mock，不发真实请求。"""
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402


class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload

    @property
    def text(self):
        return json.dumps(self._payload, ensure_ascii=False)


def ok_reply(content="你好，我是 Grok。", usage=None):
    return FakeResponse(200, {
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": usage or {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    })


class GrokChatTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["GROK_CHAT_DB"] = os.path.join(self._tmp.name, "test.db")
        os.environ["XAI_API_KEY"] = "xai-test-key"
        self.app = create_app({"TESTING": True})
        self.client = self.app.test_client()

    def tearDown(self):
        self._tmp.cleanup()
        os.environ.pop("GROK_CHAT_DB", None)
        os.environ.pop("XAI_API_KEY", None)

    def _conv(self, **kw):
        r = self.client.post("/api/conversations", json=kw or {"title": "测试"})
        self.assertEqual(r.status_code, 201, r.data)
        return r.get_json()

    def test_status_configured(self):
        self.assertTrue(self.client.get("/api/status").get_json()["configured"])
        del os.environ["XAI_API_KEY"]
        self.assertFalse(self.client.get("/api/status").get_json()["configured"])
        os.environ["XAI_API_KEY"] = "xai-test-key"

    def test_conversation_crud(self):
        conv = self._conv()
        self.assertEqual(self.client.get("/api/conversations").get_json()[0]["title"], "测试")
        r = self.client.patch(f"/api/conversations/{conv['id']}", json={"title": "改名", "temperature": 0.2})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["title"], "改名")
        self.assertEqual(r.get_json()["temperature"], 0.2)
        r = self.client.patch(f"/api/conversations/{conv['id']}", json={"temperature": 99})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.client.delete(f"/api/conversations/{conv['id']}").status_code, 200)
        self.assertEqual(self.client.get(f"/api/conversations/{conv['id']}").status_code, 404)

    @patch("app.requests.post", return_value=ok_reply())
    def test_chat_success_persists_and_returns_usage(self, mock_post):
        conv = self._conv(model="grok-3", temperature=0.5)
        r = self.client.post(f"/api/conversations/{conv['id']}/chat", json={"content": "你好"})
        self.assertEqual(r.status_code, 200, r.data)
        data = r.get_json()
        self.assertEqual(data["reply"], "你好，我是 Grok。")
        self.assertEqual(data["usage"]["total_tokens"], 15)
        # 请求确实带了模型、温度和历史
        sent = mock_post.call_args.kwargs["json"]
        self.assertEqual(sent["model"], "grok-3")
        self.assertEqual(sent["temperature"], 0.5)
        self.assertEqual(sent["messages"][0], {"role": "user", "content": "你好"})
        # 消息持久化到数据库
        msgs = self.client.get(f"/api/conversations/{conv['id']}/messages").get_json()
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant"])
        self.assertEqual(msgs[1]["total_tokens"], 15)
        # 首条消息后标题自动取自用户问题
        self.assertEqual(self.client.get(f"/api/conversations/{conv['id']}").get_json()["title"], "你好")

    def test_chat_without_api_key(self):
        conv = self._conv()
        del os.environ["XAI_API_KEY"]
        r = self.client.post(f"/api/conversations/{conv['id']}/chat", json={"content": "你好"})
        self.assertEqual(r.status_code, 503)
        self.assertIn("XAI_API_KEY", r.get_json()["error"])

    @patch("app.requests.post", return_value=FakeResponse(401, {"error": {"message": "bad key"}}))
    def test_chat_xai_401_chinese_error(self, _mock):
        conv = self._conv()
        r = self.client.post(f"/api/conversations/{conv['id']}/chat", json={"content": "你好"})
        self.assertEqual(r.status_code, 502)
        self.assertIn("401", r.get_json()["error"])
        self.assertIn("API Key", r.get_json()["error"])

    @patch("app.requests.post", return_value=ok_reply("导出测试"))
    def test_export_markdown(self, _mock):
        conv = self._conv(title="导出对话")
        self.client.post(f"/api/conversations/{conv['id']}/chat", json={"content": "你好"})
        r = self.client.get(f"/api/conversations/{conv['id']}/export")
        self.assertEqual(r.status_code, 200)
        text = r.data.decode("utf-8")
        self.assertIn("# 导出对话", text)
        self.assertIn("## 你", text)
        self.assertIn("## Grok", text)
        self.assertIn("导出测试", text)


if __name__ == "__main__":
    unittest.main()
