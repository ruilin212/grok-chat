// Grok 对话前端：流式 SSE、Markdown 渲染、模板、搜索、统计、分支、附件。
// Markdown 渲染是内置的轻量解析器，不依赖 CDN，离线也能用。
const chatEl = document.getElementById('chat');
const inputEl = document.getElementById('input');
const sendBtn = document.getElementById('sendBtn');
const stopBtn = document.getElementById('stopBtn');
const regenBtn = document.getElementById('regenBtn');
const convListEl = document.getElementById('convList');
const modelEl = document.getElementById('model');
const modelSourceEl = document.getElementById('modelSource');
const tempEl = document.getElementById('temperature');
const systemEl = document.getElementById('systemPrompt');
const settingsStatus = document.getElementById('settingsStatus');
const fileInput = document.getElementById('fileInput');
const attachStatus = document.getElementById('attachStatus');

let currentId = null;
let aborter = null;
let streaming = false;
let lastFailed = null; // {content} 失败后可重试

// ---------- 轻量 Markdown 渲染（内置，无 CDN 依赖） ----------
function escHtml(s) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function renderInline(s) {
  // 行内代码先占位，避免内部被解析
  const codes = [];
  s = s.replace(/`([^`\n]+)`/g, (_, c) => { codes.push(c); return `\u0000${codes.length - 1}\u0000`; });
  s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>');
  s = s.replace(/\[([^\]]+)\]\((https?:[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
  s = s.replace(/\u0000(\d+)\u0000/g, (_, i) => `<code>${escHtml(codes[+i])}</code>`);
  return s;
}

function renderMarkdown(text) {
  const blocks = [];
  // 代码块先抽出来
  text = text.replace(/```(\w*)\n?([\s\S]*?)```/g, (_, lang, code) => {
    blocks.push({ lang: lang || '', code: code.replace(/\n$/, '') });
    return `\u0001${blocks.length - 1}\u0001`;
  });
  const lines = text.split('\n');
  let html = '';
  let listTag = null;
  let inQuote = false;
  const closeList = () => { if (listTag) { html += `</${listTag}>`; listTag = null; } };
  const closeQuote = () => { if (inQuote) { html += '</blockquote>'; inQuote = false; } };
  for (const line of lines) {
    const codeMatch = line.match(/^\u0001(\d+)\u0001$/);
    if (codeMatch) {
      closeList(); closeQuote();
      const b = blocks[+codeMatch[1]];
      html += `<pre><code>${escHtml(b.code)}</code><button type="button" class="code-copy">复制</button></pre>`;
      continue;
    }
    const h = line.match(/^(#{1,4})\s+(.*)$/);
    if (h) { closeList(); closeQuote(); html += `<h${h[1].length}>${renderInline(escHtml(h[2]))}</h${h[1].length}>`; continue; }
    const q = line.match(/^>\s?(.*)$/);
    if (q) {
      closeList();
      if (!inQuote) { html += '<blockquote>'; inQuote = true; }
      html += renderInline(escHtml(q[1])) + '<br>';
      continue;
    }
    closeQuote();
    const ul = line.match(/^\s*[-*]\s+(.*)$/);
    const ol = line.match(/^\s*\d+[.)]\s+(.*)$/);
    if (ul || ol) {
      const tag = ul ? 'ul' : 'ol';
      if (listTag !== tag) { closeList(); html += `<${tag}>`; listTag = tag; }
      html += `<li>${renderInline(escHtml(ul ? ul[1] : ol[1]))}</li>`;
      continue;
    }
    closeList();
    if (line.trim() === '') continue;
    html += `<p>${renderInline(escHtml(line))}</p>`;
  }
  closeList(); closeQuote();
  return html;
}

function bindCopyButtons(root) {
  root.querySelectorAll('.code-copy').forEach((btn) => {
    btn.onclick = async () => {
      const code = btn.parentElement.querySelector('code').textContent;
      try {
        await navigator.clipboard.writeText(code);
        btn.textContent = '已复制';
      } catch {
        const ta = document.createElement('textarea');
        ta.value = code; document.body.appendChild(ta); ta.select();
        document.execCommand('copy'); ta.remove();
        btn.textContent = '已复制';
      }
      setTimeout(() => { btn.textContent = '复制'; }, 1500);
    };
  });
}

// ---------- API ----------
async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
    ...opts,
  });
  const data = await res.json().catch(() => null);
  if (!res.ok) throw new Error((data && data.error) || `请求失败（${res.status}）`);
  return data;
}

function tokensLine(usage) {
  if (!usage || !usage.total_tokens) return '';
  let s = `tokens：输入 ${usage.prompt_tokens ?? '-'} / 输出 ${usage.completion_tokens ?? '-'} / 总计 ${usage.total_tokens}`;
  if (usage.cost_usd != null) s += ` · 约 $${Number(usage.cost_usd).toFixed(4)}`;
  return s;
}

function addMsg(role, text, meta = {}) {
  const div = document.createElement('div');
  div.className = 'msg ' + role;
  if (meta.id) div.dataset.msgId = meta.id;
  if (meta.attachment_name) {
    const tag = document.createElement('span');
    tag.className = 'attach-tag';
    tag.textContent = '📎 ' + meta.attachment_name;
    div.appendChild(tag);
  }
  const body = document.createElement('div');
  body.className = 'msg-body';
  if (role === 'assistant') {
    body.innerHTML = renderMarkdown(text);
    bindCopyButtons(body);
  } else {
    body.textContent = text;
  }
  div.appendChild(body);
  if (meta.usage && meta.usage.total_tokens) {
    const span = document.createElement('span');
    span.className = 'tokens';
    span.textContent = tokensLine(meta.usage);
    div.appendChild(span);
  }
  if (meta.id) {
    const actions = document.createElement('div');
    actions.className = 'msg-actions';
    const copyBtn = document.createElement('button');
    copyBtn.textContent = '复制';
    copyBtn.onclick = async () => {
      try { await navigator.clipboard.writeText(text); } catch { /* 忽略 */ }
      copyBtn.textContent = '已复制';
      setTimeout(() => { copyBtn.textContent = '复制'; }, 1500);
    };
    actions.appendChild(copyBtn);
    const delBtn = document.createElement('button');
    delBtn.textContent = '删除';
    delBtn.onclick = async () => {
      if (!confirm('删除这条消息吗？')) return;
      await api(`/api/messages/${meta.id}`, { method: 'DELETE' });
      div.remove();
    };
    actions.appendChild(delBtn);
    if (role === 'user') {
      const editBtn = document.createElement('button');
      editBtn.textContent = '编辑并重发';
      editBtn.onclick = () => editAndResend(meta.id, text);
      actions.appendChild(editBtn);
      const forkBtn = document.createElement('button');
      forkBtn.textContent = '从这里分支';
      forkBtn.onclick = async () => {
        const conv = await api(`/api/conversations/${currentId}/fork`, {
          method: 'POST', body: JSON.stringify({ up_to_message_id: meta.id }),
        });
        await selectConversation(conv.id);
      };
      actions.appendChild(forkBtn);
    }
    div.appendChild(actions);
  }
  chatEl.appendChild(div);
  chatEl.scrollTop = chatEl.scrollHeight;
  return div;
}

function addErrorMsg(text, retryContent) {
  const div = document.createElement('div');
  div.className = 'msg error';
  div.textContent = text;
  const actions = document.createElement('div');
  actions.className = 'msg-actions';
  if (retryContent) {
    const retryBtn = document.createElement('button');
    retryBtn.textContent = '重试';
    retryBtn.onclick = () => { div.remove(); sendText(retryContent); };
    actions.appendChild(retryBtn);
  }
  div.appendChild(actions);
  chatEl.appendChild(div);
  chatEl.scrollTop = chatEl.scrollHeight;
  return div;
}

// ---------- SSE 流式读取 ----------
async function readStream(res, onDelta, onEvent) {
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = '';
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let idx;
    while ((idx = buf.indexOf('\n\n')) >= 0) {
      const raw = buf.slice(0, idx);
      buf = buf.slice(idx + 2);
      const line = raw.split('\n').find((l) => l.startsWith('data:'));
      if (!line) continue;
      let evt;
      try { evt = JSON.parse(line.slice(5).trim()); } catch { continue; }
      if (evt.type === 'delta') onDelta(evt.content);
      else if (onEvent) onEvent(evt);
    }
  }
}

function setBusy(busy) {
  streaming = busy;
  sendBtn.disabled = busy;
  stopBtn.disabled = !busy;
  inputEl.disabled = busy;
}

async function streamChat(url, body, { isForm = false } = {}) {
  // 返回 {reply, usage, error, aborted}，并在聊天区实时渲染
  aborter = new AbortController();
  setBusy(true);
  const thinking = addMsg('assistant', '');
  const bodyEl = thinking.querySelector('.msg-body');
  let reply = '';
  let usage = null;
  let error = null;
  let aborted = false;
  try {
    const res = await fetch(url, {
      method: 'POST',
      signal: aborter.signal,
      ...(isForm ? { body } : { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
    });
    if (!res.ok) {
      const data = await res.json().catch(() => null);
      error = (data && data.error) || `请求失败（${res.status}）`;
    } else {
      await readStream(res, (delta) => {
        reply += delta;
        bodyEl.innerHTML = renderMarkdown(reply);
        bindCopyButtons(bodyEl);
        chatEl.scrollTop = chatEl.scrollHeight;
      }, (evt) => {
        if (evt.type === 'done') usage = evt.usage;
        else if (evt.type === 'error') error = evt.error;
        else if (evt.type === 'title') loadConversations();
      });
    }
  } catch (e) {
    if (e.name === 'AbortError') aborted = true;
    else error = e.message || '网络错误，请重试。';
  } finally {
    setBusy(false);
    aborter = null;
  }
  if (aborted) {
    thinking.classList.add('error');
    bodyEl.innerHTML = renderMarkdown(reply ? reply + '\n\n（已停止生成）' : '（已停止生成）');
    return { reply, usage, error: null, aborted: true };
  }
  if (error) {
    thinking.remove();
    return { reply, usage, error, aborted: false };
  }
  // 完成后补上 tokens / 操作按钮
  thinking.dataset.msgId = '';
  if (usage && usage.total_tokens) {
    const span = document.createElement('span');
    span.className = 'tokens';
    span.textContent = tokensLine(usage);
    thinking.appendChild(span);
  }
  const actions = document.createElement('div');
  actions.className = 'msg-actions';
  const copyBtn = document.createElement('button');
  copyBtn.textContent = '复制';
  copyBtn.onclick = async () => {
    try { await navigator.clipboard.writeText(reply); } catch { /* 忽略 */ }
    copyBtn.textContent = '已复制';
    setTimeout(() => { copyBtn.textContent = '复制'; }, 1500);
  };
  actions.appendChild(copyBtn);
  thinking.appendChild(actions);
  regenBtn.disabled = false;
  return { reply, usage, error: null, aborted: false };
}

async function sendText(text, file) {
  if (!currentId) {
    const conv = await api('/api/conversations', {
      method: 'POST',
      body: JSON.stringify({ model: modelEl.value, temperature: parseFloat(tempEl.value) || 0.7, system_prompt: systemEl.value.trim() }),
    });
    currentId = conv.id;
  }
  addMsg('user', text, file ? { attachment_name: file.name } : {});
  inputEl.value = '';
  const result = await streamChat(`/api/conversations/${currentId}/chat`, file ? (() => {
    const fd = new FormData();
    fd.append('content', text);
    fd.append('file', file);
    return fd;
  })() : { content: text }, { isForm: !!file });
  if (result.error) {
    lastFailed = { content: text };
    addErrorMsg(result.error, text);
  } else {
    lastFailed = null;
    loadConversations();
  }
  if (file) { fileInput.value = ''; attachStatus.textContent = ''; }
  inputEl.focus();
}

async function send() {
  const text = inputEl.value.trim();
  if (!text || streaming) return;
  const file = fileInput.files[0] || null;
  await sendText(text, file);
}

async function editAndResend(msgId, oldText) {
  const next = prompt('编辑这条消息（改完会删掉它之后的所有回复，重新生成）：', oldText);
  if (next === null || !next.trim()) return;
  // 先在界面上删掉这条之后的所有消息
  let seen = false;
  [...chatEl.querySelectorAll('.msg')].forEach((el) => {
    if (el.dataset.msgId && +el.dataset.msgId === msgId) seen = true;
    else if (seen) el.remove();
  });
  const target = chatEl.querySelector(`[data-msg-id="${msgId}"] .msg-body`);
  if (target) target.textContent = next.trim();
  const result = await streamChat(`/api/conversations/${currentId}/messages/${msgId}/resend`, { content: next.trim() });
  if (result.error) addErrorMsg(result.error, next.trim());
  else loadConversations();
}

async function regenerate() {
  if (!currentId || streaming) return;
  const last = [...chatEl.querySelectorAll('.msg.assistant')].pop();
  if (last) last.remove();
  const result = await streamChat(`/api/conversations/${currentId}/regenerate`, {});
  if (result.error) addErrorMsg(result.error, null);
  else loadConversations();
}

stopBtn.onclick = () => { if (aborter) aborter.abort(); };
regenBtn.onclick = regenerate;
sendBtn.onclick = send;
inputEl.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    send();
  }
});
fileInput.addEventListener('change', () => {
  const f = fileInput.files[0];
  attachStatus.textContent = f ? `已选附件：${f.name}（${Math.round(f.size / 1024)}KB，发送时作为上下文）` : '';
});

// ---------- 对话列表 ----------
async function loadConversations() {
  const list = await api('/api/conversations');
  convListEl.innerHTML = '';
  for (const c of list) {
    const li = document.createElement('li');
    if (c.id === currentId) li.className = 'active';
    li.innerHTML = '<div class="title"></div><div class="preview"></div>';
    li.querySelector('.title').textContent = c.title;
    li.querySelector('.preview').textContent = c.last_message || `${c.model} · ${c.message_count} 条消息`;
    li.onclick = () => selectConversation(c.id);
    const actions = document.createElement('div');
    actions.className = 'actions';
    const renameBtn = document.createElement('button');
    renameBtn.textContent = '改名';
    renameBtn.onclick = async (e) => {
      e.stopPropagation();
      const name = prompt('新标题', c.title);
      if (name && name.trim()) {
        await api(`/api/conversations/${c.id}`, { method: 'PATCH', body: JSON.stringify({ title: name.trim() }) });
        loadConversations();
      }
    };
    const delBtn = document.createElement('button');
    delBtn.textContent = '删除';
    delBtn.onclick = async (e) => {
      e.stopPropagation();
      if (!confirm(`确定删除「${c.title}」吗？里面的消息都会删掉。`)) return;
      await api(`/api/conversations/${c.id}`, { method: 'DELETE' });
      if (currentId === c.id) {
        currentId = null;
        chatEl.innerHTML = '<div class="msg system">选择或新建一个对话，开始聊天吧。</div>';
        regenBtn.disabled = true;
      }
      loadConversations();
    };
    actions.append(renameBtn, delBtn);
    li.appendChild(actions);
    convListEl.appendChild(li);
  }
}

async function selectConversation(id, scrollToMsgId) {
  currentId = id;
  const [conv, messages] = await Promise.all([
    api(`/api/conversations/${id}`),
    api(`/api/conversations/${id}/messages`),
  ]);
  modelEl.value = conv.model;
  tempEl.value = String(conv.temperature);
  systemEl.value = conv.system_prompt || '';
  chatEl.innerHTML = '';
  if (messages.length === 0) addMsg('system', '你好，我是 Grok。输入你的问题开始聊天吧。');
  for (const m of messages) {
    addMsg(m.role, m.content, {
      id: m.id,
      attachment_name: m.attachment_name,
      usage: m.total_tokens ? {
        prompt_tokens: m.prompt_tokens,
        completion_tokens: m.completion_tokens,
        total_tokens: m.total_tokens,
        cost_usd: m.cost_usd,
      } : null,
    });
  }
  regenBtn.disabled = !messages.some((m) => m.role === 'assistant');
  loadConversations();
  if (scrollToMsgId) {
    const el = chatEl.querySelector(`[data-msg-id="${scrollToMsgId}"]`);
    if (el) el.scrollIntoView({ block: 'center' });
  }
}

document.getElementById('newConvBtn').onclick = async () => {
  const conv = await api('/api/conversations', {
    method: 'POST',
    body: JSON.stringify({ model: modelEl.value, temperature: parseFloat(tempEl.value) || 0.7, system_prompt: systemEl.value.trim() }),
  });
  await selectConversation(conv.id);
};

document.getElementById('saveSettingsBtn').onclick = async () => {
  if (!currentId) { settingsStatus.textContent = '请先选择一个对话'; return; }
  const temp = parseFloat(tempEl.value);
  if (isNaN(temp) || temp < 0 || temp > 2) { settingsStatus.textContent = '温度须在 0 到 2 之间'; return; }
  await api(`/api/conversations/${currentId}`, {
    method: 'PATCH',
    body: JSON.stringify({ model: modelEl.value, temperature: temp }),
  });
  settingsStatus.textContent = '已保存';
  setTimeout(() => { settingsStatus.textContent = ''; }, 2000);
};

document.getElementById('saveSystemBtn').onclick = async () => {
  if (!currentId) { document.getElementById('systemStatus').textContent = '请先选择一个对话'; return; }
  await api(`/api/conversations/${currentId}`, {
    method: 'PATCH', body: JSON.stringify({ system_prompt: systemEl.value.trim() }),
  });
  document.getElementById('systemStatus').textContent = '已保存，下一条消息开始生效';
  setTimeout(() => { document.getElementById('systemStatus').textContent = ''; }, 2000);
};

document.getElementById('exportBtn').onclick = () => {
  if (!currentId) { alert('请先选择一个对话'); return; }
  window.open(`/api/conversations/${currentId}/export`, '_blank');
};

// ---------- 模型 ----------
async function loadModels() {
  try {
    const data = await api('/api/models');
    modelEl.innerHTML = '';
    for (const m of data.models) {
      const opt = document.createElement('option');
      opt.value = m; opt.textContent = m;
      modelEl.appendChild(opt);
    }
    modelSourceEl.textContent = data.source === 'live' ? '模型列表来自 xAI 官方' : '未配置 Key 或拉取失败，显示内置模型列表';
    modelEl.value = 'grok-4.7';
  } catch {
    modelSourceEl.textContent = '模型列表加载失败，显示内置列表';
  }
}

// ---------- 模板 ----------
async function loadTemplates() {
  const list = await api('/api/templates');
  const ul = document.getElementById('tplList');
  ul.innerHTML = '';
  for (const t of list) {
    const li = document.createElement('li');
    const name = document.createElement('div');
    name.className = 'tpl-name';
    name.textContent = t.name + (t.is_builtin ? '（内置）' : '');
    const desc = document.createElement('div');
    desc.className = 'tpl-desc';
    desc.textContent = t.description || t.system_prompt.slice(0, 40);
    const actions = document.createElement('div');
    actions.className = 'actions';
    const applyBtn = document.createElement('button');
    applyBtn.textContent = '应用到当前对话';
    applyBtn.onclick = async () => {
      if (!currentId) { alert('请先选择一个对话'); return; }
      await api(`/api/conversations/${currentId}/apply-template`, {
        method: 'POST', body: JSON.stringify({ template_id: t.id }),
      });
      systemEl.value = t.system_prompt;
      alert(`已应用模板「${t.name}」`);
    };
    const editBtn = document.createElement('button');
    editBtn.textContent = '编辑';
    editBtn.onclick = async () => {
      const next = prompt('编辑系统提示词：', t.system_prompt);
      if (next === null || !next.trim()) return;
      await api(`/api/templates/${t.id}`, { method: 'PATCH', body: JSON.stringify({ system_prompt: next.trim() }) });
      loadTemplates();
    };
    actions.append(applyBtn, editBtn);
    if (!t.is_builtin) {
      const delBtn = document.createElement('button');
      delBtn.textContent = '删除';
      delBtn.onclick = async () => {
        if (!confirm(`删除模板「${t.name}」吗？`)) return;
        await api(`/api/templates/${t.id}`, { method: 'DELETE' });
        loadTemplates();
      };
      actions.appendChild(delBtn);
    }
    li.append(name, desc, actions);
    ul.appendChild(li);
  }
}

document.getElementById('tplCreateBtn').onclick = async () => {
  const name = document.getElementById('tplName').value.trim();
  const promptText = document.getElementById('tplPrompt').value.trim();
  const desc = document.getElementById('tplDesc').value.trim();
  const status = document.getElementById('tplStatus');
  if (!name || !promptText) { status.textContent = '名称和提示词都不能为空'; return; }
  await api('/api/templates', { method: 'POST', body: JSON.stringify({ name, system_prompt: promptText, description: desc }) });
  document.getElementById('tplName').value = '';
  document.getElementById('tplPrompt').value = '';
  document.getElementById('tplDesc').value = '';
  status.textContent = '已保存';
  setTimeout(() => { status.textContent = ''; }, 2000);
  loadTemplates();
};

// ---------- 搜索 ----------
let searchTimer = null;
document.getElementById('searchInput').addEventListener('input', (e) => {
  clearTimeout(searchTimer);
  const q = e.target.value.trim();
  const box = document.getElementById('searchResults');
  if (!q) { box.innerHTML = ''; return; }
  searchTimer = setTimeout(async () => {
    const hits = await api(`/api/search?q=${encodeURIComponent(q)}`);
    box.innerHTML = '';
    if (hits.length === 0) { box.textContent = '没有找到相关消息'; return; }
    for (const h of hits.slice(0, 10)) {
      const div = document.createElement('div');
      div.className = 'hit';
      const b = document.createElement('b');
      b.textContent = h.conversation_title;
      const span = document.createElement('span');
      span.textContent = (h.role === 'user' ? '你：' : 'Grok：') + h.snippet;
      div.append(b, span);
      div.onclick = () => selectConversation(h.conversation_id, h.message_id);
      box.appendChild(div);
    }
  }, 300);
});

// ---------- 统计 ----------
document.getElementById('statsBtn').onclick = async () => {
  const panel = document.getElementById('statsPanel');
  if (!panel.hidden) { panel.hidden = true; return; }
  const s = await api('/api/stats');
  let html = `<div>对话 ${s.total_conversations} 个 · 消息 ${s.total_messages} 条 · tokens ${s.total_tokens} · 费用约 $${s.total_cost_usd.toFixed(4)}</div>`;
  if (s.per_day.length) {
    html += '<table><tr><th>日期</th><th>消息</th><th>tokens</th><th>费用</th></tr>';
    for (const d of s.per_day.slice(0, 7)) {
      html += `<tr><td>${d.day}</td><td>${d.messages}</td><td>${d.tokens}</td><td>$${Number(d.cost).toFixed(4)}</td></tr>`;
    }
    html += '</table>';
  }
  if (s.per_model.length) {
    html += '<div style="margin-top:6px">' + s.per_model.map((m) => `${m.model}：${m.messages} 条 / ${m.tokens} tokens`).join('<br>') + '</div>';
  }
  panel.innerHTML = html;
  panel.hidden = false;
};

// ---------- 启动 ----------
(async () => {
  try {
    const status = await api('/api/status');
    document.getElementById('keyBanner').hidden = !!status.configured;
  } catch {
    document.getElementById('keyBanner').hidden = false;
  }
  await loadModels();
  await loadConversations();
  await loadTemplates();
})();
