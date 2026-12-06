# Grok 对话小应用

一个单页网页应用：用你自己的 xAI API Key 和 Grok 聊天。

## 功能

- 和 Grok 对话，支持多轮上下文（对话记录保留在当前页面）
- 模型选择：grok-4、grok-4-fast、grok-3、grok-3-mini，也可自定义输入模型名
- API Key 输入框，保存在本机浏览器 localStorage，刷新还在，随时可清除
- 清空对话按钮
- 接口报错用中文提示：Key 无效（401）、无权限（403）、模型不存在（404）、额度用完（429）、服务器错误等

## 使用方法

1. 去 [console.x.ai](https://console.x.ai/) 注册并申请一个 API Key（需要 xAI 账户，调用会消耗你自己的账户额度）。
2. 用浏览器打开 `index.html`（直接双击打开即可，也可部署到 GitHub Pages）。
3. 把 API Key 粘贴到页面顶部的输入框，点「保存 Key」。
4. 选择模型，在输入框里提问，Enter 发送，Shift + Enter 换行。

## 隐私

API Key 只保存在你本机浏览器的 localStorage 里，不会上传到任何服务器，也不会写进代码。页面只把 Key 发给 xAI 官方接口 `https://api.x.ai/v1/chat/completions`，不会发给其他任何地方。

## 技术说明

调用接口为 `POST https://api.x.ai/v1/chat/completions`，采用 OpenAI 兼容的请求格式：

```json
{
  "model": "grok-4",
  "messages": [{ "role": "user", "content": "你好" }]
}
```

模型名以 xAI 官方文档为准；如果某个模型名不存在，接口会返回 404，页面会用中文提示换一个模型。

## 作者

Xiang Yuan — X: [@skyxxzam](https://x.com/skyxxzam) — skyxxzam@gmail.com
