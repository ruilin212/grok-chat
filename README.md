# Grok 对话小应用（全栈版）

Python + Flask + SQLite 的 Grok 聊天应用：多对话、历史持久化、按对话设置模型和温度、导出 Markdown。

## 功能

- **多对话**：新建、改名、删除多个对话，左侧列表切换
- **历史持久化**：对话和消息存在 SQLite 数据库（`data/grok_chat.db`），刷新页面不会丢；首条消息自动把对话标题取自用户问题
- **按对话设置**：每个对话可单独选模型（grok-4、grok-4-fast、grok-3、grok-3-mini）和温度（0–2）
- **Token 用量显示**：接口返回 usage 时，显示输入 / 输出 / 总计 tokens
- **导出对话**：一键把整个对话导出为 Markdown 文件下载
- **中文报错**：未配 Key（503）、Key 无效（401）、无权限（403）、模型不存在（404）、额度用完（429）、服务器错误（5xx）等都有中文提示

## 技术栈

- 后端：Python 3 + Flask + `requests`，SQLite（标准库 `sqlite3`）
- 前端：`static/` 下的 `index.html` + `app.js` + `style.css`（无构建步骤）
- 测试：`tests/test_app.py`（Flask test client，xAI 调用全部 mock）

## 项目结构

```
grok-chat/
├── app.py              # Flask 后端：/api/chat 代理 xAI、对话/消息 CRUD、导出
├── requirements.txt    # Flask + requests
├── static/
│   ├── index.html      # 页面结构（对话列表 + 聊天区 + 设置）
│   ├── app.js          # 前端逻辑（fetch 调用后端 API）
│   └── style.css       # 样式
├── data/               # SQLite 数据库（本地，git 忽略，不提交）
├── tests/
│   └── test_app.py     # 后端测试
└── .gitignore
```

## 使用方法

1. 去 [console.x.ai](https://console.x.ai/) 注册并申请一个 API Key（需要 xAI 账户，调用会消耗你自己的账户额度）。

2. 设置环境变量（Key 只在服务器端，绝不写进代码、绝不存数据库）：

```bash
export XAI_API_KEY="xai-..."
```

3. 安装依赖并启动：

```bash
pip install -r requirements.txt
python app.py
# 打开 http://127.0.0.1:5000
```

数据库路径默认 `data/grok_chat.db`，可用 `GROK_CHAT_DB` 环境变量改到别处。

## 测试

```bash
python -m unittest discover -s tests -v
```

6 个测试，覆盖：对话增删改查、聊天成功（mock xAI，校验模型/温度/历史传递、消息持久化、token 用量）、未配 Key、401 中文报错、导出 Markdown。

## 接口一览

| 接口 | 说明 |
| --- | --- |
| `GET /api/status` | 是否已配置 `XAI_API_KEY` |
| `GET /api/conversations` | 对话列表（含消息数和最后一条预览） |
| `POST /api/conversations` | 新建对话（`title`、`model`、`temperature`） |
| `GET / PATCH / DELETE /api/conversations/<id>` | 查看 / 改名改设置 / 删除对话 |
| `GET /api/conversations/<id>/messages` | 某对话的全部消息 |
| `POST /api/conversations/<id>/chat` | 发送消息（非流式），返回 Grok 回复和 token 用量 |
| `GET /api/conversations/<id>/export` | 导出对话为 Markdown 文件 |

## 隐私

- API Key 只从服务器环境变量 `XAI_API_KEY` 读取，不会写进代码，不会存进数据库，不会经过浏览器。
- 后端只把消息发给 xAI 官方接口 `https://api.x.ai/v1/chat/completions`，不会发给其他任何地方。
- 对话记录只存在你自己服务器的 SQLite 文件里。

## 说明

- 目前聊天是非流式（一次返回完整回复）；如需流式输出，可在 `/api/chat` 里改用 `stream=True` 的 SSE 实现。
- 模型名以 xAI 官方文档为准；如果某个模型名不存在，接口会返回 404，后端会用中文提示换一个模型。

## 作者

Terry — X: [@skyxxzam](https://x.com/skyxxzam) — skyxxzam@gmail.com
