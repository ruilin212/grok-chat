"""Grok 对话小应用 — 全栈版后端（Flask + SQLite）.

功能：多对话、流式（SSE）回复、Markdown 渲染、系统提示词、提示词模板库、
全文搜索、用量统计看板、对话分支、文件附件、费用估算、限流、健康检查。

API Key 只从环境变量 XAI_API_KEY 读取，绝不写进代码、绝不存数据库。
数据库只保存对话、消息和模板（data/grok_chat.db，可用 GROK_CHAT_DB 改路径）。

启动：
    export XAI_API_KEY="xai-..."
    pip install -r requirements.txt
    python app.py
    # 打开 http://127.0.0.1:5000
"""
import json
import os
import re
import sqlite3
import time
from datetime import datetime, timezone

import requests
from flask import Flask, Response, g, jsonify, request, send_from_directory

XAI_URL = "https://api.x.ai/v1/chat/completions"
XAI_MODELS_URL = "https://api.x.ai/v1/models"
DEFAULT_MODEL = "grok-4.7"

# 模型列表：优先从 /v1/models 拉取，失败时用下面这个内置列表。
# 内置模型 id 来自 xAI 官方文档 https://docs.x.ai/docs/models（2026-12-06 查阅）。
FALLBACK_MODELS = [
    "grok-4.7",
    "grok-4",
    "grok-4-fast",
    "grok-4.1-fast",
    "grok-3",
    "grok-3-mini",
    "grok-code-fast-1",
]

# 费用表（美元 / 100 万 tokens），来自 xAI 官方文档
# https://docs.x.ai/docs/models（2026-12-06 查阅，grok-4.7 为 $2.00/$6.00）。
# 注意：价格可能调整，这里只是估算，账单以 xAI 官方为准。
# 未列出的模型不估算费用，只显示 tokens。
PRICES = {
    "grok-4.7": (2.00, 6.00),
    "grok-4": (3.00, 15.00),
    "grok-4-fast": (0.20, 0.50),
    "grok-4.1-fast": (0.20, 0.50),
    "grok-3": (3.00, 15.00),
    "grok-3-mini": (0.30, 0.50),
    "grok-code-fast-1": (0.20, 1.50),
}

# 内置提示词模板（首次建库时写入，is_builtin=1，不可删除，可编辑）。
BUILTIN_TEMPLATES = [
    (
        "翻译助手",
        "你是一名专业翻译。请把用户给出的内容翻译成目标语言，保留原文的语气和格式，专有名词尽量保留原文。翻译后不要加多余解释，除非用户要求。",
        "中英互译，保留格式和语气",
    ),
    (
        "代码审查",
        "你是一名资深代码审查员。审查用户给出的代码，指出 bug、性能问题、安全隐患和可读性问题，并给出修改后的代码片段。回答用中文，先给结论再分点说明。",
        "审查代码，指出问题并给修改建议",
    ),
    (
        "写作润色",
        "你是一名中文写作编辑。帮用户润色文字：改掉语病、让表达更简洁有力，保留原意和作者语气。先给出改后全文，再简要说明主要改动。",
        "润色中文，改语病、提表达",
    ),
    (
        "学习解释",
        "你是一名耐心的好老师。用通俗易懂的语言解释用户的问题，先讲直觉和例子，再讲原理，必要时用分点和类比。不要一次讲太多，讲完问用户哪里还不清楚。",
        "把难概念讲简单，先例子后原理",
    ),
    (
        "邮件起草",
        "你是一名商务写作助手。按用户的要求起草邮件：主题明确、结构清晰、语气得体。先给出一版草稿，再给一版更简短的备选。",
        "起草工作邮件，给两版备选",
    ),
]

# 附件限制：只接受纯文本/代码类文件，最大 100KB。
ALLOWED_EXTS = {".txt", ".md", ".py", ".js", ".ts", ".json", ".csv", ".html", ".css", ".xml", ".yaml", ".yml", ".log"}
MAX_ATTACHMENT_BYTES = 100 * 1024

# 聊天限流：每个 IP 每分钟最多 10 次聊天请求（内存计数，重启清零）。
RATE_LIMIT_PER_MINUTE = 10
RATE_WINDOW_SECONDS = 60
_RATE = {}  # ip -> [timestamps]


def reset_rate_limit():
    """测试用：清空限流计数。"""
    _RATE.clear()


def _rate_limited(ip):
    now = time.time()
    stamps = [t for t in _RATE.get(ip, []) if now - t < RATE_WINDOW_SECONDS]
    if len(stamps) >= RATE_LIMIT_PER_MINUTE:
        _RATE[ip] = stamps
        return True
    stamps.append(now)
    _RATE[ip] = stamps
    return False


SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL DEFAULT '新对话',
    model TEXT NOT NULL DEFAULT 'grok-4.7',
    temperature REAL NOT NULL DEFAULT 0.7,
    system_prompt TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    attachment_name TEXT,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    total_tokens INTEGER,
    cost_usd REAL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, id);
CREATE TABLE IF NOT EXISTS templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    system_prompt TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    is_builtin INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
"""


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get_db():
    if "db" not in g:
        db_path = os.environ.get(
            "GROK_CHAT_DB",
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "grok_chat.db"),
        )
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(SCHEMA)
        _ensure_fts(conn)
        _seed_templates(conn)
        conn.commit()
        g.db = conn
    return g.db


def _ensure_fts(conn):
    """全文搜索：FTS5 虚拟表 + 同步触发器；不支持 FTS5 时静默跳过，搜索改用 LIKE。"""
    try:
        conn.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5("
            "content, content='messages', content_rowid='id', tokenize='unicode61')"
        )
        conn.execute(
            "CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN "
            "INSERT INTO messages_fts(rowid, content) VALUES (new.id, new.content); END"
        )
        conn.execute(
            "CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN "
            "INSERT INTO messages_fts(messages_fts, rowid, content) "
            "VALUES ('delete', old.id, old.content); END"
        )
        conn.execute(
            "CREATE TRIGGER IF NOT EXISTS messages_au AFTER UPDATE ON messages BEGIN "
            "INSERT INTO messages_fts(messages_fts, rowid, content) "
            "VALUES ('delete', old.id, old.content); "
            "INSERT INTO messages_fts(rowid, content) VALUES (new.id, new.content); END"
        )
    except sqlite3.OperationalError:
        pass


def _seed_templates(conn):
    if conn.execute("SELECT COUNT(*) FROM templates").fetchone()[0] == 0:
        ts = now_iso()
        for name, prompt, desc in BUILTIN_TEMPLATES:
            conn.execute(
                "INSERT INTO templates (name, system_prompt, description, is_builtin, created_at)"
                " VALUES (?, ?, ?, 1, ?)",
                (name, prompt, desc, ts),
            )


def close_db(_exc=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def conversation_dict(row, db=None):
    d = dict(row)
    if db is not None:
        d["message_count"] = db.execute(
            "SELECT COUNT(*) FROM messages WHERE conversation_id = ?", (row["id"],)
        ).fetchone()[0]
        last = db.execute(
            "SELECT content FROM messages WHERE conversation_id = ? ORDER BY id DESC LIMIT 1",
            (row["id"],),
        ).fetchone()
        d["last_message"] = last["content"][:80] if last else ""
    return d


def message_dict(row):
    return {
        "id": row["id"],
        "role": row["role"],
        "content": row["content"],
        "attachment_name": row["attachment_name"],
        "prompt_tokens": row["prompt_tokens"],
        "completion_tokens": row["completion_tokens"],
        "total_tokens": row["total_tokens"],
        "cost_usd": row["cost_usd"],
        "created_at": row["created_at"],
    }


def template_dict(row):
    return {
        "id": row["id"],
        "name": row["name"],
        "system_prompt": row["system_prompt"],
        "description": row["description"],
        "is_builtin": bool(row["is_builtin"]),
        "created_at": row["created_at"],
    }


def estimate_cost(model, prompt_tokens, completion_tokens):
    """按 PRICES 表估算费用（美元），未知模型返回 None。"""
    prices = PRICES.get(model)
    if not prices or prompt_tokens is None or completion_tokens is None:
        return None
    return round(prompt_tokens * prices[0] / 1_000_000 + completion_tokens * prices[1] / 1_000_000, 6)


def xai_error_message(status, detail=""):
    if status == 401:
        return "API Key 无效或已过期（401）。请检查服务器上的 XAI_API_KEY 是否正确，或去 console.x.ai 重新生成一个。"
    if status == 403:
        return "没有权限访问该模型或接口（403）。请确认 xAI 账户有该模型的访问权限。"
    if status == 404:
        return "模型不存在（404）。请换一个模型名，例如 grok-4.7 或 grok-4-fast。"
    if status == 429:
        return "请求太频繁或额度用完了（429）。请稍后再试，或检查 xAI 账户余额。"
    if status >= 500:
        return f"xAI 服务器出错（{status}），请稍后再试。"
    return f"请求失败（{status}）{('：' + detail[:200]) if detail else ''}，请稍后再试。"


def _xai_headers(api_key):
    return {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}


def _build_payload(conv, db):
    """组装发给 xAI 的 messages：系统提示词在前，其次是历史消息。"""
    history = db.execute(
        "SELECT role, content FROM messages WHERE conversation_id = ? ORDER BY id",
        (conv["id"],),
    ).fetchall()
    payload = []
    if conv["system_prompt"]:
        payload.append({"role": "system", "content": conv["system_prompt"]})
    payload.extend({"role": r["role"], "content": r["content"]} for r in history)
    return payload


def _save_assistant_message(db, conv_id, model, content, usage, ts):
    cost = estimate_cost(
        model, (usage or {}).get("prompt_tokens"), (usage or {}).get("completion_tokens")
    )
    cur = db.execute(
        "INSERT INTO messages (conversation_id, role, content, prompt_tokens,"
        " completion_tokens, total_tokens, cost_usd, created_at)"
        " VALUES (?, 'assistant', ?, ?, ?, ?, ?, ?)",
        (
            conv_id,
            content,
            (usage or {}).get("prompt_tokens"),
            (usage or {}).get("completion_tokens"),
            (usage or {}).get("total_tokens"),
            cost,
            ts,
        ),
    )
    db.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (ts, conv_id))
    db.commit()
    return cur.lastrowid, cost


def _nonstream_chat(api_key, conv, payload):
    """非流式调用一次 xAI，返回 (reply, usage, error_text)。"""
    resp = requests.post(
        XAI_URL,
        headers=_xai_headers(api_key),
        json={
            "model": conv["model"],
            "temperature": conv["temperature"],
            "messages": payload,
        },
        timeout=120,
    )
    if resp.status_code != 200:
        try:
            err = resp.json().get("error", {})
            detail = err.get("message") if isinstance(err, dict) else str(err)
        except ValueError:
            detail = resp.text
        return None, None, xai_error_message(resp.status_code, detail or "")
    try:
        body = resp.json()
        reply = body["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError):
        return None, None, "接口返回了无法解析的回复，请稍后再试。"
    if not reply:
        return None, None, "接口返回了空回复，请换个问题再试一次。"
    return reply, body.get("usage") or {}, None


def _stream_chat(api_key, conv, payload):
    """流式调用 xAI，生成 (kind, data)：kind 为 delta/usage/error。

    流式失败且尚未输出任何内容时，调用方应回退到非流式。
    """
    resp = requests.post(
        XAI_URL,
        headers=_xai_headers(api_key),
        json={
            "model": conv["model"],
            "temperature": conv["temperature"],
            "messages": payload,
            "stream": True,
            "stream_options": {"include_usage": True},
        },
        timeout=120,
        stream=True,
    )
    if resp.status_code != 200:
        try:
            detail = resp.text[:500]
            err = json.loads(detail).get("error", {})
            detail = err.get("message") if isinstance(err, dict) else detail
        except ValueError:
            pass
        yield "error", xai_error_message(resp.status_code, detail or "")
        return
    if not callable(getattr(resp, "iter_lines", None)):
        # 非流式响应被误当成流式：交给调用方回退到非流式
        yield "error", "流式响应不可用，正在回退到普通模式。"
        return
    for raw in resp.iter_lines(decode_unicode=True):
        if not raw:
            continue
        line = raw.strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            chunk = json.loads(data)
        except ValueError:
            continue
        usage = chunk.get("usage")
        if usage:
            yield "usage", usage
            continue
        try:
            delta = chunk["choices"][0]["delta"].get("content") or ""
        except (KeyError, IndexError, TypeError):
            continue
        if delta:
            yield "delta", delta


def _sse(data):
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


_models_cache = {"at": 0.0, "data": None}


def _fetch_models(api_key):
    """拉取 /v1/models，10 分钟缓存；失败返回内置列表。"""
    now = time.time()
    if _models_cache["data"] is not None and now - _models_cache["at"] < 600:
        return _models_cache["data"], "cache"
    try:
        resp = requests.get(XAI_MODELS_URL, headers={"Authorization": f"Bearer {api_key}"}, timeout=15)
        if resp.status_code == 200:
            ids = sorted({m["id"] for m in resp.json().get("data", []) if m.get("id")})
            chat_ids = [i for i in ids if "grok" in i.lower()]
            if chat_ids:
                _models_cache.update({"at": now, "data": chat_ids})
                return chat_ids, "live"
    except requests.RequestException:
        pass
    return list(FALLBACK_MODELS), "fallback"


def create_app(test_config=None):
    app = Flask(__name__, static_folder="static", static_url_path="")
    if test_config:
        app.config.update(test_config)

    @app.teardown_appcontext
    def teardown(_exc):
        close_db()

    @app.get("/")
    def index():
        return send_from_directory(app.static_folder, "index.html")

    @app.get("/api/health")
    def health():
        try:
            db = get_db()
            db.execute("SELECT 1").fetchone()
            db_ok = True
        except sqlite3.Error:
            db_ok = False
        return jsonify(
            {
                "status": "ok" if db_ok else "degraded",
                "configured": bool(os.environ.get("XAI_API_KEY")),
                "db": "ok" if db_ok else "error",
            }
        )

    @app.get("/api/status")
    def status():
        return jsonify({"configured": bool(os.environ.get("XAI_API_KEY"))})

    @app.get("/api/models")
    def models():
        api_key = os.environ.get("XAI_API_KEY")
        if not api_key:
            return jsonify({"models": list(FALLBACK_MODELS), "source": "fallback", "configured": False})
        ids, source = _fetch_models(api_key)
        return jsonify({"models": ids, "source": source, "configured": True})

    # ---------- 对话 ----------

    @app.get("/api/conversations")
    def list_conversations():
        db = get_db()
        rows = db.execute(
            "SELECT * FROM conversations ORDER BY updated_at DESC, id DESC"
        ).fetchall()
        return jsonify([conversation_dict(r, db) for r in rows])

    @app.post("/api/conversations")
    def create_conversation():
        data = request.get_json(silent=True) or {}
        model = data.get("model") or DEFAULT_MODEL
        try:
            temperature = float(data.get("temperature", 0.7))
        except (TypeError, ValueError):
            return jsonify({"error": "temperature 必须是数字"}), 400
        if not 0 <= temperature <= 2:
            return jsonify({"error": "temperature 须在 0 到 2 之间"}), 400
        title = (data.get("title") or "新对话").strip() or "新对话"
        system_prompt = (data.get("system_prompt") or "").strip()
        db = get_db()
        cur = db.execute(
            "INSERT INTO conversations (title, model, temperature, system_prompt, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (title, model, temperature, system_prompt, now_iso(), now_iso()),
        )
        db.commit()
        row = db.execute(
            "SELECT * FROM conversations WHERE id = ?", (cur.lastrowid,)
        ).fetchone()
        return jsonify(conversation_dict(row, db)), 201

    @app.get("/api/conversations/<int:conv_id>")
    def get_conversation(conv_id):
        db = get_db()
        row = db.execute(
            "SELECT * FROM conversations WHERE id = ?", (conv_id,)
        ).fetchone()
        if row is None:
            return jsonify({"error": "对话不存在"}), 404
        return jsonify(conversation_dict(row, db))

    @app.patch("/api/conversations/<int:conv_id>")
    def update_conversation(conv_id):
        data = request.get_json(silent=True) or {}
        db = get_db()
        row = db.execute(
            "SELECT * FROM conversations WHERE id = ?", (conv_id,)
        ).fetchone()
        if row is None:
            return jsonify({"error": "对话不存在"}), 404
        title = data.get("title")
        model = data.get("model")
        temperature = data.get("temperature")
        system_prompt = data.get("system_prompt")
        if temperature is not None:
            try:
                temperature = float(temperature)
            except (TypeError, ValueError):
                return jsonify({"error": "temperature 必须是数字"}), 400
            if not 0 <= temperature <= 2:
                return jsonify({"error": "temperature 须在 0 到 2 之间"}), 400
        db.execute(
            "UPDATE conversations SET title = COALESCE(?, title), model = COALESCE(?, model),"
            " temperature = COALESCE(?, temperature), system_prompt = COALESCE(?, system_prompt),"
            " updated_at = ? WHERE id = ?",
            (
                title.strip() if isinstance(title, str) and title.strip() else None,
                model or None,
                temperature,
                system_prompt.strip() if isinstance(system_prompt, str) else None,
                now_iso(),
                conv_id,
            ),
        )
        db.commit()
        row = db.execute(
            "SELECT * FROM conversations WHERE id = ?", (conv_id,)
        ).fetchone()
        return jsonify(conversation_dict(row, db))

    @app.delete("/api/conversations/<int:conv_id>")
    def delete_conversation(conv_id):
        db = get_db()
        row = db.execute(
            "SELECT * FROM conversations WHERE id = ?", (conv_id,)
        ).fetchone()
        if row is None:
            return jsonify({"error": "对话不存在"}), 404
        db.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
        db.commit()
        return jsonify({"deleted": True})

    @app.post("/api/conversations/<int:conv_id>/fork")
    def fork_conversation(conv_id):
        """分支：从某条消息处复制对话，生成一个新对话。"""
        data = request.get_json(silent=True) or {}
        up_to = data.get("up_to_message_id")
        db = get_db()
        conv = db.execute(
            "SELECT * FROM conversations WHERE id = ?", (conv_id,)
        ).fetchone()
        if conv is None:
            return jsonify({"error": "对话不存在"}), 404
        query = "SELECT * FROM messages WHERE conversation_id = ? ORDER BY id"
        args = (conv_id,)
        if up_to is not None:
            query = "SELECT * FROM messages WHERE conversation_id = ? AND id <= ? ORDER BY id"
            args = (conv_id, up_to)
        rows = db.execute(query, args).fetchall()
        ts = now_iso()
        cur = db.execute(
            "INSERT INTO conversations (title, model, temperature, system_prompt, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (conv["title"] + "（分支）", conv["model"], conv["temperature"], conv["system_prompt"], ts, ts),
        )
        new_id = cur.lastrowid
        for r in rows:
            db.execute(
                "INSERT INTO messages (conversation_id, role, content, attachment_name,"
                " prompt_tokens, completion_tokens, total_tokens, cost_usd, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    new_id,
                    r["role"],
                    r["content"],
                    r["attachment_name"],
                    r["prompt_tokens"],
                    r["completion_tokens"],
                    r["total_tokens"],
                    r["cost_usd"],
                    r["created_at"],
                ),
            )
        db.commit()
        row = db.execute("SELECT * FROM conversations WHERE id = ?", (new_id,)).fetchone()
        return jsonify(conversation_dict(row, db)), 201

    # ---------- 消息 ----------

    @app.get("/api/conversations/<int:conv_id>/messages")
    def list_messages(conv_id):
        db = get_db()
        if db.execute(
            "SELECT 1 FROM conversations WHERE id = ?", (conv_id,)
        ).fetchone() is None:
            return jsonify({"error": "对话不存在"}), 404
        rows = db.execute(
            "SELECT * FROM messages WHERE conversation_id = ? ORDER BY id",
            (conv_id,),
        ).fetchall()
        return jsonify([message_dict(r) for r in rows])

    @app.delete("/api/messages/<int:msg_id>")
    def delete_message(msg_id):
        db = get_db()
        row = db.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
        if row is None:
            return jsonify({"error": "消息不存在"}), 404
        db.execute("DELETE FROM messages WHERE id = ?", (msg_id,))
        db.commit()
        return jsonify({"deleted": True})

    def _read_attachment():
        """读取上传的附件（表单字段 file），返回 (suffix, name, error)。"""
        f = request.files.get("file")
        if f is None or not f.filename:
            return "", None, None
        ext = os.path.splitext(f.filename)[1].lower()
        if ext not in ALLOWED_EXTS:
            return None, None, f"附件只支持文本/代码文件（{', '.join(sorted(ALLOWED_EXTS))}），不支持 {ext or '该类型'}。"
        raw = f.read(MAX_ATTACHMENT_BYTES + 1)
        if len(raw) > MAX_ATTACHMENT_BYTES:
            return None, None, "附件超过 100KB 限制，请换个小一点的文件。"
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("utf-8", errors="replace")
        suffix = f"\n\n【附件：{f.filename}】\n```{ext[1:]}\n{text}\n```"
        return suffix, f.filename, None

    def _chat_stream_body(conv_id, user_content, attachment_suffix, attachment_name, reuse_last):
        """SSE 生成器主体：保存用户消息（如需），流式调用 xAI，保存助手回复。"""
        api_key = os.environ.get("XAI_API_KEY")
        db = get_db()
        conv = db.execute(
            "SELECT * FROM conversations WHERE id = ?", (conv_id,)
        ).fetchone()
        if conv is None:
            yield _sse({"type": "error", "error": "对话不存在"})
            return
        ts = now_iso()
        if reuse_last:
            last = db.execute(
                "SELECT content FROM messages WHERE conversation_id = ? AND role = 'user'"
                " ORDER BY id DESC LIMIT 1",
                (conv_id,),
            ).fetchone()
            if last is None:
                yield _sse({"type": "error", "error": "没有可重新发送的消息"})
                return
            user_content = last["content"]
        else:
            full_content = user_content + attachment_suffix
            db.execute(
                "INSERT INTO messages (conversation_id, role, content, attachment_name, created_at)"
                " VALUES (?, 'user', ?, ?, ?)",
                (conv_id, full_content, attachment_name, ts),
            )
            db.commit()
        if conv["title"] == "新对话":
            title = re.sub(r"\s+", " ", user_content).strip()[:20] or "新对话"
            db.execute("UPDATE conversations SET title = ? WHERE id = ?", (title, conv_id))
            db.commit()
            yield _sse({"type": "title", "title": title})
        payload = _build_payload(conv, db)
        chunks = []
        usage = {}
        got_any = False
        stream_error = None
        try:
            for kind, data in _stream_chat(api_key, conv, payload):
                if kind == "delta":
                    got_any = True
                    chunks.append(data)
                    yield _sse({"type": "delta", "content": data})
                elif kind == "usage":
                    usage = data
                elif kind == "error":
                    stream_error = data
                    break
        except requests.RequestException as exc:
            stream_error = f"网络请求失败：{exc}。请检查服务器网络，或确认能访问 api.x.ai。"
        if stream_error and not got_any:
            # 流式尚未输出任何内容：回退到非流式
            reply, usage2, err = _nonstream_chat(api_key, conv, payload)
            if err:
                yield _sse({"type": "error", "error": err})
                return
            reply_text = reply
            usage = usage2
            yield _sse({"type": "delta", "content": reply_text})
            chunks = [reply_text]
        elif stream_error:
            yield _sse({"type": "error", "error": stream_error})
            return
        reply_text = "".join(chunks)
        if not reply_text:
            yield _sse({"type": "error", "error": "接口返回了空回复，请换个问题再试一次。"})
            return
        msg_id, cost = _save_assistant_message(db, conv_id, conv["model"], reply_text, usage, now_iso())
        yield _sse(
            {
                "type": "done",
                "message_id": msg_id,
                "usage": {
                    "prompt_tokens": usage.get("prompt_tokens"),
                    "completion_tokens": usage.get("completion_tokens"),
                    "total_tokens": usage.get("total_tokens"),
                    "cost_usd": cost,
                },
            }
        )

    def _chat_stream_response(conv_id, user_content, attachment_suffix, attachment_name, reuse_last):
        """SSE 响应生成器：自带 app context，因为流式体在请求上下文弹出后才被消费。"""
        def _gen():
            with app.app_context():
                yield from _chat_stream_body(
                    conv_id, user_content, attachment_suffix, attachment_name, reuse_last
                )

        return _gen()

    @app.post("/api/conversations/<int:conv_id>/chat")
    def chat(conv_id):
        api_key = os.environ.get("XAI_API_KEY")
        if not api_key:
            return jsonify({"error": "服务器未配置 XAI_API_KEY，请在启动前设置环境变量。"}), 503
        ip = request.remote_addr or "unknown"
        if _rate_limited(ip):
            return (
                jsonify({"error": "发得太快了（每分钟最多 10 次），请稍等一会儿再试。"}),
                429,
            )
        # 兼容 JSON 和 multipart（附件）两种提交方式
        if request.files or request.form:
            content = (request.form.get("content") or "").strip()
            stream = request.form.get("stream", "true").lower() != "false"
        else:
            data = request.get_json(silent=True) or {}
            content = (data.get("content") or "").strip()
            stream = data.get("stream", True) is not False
        if not content:
            return jsonify({"error": "消息内容不能为空"}), 400
        suffix, attachment_name, attach_err = _read_attachment()
        if attach_err:
            return jsonify({"error": attach_err}), 400
        if stream:
            return Response(
                _chat_stream_response(conv_id, content, suffix, attachment_name, reuse_last=False),
                mimetype="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )
        # 非流式：直接返回 JSON
        db = get_db()
        conv = db.execute(
            "SELECT * FROM conversations WHERE id = ?", (conv_id,)
        ).fetchone()
        if conv is None:
            return jsonify({"error": "对话不存在"}), 404
        ts = now_iso()
        db.execute(
            "INSERT INTO messages (conversation_id, role, content, attachment_name, created_at)"
            " VALUES (?, 'user', ?, ?, ?)",
            (conv_id, content + suffix, attachment_name, ts),
        )
        db.commit()
        if conv["title"] == "新对话":
            title = re.sub(r"\s+", " ", content).strip()[:20] or "新对话"
            db.execute("UPDATE conversations SET title = ? WHERE id = ?", (title, conv_id))
            db.commit()
        payload = _build_payload(conv, db)
        try:
            reply, usage, err = _nonstream_chat(api_key, conv, payload)
        except requests.RequestException as exc:
            return jsonify({"error": f"网络请求失败：{exc}。请检查服务器网络，或确认能访问 api.x.ai。"}), 502
        if err:
            return jsonify({"error": err}), 502
        msg_id, cost = _save_assistant_message(db, conv_id, conv["model"], reply, usage, now_iso())
        return jsonify(
            {
                "reply": reply,
                "message_id": msg_id,
                "usage": {
                    "prompt_tokens": usage.get("prompt_tokens"),
                    "completion_tokens": usage.get("completion_tokens"),
                    "total_tokens": usage.get("total_tokens"),
                    "cost_usd": cost,
                },
            }
        )

    @app.post("/api/conversations/<int:conv_id>/regenerate")
    def regenerate(conv_id):
        """重新生成：删掉最后一条助手回复，再流式生成一次。"""
        api_key = os.environ.get("XAI_API_KEY")
        if not api_key:
            return jsonify({"error": "服务器未配置 XAI_API_KEY，请在启动前设置环境变量。"}), 503
        ip = request.remote_addr or "unknown"
        if _rate_limited(ip):
            return (
                jsonify({"error": "发得太快了（每分钟最多 10 次），请稍等一会儿再试。"}),
                429,
            )
        db = get_db()
        conv = db.execute(
            "SELECT * FROM conversations WHERE id = ?", (conv_id,)
        ).fetchone()
        if conv is None:
            return jsonify({"error": "对话不存在"}), 404
        last = db.execute(
            "SELECT * FROM messages WHERE conversation_id = ? ORDER BY id DESC LIMIT 1",
            (conv_id,),
        ).fetchone()
        if last is None or last["role"] != "assistant":
            return jsonify({"error": "没有可重新生成的回复"}), 400
        db.execute("DELETE FROM messages WHERE id = ?", (last["id"],))
        db.commit()
        return Response(
            _chat_stream_response(conv_id, "", "", None, reuse_last=True),
            mimetype="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/conversations/<int:conv_id>/messages/<int:msg_id>/resend")
    def resend_message(conv_id, msg_id):
        """编辑并重发：改掉一条用户消息，删掉它之后的所有消息，再流式生成新回复。"""
        api_key = os.environ.get("XAI_API_KEY")
        if not api_key:
            return jsonify({"error": "服务器未配置 XAI_API_KEY，请在启动前设置环境变量。"}), 503
        ip = request.remote_addr or "unknown"
        if _rate_limited(ip):
            return (
                jsonify({"error": "发得太快了（每分钟最多 10 次），请稍等一会儿再试。"}),
                429,
            )
        data = request.get_json(silent=True) or {}
        content = (data.get("content") or "").strip()
        if not content:
            return jsonify({"error": "消息内容不能为空"}), 400
        db = get_db()
        conv = db.execute(
            "SELECT * FROM conversations WHERE id = ?", (conv_id,)
        ).fetchone()
        if conv is None:
            return jsonify({"error": "对话不存在"}), 404
        msg = db.execute(
            "SELECT * FROM messages WHERE id = ? AND conversation_id = ?",
            (msg_id, conv_id),
        ).fetchone()
        if msg is None or msg["role"] != "user":
            return jsonify({"error": "只能编辑用户消息"}), 400
        db.execute(
            "UPDATE messages SET content = ?, attachment_name = NULL WHERE id = ?",
            (content, msg_id),
        )
        db.execute(
            "DELETE FROM messages WHERE conversation_id = ? AND id > ?", (conv_id, msg_id)
        )
        db.commit()
        return Response(
            _chat_stream_response(conv_id, "", "", None, reuse_last=True),
            mimetype="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # ---------- 提示词模板 ----------

    @app.get("/api/templates")
    def list_templates():
        db = get_db()
        rows = db.execute("SELECT * FROM templates ORDER BY is_builtin DESC, id").fetchall()
        return jsonify([template_dict(r) for r in rows])

    @app.post("/api/templates")
    def create_template():
        data = request.get_json(silent=True) or {}
        name = (data.get("name") or "").strip()
        system_prompt = (data.get("system_prompt") or "").strip()
        if not name or not system_prompt:
            return jsonify({"error": "模板名称和系统提示词都不能为空"}), 400
        db = get_db()
        cur = db.execute(
            "INSERT INTO templates (name, system_prompt, description, is_builtin, created_at)"
            " VALUES (?, ?, ?, 0, ?)",
            (name, system_prompt, (data.get("description") or "").strip(), now_iso()),
        )
        db.commit()
        row = db.execute("SELECT * FROM templates WHERE id = ?", (cur.lastrowid,)).fetchone()
        return jsonify(template_dict(row)), 201

    @app.patch("/api/templates/<int:tpl_id>")
    def update_template(tpl_id):
        data = request.get_json(silent=True) or {}
        db = get_db()
        row = db.execute("SELECT * FROM templates WHERE id = ?", (tpl_id,)).fetchone()
        if row is None:
            return jsonify({"error": "模板不存在"}), 404
        db.execute(
            "UPDATE templates SET name = COALESCE(?, name), system_prompt = COALESCE(?, system_prompt),"
            " description = COALESCE(?, description) WHERE id = ?",
            (
                data.get("name").strip() if isinstance(data.get("name"), str) and data.get("name").strip() else None,
                data.get("system_prompt").strip()
                if isinstance(data.get("system_prompt"), str) and data.get("system_prompt").strip()
                else None,
                data.get("description").strip() if isinstance(data.get("description"), str) else None,
                tpl_id,
            ),
        )
        db.commit()
        row = db.execute("SELECT * FROM templates WHERE id = ?", (tpl_id,)).fetchone()
        return jsonify(template_dict(row))

    @app.delete("/api/templates/<int:tpl_id>")
    def delete_template(tpl_id):
        db = get_db()
        row = db.execute("SELECT * FROM templates WHERE id = ?", (tpl_id,)).fetchone()
        if row is None:
            return jsonify({"error": "模板不存在"}), 404
        if row["is_builtin"]:
            return jsonify({"error": "内置模板不能删除，可以编辑它"}), 400
        db.execute("DELETE FROM templates WHERE id = ?", (tpl_id,))
        db.commit()
        return jsonify({"deleted": True})

    @app.post("/api/conversations/<int:conv_id>/apply-template")
    def apply_template(conv_id):
        data = request.get_json(silent=True) or {}
        tpl_id = data.get("template_id")
        db = get_db()
        conv = db.execute(
            "SELECT * FROM conversations WHERE id = ?", (conv_id,)
        ).fetchone()
        if conv is None:
            return jsonify({"error": "对话不存在"}), 404
        tpl = db.execute("SELECT * FROM templates WHERE id = ?", (tpl_id,)).fetchone()
        if tpl is None:
            return jsonify({"error": "模板不存在"}), 404
        db.execute(
            "UPDATE conversations SET system_prompt = ?, updated_at = ? WHERE id = ?",
            (tpl["system_prompt"], now_iso(), conv_id),
        )
        db.commit()
        row = db.execute(
            "SELECT * FROM conversations WHERE id = ?", (conv_id,)
        ).fetchone()
        return jsonify(conversation_dict(row, db))

    # ---------- 搜索与统计 ----------

    @app.get("/api/search")
    def search():
        q = (request.args.get("q") or "").strip()
        if not q:
            return jsonify([])
        if len(q) > 200:
            return jsonify({"error": "搜索词太长"}), 400
        db = get_db()
        results = []
        try:
            rows = db.execute(
                "SELECT m.id, m.conversation_id, m.role, m.content, c.title"
                " FROM messages_fts f JOIN messages m ON m.id = f.rowid"
                " JOIN conversations c ON c.id = m.conversation_id"
                " WHERE messages_fts MATCH ? ORDER BY m.id DESC LIMIT 50",
                (q,),
            ).fetchall()
        except sqlite3.OperationalError:
            rows = []
        if not rows:
            like = f"%{q}%"
            rows = db.execute(
                "SELECT m.id, m.conversation_id, m.role, m.content, c.title"
                " FROM messages m JOIN conversations c ON c.id = m.conversation_id"
                " WHERE m.content LIKE ? ORDER BY m.id DESC LIMIT 50",
                (like,),
            ).fetchall()
        for r in rows:
            idx = r["content"].lower().find(q.lower())
            start = max(0, idx - 30) if idx >= 0 else 0
            snippet = r["content"][start : start + 120]
            results.append(
                {
                    "message_id": r["id"],
                    "conversation_id": r["conversation_id"],
                    "conversation_title": r["title"],
                    "role": r["role"],
                    "snippet": snippet,
                }
            )
        return jsonify(results)

    @app.get("/api/stats")
    def stats():
        db = get_db()
        total = db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        total_conv = db.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
        total_cost = db.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM messages").fetchone()[0]
        total_tokens = db.execute("SELECT COALESCE(SUM(total_tokens), 0) FROM messages").fetchone()[0]
        per_day = db.execute(
            "SELECT substr(created_at, 1, 10) AS day, COUNT(*) AS messages,"
            " COALESCE(SUM(total_tokens), 0) AS tokens, COALESCE(SUM(cost_usd), 0) AS cost"
            " FROM messages GROUP BY day ORDER BY day DESC LIMIT 30"
        ).fetchall()
        per_model = db.execute(
            "SELECT c.model AS model, COUNT(*) AS messages, COALESCE(SUM(m.total_tokens), 0) AS tokens"
            " FROM messages m JOIN conversations c ON c.id = m.conversation_id"
            " WHERE m.role = 'assistant' GROUP BY c.model ORDER BY messages DESC"
        ).fetchall()
        return jsonify(
            {
                "total_messages": total,
                "total_conversations": total_conv,
                "total_tokens": total_tokens,
                "total_cost_usd": round(total_cost, 4),
                "per_day": [dict(r) for r in per_day],
                "per_model": [dict(r) for r in per_model],
            }
        )

    # ---------- 导出 ----------

    @app.get("/api/conversations/<int:conv_id>/export")
    def export_conversation(conv_id):
        db = get_db()
        conv = db.execute(
            "SELECT * FROM conversations WHERE id = ?", (conv_id,)
        ).fetchone()
        if conv is None:
            return jsonify({"error": "对话不存在"}), 404
        rows = db.execute(
            "SELECT * FROM messages WHERE conversation_id = ? ORDER BY id",
            (conv_id,),
        ).fetchall()
        lines = [
            f"# {conv['title']}",
            "",
            f"模型：{conv['model']}　温度：{conv['temperature']}",
        ]
        if conv["system_prompt"]:
            lines += ["", f"系统提示词：{conv['system_prompt']}"]
        lines.append("")
        for r in rows:
            who = "你" if r["role"] == "user" else "Grok"
            lines.append(f"## {who}")
            lines.append("")
            lines.append(r["content"])
            lines.append("")
            if r["total_tokens"]:
                cost = f"，约 ${r['cost_usd']:.4f}" if r["cost_usd"] else ""
                lines.append(f"（tokens：{r['total_tokens']}{cost}）")
                lines.append("")
        body = "\n".join(lines)
        return app.response_class(
            body,
            mimetype="text/markdown",
            headers={
                "Content-Disposition": f'attachment; filename="conversation-{conv_id}.md"'
            },
        )

    return app


if __name__ == "__main__":
    create_app().run(host="127.0.0.1", port=5000, debug=True)
