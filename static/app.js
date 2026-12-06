const chatEl = document.getElementById('chat');
const inputEl = document.getElementById('input');
const sendBtn = document.getElementById('sendBtn');
const convListEl = document.getElementById('convList');
const modelEl = document.getElementById('model');
const tempEl = document.getElementById('temperature');
const settingsStatus = document.getElementById('settingsStatus');

let currentId = null;

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
    ...opts,
  });
  const data = await res.json().catch(() => null);
  if (!res.ok) throw new Error((data && data.error) || `请求失败（${res.status}）`);
  return data;
}

function addMsg(role, text, tokens) {
  const div = document.createElement('div');
  div.className = 'msg ' + role;
  div.textContent = text;
  if (tokens) {
    const span = document.createElement('span');
    span.className = 'tokens';
    span.textContent = `tokens：输入 ${tokens.prompt_tokens ?? '-'} / 输出 ${tokens.completion_tokens ?? '-'} / 总计 ${tokens.total_tokens ?? '-'}`;
    div.appendChild(span);
  }
  chatEl.appendChild(div);
  chatEl.scrollTop = chatEl.scrollHeight;
  return div;
}

async function loadConversations() {
  const list = await api('/api/conversations');
  convListEl.innerHTML = '';
  for (const c of list) {
    const li = document.createElement('li');
    if (c.id === currentId) li.className = 'active';
    li.innerHTML = `<div class="title"></div><div class="preview"></div>`;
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
      if (currentId === c.id) { currentId = null; chatEl.innerHTML = '<div class="msg system">选择或新建一个对话，开始聊天吧。</div>'; }
      loadConversations();
    };
    actions.append(renameBtn, delBtn);
    li.appendChild(actions);
    convListEl.appendChild(li);
  }
}

async function selectConversation(id) {
  currentId = id;
  const [conv, messages] = await Promise.all([
    api(`/api/conversations/${id}`),
    api(`/api/conversations/${id}/messages`),
  ]);
  modelEl.value = conv.model;
  tempEl.value = String(conv.temperature);
  chatEl.innerHTML = '';
  if (messages.length === 0) addMsg('system', '你好，我是 Grok。输入你的问题开始聊天吧。');
  for (const m of messages) {
    addMsg(m.role, m.content, m.total_tokens ? {
      prompt_tokens: m.prompt_tokens,
      completion_tokens: m.completion_tokens,
      total_tokens: m.total_tokens,
    } : null);
  }
  loadConversations();
}

document.getElementById('newConvBtn').onclick = async () => {
  const conv = await api('/api/conversations', {
    method: 'POST',
    body: JSON.stringify({ model: modelEl.value, temperature: parseFloat(tempEl.value) || 0.7 }),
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

document.getElementById('exportBtn').onclick = () => {
  if (!currentId) { alert('请先选择一个对话'); return; }
  window.open(`/api/conversations/${currentId}/export`, '_blank');
};

async function send() {
  const text = inputEl.value.trim();
  if (!text) return;
  if (!currentId) {
    const conv = await api('/api/conversations', {
      method: 'POST',
      body: JSON.stringify({ model: modelEl.value, temperature: parseFloat(tempEl.value) || 0.7 }),
    });
    currentId = conv.id;
  }
  inputEl.value = '';
  addMsg('user', text);
  const thinking = addMsg('assistant', 'Grok 正在思考…');
  sendBtn.disabled = true;
  try {
    const data = await api(`/api/conversations/${currentId}/chat`, {
      method: 'POST',
      body: JSON.stringify({ content: text }),
    });
    thinking.textContent = data.reply;
    if (data.usage && data.usage.total_tokens) {
      const span = document.createElement('span');
      span.className = 'tokens';
      span.textContent = `tokens：输入 ${data.usage.prompt_tokens ?? '-'} / 输出 ${data.usage.completion_tokens ?? '-'} / 总计 ${data.usage.total_tokens ?? '-'}`;
      thinking.appendChild(span);
    }
    loadConversations();
  } catch (e) {
    thinking.className = 'msg error';
    thinking.textContent = e.message;
  } finally {
    sendBtn.disabled = false;
    inputEl.focus();
  }
}

sendBtn.onclick = send;
inputEl.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    send();
  }
});

(async () => {
  try {
    const status = await api('/api/status');
    document.getElementById('keyBanner').hidden = !!status.configured;
  } catch {
    document.getElementById('keyBanner').hidden = false;
  }
  await loadConversations();
})();
