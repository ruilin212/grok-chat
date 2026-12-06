"""Grok 对话小应用 — 全栈版后端（Flask + SQLite）.

API Key 只从环境变量 XAI_API_KEY 读取，绝不写进代码、绝不存数据库。
数据库只保存对话和消息（data/grok_chat.db，可用 GROK_CHAT_DB 环境变量改路径）。

启动：
    export XAI_API_KEY="xai-..."
    pip install -r requirements.txt
    python app.py
    # 打开 http://127.0.0.1:5000
"""
import json
import os
import sqlite3
from datetime import datetime, timezone

import requests
from flask import Flask, g, jsonify, request, send_from_directory

XAI_URL = "https://api.x.ai/v1/chat/completions"
DEFAULT_MODEL = "grok-4"
MODELS = ["grok-4", "grok-4-fast", "grok-3", "grok-3-mini"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL DEFAULT '新对话',
    model TEXT NOT NULL DEFAULT 'grok-4',
    temperature REAL NOT NULL DEFAULT 0.7,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    total_tokens INTEGER,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, id);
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
        g.db = conn
    return g.db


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
        "prompt_tokens": row["prompt_tokens"],
        "completion_tokens": row["completion_tokens"],
        "total_tokens": row["total_tokens"],
        "created_at": row["created_at"],
    }


def xai_error_message(status, detail=""):
    if status == 401:
        return "API Key 无效或已过期（401）。请检查服务器上的 XAI_API_KEY 是否正确，或去 console.x.ai 重新生成一个。"
    if status == 403:
        return "没有权限访问该模型或接口（403）。请确认 xAI 账户有该模型的访问权限。"
    if status == 404:
        return "模型不存在（404）。请换一个模型名，例如 grok-4 或 grok-3。"
    if status == 429:
        return "请求太频繁或额度用完了（429）。请稍后再试，或检查 xAI 账户余额。"
    if status >= 500:
        return f"xAI 服务器出错（{status}），请稍后再试。"
    return f"请求失败（{status}）{('：' + detail[:200]) if detail else ''}，请稍后再试。"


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

    @app.get("/api/status")
    def status():
        return jsonify({"configured": bool(os.environ.get("XAI_API_KEY"))})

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
        db = get_db()
        cur = db.execute(
            "INSERT INTO conversations (title, model, temperature, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (title, model, temperature, now_iso(), now_iso()),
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
        if temperature is not None:
            try:
                temperature = float(temperature)
            except (TypeError, ValueError):
                return jsonify({"error": "temperature 必须是数字"}), 400
            if not 0 <= temperature <= 2:
                return jsonify({"error": "temperature 须在 0 到 2 之间"}), 400
        db.execute(
            "UPDATE conversations SET title = COALESCE(?, title), model = COALESCE(?, model),"
            " temperature = COALESCE(?, temperature), updated_at = ? WHERE id = ?",
            (
                title.strip() if isinstance(title, str) and title.strip() else None,
                model or None,
                temperature,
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

    @app.post("/api/conversations/<int:conv_id>/chat")
    def chat(conv_id):
        api_key = os.environ.get("XAI_API_KEY")
        if not api_key:
            return jsonify({"error": "服务器未配置 XAI_API_KEY，请在启动前设置环境变量。"}), 503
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

        ts = now_iso()
        db.execute(
            "INSERT INTO messages (conversation_id, role, content, created_at)"
            " VALUES (?, 'user', ?, ?)",
            (conv_id, content, ts),
        )
        history = db.execute(
            "SELECT role, content FROM messages WHERE conversation_id = ? ORDER BY id",
            (conv_id,),
        ).fetchall()
        payload_messages = [
            {"role": r["role"], "content": r["content"]} for r in history
        ]

        try:
            resp = requests.post(
                XAI_URL,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {api_key}",
                },
                json={
                    "model": conv["model"],
                    "temperature": conv["temperature"],
                    "messages": payload_messages,
                },
                timeout=120,
            )
        except requests.RequestException as exc:
            return jsonify({"error": f"网络请求失败：{exc}。请检查服务器网络，或确认能访问 api.x.ai。"}), 502

        if resp.status_code != 200:
            try:
                err = resp.json().get("error", {})
                detail = err.get("message") if isinstance(err, dict) else str(err)
            except ValueError:
                detail = resp.text
            return jsonify({"error": xai_error_message(resp.status_code, detail or "")}), 502

        try:
            body = resp.json()
            reply = body["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            return jsonify({"error": "接口返回了无法解析的回复，请稍后再试。"}), 502
        if not reply:
            return jsonify({"error": "接口返回了空回复，请换个问题再试一次。"}), 502

        usage = body.get("usage") or {}
        db.execute(
            "INSERT INTO messages (conversation_id, role, content, prompt_tokens,"
            " completion_tokens, total_tokens, created_at) VALUES (?, 'assistant', ?, ?, ?, ?, ?)",
            (
                conv_id,
                reply,
                usage.get("prompt_tokens"),
                usage.get("completion_tokens"),
                usage.get("total_tokens"),
                now_iso(),
            ),
        )
        if conv["title"] == "新对话":
            db.execute(
                "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
                (content[:30], now_iso(), conv_id),
            )
        else:
            db.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?", (now_iso(), conv_id)
            )
        db.commit()
        return jsonify(
            {
                "reply": reply,
                "usage": {
                    "prompt_tokens": usage.get("prompt_tokens"),
                    "completion_tokens": usage.get("completion_tokens"),
                    "total_tokens": usage.get("total_tokens"),
                },
            }
        )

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
        lines = [f"# {conv['title']}", "", f"模型：{conv['model']}　温度：{conv['temperature']}", ""]
        for r in rows:
            who = "你" if r["role"] == "user" else "Grok"
            lines.append(f"## {who}")
            lines.append("")
            lines.append(r["content"])
            lines.append("")
            if r["total_tokens"]:
                lines.append(f"（tokens：{r['total_tokens']}）")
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
