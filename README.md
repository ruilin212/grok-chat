# Grok 对话小应用（全栈版）

Python + Flask + SQLite 的 Grok 聊天应用：流式回复、Markdown 渲染、提示词模板、全文搜索、用量统计、对话分支、文件附件。

## 功能

- **流式回复（SSE）**：回答逐字打出，可随时点“停止”中断；流式失败且还没出字时自动回退到非流式
- **Markdown 渲染**：标题、列表、引用、链接、行内代码都能正确显示；代码块带一键复制按钮（内置轻量解析器，不依赖 CDN，离线也能用）
- **多对话**：新建、改名、删除多个对话，左侧列表切换；首条消息自动把对话标题取自用户问题前 20 个字（本地规则，不额外调用 API）
- **系统提示词**：每个对话可单独写人设 / 指令，存在数据库里，发消息时放在最前面一起发给模型；也可从模板一键应用
- **提示词模板库**：内置 5 个模板（翻译助手、代码审查、写作润色、学习解释、邮件起草），可新建、编辑、删除自己的模板；内置模板可编辑、不可删除
- **重新生成 / 编辑重发 / 删单条消息**：对最后一条回复点“重新生成”；编辑任意一条用户消息会删掉它之后的所有回复并重新生成；每条消息都可单独删除；失败的消息带“重试”按钮
- **对话分支**：从任意一条消息处把对话复制成一个新对话（原对话不动）
- **全文搜索**：搜索框搜全部对话和消息（SQLite FTS5，命中结果带摘要，点击直接跳到那条消息）
- **用量统计看板**：总消息数、总 tokens、总费用估算，近 30 天按天统计，各模型用量分布
- **Token 与费用**：每条回复显示输入 / 输出 / 总计 tokens，费用按 xAI 官方价目表估算（见下表），仅供参考，以账单为准
- **模型选择**：有 Key 时从 `GET /v1/models` 拉取真实模型列表（10 分钟缓存），失败或无 Key 时用内置列表
- **文件附件**：发送时可附加一个文本 / 代码文件（.txt/.md/.py/.js/.ts/.json/.csv/.html/.css/.xml/.yaml/.log，最大 100KB），内容作为上下文一起发给模型
- **健康检查与限流**：`GET /api/health`；聊天接口每个 IP 每分钟最多 10 次（内存计数，重启清零），超了返回 429 中文提示
- **导出对话**：一键把整个对话导出为 Markdown 文件下载
- **中文报错**：未配 Key（503）、Key 无效（401）、无权限（403）、模型不存在（404）、额度用完（429）、服务器错误（5xx）、限流（429）等都有中文提示
- **键盘与手机**：Enter 发送，Shift + Enter 换行；窄屏自动变成单栏布局

## 模型与费用（2026-12-06 查阅 xAI 官方文档 https://docs.x.ai/docs/models）

| 模型 | 输入 / 100 万 tokens | 输出 / 100 万 tokens |
| --- | --- | --- |
| grok-4.7（旗舰，默认） | $2.00 | $6.00 |
| grok-4 | $3.00 | $15.00 |
| grok-4-fast | $0.20 | $0.50 |
| grok-4.1-fast | $0.20 | $0.50 |
| grok-3 | $3.00 | $15.00 |
| grok-3-mini | $0.30 | $0.50 |
| grok-code-fast-1 | $0.20 | $1.50 |

价格可能调整，费用只是估算。未列出的模型（从 `/v1/models` 拉到的新模型）只显示 tokens，不估算费用。

## 技术栈

- 后端：Python 3 + Flask + `requests`，SQLite（标准库 `sqlite3`，FTS5 全文搜索）
- 前端：`static/` 下的 `index.html` + `app.js` + `style.css`（无构建步骤）
- 测试：`tests/test_app.py`（Flask test client，xAI 调用全部 mock）

## 项目结构

```
grok-chat/
├── app.py              # Flask 后端：流式聊天、对话/消息/模板 CRUD、搜索、统计、分支、导出
├── requirements.txt    # Flask + requests
├── static/
│   ├── index.html      # 页面结构（对话列表 + 搜索 + 统计 + 模板 + 聊天区）
│   ├── app.js          # 前端逻辑（SSE 流式、Markdown 渲染、模板/搜索/统计/附件）
│   └── style.css       # 样式（含 Markdown、代码块、手机单栏）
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

24 个测试（12 个用例 × 2 个测试类），覆盖：对话增删改查、非流式聊天（模型/温度/系统提示词传递、消息持久化、token 用量与费用）、流式 SSE（成功、失败回退非流式）、未配 Key、401 中文报错、重新生成、编辑重发、模板增删改查与应用、搜索、统计、分支、删单条消息、附件（合法与非法类型）、健康检查、模型列表（内置与在线）、限流、导出 Markdown。

## 接口一览

| 接口 | 说明 |
| --- | --- |
| `GET /api/health` | 健康检查（数据库、是否配 Key） |
| `GET /api/status` | 是否已配置 `XAI_API_KEY` |
| `GET /api/models` | 模型列表（在线拉取或内置，注明来源） |
| `GET /api/conversations` | 对话列表（含消息数和最后一条预览） |
| `POST /api/conversations` | 新建对话（`title`、`model`、`temperature`、`system_prompt`） |
| `GET / PATCH / DELETE /api/conversations/<id>` | 查看 / 改名改设置改系统提示词 / 删除对话 |
| `POST /api/conversations/<id>/fork` | 分支（`up_to_message_id` 可选，默认复制全部） |
| `GET /api/conversations/<id>/messages` | 某对话的全部消息 |
| `DELETE /api/messages/<id>` | 删除单条消息 |
| `POST /api/conversations/<id>/chat` | 发送消息（默认流式 SSE；`{"stream": false}` 为非流式 JSON；支持 multipart 附件） |
| `POST /api/conversations/<id>/regenerate` | 重新生成最后一条回复（流式） |
| `POST /api/conversations/<id>/messages/<id>/resend` | 编辑用户消息并重发（流式） |
| `GET / POST / PATCH / DELETE /api/templates` | 模板列表 / 新建 / 编辑 / 删除（内置模板不可删） |
| `POST /api/conversations/<id>/apply-template` | 把模板的系统提示词应用到对话 |
| `GET /api/search?q=...` | 全文搜索全部消息 |
| `GET /api/stats` | 用量统计（总计、按天、按模型） |
| `GET /api/conversations/<id>/export` | 导出对话为 Markdown 文件 |

流式事件（SSE，`data: {...}`）：`{"type": "delta", "content": "..."}`、`{"type": "title", "title": "..."}`（自动生成标题时）、`{"type": "done", "message_id": ..., "usage": {...}}`、`{"type": "error", "error": "..."}`。

## 隐私

- API Key 只从服务器环境变量 `XAI_API_KEY` 读取，不会写进代码，不会存进数据库，不会经过浏览器。
- 后端只把消息发给 xAI 官方接口 `https://api.x.ai/v1/chat/completions` 和 `https://api.x.ai/v1/models`，不会发给其他任何地方。
- 对话记录、模板只存在你自己服务器的 SQLite 文件里。

## 作者

Terry — X: [@skyxxzam](https://x.com/skyxxzam) — skyxxzam@gmail.com
