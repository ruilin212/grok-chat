"""grok-chat 后端测试：用 Flask test client，xAI 调用全部 mock，不发真实请求。"""
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app, reset_rate_limit  # noqa: E402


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
        reset_rate_limit()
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
        r = self.client.post(f"/api/conversations/{conv['id']}/chat", json={"content": "你好", "stream": False})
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
        r = self.client.post(f"/api/conversations/{conv['id']}/chat", json={"content": "你好", "stream": False})
        self.assertEqual(r.status_code, 503)
        self.assertIn("XAI_API_KEY", r.get_json()["error"])

    @patch("app.requests.post", return_value=FakeResponse(401, {"error": {"message": "bad key"}}))
    def test_chat_xai_401_chinese_error(self, _mock):
        conv = self._conv()
        r = self.client.post(f"/api/conversations/{conv['id']}/chat", json={"content": "你好", "stream": False})
        self.assertEqual(r.status_code, 502)
        self.assertIn("401", r.get_json()["error"])
        self.assertIn("API Key", r.get_json()["error"])

    @patch("app.requests.post", return_value=ok_reply("导出测试"))
    def test_export_markdown(self, _mock):
        conv = self._conv(title="导出对话")
        self.client.post(f"/api/conversations/{conv['id']}/chat", json={"content": "你好", "stream": False})
        r = self.client.get(f"/api/conversations/{conv['id']}/export")
        self.assertEqual(r.status_code, 200)
        text = r.data.decode("utf-8")
        self.assertIn("# 导出对话", text)
        self.assertIn("## 你", text)
        self.assertIn("## Grok", text)
        self.assertIn("导出测试", text)


if __name__ == "__main__":
    unittest.main()


class FakeStreamResponse:
    """模拟 xAI 流式响应：iter_lines 产出 SSE 行。"""

    def __init__(self, status_code=200, chunks=None, usage=None):
        self.status_code = status_code
        self._chunks = chunks or ["你好", "，我是 Grok。"]
        self._usage = usage or {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        self.text = ""

    def iter_lines(self, decode_unicode=True):
        for c in self._chunks:
            yield f"data: {json.dumps({'choices': [{'delta': {'content': c}}]}, ensure_ascii=False)}"
        yield f"data: {json.dumps({'usage': self._usage}, ensure_ascii=False)}"
        yield "data: [DONE]"


class FakeModelsResponse:
    def __init__(self, status_code, data):
        self.status_code = status_code
        self._data = data

    def json(self):
        return self._data


class GrokChatAdvancedTest(GrokChatTest):
    """新增功能测试：流式、系统提示词、模板、搜索、统计、分支、附件、健康、限流。"""

    def _chat(self, conv_id, content="你好", stream=True):
        return self.client.post(
            f"/api/conversations/{conv_id}/chat",
            json={"content": content, "stream": stream},
        )

    @patch("app.requests.post", return_value=FakeStreamResponse())
    def test_stream_chat_sse_and_persist(self, _mock):
        conv = self._conv()
        r = self._chat(conv["id"], "你好")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertIn("text/event-stream", r.content_type)
        body = r.data.decode("utf-8")
        self.assertIn('"type": "delta"', body)
        self.assertIn("你好", body)
        self.assertIn('"type": "done"', body)
        self.assertIn('"total_tokens": 15', body)
        msgs = self.client.get(f"/api/conversations/{conv['id']}/messages").get_json()
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant"])
        self.assertEqual(msgs[1]["content"], "你好，我是 Grok。")
        self.assertEqual(msgs[1]["total_tokens"], 15)
        self.assertIsNotNone(msgs[1]["cost_usd"])

    @patch("app.requests.post")
    def test_stream_failure_falls_back_to_nonstream(self, mock_post):
        # 第一次流式调用返回 401，尚未输出内容 -> 回退非流式成功
        err_stream = FakeStreamResponse(status_code=401)
        err_stream.text = json.dumps({"error": {"message": "bad key"}})
        mock_post.side_effect = [err_stream, ok_reply("回退成功")]
        conv = self._conv()
        r = self._chat(conv["id"], "你好")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertIn("回退成功", r.data.decode("utf-8"))
        self.assertEqual(mock_post.call_count, 2)
        self.assertFalse(mock_post.call_args.kwargs.get("stream"))

    @patch("app.requests.post", return_value=ok_reply())
    def test_system_prompt_sent_first(self, mock_post):
        conv = self._conv(system_prompt="你是一名翻译")
        r = self._chat(conv["id"], "hello", stream=False)
        self.assertEqual(r.status_code, 200, r.data)
        sent = mock_post.call_args.kwargs["json"]
        self.assertEqual(sent["messages"][0], {"role": "system", "content": "你是一名翻译"})
        self.assertEqual(sent["messages"][1], {"role": "user", "content": "hello"})
        # PATCH 改系统提示词
        r = self.client.patch(
            f"/api/conversations/{conv['id']}", json={"system_prompt": "你是老师"}
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["system_prompt"], "你是老师")

    def test_templates_crud_and_apply(self):
        seeded = self.client.get("/api/templates").get_json()
        self.assertEqual(len(seeded), 5)
        self.assertTrue(all(t["is_builtin"] for t in seeded))
        names = [t["name"] for t in seeded]
        self.assertIn("翻译助手", names)
        self.assertIn("代码审查", names)
        # 内置模板不能删
        self.assertEqual(self.client.delete(f"/api/templates/{seeded[0]['id']}").status_code, 400)
        # 新建 / 应用 / 删除自定义模板
        r = self.client.post(
            "/api/templates",
            json={"name": "我的模板", "system_prompt": "你是助手", "description": "测试"},
        )
        self.assertEqual(r.status_code, 201, r.data)
        tpl_id = r.get_json()["id"]
        conv = self._conv()
        r = self.client.post(
            f"/api/conversations/{conv['id']}/apply-template", json={"template_id": tpl_id}
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["system_prompt"], "你是助手")
        self.assertEqual(self.client.delete(f"/api/templates/{tpl_id}").status_code, 200)
        # 空名称 400
        self.assertEqual(
            self.client.post("/api/templates", json={"name": "", "system_prompt": "x"}).status_code,
            400,
        )

    @patch("app.requests.post", return_value=ok_reply())
    def test_search_and_stats(self, _mock):
        conv = self._conv()
        self._chat(conv["id"], "量子计算机原理", stream=False)
        hits = self.client.get("/api/search?q=量子").get_json()
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["conversation_id"], conv["id"])
        self.assertIn("量子", hits[0]["snippet"])
        self.assertEqual(self.client.get("/api/search?q=不存在的词xyz").get_json(), [])
        stats = self.client.get("/api/stats").get_json()
        self.assertEqual(stats["total_messages"], 2)
        self.assertEqual(stats["total_conversations"], 1)
        self.assertEqual(stats["total_tokens"], 15)
        self.assertGreater(stats["total_cost_usd"], 0)
        self.assertEqual(len(stats["per_day"]), 1)
        self.assertEqual(stats["per_day"][0]["messages"], 2)
        self.assertEqual(stats["per_model"][0]["model"], "grok-4.7")

    @patch("app.requests.post", return_value=ok_reply())
    def test_fork_and_delete_message(self, _mock):
        conv = self._conv()
        self._chat(conv["id"], "第一条", stream=False)
        msgs = self.client.get(f"/api/conversations/{conv['id']}/messages").get_json()
        user_msg = msgs[0]
        r = self.client.post(
            f"/api/conversations/{conv['id']}/fork",
            json={"up_to_message_id": user_msg["id"]},
        )
        self.assertEqual(r.status_code, 201, r.data)
        forked = r.get_json()
        self.assertTrue(forked["title"].endswith("（分支）"))
        forked_msgs = self.client.get(
            f"/api/conversations/{forked['id']}/messages"
        ).get_json()
        self.assertEqual(len(forked_msgs), 1)
        self.assertEqual(forked_msgs[0]["content"], "第一条")
        # 删单条消息
        self.assertEqual(
            self.client.delete(f"/api/messages/{msgs[1]['id']}").status_code, 200
        )
        left = self.client.get(f"/api/conversations/{conv['id']}/messages").get_json()
        self.assertEqual(len(left), 1)
        self.assertEqual(self.client.delete("/api/messages/999999").status_code, 404)

    @patch("app.requests.post", return_value=ok_reply("新的回答"))
    def test_regenerate(self, mock_post):
        conv = self._conv()
        self._chat(conv["id"], "你好", stream=False)
        # 重新生成：mock 返回流式响应
        mock_post.return_value = FakeStreamResponse(chunks=["新的回答"])
        r = self.client.post(f"/api/conversations/{conv['id']}/regenerate")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertIn("新的回答", r.data.decode("utf-8"))
        msgs = self.client.get(f"/api/conversations/{conv['id']}/messages").get_json()
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[1]["content"], "新的回答")

    @patch("app.requests.post", return_value=ok_reply())
    def test_resend_edits_message(self, mock_post):
        conv = self._conv()
        self._chat(conv["id"], "旧问题", stream=False)
        msgs = self.client.get(f"/api/conversations/{conv['id']}/messages").get_json()
        mock_post.return_value = FakeStreamResponse(chunks=["针对新问题的回答"])
        r = self.client.post(
            f"/api/conversations/{conv['id']}/messages/{msgs[0]['id']}/resend",
            json={"content": "新问题"},
        )
        self.assertEqual(r.status_code, 200, r.data)
        msgs = self.client.get(f"/api/conversations/{conv['id']}/messages").get_json()
        self.assertEqual(msgs[0]["content"], "新问题")
        self.assertEqual(msgs[1]["content"], "针对新问题的回答")

    @patch("app.requests.post", return_value=FakeStreamResponse())
    def test_attachment_text_file(self, _mock):
        import io

        conv = self._conv()
        r = self.client.post(
            f"/api/conversations/{conv['id']}/chat",
            data={
                "content": "帮我看看这段代码",
                "file": (io.BytesIO(b"print('hi')\n"), "a.py"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(r.status_code, 200, r.data)
        msgs = self.client.get(f"/api/conversations/{conv['id']}/messages").get_json()
        self.assertEqual(msgs[0]["attachment_name"], "a.py")
        self.assertIn("print('hi')", msgs[0]["content"])
        # 不支持的文件类型
        r = self.client.post(
            f"/api/conversations/{conv['id']}/chat",
            data={
                "content": "x",
                "file": (io.BytesIO(b"PK"), "a.zip"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(r.status_code, 400)

    def test_health_and_models_fallback(self):
        r = self.client.get("/api/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["status"], "ok")
        self.assertTrue(r.get_json()["configured"])
        del os.environ["XAI_API_KEY"]
        r = self.client.get("/api/models")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["source"], "fallback")
        self.assertIn("grok-4.7", r.get_json()["models"])
        os.environ["XAI_API_KEY"] = "xai-test-key"

    @patch("app.requests.get")
    def test_models_live(self, mock_get):
        import app as app_module

        app_module._models_cache.update({"at": 0.0, "data": None})
        mock_get.return_value = FakeModelsResponse(
            200, {"data": [{"id": "grok-4.7"}, {"id": "grok-4.1-fast"}, {"id": "whisper-large"}]}
        )
        r = self.client.get("/api/models")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertEqual(data["source"], "live")
        self.assertIn("grok-4.7", data["models"])
        self.assertNotIn("whisper-large", data["models"])

    @patch("app.requests.post", return_value=ok_reply())
    def test_chat_rate_limit(self, _mock):
        conv = self._conv()
        for _ in range(10):
            r = self._chat(conv["id"], "hi", stream=False)
            self.assertEqual(r.status_code, 200, r.data)
        r = self._chat(conv["id"], "hi", stream=False)
        self.assertEqual(r.status_code, 429)
        self.assertIn("太快", r.get_json()["error"])
