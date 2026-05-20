// 多 Agent 群聊 — 前端逻辑（原生 JS，零依赖）

const state = {
  user: null,
  agents: [],
  chats: [],
  activeChatId: null,
  activeChat: null,
  messages: [],
  pendingAttachments: [],
  // 流式消息聚合：message_id -> { msg, textBuffer, el, contentEl }
  streamingMessages: new Map(),
  // 模型清单：[{id, name, family, badge, description}, ...]，boot 时从 /api/models 拿
  models: [],
  defaultModeratorModel: 'senseaudio-s2',
  // sticky-bottom 滚动:用户主动上滑后,新消息进来不抢焦点,只累计 counter 显示"⬇N 条"按钮
  userScrolledUp: false,
  newMessageCount: 0,
};

const SCROLL_STICKY_THRESHOLD_PX = 80;  // 距底 ≤80px 视为"在底部"

// ================ API helpers ================

const api = {
  async json(method, url, body) {
    const opts = { method, headers: { 'Content-Type': 'application/json' } };
    if (body) opts.body = JSON.stringify(body);
    const r = await fetch(url, opts);
    if (!r.ok) throw new Error(`${url} → ${r.status}`);
    return r.json();
  },
  get(url) { return this.json('GET', url); },
  post(url, body) { return this.json('POST', url, body); },
};

// ================ DOM helpers ================

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => document.querySelectorAll(sel);
const el = (tag, props = {}, ...children) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === 'class') e.className = v;
    else if (k === 'html') e.innerHTML = v;
    else if (k.startsWith('on') && typeof v === 'function') e.addEventListener(k.slice(2), v);
    else if (k === 'attrs') {
      for (const [ak, av] of Object.entries(v)) e.setAttribute(ak, av);
    } else e[k] = v;
  }
  for (const c of children) {
    if (c == null) continue;
    if (typeof c === 'string') e.appendChild(document.createTextNode(c));
    else e.appendChild(c);
  }
  return e;
};

const escapeHtml = (s) => String(s)
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

// v2.1.0: 统一线性 SVG icon (参考 Lucide 风格, MIT). 替代 emoji 让风格跟 audioclaw 客户端一致.
const _ICON_PATHS = {
  lightbulb:   '<path d="M9 18h6"/><path d="M10 22h4"/><path d="M2 9a7 7 0 0 1 14 0c0 2.5-2 3.5-2 6H4c0-2.5-2-3.5-2-6Z" transform="translate(3 0)"/>',
  puzzle:      '<path d="M19.439 7.85c-.049.322.059.648.289.878l1.568 1.568c.47.47.706 1.087.706 1.704s-.235 1.233-.706 1.704l-1.611 1.611a.98.98 0 0 1-.837.276c-.47-.07-.802-.48-.968-.925a2.501 2.501 0 1 0-3.214 3.214c.446.166.855.497.925.968a.979.979 0 0 1-.276.837l-1.61 1.61a2.404 2.404 0 0 1-1.705.707 2.402 2.402 0 0 1-1.704-.706l-1.568-1.568a1.026 1.026 0 0 0-.877-.29c-.493.074-.84.504-1.02.968a2.5 2.5 0 1 1-3.237-3.237c.464-.18.894-.527.967-1.02a1.026 1.026 0 0 0-.289-.877l-1.568-1.568A2.402 2.402 0 0 1 1.998 12c0-.617.236-1.234.706-1.704L4.23 8.77c.24-.24.581-.353.917-.303.515.077.877.528 1.073 1.01a2.5 2.5 0 1 0 3.259-3.259c-.482-.196-.933-.558-1.01-1.073-.05-.336.062-.676.303-.917l1.525-1.525A2.402 2.402 0 0 1 12 1.998c.617 0 1.234.236 1.704.706l1.568 1.568c.23.23.556.338.877.29.493-.074.84-.504 1.02-.968a2.5 2.5 0 1 1 3.237 3.237c-.464.18-.894.527-.967 1.02Z"/>',
  search:      '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
  microscope:  '<path d="M6 18h8"/><path d="M3 22h18"/><path d="M14 22a7 7 0 1 0 0-14h-1"/><path d="M9 14h2"/><path d="M9 12a2 2 0 0 1-2-2V6h6v4a2 2 0 0 1-2 2Z"/><path d="M12 6V3a1 1 0 0 0-1-1H9a1 1 0 0 0-1 1v3"/>',
  vote:        '<path d="m9 12 2 2 4-4"/><path d="M5 7c0-1.1.9-2 2-2h10a2 2 0 0 1 2 2v12H5V7Z"/><path d="M22 19H2"/>',
  checkcircle: '<path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/>',
  paperclip:   '<path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 17.93 8.83l-8.57 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48"/>',
  settings:    '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-2 2 2 2 0 0 1-2-2v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1-2-2 2 2 0 0 1 2-2h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 2-2 2 2 0 0 1 2 2v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 2 2 2 2 0 0 1-2 2h-.09a1.65 1.65 0 0 0-1.51 1Z"/>',
  list:        '<line x1="8" y1="6" x2="21" y2="6"/><line x1="8" y1="12" x2="21" y2="12"/><line x1="8" y1="18" x2="21" y2="18"/><line x1="3" y1="6" x2="3.01" y2="6"/><line x1="3" y1="12" x2="3.01" y2="12"/><line x1="3" y1="18" x2="3.01" y2="18"/>',
  chevronleft: '<polyline points="15 18 9 12 15 6"/>',
  chevronright:'<polyline points="9 18 15 12 9 6"/>',
  chevrondown: '<polyline points="6 9 12 15 18 9"/>',
  send:        '<path d="m22 2-7 20-4-9-9-4Z"/><path d="M22 2 11 13"/>',
  x:           '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
  plus:        '<path d="M5 12h14"/><path d="M12 5v14"/>',
  copy:        '<rect width="14" height="14" x="8" y="8" rx="2" ry="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>',
  check:       '<polyline points="20 6 9 17 4 12"/>',
  arrowdown:   '<line x1="12" y1="5" x2="12" y2="19"/><polyline points="19 12 12 19 5 12"/>',
  // Bug[21] 二轮 — 系统通知里前缀 emoji 的 SVG 等价
  speech:      '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2Z"/>',
  flame:       '<path d="M8.5 14.5A2.5 2.5 0 0 0 11 12c0-1.38-.5-2-1-3-1.072-2.143-.224-4.054 2-6 .5 2.5 2 4.9 4 6.5 2 1.6 3 3.5 3 5.5a7 7 0 1 1-14 0c0-1.153.433-2.294 1-3a2.5 2.5 0 0 0 2.5 2.5z"/>',
  mic:         '<path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" x2="12" y1="19" y2="22"/>',
  pause:       '<rect x="6" y="4" width="4" height="16" rx="1"/><rect x="14" y="4" width="4" height="16" rx="1"/>',
  play:        '<polygon points="6 3 20 12 6 21 6 3"/>',
  stopcircle:  '<rect x="5" y="5" width="14" height="14" rx="2"/>',
  alert:       '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><line x1="12" x2="12" y1="9" y2="13"/><line x1="12" x2="12.01" y1="17" y2="17"/>',
};

// system_notice 文本前缀 emoji → SVG icon 映射 (Bug[21] 二轮 轻量方案: 不改后端)
const _SYSTEM_EMOJI_ICON = {
  '💬': 'speech',
  '🔥': 'flame',
  '🎙': 'mic',
  '⏸️': 'pause',  '⏸': 'pause',
  '▶️': 'play',  '▶': 'play',
  '⏹️': 'stopcircle', '⏹': 'stopcircle',
  '⚠️': 'alert', '⚠': 'alert',
};
// 把 text 开头第一个匹配到的 emoji 摘出来,返回 [iconName, restText]; 无匹配返 [null, text]
function extractLeadingSystemEmoji(text) {
  if (!text) return [null, text || ''];
  // 按 key 长度从长到短匹配,避免 ⏸ 抢在 ⏸️ 前
  const keys = Object.keys(_SYSTEM_EMOJI_ICON).sort((a, b) => b.length - a.length);
  const trimmed = text.trimStart();
  for (const k of keys) {
    if (trimmed.startsWith(k)) {
      return [_SYSTEM_EMOJI_ICON[k], trimmed.slice(k.length).trimStart()];
    }
  }
  return [null, text];
}
function icon(name, size = 16) {
  const path = _ICON_PATHS[name] || '';
  const wrap = document.createElement('span');
  wrap.className = 'svg-icon';
  wrap.innerHTML = `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round">${path}</svg>`;
  return wrap;
}
// v2.1.0: 启动时把 HTML 里的几处 emoji 替换为 SVG icon
function bootIcons() {
  // 左下角 ⚙ 设置按钮
  const settingsBtn = document.getElementById('btn-settings');
  if (settingsBtn && settingsBtn.textContent.trim() === '⚙') {
    settingsBtn.textContent = '';
    settingsBtn.appendChild(icon('settings', 16));
  }
  // composer 附件 📎
  document.querySelectorAll('.composer-actions .icon-btn').forEach(label => {
    if (label.textContent.includes('📎')) {
      const input = label.querySelector('input');
      label.textContent = '';
      label.appendChild(icon('paperclip', 18));
      if (input) label.appendChild(input);
    }
  });
  // outline 标题 "📋 讨论进展" → list icon + "讨论进展"
  const outlineTitle = document.querySelector('.outline-title');
  if (outlineTitle && outlineTitle.textContent.includes('📋')) {
    outlineTitle.textContent = '';
    outlineTitle.appendChild(icon('list', 14));
    outlineTitle.appendChild(document.createTextNode('讨论进展'));
  }
  // outline 抽屉把手箭头 ▶ → chevron-left (因为展开状态时箭头朝左指"收起方向")
  const handleArrow = document.querySelector('.outline-handle-arrow');
  if (handleArrow) {
    handleArrow.textContent = '';
    handleArrow.appendChild(icon('chevronleft', 12));
  }
  // onboarding 末尾的 inline ⚙
  document.querySelectorAll('.inline-settings-icon').forEach(el => {
    if (el.textContent.trim() === '⚙') {
      el.textContent = '';
      el.appendChild(icon('settings', 14));
    }
  });
  // onboarding 第三屏 illust "📋" — 用 list icon 大一号
  const obIllust = document.querySelector('.onboarding-illust');
  if (obIllust && obIllust.textContent.trim() === '📋') {
    obIllust.textContent = '';
    obIllust.appendChild(icon('list', 48));
  }
}

const fmtTime = (ts) => {
  const d = new Date(ts * 1000);
  const pad = (n) => String(n).padStart(2, '0');
  return `${pad(d.getMonth()+1)}/${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
};

// ================ Boot ================

async function boot() {
  await loadUser();
  await loadAgents();
  await loadModels();
  bindEvents();
  // 检查首席秘书是否已配置；未配置则强制 onboarding
  const sec = await loadSecretary();
  if (!sec.configured) {
    openOnboarding(sec);
    // onboarding 完成后会调用 finishBoot()
  } else {
    state.secretary = sec.secretary;
    await finishBoot();
  }
}

async function loadModels() {
  try {
    const r = await api.get('/api/models');
    state.models = r.models || [];
    state.defaultModeratorModel = r.default_moderator_model || 'senseaudio-s2';
  } catch (e) {
    console.warn('failed to load /api/models', e);
    state.models = [];
  }
}

// 渲染一个 model 下拉框。
// opts: { value, includeAuto, includeInherit, name, onchange }
//   value         — 当前选中的 model_id（'' / 'auto' / 真实 model id）
//   includeAuto   — 是否带"🤖 自动分配"选项（创建群聊时用，已存在的群聊不需要）
//   includeInherit— 是否带"跟随 audioclaw 全局"（即不指定 override）
function renderModelSelect({ value = '', includeAuto = false, includeInherit = true,
                             name = 'model', onchange = null } = {}) {
  const sel = el('select', { class: 'model-select', name });
  if (includeAuto) sel.appendChild(el('option', { value: 'auto' }, '🤖 自动分配多模型'));
  if (includeInherit) sel.appendChild(el('option', { value: '' }, '跟随 audioclaw 全局'));
  for (const m of state.models) {
    const label = `${m.badge} · ${m.name}`;
    const opt = el('option', { value: m.id, attrs: { title: m.description || '' } }, label);
    sel.appendChild(opt);
  }
  sel.value = value;
  if (onchange) sel.addEventListener('change', onchange);
  return sel;
}

// 首席秘书专用 — "跟随全局"在首席秘书这里没意义,因为首席秘书默认就是 senseaudio-s2 而不是
// audioclaw 当前模型;空值显示成"默认（SenseAudio S2）",而不是"跟随 audioclaw 全局"
function renderSecretaryModelSelect(currentValue = '') {
  const sel = el('select', { class: 'model-select' });
  const defaultLabel = `默认（${state.defaultModeratorModel}）`;
  sel.appendChild(el('option', { value: '' }, defaultLabel));
  for (const m of state.models) {
    sel.appendChild(el('option', { value: m.id, attrs: { title: m.description || '' } },
      `${m.badge} · ${m.name}`));
  }
  sel.value = currentValue || '';
  return sel;
}

async function finishBoot() {
  await loadChats();
  startSse();
}

async function loadUser() {
  try {
    state.user = await api.get('/api/user');
    const name = state.user.nickname || 'User';
    $('#user-name').textContent = name;
    $('#user-avatar').textContent = name.slice(0, 1);
    // 顺便看下 endpoint 状态作为底部提示（不影响正常使用）
    try {
      const ep = await api.get('/api/endpoint');
      if (ep.ok) {
        $('#user-sub').textContent = '已就绪';
        $('#user-sub').title = `${ep.source} · ${ep.model}`;
      } else {
        $('#user-sub').textContent = '⚠ LLM 未连通';
        $('#user-sub').classList.add('warn');
      }
    } catch {}
  } catch (e) {
    $('#user-name').textContent = '未登录';
  }
}

async function loadAgents() {
  const r = await api.get('/api/agents');
  state.agents = r.agents || [];
}

async function loadSecretary() {
  const r = await api.get('/api/secretary');
  return r;
}

async function checkSecretaryNameConflict(name) {
  if (!name) return { conflicts: [] };
  return api.get('/api/secretary/check?name=' + encodeURIComponent(name));
}

async function loadChats() {
  const r = await api.get('/api/chats');
  state.chats = r.chats || [];
  renderChatList();
}

// ================ Render: chat list ================

function renderChatList() {
  const ul = $('#chat-list');
  ul.innerHTML = '';
  if (state.chats.length === 0) {
    ul.appendChild(el('li', { class: 'item muted', style: 'padding: 24px 16px; text-align: center;' }, '暂无群聊，点上方按钮新建'));
    return;
  }
  for (const c of state.chats) {
    const item = el('li', {
      class: 'item' + (c.id === state.activeChatId ? ' active' : ''),
      onclick: () => openChat(c.id),
    });
    item.appendChild(el('div', { class: 'name' }, c.name));
    item.appendChild(el('div', { class: 'meta' },
      el('span', {}, c.members.filter(m => !m.is_moderator).length + ' 位专家'),
      el('span', { class: 'meta-dot' }, '·'),
      el('span', {}, fmtChatTime(c.updated_at)),
    ));
    // 删除按钮（hover 时显示）
    const delBtn = el('button', {
      class: 'chat-item-delete',
      title: '删除会话',
      onclick: async (e) => {
        e.stopPropagation();
        if (!confirm(`删除会话「${c.name}」？历史记录将一并清除。`)) return;
        await api.post(`/api/chats/${c.id}/delete`, {});
        if (state.activeChatId === c.id) {
          state.activeChatId = null;
          state.activeChat = null;
          state.messages = [];
          renderChatHeader();
          renderMessages();
          $('#composer').classList.add('hidden');
        }
        await loadChats();
      },
    }, '✕');
    item.appendChild(delBtn);
    ul.appendChild(item);
  }
}

function fmtChatTime(ts) {
  const now = Date.now() / 1000;
  const dt = now - ts;
  if (dt < 60) return '刚刚';
  if (dt < 3600) return `${Math.floor(dt / 60)} 分钟前`;
  if (dt < 86400) return `${Math.floor(dt / 3600)} 小时前`;
  const d = new Date(ts * 1000);
  const pad = (n) => String(n).padStart(2, '0');
  return `${pad(d.getMonth()+1)}/${pad(d.getDate())}`;
}

// ---- 群聊头部 member chip 的模型徽章 ----

function _renderMemberModelLabel(member) {
  // 首席秘书：固定显示"S · SenseAudio S2"那样的家族缩写（来自秘书 effective_model）
  if (member.is_moderator) {
    const id = (state.secretary && state.secretary.effective_model) || state.defaultModeratorModel;
    const m = state.models.find(x => x.id === id);
    return m ? `${m.badge} · ${m.name}` : '首席秘书';
  }
  // 专家：有 override 就显示其家族；没有就 "跟随全局"
  if (member.model_info && member.model_info.id) {
    return `${member.model_info.badge} · ${member.model_info.name}`;
  }
  return '跟随全局';
}

function openMemberModelPopover(anchor, member) {
  // 关掉已存在的 popover
  document.querySelectorAll('.model-popover').forEach(p => p.remove());

  const isModerator = !!member.is_moderator;
  const sel = isModerator
    ? renderSecretaryModelSelect((state.secretary && state.secretary.model_id) || '')
    : renderModelSelect({
        value: (member.model_info && member.model_info.id) || '',
        includeAuto: false,
        includeInherit: true,
      });

  const note = isModerator
    ? '首席秘书模型在「左下角设置」里改更省事，这里只快速覆盖一次。'
    : '改完立即生效，下一轮该 agent 就用新模型。';

  const pop = el('div', { class: 'model-popover' },
    el('div', { class: 'model-popover-title' },
      isModerator ? `${member.name} · 模型` : `${member.name} · 模型`),
    el('div', { class: 'model-popover-body' }, sel),
    el('div', { class: 'model-popover-note' }, note),
  );
  document.body.appendChild(pop);

  const r = anchor.getBoundingClientRect();
  pop.style.left = `${Math.max(8, Math.min(window.innerWidth - 320, r.left))}px`;
  pop.style.top = `${r.bottom + 6}px`;

  // 点外面关闭
  const onDocClick = (e) => {
    if (pop.contains(e.target) || anchor.contains(e.target)) return;
    pop.remove();
    document.removeEventListener('mousedown', onDocClick, true);
  };
  document.addEventListener('mousedown', onDocClick, true);

  sel.addEventListener('change', async () => {
    const newVal = sel.value || '';
    try {
      if (isModerator) {
        // 首席秘书走秘书 endpoint
        await api.post('/api/secretary', { model_id: newVal,
          name: state.secretary?.name || '',
          gender: state.secretary?.gender || 'neutral',
          personality: state.secretary?.personality || '' });
        // 刷新本地秘书状态
        const r2 = await api.get('/api/secretary');
        state.secretary = r2.secretary;
      } else {
        await api.post(
          `/api/chats/${state.activeChatId}/members/${member.agent_id}/model`,
          { model_id: newVal },
        );
      }
      // 重新拉群聊状态以反映新值
      const chat = await api.get(`/api/chats/${state.activeChatId}`);
      state.activeChat = chat;
      renderChatHeader();
    } catch (e) {
      alert('修改模型失败：' + e.message);
    } finally {
      pop.remove();
      document.removeEventListener('mousedown', onDocClick, true);
    }
  });
}

// ================ Render: chat header ================

function renderChatHeader() {
  const header = $('#chat-header');
  header.innerHTML = '';
  if (!state.activeChat) {
    header.classList.add('empty');
    header.appendChild(el('div', { class: 'placeholder' }, '未选中群聊'));
    return;
  }
  header.classList.remove('empty');
  const c = state.activeChat;
  // v2.1.0: .name 和 .actions 在第一行;.members 独占第二行整行宽,避免 chip 挤在左半边
  const left = el('div', { class: 'left' });
  // v2.1.0: 群名加 hover 编辑按钮(铅笔图标),点击进入 inline 编辑
  const nameEl = el('div', {
    class: 'name',
    title: '点击编辑群名',
    onclick: () => startEditChatName(c.id, c.name),
  }, c.name);
  left.appendChild(nameEl);
  const members = el('div', { class: 'members' });
  for (const m of c.members) {
    const chip = el('span', { class: 'member-chip' }, m.name);
    // 对抗角色 badge（只在专家上,首席秘书永远不带）
    if (m.role_info && m.role_info.tag) {
      chip.appendChild(el('span', {
        class: 'member-role-badge',
        attrs: {
          title: `${m.role_info.name}：${m.role_info.short_desc}`,
        },
      }, m.role_info.badge));
    }
    // 模型徽章 — 首席秘书用 secretary 默认；专家用 model_override，没设就显示"全局"
    const badge = el('span', {
      class: 'member-model-badge',
      title: '点击修改模型',
      onclick: (e) => { e.stopPropagation(); openMemberModelPopover(chip, m); },
    }, _renderMemberModelLabel(m));
    chip.appendChild(badge);
    if (!m.is_moderator) {
      const x = el('span', { class: 'x', title: '踢出', onclick: () => kickAgent(m.agent_id) }, '✕');
      chip.appendChild(x);
    }
    members.appendChild(chip);
  }
  header.appendChild(left);

  const actions = el('div', { class: 'actions' });

  // v2.1.0: 按 chat 现状决定显示哪些决策按钮 — 避免错时机点导致误操作 (Bug[10])
  const msgs = state.messages || [];
  const hasFinal = !!c.final_summary;
  const hasAnalysis = msgs.some(m => m.kind === 'analysis_panel');
  const hasDebate = msgs.some(m => m.kind === 'debate_utterance');
  const hasProposal = msgs.some(m => m.kind === 'proposal_panel' || m.kind === 'consolidated_panel');
  // 是否在等用户决定继续/投票 (sealed_rounds 20/30 条提示后会暂停,messages 末尾有"未收口"提示)
  const lastMsg = msgs[msgs.length - 1];
  const awaitingContinue = !hasFinal && lastMsg
    && lastMsg.kind === 'message' && lastMsg.role === 'moderator'
    && /未收口/.test(lastMsg.text || '');

  // 邀请: 总能加新成员
  actions.appendChild(el('button', { class: 'btn-secondary', onclick: openInviteModal }, '+ 邀请'));

  if (hasFinal) {
    // final 后: 推翻 / 归档 (不再显示开始投票/采纳,语义已结束)
    actions.appendChild(el('button', { class: 'btn-secondary', onclick: overturnVote }, '推翻 / 重新讨论'));
    actions.appendChild(el('button', { class: 'btn-secondary', onclick: archiveSummary }, '归档结论'));
  } else if (hasAnalysis || hasDebate) {
    // 分析/辩论已发生 → 可以投票或采纳。20/30 条卡顿时"开始投票"高亮主按钮
    const voteBtn = el('button', {
      class: awaitingContinue ? 'btn-primary' : 'btn-warn',
      onclick: requestVote,
      title: awaitingContinue ? '触发最终表态 + 投票' : '让专家进入投票阶段',
    }, '开始投票');
    actions.appendChild(voteBtn);
    actions.appendChild(el('button', { class: 'btn-warn', onclick: forceClose, title: '基于当前讨论内容直接出推荐方向(无投票)' }, '采纳当前讨论'));
  } else if (hasProposal) {
    // 已抛方案但还没到 analysis: 投票按钮 disable + tooltip 说明
    actions.appendChild(el('button', {
      class: 'btn-warn',
      attrs: { disabled: 'disabled' },
      title: '当前还在 review/analysis 阶段,等专家分析完成后才能投票',
    }, '开始投票'));
  }
  // 完全初始 (没 proposal_panel) 时,只显示 + 邀请 / 删除 — 流程会自动从用户首条消息触发

  actions.appendChild(el('button', { class: 'btn-danger', onclick: deleteChat, title: '永久删除该会话（连同历史记录）' }, '删除会话'));
  // v2.1.0: 协议大纲 toggle 已挪到右侧侧栏的"抽屉把手", 不再放 chat-header
  header.appendChild(actions);
  // v2.1.0: members 作为 chat-header 直接子节点,独占整行(CSS 控制 flex-basis: 100%)
  header.appendChild(members);
  renderAwaitingDecision();
}

// ================ Render: messages ================

function renderMessages() {
  const box = $('#messages');
  box.innerHTML = '';
  state.streamingMessages.clear();
  if (!state.activeChat) {
    box.classList.add('empty');
    box.appendChild(el('div', { class: 'empty-tip' },
      el('div', {}, '👈 选择左侧群聊，或'),
      el('div', {},
        el('button', { class: 'btn-primary', onclick: openNewChatModal }, '新建一场群聊')
      ),
    ));
    renderOutline();
    return;
  }
  box.classList.remove('empty');
  const finalIds = (state.messages || []).filter(m => m.kind === 'final_summary').map(m => m.id);
  const currentFinalId = finalIds.length ? finalIds[finalIds.length - 1] : null;
  for (const m of state.messages) {
    box.appendChild(renderMessageEl(m, { currentFinalId, finalCount: finalIds.length }));
  }
  // 切换 chat 等同重新进入,清掉 sticky 状态;首次渲染肯定要落底
  state.userScrolledUp = false;
  state.newMessageCount = 0;
  updateNewMsgIndicator();
  attachMessagesScrollListener();
  scrollToBottom(true);
  renderOutline();
}

// ================ Outline (v2.1.0) ================

// 协议阶段固定顺序 — 即使尚未发生也会列出(灰色 pending 态). v2.1.0: emoji → SVG
const OUTLINE_STAGES = [
  { key: 'proposal_panel',     iconName: 'lightbulb',   title: '抛方案' },
  { key: 'consolidated_panel', iconName: 'puzzle',      title: '合并方案' },
  { key: 'merge_review_panel', iconName: 'search',      title: '合并审查' },
  { key: 'analysis_panel',     iconName: 'microscope',  title: '交叉分析' },
  { key: 'vote_panel',         iconName: 'vote',        title: '投票' },
  { key: 'final_summary',      iconName: 'checkcircle', title: '最终汇总' },
];
const OUTLINE_KIND_META = Object.fromEntries(OUTLINE_STAGES.map(s => [s.key, s]));
// outline-item 当前展开的 stage key 集合(per chat 记忆)
const _outlineExpanded = new Set();

function loadOutlineVisible() {
  // v2.1.0: 默认展开 — localStorage 未设时返 true
  const v = localStorage.getItem('outline_visible');
  return v === null ? true : v === '1';
}
function saveOutlineVisible(v) {
  localStorage.setItem('outline_visible', v ? '1' : '0');
}
function applyOutlineVisibility(v) {
  const aside = $('#chat-outline');
  if (!aside) return;
  aside.classList.toggle('collapsed', !v);  // handle 永远显示, collapsed 时只隐藏 body
}
function toggleOutline() {
  const next = !loadOutlineVisible();
  saveOutlineVisible(next);
  applyOutlineVisibility(next);
  if (next) renderOutline();
}

function _outlineSubText(msg) {
  if (!msg) return '';
  const ex = msg.extra || {};
  if (msg.kind === 'consolidated_panel') {
    const n = (ex.consolidated || []).length;
    return `${n} 个共识方案`;
  }
  if (msg.kind === 'merge_review_panel') {
    const reviews = ex.reviews || ex.decisions || [];
    const accept = reviews.filter(d => /接受|同意/.test(d.decision || '')).length;
    const total = reviews.length;
    return total ? `${accept}/${total} 接受合并` : '审查完成';
  }
  if (msg.kind === 'analysis_panel') {
    const n = (ex.analyses || []).filter(a => !a.error).length;
    return `${n} 位专家分析完成`;
  }
  if (msg.kind === 'vote_panel') {
    const tally = ex.tally || {};
    const entries = Object.entries(tally).sort((a, b) => b[1] - a[1]);
    if (entries.length === 0) return '投票完成';
    const [topCid, topCount] = entries[0];
    return `领先 ${topCid}: ${topCount} 票`;
  }
  if (msg.kind === 'final_summary') {
    return '首席秘书已给出最终判断';
  }
  if (msg.kind === 'proposal_panel') {
    const n = (ex.proposals || []).length;
    return `${n} 位专家提出方案`;
  }
  return '';
}

// 把每个阶段的 panel msg 详细数据展开成 inline 摘要 DOM
function _outlineDetailEl(msg) {
  if (!msg) return el('div', { class: 'outline-detail-empty' }, '(暂无)');
  const ex = msg.extra || {};
  const detail = el('div', { class: 'outline-detail' });
  if (msg.kind === 'proposal_panel') {
    for (const p of (ex.proposals || [])) {
      if (p.error) continue;
      detail.appendChild(el('div', { class: 'outline-detail-row' },
        el('div', { class: 'outline-detail-head' }, p.agent_name || ''),
        el('div', { class: 'outline-detail-body' }, (p.summary || '').slice(0, 80)),
      ));
    }
  } else if (msg.kind === 'consolidated_panel') {
    for (const c of (ex.consolidated || [])) {
      detail.appendChild(el('div', { class: 'outline-detail-row' },
        el('div', { class: 'outline-detail-head' }, `${c.cid} · ${c.concept || ''}`),
        el('div', { class: 'outline-detail-body' }, (c.key_choices || c.rationale || '').slice(0, 80)),
      ));
    }
  } else if (msg.kind === 'merge_review_panel') {
    const reviews = ex.reviews || ex.decisions || [];
    for (const r of reviews) {
      const isAccept = /接受|同意/.test(r.decision || '');
      detail.appendChild(el('div', { class: 'outline-detail-row' },
        el('div', { class: 'outline-detail-head' },
          el('span', { class: isAccept ? 'tag-accept' : 'tag-dissent' }, isAccept ? '✓' : '✕'),
          ' ' + (r.agent_name || ''),
        ),
        el('div', { class: 'outline-detail-body' }, (r.text || r.reason || '').slice(0, 80)),
      ));
    }
  } else if (msg.kind === 'analysis_panel') {
    // 按 preferred_cid 分组列出每位专家
    const byCid = {};
    for (const a of (ex.analyses || [])) {
      if (a.error || !a.preferred_cid) continue;
      (byCid[a.preferred_cid] = byCid[a.preferred_cid] || []).push(a.agent_name);
    }
    for (const cid of Object.keys(byCid).sort()) {
      detail.appendChild(el('div', { class: 'outline-detail-row' },
        el('div', { class: 'outline-detail-head' }, `${cid} (${byCid[cid].length} 倾向)`),
        el('div', { class: 'outline-detail-body' }, byCid[cid].join('、')),
      ));
    }
  } else if (msg.kind === 'vote_panel') {
    const tally = ex.tally || {};
    const votes = ex.votes || [];
    const voterByCid = {};
    for (const v of votes) {
      if (v.error) continue;
      (voterByCid[v.voted_for_cid] = voterByCid[v.voted_for_cid] || []).push(v.agent_name);
    }
    const sorted = Object.entries(tally).sort((a, b) => b[1] - a[1]);
    for (const [cid, count] of sorted) {
      detail.appendChild(el('div', { class: 'outline-detail-row' },
        el('div', { class: 'outline-detail-head' }, `${cid}: ${count} 票`),
        el('div', { class: 'outline-detail-body' }, (voterByCid[cid] || []).join('、')),
      ));
    }
  } else if (msg.kind === 'final_summary') {
    // 取 final 文本前 3 段或前 240 字
    const text = (msg.text || '').slice(0, 240);
    detail.appendChild(el('div', { class: 'outline-detail-body', style: 'white-space:pre-wrap' }, text + (msg.text && msg.text.length > 240 ? '...' : '')));
  }
  if (!detail.childElementCount) {
    detail.appendChild(el('div', { class: 'outline-detail-empty' }, '(此阶段未产生详细数据)'));
  }
  return detail;
}

// v2.1.0 自由讨论侧栏: 话题脉络(简化版 — 群内大事记)
function renderFreestyleTimeline(box) {
  const msgs = state.messages || [];
  // 抽"大事件":用户消息 / 系统通知 / 协议切换 / final / 加入退出
  const events = [];
  for (const m of msgs) {
    if (m.sender_id === 'user' && m.kind === 'message') {
      events.push({ ts: m.timestamp, type: 'user', text: (m.text || '').slice(0, 40), id: m.id });
    } else if (m.kind === 'system_notice') {
      const txt = m.text || '';
      // 只保留"已加入/已将/识别到任务/阶段 X/N条上限/⚠错误"
      if (/已加入|已将|识别到任务|阶段|未收口|⚠️|后台错误/.test(txt)) {
        events.push({ ts: m.timestamp, type: 'sys', text: txt.slice(0, 50), id: m.id });
      }
    } else if (m.kind === 'final_summary') {
      events.push({ ts: m.timestamp, type: 'final', text: '协议讨论收口 — final', id: m.id });
    }
  }
  if (events.length === 0) {
    box.appendChild(el('div', { class: 'outline-empty' }, '群刚建,还没有事件'));
    return;
  }
  const list = el('div', { class: 'freestyle-timeline' });
  for (const ev of events.slice(-30)) {  // 最多展示最近 30 条事件
    const d = new Date(ev.ts * 1000);
    const tstr = `${String(d.getHours()).padStart(2,'0')}:${String(d.getMinutes()).padStart(2,'0')}`;
    const dotCls = ev.type === 'user' ? 'tl-dot-user'
                 : ev.type === 'final' ? 'tl-dot-final'
                 : 'tl-dot-sys';
    const row = el('div', {
      class: 'freestyle-timeline-row',
      onclick: () => jumpToMessage(ev.id),
      style: 'cursor: pointer',
    });
    row.appendChild(el('span', { class: `tl-dot ${dotCls}` }, ''));
    row.appendChild(el('span', { class: 'tl-time' }, tstr));
    row.appendChild(el('span', { class: 'tl-text' }, ev.text));
    list.appendChild(row);
  }
  box.appendChild(list);
}

function renderOutline() {
  const aside = $('#chat-outline');
  if (!aside) return;
  const box = $('#outline-items');
  if (!box) return;
  box.innerHTML = '';
  if (!state.activeChat) {
    box.appendChild(el('div', { class: 'outline-empty' }, '未选中群聊'));
    return;
  }
  // v2.1.0: 侧栏标题随 discussion_kind 自适应
  const isFreestyle = state.activeChat.discussion_kind === 'freestyle';
  const titleEl = document.querySelector('.outline-title');
  const handleLabel = document.querySelector('.outline-handle-label');
  if (titleEl) {
    titleEl.innerHTML = '';
    titleEl.appendChild(icon('list', 14));
    titleEl.appendChild(document.createTextNode(isFreestyle ? '话题脉络' : '讨论进展'));
  }
  if (handleLabel) handleLabel.textContent = isFreestyle ? '话题脉络' : '讨论进展';
  // freestyle 模式渲染话题脉络(简化版:群内大事记),而非协议流水线
  if (isFreestyle) {
    renderFreestyleTimeline(box);
    return;
  }
  // 按 kind 索引现有 panel 消息
  const msgByKind = {};
  for (const m of (state.messages || [])) {
    if (OUTLINE_KIND_META[m.kind]) msgByKind[m.kind] = m;  // 同 kind 保留最新一条
  }
  // 第一个未完成的 stage 在 chat 仍 running 时视为"进行中"
  const isRunning = !!state.activeChat?.is_running;
  let runningIdx = -1;
  for (let i = 0; i < OUTLINE_STAGES.length; i++) {
    if (!msgByKind[OUTLINE_STAGES[i].key]) { runningIdx = i; break; }
  }

  OUTLINE_STAGES.forEach((stage, i) => {
    const msg = msgByKind[stage.key];
    let status;
    if (msg) status = 'done';
    else if (isRunning && i === runningIdx) status = 'running';
    else status = 'pending';

    const expanded = _outlineExpanded.has(stage.key);
    const item = el('div', { class: `outline-item state-${status}${expanded ? ' expanded' : ''}` });
    const row = el('div', { class: 'outline-item-row' });
    // 序号气泡 / 图标 / 标题 都在 row 里水平居中
    row.appendChild(el('span', { class: 'outline-item-num' }, String(i + 1)));
    const main = el('div', {
      class: 'outline-item-main',
      onclick: () => msg && jumpToMessage(msg.id),
      style: msg ? 'cursor: pointer' : 'cursor: default',
    });
    const iconWrap = el('span', { class: 'outline-item-icon' });
    iconWrap.appendChild(icon(stage.iconName, 14));
    main.appendChild(iconWrap);
    main.appendChild(el('span', { class: 'outline-item-title' }, stage.title));
    row.appendChild(main);
    const sub = _outlineSubText(msg);
    // 状态: done ✓ / running spinner / pending ◌
    const statusEl = el('span', { class: 'outline-item-status' });
    if (status === 'done') statusEl.textContent = '✓';
    else if (status === 'running') statusEl.appendChild(el('span', { class: 'spinner' }));
    else statusEl.textContent = '◌';
    row.appendChild(statusEl);
    // 展开按钮(只在已完成时有意义)
    if (status === 'done') {
      const expandBtn = el('button', {
        class: 'outline-item-expand',
        title: expanded ? '收起详情' : '展开详情',
        onclick: (e) => {
          e.stopPropagation();
          if (_outlineExpanded.has(stage.key)) _outlineExpanded.delete(stage.key);
          else _outlineExpanded.add(stage.key);
          renderOutline();
        },
      });
      expandBtn.appendChild(icon(expanded ? 'chevrondown' : 'chevronright', 12));
      row.appendChild(expandBtn);
    }
    item.appendChild(row);
    // 详情区(展开时)
    if (expanded && status === 'done') {
      item.appendChild(_outlineDetailEl(msg));
    }
    // 最后一个 stage 无 connector,sub 留在 item 内独行;其他 stage 的 sub 跟 connector 并排
    const isLast = i === OUTLINE_STAGES.length - 1;
    if (sub && isLast) item.appendChild(el('div', { class: 'outline-item-sub last-stage-sub' }, sub));
    box.appendChild(item);
    // 阶段之间的连接箭头:SVG ↓ + sub 文字水平并排
    if (!isLast) {
      const conn = el('div', { class: `outline-connector connector-${status}` });
      conn.appendChild(icon('arrowdown', 14));
      if (sub) conn.appendChild(el('span', { class: 'outline-connector-sub' }, sub));
      box.appendChild(conn);
    }
  });
}

function jumpToMessage(msgId) {
  if (!msgId) return;
  // renderMessageEl 给每条加 data-message-id 属性
  const target = document.querySelector(`[data-message-id="${msgId}"]`);
  if (!target) return;
  target.scrollIntoView({ behavior: 'smooth', block: 'start' });
  target.classList.add('outline-item-flash');
  setTimeout(() => target.classList.remove('outline-item-flash'), 1800);
}

// 8 套柔和渐变（红/橙/黄/绿/青/蓝/紫/粉），按 agent_id 哈希映射 → 同一个 agent 永远同色
const AVATAR_GRADIENTS = [
  'linear-gradient(135deg, #ff8a3d, #ff5757)', // 橘红
  'linear-gradient(135deg, #ffa45c, #ff6b3d)', // 橙
  'linear-gradient(135deg, #ffc839, #ffa039)', // 金
  'linear-gradient(135deg, #5fcc7a, #2da14e)', // 绿
  'linear-gradient(135deg, #4ecdc4, #2eaba3)', // 青
  'linear-gradient(135deg, #5b9dff, #3d7fff)', // 蓝
  'linear-gradient(135deg, #c084fc, #a855f7)', // 紫
  'linear-gradient(135deg, #f472b6, #ec4899)', // 粉
];

function pickGradientFor(id) {
  let h = 0;
  for (let i = 0; i < (id || '').length; i++) {
    h = ((h << 5) - h + id.charCodeAt(i)) | 0;
  }
  return AVATAR_GRADIENTS[Math.abs(h) % AVATAR_GRADIENTS.length];
}

function buildAvatarEl(senderId, senderName, isUser, isMod, isSys) {
  const avatar = el('div', { class: 'avatar' });
  if (isUser) {
    avatar.textContent = (state.user?.nickname || '我').slice(0, 1);
    return avatar;
  }
  if (isMod) {
    // 首席秘书：优先用上传的自定义头像，没有则用昵称首字+暖橙渐变
    const secName = state.secretary?.name || senderName?.replace(/^首席秘书[-·]?/, '') || '主';
    const img = el('img', {});
    img.src = `/api/secretary/avatar?t=${state.secretaryAvatarVersion || 0}`;
    img.onerror = () => {
      avatar.innerHTML = '';
      avatar.textContent = secName.slice(0, 1);
    };
    avatar.appendChild(img);
    return avatar;
  }
  if (isSys) {
    avatar.textContent = '系';
    return avatar;
  }
  // 普通 agent：先尝试加载图片头像，失败则 fallback 到首字+确定性渐变
  const img = el('img', {});
  img.src = `/api/chats/${state.activeChatId}/avatar/${senderId}`;
  img.onerror = () => {
    avatar.innerHTML = '';
    avatar.textContent = (senderName || '?').slice(0, 1);
    avatar.style.background = pickGradientFor(senderId);
    avatar.style.color = '#fff';
    avatar.style.borderColor = 'transparent';
  };
  avatar.appendChild(img);
  return avatar;
}

// 立场快照（首席秘书在 silent round 后发布）— 结构化卡片视图
function renderPositionSnapshotBody(positions) {
  const wrap = el('div', { class: 'position-snapshot' });
  wrap.appendChild(el('div', { class: 'position-snapshot-title' },
    `所有专家在不看彼此的前提下独立产出的初始立场（共 ${positions.length} 位）`));
  for (const p of positions) {
    const row = el('div', { class: 'position-row' });
    const head = el('div', { class: 'position-head' });
    head.appendChild(el('span', { class: 'position-agent' }, p.agent_name));
    if (p.role) {
      const roleNames = {
        challenger: ['🗡', '挑战者'],
        data_skeptic: ['🔍', '证据派'],
        pragmatist: ['🛠', '务实派'],
        outlier: ['🌀', '异路派'],
      };
      const r = roleNames[p.role];
      if (r) head.appendChild(el('span', {
        class: 'position-role-tag',
        attrs: { title: `角色：${r[1]}` },
      }, `${r[0]} ${r[1]}`));
    }
    row.appendChild(head);
    if (p.error) {
      row.appendChild(el('div', { class: 'position-error' },
        `[未响应] ${escapeHtml(p.error)}`));
    } else {
      row.appendChild(_pField('立场', p.stance));
      row.appendChild(_pField('论据', p.key_argument));
      row.appendChild(_pField('担忧', p.main_concern));
    }
    wrap.appendChild(row);
  }
  return wrap;
}

function _pField(label, val) {
  const r = el('div', { class: 'position-field' });
  r.appendChild(el('span', { class: 'position-field-label' }, label + '：'));
  r.appendChild(el('span', { class: 'position-field-val' }, val || '(无)'));
  return r;
}

// 单个 agent 的初始立场气泡 — extra 里有 stance/key_argument/main_concern
function renderInitialPositionBody(extra) {
  const wrap = el('div', { class: 'initial-position' });
  wrap.appendChild(_pField('立场', extra.stance));
  wrap.appendChild(_pField('论据', extra.key_argument));
  wrap.appendChild(_pField('担忧', extra.main_concern));
  return wrap;
}

// v1.3 — 单个 agent 的 proposal/analysis/vote 紧凑卡片
function renderProposalBody(p) {
  const wrap = el('div', { class: 'initial-position' });
  wrap.appendChild(_pField('方案概要', p.summary));
  wrap.appendChild(_pField('关键选择', p.key_choices));
  wrap.appendChild(_pField('为什么', p.rationale));
  // v2.1.0 Bug[23]: 命名/文案/代码等创意议题的具体产物
  if (p.output && p.output.trim()) {
    const outRow = el('div', { class: 'position-field proposal-output' });
    outRow.appendChild(el('span', { class: 'position-field-label' }, '具体产物：'));
    const val = el('div', { class: 'position-field-val proposal-output-body' });
    val.textContent = p.output;
    outRow.appendChild(val);
    wrap.appendChild(outRow);
  }
  return wrap;
}

function renderAnalysisBody(a) {
  const wrap = el('div', { class: 'initial-position' });
  const prefStr = a.preferred_label
    ? `${a.preferred_cid} (${a.preferred_label}) — ${a.preferred_reason}`
    : `${a.preferred_cid} — ${a.preferred_reason}`;
  wrap.appendChild(_pField('偏好', prefStr));
  if (Array.isArray(a.evaluations) && a.evaluations.length) {
    const evalWrap = el('div', { class: 'analysis-rejections' });
    evalWrap.appendChild(el('span', { class: 'position-field-label' }, '客观评价：'));
    const ul = el('ul', { class: 'analysis-rejection-list' });
    for (const e of a.evaluations) {
      const pros = (e.pros || []).join(' / ') || '(无)';
      const cons = (e.cons || []).join(' / ') || '(无)';
      ul.appendChild(el('li', {}, `${e.cid}：优 [${pros}] / 劣 [${cons}]`));
    }
    evalWrap.appendChild(ul);
    wrap.appendChild(evalWrap);
  }
  return wrap;
}

function voteOriginLabel(v) {
  return v && v.origin === 'stance' ? '讨论表态折算' : '独立投票';
}

function renderVoteBallotBody(v) {
  const wrap = el('div', { class: 'initial-position' });
  const head = el('div', { class: 'vote-ballot-head' });
  head.appendChild(el('span', { class: 'vote-arrow' }, '→'));
  const label = v.voted_for_cid
    ? `${v.voted_for_cid}${v.voted_for_label ? ' (' + v.voted_for_label + ')' : ''}`
    : '(未明确)';
  head.appendChild(el('span', { class: 'vote-target' }, label));
  if (v.changed_from_analysis) {
    head.appendChild(el('span', { class: 'vote-changed' }, '⟳ 改变倾向'));
  }
  head.appendChild(el('span', { class: `vote-origin ${v.origin === 'stance' ? 'stance' : 'silent'}` },
    voteOriginLabel(v)));
  wrap.appendChild(head);
  wrap.appendChild(_pField('理由', v.reason));
  if (v.changed_from_analysis && v.change_basis) {
    wrap.appendChild(_pField('依据', v.change_basis));
  }
  return wrap;
}

// v1.4/v1.5 — consolidated_panel: 首席秘书合并同源方案的汇总气泡 (有 revision 标记)
function renderConsolidatedPanelBody(extra) {
  const consolidated = extra.consolidated || [];
  const reasoning = extra.merge_reasoning || '';
  const revision = extra.revision || 'initial';
  const reviewDecisions = extra.review_decisions || [];
  const wrap = el('div', { class: 'position-snapshot' });
  const titleText = revision === 'revised'
    ? `修订版 — 首席秘书已根据审查异议调整为 ${consolidated.length} 个共识方向`
    : `初版 — 首席秘书把原始方案合并为 ${consolidated.length} 个共识方向(等待 agent 审查)`;
  wrap.appendChild(el('div', { class: 'position-snapshot-title' }, titleText));
  if (revision === 'revised') {
    wrap.appendChild(el('span', { class: 'revision-badge revision-revised' }, 'v2 修订版'));
  }
  if (reasoning) {
    wrap.appendChild(el('div', { class: 'consolidate-reasoning' },
      `首席秘书合并思路：${reasoning}`));
  }
  for (const c of consolidated) {
    const row = el('div', { class: 'position-row consolidated-row' });
    const head = el('div', { class: 'position-head' });
    head.appendChild(el('span', { class: 'consolidated-cid' }, c.cid));
    head.appendChild(el('span', { class: 'position-agent' }, c.concept));
    row.appendChild(head);
    row.appendChild(_pField('关键选择', c.key_choices));
    row.appendChild(_pField('理由', c.rationale));
    row.appendChild(_pField('差异点', c.distinctive_axis));
    if (c.fallback) {
      row.appendChild(el('div', { class: 'fallback-proposal-note' },
        '系统补入：首席秘书漏合并该原始方案，已按原始内容保留，供后续分析/投票使用。'));
      if (c.source_output) row.appendChild(_pField('原始产物', c.source_output));
    }
    const merged = (c.merged_proposer_names || []).join('、') || '(无)';
    const mergedRow = el('div', { class: 'consolidated-merged' });
    mergedRow.appendChild(el('span', { class: 'position-field-label' }, '涵盖原始方案：'));
    mergedRow.appendChild(el('span', { class: 'consolidated-merged-list' }, merged));
    row.appendChild(mergedRow);
    wrap.appendChild(row);
  }
  // v2 时附带"首席秘书对各 agent 异议的处理"
  if (revision === 'revised' && reviewDecisions.length) {
    const decisionsWrap = el('div', { class: 'review-decisions' });
    decisionsWrap.appendChild(el('div', { class: 'review-decisions-title' },
      '首席秘书对异议的处理'));
    for (const rd of reviewDecisions) {
      const cls = (rd.decision || '').includes('采纳') ? 'rd-accepted' :
                  (rd.decision || '').includes('驳回') ? 'rd-rejected' : 'rd-other';
      const row = el('div', { class: `review-decision-row ${cls}` });
      row.appendChild(el('span', { class: 'review-decision-name' }, rd.agent_name || ''));
      row.appendChild(el('span', { class: `review-decision-tag ${cls}` }, rd.decision || ''));
      row.appendChild(el('span', { class: 'review-decision-expl' }, rd.explanation || ''));
      decisionsWrap.appendChild(row);
    }
    wrap.appendChild(decisionsWrap);
  }
  return wrap;
}

// v1.5 — 单个 agent 的 review 气泡
function renderReviewBody(extra) {
  const wrap = el('div', { class: 'initial-position' });
  const head = el('div', { class: 'review-head' });
  if (extra.accept) {
    head.appendChild(el('span', { class: 'review-accept-tag' }, '✓ 接受合并'));
  } else {
    head.appendChild(el('span', { class: 'review-objection-tag' }, '✕ 异议'));
  }
  wrap.appendChild(head);
  wrap.appendChild(_pField('反馈', extra.review_text || ''));
  return wrap;
}

// v1.5 — 合并审查汇总气泡
// ---------- Panel meta-view helpers (v1.6) ----------
// 设计:每个 agent 的产出已经作为单独 bubble 流式展示;首席秘书的 panel 不再复述原文,
// 改成"meta 视图"——展示分布/差异/异议焦点等聚合洞察,原文进 <details> 折叠。

function _makeFoldDetails(summary, contentEl) {
  const det = el('details', { class: 'panel-fold' });
  det.appendChild(el('summary', { class: 'panel-fold-summary' }, summary));
  det.appendChild(contentEl);
  return det;
}

function _statBlock(label, value, hint) {
  const b = el('div', { class: 'meta-stat' });
  b.appendChild(el('div', { class: 'meta-stat-label' }, label));
  b.appendChild(el('div', { class: 'meta-stat-value' }, String(value)));
  if (hint) b.appendChild(el('div', { class: 'meta-stat-hint' }, hint));
  return b;
}

function _renderMergeReviewMeta(reviews, objectionCount) {
  const ok = reviews.filter(r => !r.error);
  const accepted = ok.filter(r => r.accept);
  const objected = ok.filter(r => !r.accept);
  const meta = el('div', { class: 'panel-meta' });

  // 1) 顶部统计条
  const stats = el('div', { class: 'meta-stats-row' });
  stats.appendChild(_statBlock('接受合并', accepted.length, `共 ${ok.length} 位审查`));
  stats.appendChild(_statBlock('提出异议', objected.length || objectionCount,
    objected.length ? '首席秘书将基于异议修订合并' : '本轮无异议'));
  meta.appendChild(stats);

  // 2) 异议焦点(只列异议方,这才是用户需要快速看到的)
  if (objected.length) {
    const focus = el('div', { class: 'meta-section' });
    focus.appendChild(el('div', { class: 'meta-section-title' }, '⚡ 异议焦点'));
    for (const r of objected) {
      const row = el('div', { class: 'meta-objection-row' });
      const head = el('div', { class: 'meta-objection-head' });
      head.appendChild(el('span', { class: 'position-agent' }, r.agent_name));
      const rt = _renderRoleTag(r.role);
      if (rt) head.appendChild(rt);
      row.appendChild(head);
      if (r.review_text) row.appendChild(el('div', { class: 'meta-objection-text' }, r.review_text));
      focus.appendChild(row);
    }
    meta.appendChild(focus);
  } else {
    meta.appendChild(el('div', { class: 'meta-empty-line' }, '✓ 全员接受当前合并方案,直接进入交叉分析阶段'));
  }

  // 3) 接受方名单(扁平文本,不展开)
  if (accepted.length) {
    meta.appendChild(el('div', { class: 'meta-accept-line' },
      `接受方:${accepted.map(r => r.agent_name).join('、')}`));
  }

  // 4) 折叠原文
  const rawWrap = el('div');
  for (const r of reviews) {
    const row = el('div', { class: 'position-row review-row' });
    const head = el('div', { class: 'position-head' });
    head.appendChild(el('span', { class: 'position-agent' }, r.agent_name));
    const rt = _renderRoleTag(r.role);
    if (rt) head.appendChild(rt);
    if (r.error) head.appendChild(el('span', { class: 'review-error-tag' }, '[未响应]'));
    else if (r.accept) head.appendChild(el('span', { class: 'review-accept-tag' }, '✓ 接受'));
    else head.appendChild(el('span', { class: 'review-objection-tag' }, '✕ 异议'));
    row.appendChild(head);
    if (r.review_text) row.appendChild(el('div', { class: 'review-text' }, r.review_text));
    rawWrap.appendChild(row);
  }
  meta.appendChild(_makeFoldDetails(`查看 ${reviews.length} 份审查原文`, rawWrap));

  return meta;
}

function renderMergeReviewPanelBody(reviews, objectionCount) {
  const wrap = el('div', { class: 'position-snapshot' });
  wrap.appendChild(el('div', { class: 'position-snapshot-title' }, '审查阶段汇总'));
  wrap.appendChild(_renderMergeReviewMeta(reviews, objectionCount));
  return wrap;
}

// v1.3 — 阶段汇总(panel)
const _ROLE_BADGES = {
  challenger: ['🗡', '挑战者'],
  data_skeptic: ['🔍', '证据派'],
  pragmatist: ['🛠', '务实派'],
  outlier: ['🌀', '异路派'],
};

function _renderRoleTag(roleTag) {
  if (!roleTag || !_ROLE_BADGES[roleTag]) return null;
  const [emoji, name] = _ROLE_BADGES[roleTag];
  return el('span', {
    class: 'position-role-tag',
    attrs: { title: `角色：${name}` },
  }, `${emoji} ${name}`);
}

function renderProposalPanelBody(proposals) {
  const ok = proposals.filter(p => !p.error);
  const wrap = el('div', { class: 'position-snapshot' });
  wrap.appendChild(el('div', { class: 'position-snapshot-title' }, '提案阶段汇总'));

  const meta = el('div', { class: 'panel-meta' });
  // 统计条:只展示"独立提案数"。v1.6.1 关掉了"角色注入"机制 — sealed parallel
  // 下不存在社交锚定,角色注入反而强加立场污染客观判断,故移除该 stat。
  const stats = el('div', { class: 'meta-stats-row' });
  stats.appendChild(_statBlock('独立提案', ok.length,
    proposals.length > ok.length ? `${proposals.length - ok.length} 位未响应` : '彼此不可见'));
  meta.appendChild(stats);

  // 2) 概览列表 — 只取每个 agent 的 summary 一行,不复述完整字段(原文已是单独 bubble)
  if (ok.length) {
    const overview = el('div', { class: 'meta-section' });
    overview.appendChild(el('div', { class: 'meta-section-title' }, '📋 方案速览'));
    const ul = el('ul', { class: 'meta-overview-list' });
    for (const p of ok) {
      const li = el('li', {});
      li.appendChild(el('span', { class: 'meta-overview-agent' }, p.agent_name + ':'));
      li.appendChild(el('span', { class: 'meta-overview-text' }, p.summary || '(未给出)'));
      ul.appendChild(li);
    }
    overview.appendChild(ul);
    meta.appendChild(overview);
  }

  // 3) 折叠原文(关键选择 + 为什么)
  const rawWrap = el('div');
  for (const p of proposals) {
    const row = el('div', { class: 'position-row' });
    const head = el('div', { class: 'position-head' });
    head.appendChild(el('span', { class: 'position-agent' }, p.agent_name));
    const rt = _renderRoleTag(p.role);
    if (rt) head.appendChild(rt);
    row.appendChild(head);
    if (p.error) row.appendChild(el('div', { class: 'position-error' }, `[未响应] ${p.error}`));
    else {
      row.appendChild(_pField('方案', p.summary));
      row.appendChild(_pField('关键选择', p.key_choices));
      row.appendChild(_pField('为什么', p.rationale));
      // v2.1.0 Bug[23]: 折叠原文里也要包含具体产物清单
      if (p.output && p.output.trim()) {
        const outRow = el('div', { class: 'position-field proposal-output' });
        outRow.appendChild(el('span', { class: 'position-field-label' }, '具体产物：'));
        const val = el('div', { class: 'position-field-val proposal-output-body' });
        val.textContent = p.output;
        outRow.appendChild(val);
        row.appendChild(outRow);
      }
    }
    rawWrap.appendChild(row);
  }
  meta.appendChild(_makeFoldDetails(`查看 ${proposals.length} 份方案完整内容`, rawWrap));

  wrap.appendChild(meta);
  return wrap;
}

function renderAnalysisPanelBody(analyses, consolidated) {
  const cidLabel = {};
  for (const c of (consolidated || [])) cidLabel[c.cid] = c.concept;
  const ok = analyses.filter(a => !a.error);
  const wrap = el('div', { class: 'position-snapshot' });
  wrap.appendChild(el('div', { class: 'position-snapshot-title' }, '交叉分析阶段汇总'));

  const meta = el('div', { class: 'panel-meta' });

  // 1) 偏好分布(投票预热) — 这是用户最关心的
  const prefCount = {};
  const prefByAgent = {};
  for (const a of ok) {
    if (a.preferred_cid) {
      prefCount[a.preferred_cid] = (prefCount[a.preferred_cid] || 0) + 1;
      (prefByAgent[a.preferred_cid] = prefByAgent[a.preferred_cid] || []).push(a.agent_name);
    }
  }
  const total = ok.length || 1;
  const sorted = Object.entries(prefCount).sort((a, b) => b[1] - a[1]);
  if (sorted.length) {
    const dist = el('div', { class: 'meta-section' });
    dist.appendChild(el('div', { class: 'meta-section-title' }, '🎯 偏好分布(投票预热)'));
    for (const [cid, count] of sorted) {
      const concept = cidLabel[cid] || '';
      const pct = (count / total) * 100;
      const row = el('div', { class: 'vote-tally-row' });
      row.appendChild(el('span', { class: 'vote-tally-name' },
        concept ? `${cid} (${concept})` : cid));
      const barWrap = el('div', { class: 'vote-tally-bar-wrap' });
      barWrap.appendChild(el('div', {
        class: 'vote-tally-bar',
        attrs: { style: `width: ${pct}%` },
      }));
      row.appendChild(barWrap);
      const voters = (prefByAgent[cid] || []).join('、');
      const countText = `${count} 倾向 · ${voters}`;
      row.appendChild(el('span', { class: 'vote-tally-count', title: countText }, countText));
      dist.appendChild(row);
    }
    meta.appendChild(dist);
  }

  // 2) 关键分歧 — 同一个 cid 被多 agent 评出不同 cons,说明确实有争议
  const cidConsCount = {};  // cid → count of distinct cons keywords
  for (const a of ok) {
    for (const ev of (a.evaluations || [])) {
      if (ev.cons && ev.cons.length) {
        cidConsCount[ev.cid] = (cidConsCount[ev.cid] || 0) + ev.cons.length;
      }
    }
  }
  const contestedCids = Object.entries(cidConsCount).sort((a, b) => b[1] - a[1]).slice(0, 3);
  if (contestedCids.length) {
    const div = el('div', { class: 'meta-section' });
    div.appendChild(el('div', { class: 'meta-section-title' }, '⚡ 争议焦点(被点出最多劣势的 cid)'));
    const ul = el('ul', { class: 'meta-contested-list' });
    for (const [cid, n] of contestedCids) {
      const concept = cidLabel[cid] || '';
      ul.appendChild(el('li', {},
        `${cid}${concept ? ' (' + concept + ')' : ''}: ${n} 处劣势点`));
    }
    div.appendChild(ul);
    meta.appendChild(div);
  }

  // 3) 折叠原文
  const rawWrap = el('div');
  for (const a of analyses) {
    const row = el('div', { class: 'position-row' });
    const head = el('div', { class: 'position-head' });
    head.appendChild(el('span', { class: 'position-agent' }, a.agent_name));
    const rt = _renderRoleTag(a.role);
    if (rt) head.appendChild(rt);
    row.appendChild(head);
    if (a.error) {
      row.appendChild(el('div', { class: 'position-error' }, `[未响应] ${a.error}`));
    } else {
      const prefLabel = cidLabel[a.preferred_cid] || a.preferred_label || '';
      row.appendChild(_pField('偏好',
        `${a.preferred_cid}${prefLabel ? ' (' + prefLabel + ')' : ''} — ${a.preferred_reason}`));
      if (Array.isArray(a.evaluations) && a.evaluations.length) {
        const ul = el('ul', { class: 'analysis-rejection-list' });
        for (const e of a.evaluations) {
          const pros = (e.pros || []).join(' / ') || '(无)';
          const cons = (e.cons || []).join(' / ') || '(无)';
          ul.appendChild(el('li', {}, `${e.cid}：优 [${pros}] / 劣 [${cons}]`));
        }
        row.appendChild(ul);
      }
    }
    rawWrap.appendChild(row);
  }
  meta.appendChild(_makeFoldDetails(`查看 ${analyses.length} 份分析完整内容`, rawWrap));

  wrap.appendChild(meta);
  return wrap;
}

function renderVotePanelBody(votes, tally, consolidated) {
  const cidLabel = {};
  for (const c of (consolidated || [])) cidLabel[c.cid] = c.concept;
  const ok = votes.filter(v => !v.error);
  const wrap = el('div', { class: 'position-snapshot' });
  wrap.appendChild(el('div', { class: 'position-snapshot-title' }, '投票阶段汇总'));

  const meta = el('div', { class: 'panel-meta' });
  const stanceVotes = ok.filter(v => v.origin === 'stance');
  const silentVotes = ok.filter(v => v.origin !== 'stance');
  if (stanceVotes.length) {
    const origin = el('div', { class: 'vote-origin-summary' });
    origin.appendChild(el('strong', {}, '计票来源：'));
    origin.appendChild(el('span', {},
      `${stanceVotes.length} 票来自讨论收尾表态，${silentVotes.length} 票来自后续独立投票。`));
    meta.appendChild(origin);
  }

  // 1) tally 直方图(必须保留 — 这是决策结果)
  const tallyEntries = Object.entries(tally).sort((a, b) => b[1] - a[1]);
  const total = votes.length || 1;
  if (tallyEntries.length) {
    const dist = el('div', { class: 'meta-section' });
    dist.appendChild(el('div', { class: 'meta-section-title' }, '🗳 票数分布'));
    const tallyWrap = el('div', { class: 'vote-tally' });
    for (const [cid, count] of tallyEntries) {
      const pct = (count / total) * 100;
      const row = el('div', { class: 'vote-tally-row' });
      const concept = cidLabel[cid] || '';
      row.appendChild(el('span', { class: 'vote-tally-name' },
        concept ? `${cid} (${concept})` : cid));
      const barWrap = el('div', { class: 'vote-tally-bar-wrap' });
      barWrap.appendChild(el('div', {
        class: 'vote-tally-bar',
        attrs: { style: `width: ${pct}%` },
      }));
      row.appendChild(barWrap);
      row.appendChild(el('span', { class: 'vote-tally-count' }, `${count} 票`));
      tallyWrap.appendChild(row);
    }
    dist.appendChild(tallyWrap);
    meta.appendChild(dist);
  }

  // 2) 改投洞察(只列出 changed=true 的 — 这是从分析阶段到投票阶段的"被说服"事件)
  const changed = ok.filter(v => v.changed_from_analysis);
  if (changed.length) {
    const div = el('div', { class: 'meta-section' });
    div.appendChild(el('div', { class: 'meta-section-title' },
      `🔄 改变倾向(${changed.length} 位被说服)`));
    for (const v of changed) {
      const row = el('div', { class: 'meta-objection-row' });
      const head = el('div', { class: 'meta-objection-head' });
      head.appendChild(el('span', { class: 'position-agent' }, v.agent_name));
      const rt = _renderRoleTag(v.role);
      if (rt) head.appendChild(rt);
      head.appendChild(el('span', { class: 'vote-arrow' }, '→'));
      head.appendChild(el('span', { class: 'vote-target' },
        `${v.voted_for_cid}${cidLabel[v.voted_for_cid] ? ' (' + cidLabel[v.voted_for_cid] + ')' : ''}`));
      head.appendChild(el('span', { class: `vote-origin ${v.origin === 'stance' ? 'stance' : 'silent'}` },
        voteOriginLabel(v)));
      row.appendChild(head);
      if (v.change_basis) {
        row.appendChild(el('div', { class: 'meta-objection-text' }, '依据:' + v.change_basis));
      }
      div.appendChild(row);
    }
    meta.appendChild(div);
  } else if (ok.length) {
    meta.appendChild(el('div', { class: 'meta-empty-line' },
      '本轮无改投 — 全员维持分析阶段的初始倾向'));
  }

  // 3) 投票一览(仅 cid → 谁投的,不复述理由 — 理由已是单独 bubble)
  if (ok.length) {
    const div = el('div', { class: 'meta-section' });
    div.appendChild(el('div', { class: 'meta-section-title' }, '📋 投票一览'));
    const byTarget = {};
    for (const v of ok) {
      const k = v.voted_for_cid || '(未明确)';
      (byTarget[k] = byTarget[k] || []).push(v.agent_name);
    }
    const ul = el('ul', { class: 'meta-overview-list' });
    for (const [cid, names] of Object.entries(byTarget)) {
      const concept = cidLabel[cid] || '';
      const li = el('li', {});
      li.appendChild(el('span', { class: 'meta-overview-agent' },
        `${cid}${concept ? ' (' + concept + ')' : ''}:`));
      li.appendChild(el('span', { class: 'meta-overview-text' }, names.join('、')));
      ul.appendChild(li);
    }
    div.appendChild(ul);
    meta.appendChild(div);
  }

  // 4) 折叠原文
  const rawWrap = el('div');
  for (const v of votes) {
    const row = el('div', { class: 'position-row vote-detail-row' });
    const head = el('div', { class: 'position-head' });
    head.appendChild(el('span', { class: 'position-agent' }, v.agent_name));
    const rt = _renderRoleTag(v.role);
    if (rt) head.appendChild(rt);
    head.appendChild(el('span', { class: 'vote-arrow' }, '→'));
    const target = v.voted_for_cid
      ? `${v.voted_for_cid}${cidLabel[v.voted_for_cid] ? ' (' + cidLabel[v.voted_for_cid] + ')' : ''}`
      : '(未明确)';
    head.appendChild(el('span', { class: 'vote-target' }, target));
    if (v.changed_from_analysis) head.appendChild(el('span', { class: 'vote-changed' }, '⟳ 改变倾向'));
    head.appendChild(el('span', { class: `vote-origin ${v.origin === 'stance' ? 'stance' : 'silent'}` },
      voteOriginLabel(v)));
    row.appendChild(head);
    if (v.error) row.appendChild(el('div', { class: 'position-error' }, `[未响应] ${v.error}`));
    else {
      row.appendChild(_pField('理由', v.reason));
      if (v.changed_from_analysis && v.change_basis) row.appendChild(_pField('依据', v.change_basis));
    }
    rawWrap.appendChild(row);
  }
  meta.appendChild(_makeFoldDetails(`查看 ${votes.length} 份投票完整理由`, rawWrap));

  wrap.appendChild(meta);
  return wrap;
}

function renderMessageEl(m, context = {}) {
  const isUser = m.sender_id === 'user';
  const isMod = m.sender_id === '__moderator__';
  const isSys = m.sender_id === 'system';
  const isHistoricalFinal = m.kind === 'final_summary'
    && context.finalCount > 1
    && m.id !== context.currentFinalId;
  const fromCls = isUser ? 'from-user' : isMod ? 'from-moderator' : isSys ? 'from-system' : 'from-agent';
  const wrapper = el('div', {
    class: `msg ${fromCls} kind-${m.kind || 'message'} mode-${m.mode || 'chat'}${isHistoricalFinal ? ' historical-final' : ''}`,
    attrs: { 'data-message-id': m.id },
  });
  wrapper.appendChild(buildAvatarEl(m.sender_id, m.sender_name, isUser, isMod, isSys));

  const body = el('div', { class: 'body' });
  const meta = el('div', { class: 'meta' });
  meta.appendChild(el('span', { class: 'role-tag ' + (isMod ? 'moderator' : isSys ? 'system' : '') }, m.sender_name || ''));
  meta.appendChild(el('span', {}, fmtTime(m.timestamp)));
  // kind 标签
  const kindLabels = {
    final_summary: ['✓ 最终汇总', 'var(--user)'],
    vote_request:  ['🗳 投票', 'var(--accent)'],
    position_snapshot: ['📋 立场快照', 'var(--moderator)'],
    initial_position:  ['🤐 初始立场', 'var(--text-muted)'],
    proposal:          ['💡 方案', 'var(--text-muted)'],
    proposal_panel:    ['💡 方案汇总', 'var(--moderator)'],
    consolidated_panel:['🧩 合并共识方案', 'var(--moderator)'],
    review:            ['📋 合并审查', 'var(--text-muted)'],
    merge_review_panel:['📋 审查汇总', 'var(--moderator)'],
    analysis:          ['🔬 分析', 'var(--text-muted)'],
    analysis_panel:    ['🔬 交叉分析汇总', 'var(--moderator)'],
    debate_utterance:  ['💬 发言', 'var(--accent)'],
    // 注:debate_utterance 中 extra.is_stance_announcement=true 的是讨论收尾的"立场表态",
    // 由 chat header 区域自适应显示(meta.label 在 renderMessageEl 里特殊处理)。
    vote_ballot:       ['🗳 投票', 'var(--text-muted)'],
    vote_panel:        ['🗳 投票汇总', 'var(--moderator)'],
  };
  let lab = kindLabels[m.kind];
  // debate_utterance 里收尾的"立场表态"特殊 label
  if (m.kind === 'debate_utterance' && m.extra && m.extra.is_stance_announcement) {
    lab = ['🎙 立场表态', 'var(--moderator)'];
  }
  if (lab) meta.appendChild(el('span', { style: `color: ${lab[1]}` }, lab[0]));
  if (m.kind === 'final_summary') {
    const round = m.extra && m.extra.vote_round ? `第 ${m.extra.vote_round} 轮` : '';
    meta.appendChild(el('span', {
      class: isHistoricalFinal ? 'final-state-badge old' : 'final-state-badge current',
    }, isHistoricalFinal ? `${round ? round + ' · ' : ''}历史结论` : `${round ? round + ' · ' : ''}当前结论`));
  }
  body.appendChild(meta);

  const bubble = el('div', { class: 'bubble' });
  if (isHistoricalFinal) {
    bubble.appendChild(el('div', { class: 'historical-final-note' },
      '这是一轮已被后续推翻/重跑取代的历史结论，仅供回溯。当前有效结论见本会话最后一条最终汇总。'));
  }
  // 结构化气泡：根据 kind 选不同的渲染
  if (m.kind === 'position_snapshot' && m.extra && Array.isArray(m.extra.positions)) {
    bubble.appendChild(renderPositionSnapshotBody(m.extra.positions));
  } else if (m.kind === 'initial_position' && m.extra) {
    bubble.appendChild(renderInitialPositionBody(m.extra));
  } else if (m.kind === 'proposal' && m.extra) {
    bubble.appendChild(renderProposalBody(m.extra));
  } else if (m.kind === 'proposal_panel' && m.extra && Array.isArray(m.extra.proposals)) {
    bubble.appendChild(renderProposalPanelBody(m.extra.proposals));
  } else if (m.kind === 'consolidated_panel' && m.extra && Array.isArray(m.extra.consolidated)) {
    bubble.appendChild(renderConsolidatedPanelBody(m.extra));
  } else if (m.kind === 'review' && m.extra) {
    bubble.appendChild(renderReviewBody(m.extra));
  } else if (m.kind === 'merge_review_panel' && m.extra && Array.isArray(m.extra.reviews)) {
    bubble.appendChild(renderMergeReviewPanelBody(m.extra.reviews, m.extra.objection_count || 0));
  } else if (m.kind === 'analysis' && m.extra) {
    bubble.appendChild(renderAnalysisBody(m.extra));
  } else if (m.kind === 'analysis_panel' && m.extra && Array.isArray(m.extra.analyses)) {
    bubble.appendChild(renderAnalysisPanelBody(m.extra.analyses, m.extra.consolidated || []));
  } else if (m.kind === 'vote_ballot' && m.extra) {
    bubble.appendChild(renderVoteBallotBody(m.extra));
  } else if (m.kind === 'vote_panel' && m.extra && Array.isArray(m.extra.votes)) {
    bubble.appendChild(renderVotePanelBody(m.extra.votes, m.extra.tally || {}, m.extra.consolidated || []));
  } else {
    // 系统通知:前缀 emoji 换 SVG icon (Bug[21] 二轮)
    if (isSys) {
      const [iconName, rest] = extractLeadingSystemEmoji(m.text || '');
      if (iconName) {
        const ic = icon(iconName, 14);
        ic.classList.add('system-notice-icon');
        bubble.appendChild(ic);
        const content = el('span', {});
        content.innerHTML = renderMessageText(rest, m.mentioned || []);
        bubble.appendChild(content);
      } else {
        const content = el('span', {});
        content.innerHTML = renderMessageText(m.text || '', m.mentioned || []);
        bubble.appendChild(content);
      }
    } else {
      const content = el('span', {});
      content.innerHTML = renderMessageText(m.text || '', m.mentioned || []);
      bubble.appendChild(content);
    }
  }

  // attachments
  if (m.attachments && m.attachments.length) {
    const atts = el('div', { class: 'attachments' });
    for (const a of m.attachments) {
      if (a.type && a.type.startsWith('image')) {
        const img = el('img', {});
        img.src = a.data_url || a.data_b64;
        atts.appendChild(img);
      } else {
        atts.appendChild(el('span', { class: 'file-chip' }, `📄 ${a.name || 'file'}`));
      }
    }
    bubble.appendChild(atts);
  }

  // v2.1.0: hover 时右上角"复制"按钮 — 系统消息(无内容价值)不加
  if (!isSys) {
    bubble.appendChild(buildCopyBtn(m, bubble));
  }

  body.appendChild(bubble);
  wrapper.appendChild(body);

  return wrapper;
}

function buildCopyBtn(m, bubble) {
  const btn = document.createElement('button');
  btn.className = 'msg-copy-btn';
  btn.type = 'button';
  btn.title = '复制内容';
  btn.setAttribute('aria-label', '复制消息内容');
  btn.appendChild(icon('copy', 13));
  btn.addEventListener('click', async (e) => {
    e.stopPropagation();
    // 优先 m.text;结构化气泡 m.text 多为空,fallback 取 bubble 内文(去掉按钮自身)
    let txt = (m.text || '').trim();
    if (!txt) {
      const clone = bubble.cloneNode(true);
      clone.querySelectorAll('.msg-copy-btn').forEach(n => n.remove());
      txt = (clone.innerText || '').trim();
    }
    if (!txt) return;
    try {
      await navigator.clipboard.writeText(txt);
      btn.classList.add('copied');
      btn.innerHTML = '';
      btn.appendChild(icon('check', 13));
      setTimeout(() => {
        btn.classList.remove('copied');
        btn.innerHTML = '';
        btn.appendChild(icon('copy', 13));
      }, 1200);
    } catch (err) {
      console.error('clipboard write failed', err);
    }
  });
  return btn;
}

function renderMessageText(text, mentioned) {
  let html = escapeHtml(text);
  // 高亮 @xxx（粗略匹配）
  html = html.replace(/@([\p{L}\p{N}_-]+)/gu, '<span class="mention">@$1</span>');
  // 高亮 [支持 C#]  自由讨论阶段每条结尾的 cid chip
  html = html.replace(/\[支持\s*(C\d+)\s*\]/g, '<span class="debate-cid-chip">$1</span>');
  return html;
}

function isScrolledNearBottom() {
  const box = $('#messages');
  if (!box) return true;
  return (box.scrollHeight - box.scrollTop - box.clientHeight) <= SCROLL_STICKY_THRESHOLD_PX;
}

function scrollToBottom(force = false) {
  const box = $('#messages');
  if (!box) return;
  // 用户主动上滑时不抢焦点,除非显式 force=true(用户点"⬇ N 条新消息"按钮)
  if (!force && state.userScrolledUp) {
    state.newMessageCount += 1;
    updateNewMsgIndicator();
    return;
  }
  setTimeout(() => { box.scrollTop = box.scrollHeight; }, 30);
}

function attachMessagesScrollListener() {
  const box = $('#messages');
  if (!box || box.dataset.scrollBound === '1') return;
  box.dataset.scrollBound = '1';
  box.addEventListener('scroll', () => {
    if (isScrolledNearBottom()) {
      state.userScrolledUp = false;
      state.newMessageCount = 0;
      updateNewMsgIndicator();
    } else {
      state.userScrolledUp = true;
    }
  }, { passive: true });
}

function updateNewMsgIndicator() {
  let btn = $('#new-msg-indicator');
  if (!btn) {
    btn = el('button', {
      id: 'new-msg-indicator',
      class: 'new-msg-indicator hidden',
      onclick: () => {
        state.userScrolledUp = false;
        state.newMessageCount = 0;
        scrollToBottom(true);
        updateNewMsgIndicator();
      },
    }, '');
    document.body.appendChild(btn);
    positionNewMsgIndicator();
    window.addEventListener('resize', positionNewMsgIndicator);
  }
  if (state.userScrolledUp && state.newMessageCount > 0) {
    btn.textContent = `⬇ ${state.newMessageCount} 条新消息`;
    btn.classList.remove('hidden');
    positionNewMsgIndicator();
  } else {
    btn.classList.add('hidden');
  }
}

function positionNewMsgIndicator() {
  const btn = $('#new-msg-indicator');
  const box = $('#messages');
  if (!btn || !box) return;
  const rect = box.getBoundingClientRect();
  btn.style.top = `${rect.bottom - 56}px`;  // 距底 56px
  btn.style.left = `${rect.left + rect.width / 2 - 60}px`;  // 居中(按钮宽 ~120px)
}

// ================ Open chat ================

async function openChat(chatId) {
  state.activeChatId = chatId;
  state.activeChat = state.chats.find(c => c.id === chatId);
  if (!state.activeChat) {
    state.activeChat = await api.get(`/api/chats/${chatId}`);
  }
  // 拉取完整 chat（含 final_summary + is_running）
  state.activeChat = await api.get(`/api/chats/${chatId}`);
  const r = await api.get(`/api/chats/${chatId}/messages`);
  state.messages = r.messages || [];
  renderChatList();
  renderChatHeader();
  renderMessages();
  $('#composer').classList.remove('hidden');
  renderAwaitingDecision();
  // 初始化发送/停止按钮状态
  setRunningState(!!state.activeChat.is_running);
}

function getAwaitingDecisionState() {
  const msgs = state.messages || [];
  const lastMsg = msgs[msgs.length - 1];
  const hasFinal = !!state.activeChat?.final_summary;
  const awaitingContinue = !hasFinal && lastMsg
    && lastMsg.kind === 'message' && lastMsg.role === 'moderator'
    && /未收口/.test(lastMsg.text || '');
  return { awaitingContinue, lastMsg };
}

function renderAwaitingDecision() {
  const host = $('#awaiting-decision');
  if (!host) return;
  host.innerHTML = '';
  const { awaitingContinue } = getAwaitingDecisionState();
  host.classList.toggle('hidden', !awaitingContinue);
  if (!awaitingContinue) return;

  const copy = el('div', { class: 'awaiting-copy' });
  copy.appendChild(el('strong', {}, '讨论暂停，等待你的选择'));
  copy.appendChild(el('span', {}, '专家已经聊到上限。继续一轮，或直接进入最终表态与投票。'));
  host.appendChild(copy);

  const actions = el('div', { class: 'awaiting-actions' });
  actions.appendChild(el('button', {
    class: 'btn-secondary',
    onclick: async () => {
      const input = $('#input');
      if (input) input.value = '继续';
      await sendUserMessage();
    },
  }, '继续讨论'));
  actions.appendChild(el('button', { class: 'btn-primary', onclick: requestVote }, '进入投票'));
  host.appendChild(actions);
}

// 切换发送 ↔ 停止 按钮（VSCode 风格）
// 规则：输入框有内容 → 永远是"发送"；为空 + running → "停止"；为空 + 空闲 → "发送"（禁用观感）
function setRunningState(running) {
  state.isRunning = !!running;
  refreshSendButton();
}

function refreshSendButton() {
  const btn = $('#btn-send');
  if (!btn) return;
  const ta = $('#input');
  const hasContent = (ta && ta.value.trim().length > 0)
                     || (state.pendingAttachments && state.pendingAttachments.length > 0);
  if (!hasContent && state.isRunning) {
    btn.textContent = '停止';
    btn.classList.add('btn-stop');
    btn.classList.remove('btn-primary');
    btn.title = '停止讨论（也可按 ESC）';
  } else {
    btn.textContent = '发送';
    btn.classList.remove('btn-stop');
    btn.classList.add('btn-primary');
    btn.title = hasContent
      ? '发送（回车）— 会自动打断当前讨论'
      : '请输入内容（回车发送）';
  }
}

function decideEnterAction() {
  const ta = $('#input');
  const hasContent = (ta && ta.value.trim().length > 0)
                     || (state.pendingAttachments && state.pendingAttachments.length > 0);
  if (hasContent) return 'send';
  if (state.isRunning) return 'stop';
  return 'noop';
}

// ================ Send message ================

async function sendUserMessage() {
  const ta = $('#input');
  const text = ta.value.trim();
  if (!text && state.pendingAttachments.length === 0) return;
  if (!state.activeChatId) return;
  const attachments = state.pendingAttachments.slice();
  ta.value = '';
  state.pendingAttachments = [];
  renderAttachPreview();  // 内部会调 refreshSendButton
  refreshSendButton();    // 兜底：清空后立即刷新按钮文案
  await api.post(`/api/chats/${state.activeChatId}/messages`, { text, attachments });
}

// ================ Attachments ================

function addAttachmentFromFile(file) {
  return new Promise((resolve) => {
    const reader = new FileReader();
    reader.onload = () => {
      const url = reader.result; // data:...;base64,...
      state.pendingAttachments.push({
        type: file.type || 'application/octet-stream',
        name: file.name,
        data_url: url,
      });
      renderAttachPreview();
      resolve();
    };
    reader.readAsDataURL(file);
  });
}

function renderAttachPreview() {
  const box = $('#attach-preview');
  box.innerHTML = '';
  state.pendingAttachments.forEach((a, idx) => {
    const item = el('div', { class: 'item' });
    if (a.type && a.type.startsWith('image')) {
      const img = el('img', {});
      img.src = a.data_url;
      item.appendChild(img);
    } else {
      item.appendChild(el('span', {}, `📄 ${a.name}`));
    }
    item.appendChild(el('span', {
      class: 'remove', title: '移除',
      onclick: () => { state.pendingAttachments.splice(idx, 1); renderAttachPreview(); }
    }, '✕'));
    box.appendChild(item);
  });
  refreshSendButton();
}

// ================ Modals ================

function openNewChatModal() {
  $('#new-chat-name').value = '';
  $('#new-chat-topic').value = '';
  // v2.1.0 自动建群: 重置 auto tab 状态
  const autoTopicEl = $('#auto-topic');
  const autoNameEl = $('#auto-name');
  const autoResultEl = $('#auto-result');
  if (autoTopicEl) autoTopicEl.value = '';
  if (autoNameEl) autoNameEl.value = '';
  if (autoResultEl) { autoResultEl.style.display = 'none'; autoResultEl.innerHTML = ''; }
  // v2.2.0: 重置 inline 调整区
  const teamArea = $('#auto-team');
  if (teamArea) teamArea.style.display = 'none';
  window.__autoTeamRefresh = null;
  // v2.1.1: 默认智能组建 tab(原 manual)
  switchNewChatTab('auto');

  const avail = $('#available-agents');
  const sel = $('#selected-agents');
  avail.innerHTML = '';
  sel.innerHTML = '';
  $('#selected-count').textContent = '(0)';

  // 每个被选中的 agent 各自的 model 选择:'auto' / '' / 真实 model_id
  // Map<agent_id, model_id_string>
  const memberModels = new Map();
  // v2.2.0: 智能模式下"待 catalog 实例化"的 role 列表 — 用户点"创建群聊"时统一弹确认并真创建
  // Map<role_id, {role_id, name, vibe, category}>
  const pendingRoles = new Map();
  // v2.1.0: 多/单模型选项移除,默认永远多模型分流(后端 round-robin)。
  // agent 级模型仍可在 chat header 点 chip 单独调整。
  const isAutoDefault = true;

  // v2.1.0 自动建群: tab 切换 + 自动组队
  $('#tab-manual').onclick = () => switchNewChatTab('manual');
  $('#tab-auto').onclick = () => switchNewChatTab('auto');
  // v2.1.0 自由讨论: kind 切换显示 protocol/freestyle 子选项
  document.querySelectorAll('input[name="discussion-kind"]').forEach(r => {
    r.onchange = () => {
      const kind = document.querySelector('input[name="discussion-kind"]:checked')?.value || 'protocol';
      const protoEl = $('#protocol-options');
      const freeEl = $('#freestyle-options');
      if (protoEl) protoEl.style.display = (kind === 'protocol') ? '' : 'none';
      if (freeEl) freeEl.style.display = (kind === 'freestyle') ? '' : 'none';
    };
  });
  // 默认协议
  const protocolRadio = document.querySelector('input[name="discussion-kind"][value="protocol"]');
  if (protocolRadio) protocolRadio.checked = true;
  $('#protocol-options').style.display = '';
  $('#freestyle-options').style.display = 'none';
  // v2.2.0: 自定义 tab "+ 浏览 catalog 模板"
  const browseBtn = $('#btn-browse-catalog');
  if (browseBtn) {
    browseBtn.onclick = () => showCatalogBrowserModal(memberModels, isAutoDefault);
  }
  $('#btn-auto-compose').onclick = async () => {
    const topic = $('#auto-topic').value.trim();
    if (!topic) {
      alert('请先填写议题');
      return;
    }
    const composeBtn = $('#btn-auto-compose');
    composeBtn.disabled = true;
    composeBtn.textContent = '正在分析议题...';
    try {
      const resp = await api.post('/api/auto_compose_team', { topic });
      if (!resp.ok || !resp.recommended_agents) {
        autoResultEl.innerHTML = `<div class="hint warn">自动组队失败: ${resp.reason || '未知原因'}</div>`;
        autoResultEl.style.display = 'block';
        return;
      }
      // v2.2.0: 推荐成功后,memberModels = LLM 推荐的已实例化 agent,pendingRoles = catalog 补缺
      // 直接展开调整区,用户可继续增删
      memberModels.clear();
      pendingRoles.clear();
      for (const a of (resp.recommended_agents || [])) {
        memberModels.set(a.id, isAutoDefault ? 'auto' : '');
      }
      for (const r of (resp.recommended_roles || [])) {
        pendingRoles.set(r.role_id, r);
      }
      renderAutoComposeResult(resp);
      renderAutoTeam(resp, memberModels, pendingRoles, isAutoDefault);
    } catch (e) {
      autoResultEl.innerHTML = `<div class="hint warn">自动组队失败: ${e.message}</div>`;
      autoResultEl.style.display = 'block';
    } finally {
      composeBtn.disabled = false;
      composeBtn.textContent = '系统帮我组队 ✨';
    }
  };
  // v1.6.1 讨论模式三选一:每次打开默认快速模式
  const modeQuickRadio = document.querySelector('input[name="discussion-mode"][value="quick"]');
  if (modeQuickRadio) modeQuickRadio.checked = true;

  function refresh() {
    avail.innerHTML = '';
    sel.innerHTML = '';
    const isAuto = isAutoDefault;
    for (const a of state.agents) {
      const isSelected = memberModels.has(a.id);
      const onClick = () => {
        if (isSelected) memberModels.delete(a.id);
        else memberModels.set(a.id, isAuto ? 'auto' : '');
        refresh();
      };

      if (isSelected) {
        // 已选 — 一行 = 名字 + vibe + model 下拉
        const left = el('div', { class: 'sel-agent-info' },
          el('div', { class: 'name' }, a.name),
          el('div', { class: 'vibe' }, a.vibe || a.identity_excerpt || ''),
        );
        let sel_;
        if (!isAuto) {
          // 关闭多模型分配:所有专家共用 audioclaw 默认模型 → 下拉锁死、显示默认
          const defaultId = state.defaultModeratorModel || '';
          const defaultModel = state.models.find(m => m.id === defaultId);
          const labelText = defaultModel
            ? `${defaultModel.badge} · ${defaultModel.name}（默认）`
            : '跟随 audioclaw 全局';
          sel_ = el('select', { class: 'model-select', attrs: { disabled: 'disabled' } });
          sel_.appendChild(el('option', { value: '' }, labelText));
          sel_.title = '关闭多模型分配时,所有专家共用 audioclaw 默认模型,不可单独修改';
        } else {
          sel_ = renderModelSelect({
            value: memberModels.get(a.id),
            includeAuto: isAuto,
            includeInherit: true,
            onchange: (e) => { memberModels.set(a.id, e.target.value); },
          });
        }
        // 阻止下拉框点击冒泡到外层 (避免点 select 时取消选中)
        sel_.addEventListener('click', (e) => e.stopPropagation());
        // li 整行可点 → 退选,委托给 onClick;点到模型下拉时不触发
        const item = el('li', {
          class: 'sel-agent-row',
          style: 'cursor: pointer',
          onclick: (e) => {
            if (e.target.closest('.sel-agent-model')) return;
            onClick();
          },
        },
          left,
          el('div', { class: 'sel-agent-model' }, sel_),
        );
        sel.appendChild(item);
      } else {
        const item = el('li', { onclick: onClick },
          el('div', { class: 'name' }, a.name),
          el('div', { class: 'vibe' }, a.vibe || a.identity_excerpt || ''),
        );
        avail.appendChild(item);
      }
    }
    $('#selected-count').textContent = `(${memberModels.size})`;
  }
  refresh();
  // v2.1.0 自动建群: 暴露 refresh 给 auto tab 的"应用推荐"按钮
  window.__newChatRefresh = refresh;

  const btn = $('#btn-create-chat');
  btn.disabled = false;
  btn.textContent = '创建并开始';
  btn.onclick = async () => {
    if (btn.disabled) return;
    if (memberModels.size === 0) {
      alert('至少选 1 个 Agent');
      return;
    }
    const name = $('#new-chat-name').value.trim();
    const topic = $('#new-chat-topic').value.trim();

    // v2.1.0 P2: 议题-角色相关性预检 — 有议题时才检查,否则跳过
    if (topic && memberModels.size >= 2) {
      btn.disabled = true;
      btn.textContent = '检查 agent 相关性...';
      try {
        const resp = await api.post('/api/match_agents_to_topic', {
          topic,
          agent_ids: Array.from(memberModels.keys()),
        });
        const lowRel = (resp.matches || []).filter(m => m.score < 30);
        if (lowRel.length > 0) {
          const proceed = await showLowRelevanceModal(lowRel, memberModels);
          if (!proceed) {
            btn.disabled = false;
            btn.textContent = '创建并开始';
            return;
          }
        }
      } catch (e) {
        console.warn('相关性预检失败,跳过', e);
        // 预检失败不阻断创建
      }
    }

    btn.disabled = true;
    btn.textContent = '创建中...';
    const isAuto = isAutoDefault;
    // 把 'auto' 翻译成 后端可识别的 'auto'(后端会跑 round-robin)
    // 空字符串 = 跟随 audioclaw 全局,不设 override
    const member_models = {};
    for (const [aid, mid] of memberModels.entries()) {
      member_models[aid] = mid;  // 'auto' / '' / 真实 model_id
    }
    const modeRadio = document.querySelector('input[name="discussion-mode"]:checked');
    const discussionMode = modeRadio ? modeRadio.value : 'quick';
    // v2.1.0 自由讨论字段
    const kindRadio = document.querySelector('input[name="discussion-kind"]:checked');
    const discussionKind = kindRadio ? kindRadio.value : 'protocol';
    const presetStyle = $('#freestyle-style')?.value || '';
    const customStyle = $('#freestyle-style-custom')?.value?.trim() || '';
    // 自定义文本 + 预设拼一起;只有预设就只发预设
    const freestyleStyle = customStyle
      ? (presetStyle ? `${presetStyle} + ${customStyle}` : customStyle)
      : presetStyle;
    const freestyleFallback = $('#freestyle-fallback')?.value || 'quick';
    try {
      const created = await api.post('/api/chats', {
        name,
        member_ids: Array.from(memberModels.keys()),
        initial_topic: topic,
        member_models,
        auto_assign_models: isAuto,
        discussion_mode: discussionMode,
        discussion_kind: discussionKind,
        freestyle_style: freestyleStyle,
        freestyle_fallback_mode: freestyleFallback,
      });
      closeAllModals();
      await loadChats();
      await openChat(created.id);
    } catch (e) {
      alert('创建失败:' + e.message);
    } finally {
      btn.disabled = false;
      btn.textContent = '创建并开始';
    }
  };

// v2.1.0 P2: 低相关性 agent 警告 modal — 返回 Promise<bool> (true=继续, false=取消)
async function showLowRelevanceModal(lowRel, memberModels) {
  return new Promise((resolve) => {
    const overlay = el('div', { class: 'modal-overlay' });
    const card = el('div', { class: 'modal-card', style: 'max-width: 480px' });
    const head = el('header', { class: 'modal-header' });
    head.appendChild(el('div', { class: 'title' }, '以下 agent 跟议题相关性较低'));
    card.appendChild(head);
    const body = el('div', { class: 'modal-body' });
    body.appendChild(el('p', { style: 'margin-bottom: 12px; color: var(--text-muted); font-size: 13px' },
      `这些 agent 加入可能跑题,影响讨论质量。建议移除或者保留(用户决定)。`));
    const ul = el('ul', { style: 'margin: 8px 0; padding-left: 20px' });
    for (const m of lowRel) {
      ul.appendChild(el('li', { style: 'margin: 6px 0' },
        `${m.name} (${m.score}/100) — ${m.reason || '相关性低'}`));
    }
    body.appendChild(ul);
    card.appendChild(body);
    const foot = el('div', { class: 'modal-foot', style: 'display:flex;gap:8px;justify-content:flex-end;padding:12px 16px' });
    foot.appendChild(el('button', {
      class: 'btn-secondary',
      onclick: () => { document.body.removeChild(overlay); resolve(false); },
    }, '取消(我再调整)'));
    foot.appendChild(el('button', {
      class: 'btn-secondary',
      onclick: () => {
        for (const m of lowRel) memberModels.delete(m.agent_id);
        document.body.removeChild(overlay); resolve(true);
      },
    }, '移除这些'));
    foot.appendChild(el('button', {
      class: 'btn-primary',
      onclick: () => { document.body.removeChild(overlay); resolve(true); },
    }, '全部保留'));
    card.appendChild(foot);
    overlay.appendChild(card);
    document.body.appendChild(overlay);
  });
}
  $('#modal-new-chat').classList.remove('hidden');
}

function openInviteModal() {
  if (!state.activeChat) return;
  const pool = $('#invite-pool');
  pool.innerHTML = '';
  const existing = new Set(state.activeChat.members.map(m => m.agent_id));
  // 每个候选 agent 一行:名字 + vibe + 模型下拉 + "邀请"按钮
  for (const a of state.agents) {
    if (existing.has(a.id)) continue;

    const sel_ = renderModelSelect({
      value: '',  // 默认跟随 audioclaw 全局
      includeAuto: false,  // 已存在群聊,不再走自动分配
      includeInherit: true,
    });
    sel_.addEventListener('click', (e) => e.stopPropagation());

    const inviteBtn = el('button', {
      class: 'btn-secondary invite-confirm-btn',
      onclick: async (e) => {
        e.stopPropagation();
        inviteBtn.disabled = true;
        inviteBtn.textContent = '加入中...';
        try {
          await api.post(`/api/chats/${state.activeChatId}/invite`, {
            agent_id: a.id,
            model_id: sel_.value || undefined,
          });
          closeAllModals();
          // v2.1.0: 局部刷新而非 openChat — openChat 会 renderMessages() 清掉
          // 正在 streaming 的消息和 state.streamingMessages map, 导致后续 SSE chunk 丢失
          state.activeChat = await api.get(`/api/chats/${state.activeChatId}`);
          renderChatHeader();
          await loadChats();
        } catch (err) {
          alert('邀请失败:' + err.message);
          inviteBtn.disabled = false;
          inviteBtn.textContent = '邀请';
        }
      },
    }, '邀请');

    pool.appendChild(el('li', {
      class: 'invite-row',
      style: 'cursor: pointer',
      onclick: (e) => {
        // v1.6.0: 点 li 任何空白处都委托给"邀请"按钮;
        // 点 模型下拉 / 按钮本身 时不重入(下拉是输入,按钮自带 handler)
        if (e.target.closest('.invite-model')) return;
        if (e.target === inviteBtn || e.target.closest('.invite-confirm-btn')) return;
        inviteBtn.click();
      },
    },
      el('div', { class: 'invite-info' },
        el('div', { class: 'name' }, a.name),
        el('div', { class: 'vibe' }, a.vibe || a.identity_excerpt || ''),
      ),
      el('div', { class: 'invite-model' }, sel_),
      inviteBtn,
    ));
  }
  if (pool.children.length === 0) {
    pool.appendChild(el('li', { class: 'muted' }, '没有可邀请的 agent（全部已在群里）'));
  }
  $('#modal-invite').classList.remove('hidden');
}

function closeAllModals() {
  $$('.modal').forEach(m => m.classList.add('hidden'));
}

// v2.2.0: 全局 loading toast — 用于异步操作期间(智能模式创建群聊等)
function showGlobalToast(msg) {
  hideGlobalToast();
  const toast = el('div', { class: 'global-toast', attrs: { id: '__global_toast' } });
  toast.appendChild(el('div', { class: 'spinner' }));
  toast.appendChild(el('span', { attrs: { id: '__global_toast_msg' } }, msg));
  document.body.appendChild(toast);
}
function updateGlobalToast(msg) {
  const msgEl = document.getElementById('__global_toast_msg');
  if (msgEl) msgEl.textContent = msg;
}
function hideGlobalToast() {
  const toast = document.getElementById('__global_toast');
  if (toast) toast.remove();
}

// ================ Chat actions ================

async function kickAgent(agentId) {
  if (!confirm('踢出该 agent？')) return;
  await api.post(`/api/chats/${state.activeChatId}/kick`, { agent_id: agentId });
  // v2.1.0: 局部刷新而非 openChat — 同 invite, 避免清掉 streaming
  state.activeChat = await api.get(`/api/chats/${state.activeChatId}`);
  renderChatHeader();
  await loadChats();
}

async function stopDiscussion() {
  // 三种停止方式同步触发同一个后端动作：暂停讨论 + 中断当前 stream
  if (!state.activeChatId) return;
  await api.post(`/api/chats/${state.activeChatId}/cancel_current`, {});
  await api.post(`/api/chats/${state.activeChatId}/pause`, {});
  setRunningState(false);
}

async function requestVote() {
  await api.post(`/api/chats/${state.activeChatId}/vote`, {});
}

async function forceClose() {
  if (!confirm('立即采纳当前讨论，让首席秘书出最终汇总？')) return;
  await api.post(`/api/chats/${state.activeChatId}/force_close`, {});
}

async function overturnVote() {
  if (!confirm('推翻当前投票结果，重新讨论？新方案方向必须不同。')) return;
  await api.post(`/api/chats/${state.activeChatId}/overturn`, {});
  await openChat(state.activeChatId);
}

async function archiveSummary() {
  const r = await api.post(`/api/chats/${state.activeChatId}/archive`, {});
  alert(`已归档到: ${r.path || '(未知)'}`);
}

// v2.1.0 自动建群: tab 切换
function switchNewChatTab(tab) {
  document.querySelectorAll('.modal-tab').forEach(t => t.classList.toggle('active', t.dataset.tab === tab));
  document.querySelectorAll('.tab-pane').forEach(p => {
    p.style.display = (p.id === 'tab-pane-' + tab) ? '' : 'none';
  });
  // 自动 tab 时隐藏 footer 的"创建并开始"按钮(因为推荐后会跳到 manual tab 再创建)
  const footer = document.querySelector('#modal-new-chat .modal-footer');
  if (footer) footer.style.display = (tab === 'auto') ? 'none' : '';
}

// v2.2.0: 渲染推荐结果摘要(只显示信息,操作按钮在 #auto-team 区域)
function renderAutoComposeResult(resp) {
  const autoResultEl = $('#auto-result');
  const typeLabels = {
    decision: '方向决策类', creative: '创意穷举类',
    task_execution: '任务执行类', research: '调研分析类', chitchat: '闲聊类',
  };
  const modeLabels = {
    quick: '⚡ 快速', discuss: '💬 研讨',
    roast: '🔥 互怼', freestyle: '🗨 自由讨论',
  };
  const cmpLabels = { small: '简单', medium: '中等', large: '复杂' };

  autoResultEl.innerHTML = '';
  const head = el('div', { style: 'background: var(--bg-elev); padding: 12px; border-radius: 8px; margin-bottom: 10px' });
  head.appendChild(el('div', { style: 'font-weight: 600; margin-bottom: 6px' }, '系统推荐'));
  head.appendChild(el('div', { class: 'hint muted', style: 'font-size: 12px; margin-bottom: 4px' },
    `议题类型: ${typeLabels[resp.topic_type] || resp.topic_type} · ` +
    `复杂度: ${cmpLabels[resp.complexity] || resp.complexity} · ` +
    `推荐模式: ${modeLabels[resp.recommended_mode] || resp.recommended_mode}`));
  if (resp.reasoning) {
    head.appendChild(el('div', { class: 'hint muted', style: 'font-size: 12px; font-style: italic' },
      '理由: ' + resp.reasoning));
  }
  autoResultEl.appendChild(head);
  autoResultEl.style.display = 'block';
}

// v2.2.0: 把 LLM 推荐的群聊类型/讨论强度 radio 选上(创建群聊时用)
function _applyComposeSettings(resp) {
  const modeRadio = document.querySelector(`input[name="discussion-mode"][value="${resp.recommended_mode}"]`);
  if (modeRadio) modeRadio.checked = true;
  const kindValue = (resp.recommended_mode === 'freestyle') ? 'freestyle' : 'protocol';
  const kindRadio = document.querySelector(`input[name="discussion-kind"][value="${kindValue}"]`);
  if (kindRadio) {
    kindRadio.checked = true;
    kindRadio.dispatchEvent(new Event('change', { bubbles: true }));
  }
}

// v2.2.0: 推荐成功后展开 #auto-team — chip 列表(已实例化 + 待创建) + 4 个按钮
function renderAutoTeam(resp, memberModels, pendingRoles, isAutoDefault) {
  const area = $('#auto-team');
  const chipsEl = $('#auto-team-chips');
  const countEl = $('#auto-team-count');

  const renderChips = () => {
    chipsEl.innerHTML = '';
    const total = memberModels.size + pendingRoles.size;
    if (total === 0) {
      chipsEl.appendChild(el('div', { class: 'hint muted', style: 'font-size: 12px' }, '还没有 agent,请用下方按钮添加'));
    }
    // 已实例化的 chip
    for (const aid of memberModels.keys()) {
      const a = (state.agents || []).find(x => x.id === aid);
      if (!a) continue;
      const chip = el('div', {
        style: 'display:inline-flex; align-items:center; gap:6px; padding: 4px 10px; background: var(--bg); border: 1px solid var(--border); border-radius: 14px; font-size: 13px',
      });
      chip.appendChild(el('span', {}, a.name));
      chip.appendChild(el('button', {
        type: 'button',
        style: 'border:none; background:transparent; cursor:pointer; font-size: 16px; color: var(--text-muted); padding: 0; line-height: 1',
        onclick: () => { memberModels.delete(aid); renderChips(); },
      }, '×'));
      chipsEl.appendChild(chip);
    }
    // 待创建的 catalog role chip(虚线边框 + 待创建标签)
    for (const [rid, r] of pendingRoles.entries()) {
      const chip = el('div', {
        style: 'display:inline-flex; align-items:center; gap:6px; padding: 4px 10px; background: var(--bg); border: 1px dashed var(--accent, #5b8def); border-radius: 14px; font-size: 13px; color: var(--accent, #5b8def)',
        title: '待创建 — 点"创建群聊"时会从 catalog 实例化',
      });
      chip.appendChild(el('span', {}, r.name));
      chip.appendChild(el('span', { style: 'font-size: 10px; opacity: 0.7' }, '待创建'));
      chip.appendChild(el('button', {
        type: 'button',
        style: 'border:none; background:transparent; cursor:pointer; font-size: 16px; padding: 0; line-height: 1; color: var(--accent, #5b8def)',
        onclick: () => { pendingRoles.delete(rid); renderChips(); },
      }, '×'));
      chipsEl.appendChild(chip);
    }
    countEl.textContent = `(${total})`;
  };
  window.__autoTeamRefresh = renderChips;
  renderChips();

  $('#auto-team-add-existing').onclick = () => showSelectExistingModal(memberModels, isAutoDefault);
  $('#auto-team-add-catalog').onclick = () => showCatalogBrowserModal(memberModels, isAutoDefault, pendingRoles);
  $('#auto-team-cancel').onclick = () => {
    area.style.display = 'none';
    $('#auto-result').style.display = 'none';
    $('#auto-result').innerHTML = '';
    memberModels.clear();
    pendingRoles.clear();
    window.__autoTeamRefresh = null;
  };
  $('#auto-team-create').onclick = async () => {
    if (memberModels.size + pendingRoles.size === 0) {
      alert('至少选 1 个 Agent');
      return;
    }
    // 1) 若有 pendingRoles 弹确认
    if (pendingRoles.size > 0) {
      const names = Array.from(pendingRoles.values()).map(r => r.name).join('、');
      if (!confirm(`下面 ${pendingRoles.size} 位在 audioclaw 还未添加,系统将从内置 catalog 替您创建:\n\n${names}\n\n创建后会出现在 audioclaw 客户端,可随时删除。`)) {
        return;
      }
    }
    // 2) 立刻关闭 modal,主页面显示 loading toast — 然后异步执行 instantiate + create
    const hasPending = pendingRoles.size > 0;
    closeAllModals();
    showGlobalToast(hasPending ? '正在添加内置 agent…' : '正在创建群聊…');
    let instantiateFailed = [];   // 暂存部分失败,toast 关闭后再 alert,避免被 toast 遮住
    try {
      // 2a) 实例化 catalog pending
      if (hasPending) {
        const r = await api.post('/api/instantiate_agents', {
          role_ids: Array.from(pendingRoles.keys()),
        });
        if (!r.ok) {
          throw new Error(r.message || r.reason || 'instantiate 失败');
        }
        if ((r.failed || []).length > 0) {
          instantiateFailed = r.failed;
        }
        await loadAgents();
        for (const c of (r.created || [])) {
          memberModels.set(c.agent_id, isAutoDefault ? 'auto' : '');
        }
        // 后端拒绝了的同名 role → 把已有同名 agent 加进群(用户期望的"加入这个角色"仍实现)
        for (const s of (r.skipped_duplicates || [])) {
          const existing = (state.agents || []).find(a => a.name === s.name);
          if (existing && !memberModels.has(existing.id)) {
            memberModels.set(existing.id, isAutoDefault ? 'auto' : '');
          }
        }
        pendingRoles.clear();
        updateGlobalToast('正在创建群聊…');
      }
      // 2b) 创建 chat — 智能模式跳过相关性预检(LLM 已经推荐过)
      const recMode = resp.recommended_mode || 'quick';
      const isFreestyle = recMode === 'freestyle';
      const member_models = {};
      for (const [aid, mid] of memberModels.entries()) member_models[aid] = mid;
      const created = await api.post('/api/chats', {
        name: ($('#auto-name').value || '').trim() || resp.recommended_name || '',
        member_ids: Array.from(memberModels.keys()),
        initial_topic: $('#auto-topic').value.trim(),
        member_models,
        auto_assign_models: isAutoDefault,
        discussion_mode: isFreestyle ? 'quick' : recMode,
        discussion_kind: isFreestyle ? 'freestyle' : 'protocol',
        freestyle_style: '',
        freestyle_fallback_mode: 'quick',
      });
      await loadChats();
      await openChat(created.id);
    } catch (e) {
      alert('创建失败: ' + (e.message || e));
      return;
    } finally {
      hideGlobalToast();
    }
    // toast 已关 → 现在 alert 部分失败提示(否则会被 toast 遮住)
    if (instantiateFailed.length > 0) {
      alert(`群已创建,但下面 ${instantiateFailed.length} 位 agent 创建失败,未加入群:\n\n` +
        instantiateFailed.map(f => `· ${f.name}: ${f.error}`).join('\n') +
        '\n\n可在群内点"邀请"手动重试或从其他模板创建。');
    }
  };

  area.style.display = '';
}

// v2.2.0: 从已实例化池里选 agent 加入(智能模式调整区用)
// Rule 3a: 显示全部已实例化 agent;已加进群的 disable + "✓ 已加入"标识
// 同名 agent (audioclaw 池里可能有历史遗留的同名实例) 在 UI 层按 name dedup,只显一份
async function showSelectExistingModal(memberModels, isAutoDefault) {
  const rawAgents = state.agents || [];
  if (rawAgents.length === 0) {
    alert('暂无已实例化 agent。可以从 catalog 添加新 agent。');
    return;
  }
  // 按 name 去重:同名 agent 优先取"已在群里"的那个 id;否则取第一个
  const selectedAgentNames = new Set();
  for (const aid of memberModels.keys()) {
    const a = rawAgents.find(x => x.id === aid);
    if (a && a.name) selectedAgentNames.add(a.name);
  }
  const seen = new Set();
  const allAgents = [];
  for (const a of rawAgents) {
    if (!a.name || seen.has(a.name)) continue;
    seen.add(a.name);
    const sameName = rawAgents.filter(x => x.name === a.name);
    const inGroup = sameName.find(x => memberModels.has(x.id));
    allAgents.push(inGroup || sameName[0]);
  }
  const dupCount = rawAgents.length - allAgents.length;
  const overlay = el('div', { class: 'modal-overlay' });
  const card = el('div', {
    class: 'modal-card',
    style: 'max-width: 480px; width: 480px; max-height: 70vh; display:flex; flex-direction:column',
  });
  const head = el('header', { class: 'modal-header' });
  const remainingCount = allAgents.filter(a => !selectedAgentNames.has(a.name)).length;
  head.appendChild(el('div', { class: 'title' }, `选择要加入的 agent (${remainingCount}/${allAgents.length} 可选)`));
  head.appendChild(el('button', {
    class: 'icon-btn',
    type: 'button',
    onclick: () => document.body.removeChild(overlay),
  }, '✕'));
  card.appendChild(head);
  if (dupCount > 0) {
    const hint = el('div', {
      style: 'padding: 8px 16px; font-size: 12px; color: var(--text-muted); background: var(--bg-elev); border-bottom: 1px solid var(--border)',
    }, `提示:audioclaw 池里有 ${dupCount} 个同名重复 agent(历史遗留),已按名字合并展示。如需清理,请去 audioclaw 客户端手动删除。`);
    card.appendChild(hint);
  }
  const listEl = el('div', { style: 'flex:1; overflow-y:auto; padding: 4px 16px 12px' });
  for (const a of allAgents) {
    const isSelected = selectedAgentNames.has(a.name);
    const row = el('div', {
      style: 'display:flex; align-items:center; gap:12px; padding: 10px 0; border-bottom: 1px solid var(--border)' + (isSelected ? '; opacity: 0.6' : ''),
    });
    const info = el('div', { style: 'flex:1; min-width:0' });
    const nameRow = el('div', { style: 'display:flex; align-items:center; gap:6px; flex-wrap:wrap' });
    nameRow.appendChild(el('strong', {}, a.name));
    if (isSelected) {
      nameRow.appendChild(el('span', {
        style: 'font-size: 11px; color: var(--accent, #5b8def); background: var(--bg-elev); padding: 1px 6px; border-radius: 3px',
      }, '✓ 已加入'));
    }
    info.appendChild(nameRow);
    info.appendChild(el('div', {
      style: 'font-size: 12px; color: var(--text-muted); margin-top: 2px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap',
    }, a.vibe || a.identity_excerpt || '(无简介)'));
    row.appendChild(info);
    const addBtn = el('button', {
      class: 'btn-secondary',
      type: 'button',
      style: 'padding: 4px 10px; flex-shrink: 0' + (isSelected ? '; color: var(--accent, #5b8def)' : ''),
      attrs: isSelected ? { disabled: 'disabled' } : {},
      onclick: () => {
        if (selectedAgentNames.has(a.name)) return;  // 防御:同名已加的不再处理
        memberModels.set(a.id, isAutoDefault ? 'auto' : '');
        selectedAgentNames.add(a.name);
        if (typeof window.__autoTeamRefresh === 'function') window.__autoTeamRefresh();
        if (typeof window.__newChatRefresh === 'function') window.__newChatRefresh();
        addBtn.textContent = '✓ 已加入';
        addBtn.disabled = true;
        addBtn.style.color = 'var(--accent, #5b8def)';
        row.style.opacity = '0.6';
      },
    }, isSelected ? '✓ 已加入' : '+ 加入');
    row.appendChild(addBtn);
    listEl.appendChild(row);
  }
  card.appendChild(listEl);
  overlay.appendChild(card);
  document.body.appendChild(overlay);
}

// v2.2.0: catalog browser — 从 audioclaw 211 个内置模板选
//   pendingRoles 非 null → lazy 模式:加进 pendingRoles 不调 instantiate API(智能模式用)
//   pendingRoles == null → 旧行为:点添加立即调 API 真创建(自定义 tab 用)
async function showCatalogBrowserModal(memberModels, isAutoDefault, pendingRoles = null) {
  const lazy = !!pendingRoles;
  let resp;
  try {
    resp = await api.get('/api/role_catalog');
  } catch (e) {
    alert('拉取 catalog 失败: ' + e.message);
    return;
  }
  if (!resp.ok || !(resp.roles || []).length) {
    alert('audioclaw catalog 不可用(' + (resp.reason || 'unknown') + ')');
    return;
  }
  const allRoles = resp.roles;
  const categories = Array.from(new Set(allRoles.map(r => r.category).filter(Boolean))).sort();
  const existingNames = new Set((state.agents || []).map(a => a.name));
  const pendingRoleIds = lazy ? new Set([...pendingRoles.keys()]) : new Set();

  const overlay = el('div', { class: 'modal-overlay' });
  const card = el('div', {
    class: 'modal-card',
    style: 'max-width: 720px; width: 720px; max-height: 80vh; display:flex; flex-direction:column',
  });

  const head = el('header', { class: 'modal-header' });
  head.appendChild(el('div', { class: 'title' }, `浏览 audioclaw catalog (${allRoles.length} 个模板)`));
  head.appendChild(el('button', {
    class: 'icon-btn',
    type: 'button',
    onclick: () => document.body.removeChild(overlay),
  }, '✕'));
  card.appendChild(head);

  const filterBar = el('div', {
    style: 'padding: 12px 16px; display:flex; gap:8px; border-bottom: 1px solid var(--border)',
  });
  const searchInput = el('input', {
    type: 'text', placeholder: '搜索名字或简介...',
    style: 'flex:1; padding: 6px 10px; border: 1px solid var(--border); border-radius: 6px; background: var(--bg); color: var(--text)',
  });
  const categorySelect = el('select', {
    style: 'padding: 6px 10px; border: 1px solid var(--border); border-radius: 6px; background: var(--bg); color: var(--text)',
  });
  categorySelect.appendChild(el('option', { value: '' }, '全部分类'));
  for (const c of categories) {
    categorySelect.appendChild(el('option', { value: c }, c));
  }
  filterBar.appendChild(searchInput);
  filterBar.appendChild(categorySelect);
  card.appendChild(filterBar);

  const listEl = el('div', { style: 'flex:1; overflow-y:auto; padding: 4px 16px 12px' });
  card.appendChild(listEl);

  const renderList = () => {
    const kw = searchInput.value.trim().toLowerCase();
    const cat = categorySelect.value;
    listEl.innerHTML = '';
    let n = 0;
    let hiddenDupCount = 0;
    for (const r of allRoles) {
      if (cat && r.category !== cat) continue;
      if (kw && !((r.name || '').toLowerCase().includes(kw) || (r.vibe || '').toLowerCase().includes(kw))) continue;
      // Rule 1: audioclaw 池里已有同名 agent → 直接跳过不显示(避免重复创建污染 audioclaw)
      if (existingNames.has(r.name)) {
        hiddenDupCount++;
        continue;
      }
      const alreadyAddedInGroup = lazy && pendingRoleIds.has(r.role_id);
      const row = el('div', {
        style: 'display:flex; align-items:center; gap:12px; padding: 10px 0; border-bottom: 1px solid var(--border)' + (alreadyAddedInGroup ? '; opacity: 0.6' : ''),
      });
      const info = el('div', { style: 'flex:1; min-width:0' });
      const nameRow = el('div', { style: 'display:flex; align-items:center; gap:6px; flex-wrap:wrap' });
      nameRow.appendChild(el('strong', {}, r.name));
      if (r.role_id) {
        nameRow.appendChild(el('span', {
          style: 'font-size: 10px; color: var(--text-muted); font-family: ui-monospace, monospace; opacity: 0.7',
        }, r.role_id));
      }
      if (r.category) {
        nameRow.appendChild(el('span', {
          style: 'font-size: 11px; color: var(--text-muted); background: var(--bg-elev); padding: 1px 6px; border-radius: 3px',
        }, r.category));
      }
      // Rule 3b: lazy 模式下,当前群里已 pending 的 role → disable + "✓ 已加入"
      if (alreadyAddedInGroup) {
        nameRow.appendChild(el('span', {
          style: 'font-size: 11px; color: var(--accent, #5b8def); background: var(--bg-elev); padding: 1px 6px; border-radius: 3px',
        }, '✓ 已加入'));
      }
      info.appendChild(nameRow);
      info.appendChild(el('div', {
        style: 'font-size: 12px; color: var(--text-muted); margin-top: 2px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap',
      }, r.vibe || '(无简介)'));
      row.appendChild(info);

      const addBtn = el('button', {
        class: 'btn-secondary',
        type: 'button',
        style: 'padding: 4px 10px; flex-shrink: 0' + (alreadyAddedInGroup ? '; color: var(--accent, #5b8def)' : ''),
        attrs: alreadyAddedInGroup ? { disabled: 'disabled' } : {},
        onclick: async () => {
          // lazy 模式:加进 pendingRoles,不调 API
          if (lazy) {
            pendingRoles.set(r.role_id, { role_id: r.role_id, name: r.name, vibe: r.vibe, category: r.category });
            pendingRoleIds.add(r.role_id);
            if (typeof window.__autoTeamRefresh === 'function') window.__autoTeamRefresh();
            addBtn.textContent = '✓ 已加入';
            addBtn.disabled = true;
            addBtn.style.color = 'var(--accent, #5b8def)';
            row.style.opacity = '0.6';
            return;
          }
          // 非 lazy 模式(自定义 tab):立即调 API 真创建
          if (!confirm(`确认从 catalog 创建 "${r.name}" 并加入群?\n\n创建后会出现在 audioclaw 客户端,可随时删除。`)) return;
          addBtn.disabled = true;
          addBtn.textContent = '创建中...';
          try {
            const r2 = await api.post('/api/instantiate_agents', { role_ids: [r.role_id] });
            if (!r2.ok) {
              alert('创建失败: ' + (r2.message || r2.reason || '未知'));
              addBtn.disabled = false;
              addBtn.textContent = '+ 添加';
              return;
            }
            if ((r2.failed || []).length > 0) {
              alert('创建失败: ' + r2.failed.map(f => f.error).join('\n'));
              addBtn.disabled = false;
              addBtn.textContent = '+ 添加';
              return;
            }
            await loadAgents();
            for (const c of (r2.created || [])) {
              memberModels.set(c.agent_id, isAutoDefault ? 'auto' : '');
              existingNames.add(c.name);
            }
            if (typeof window.__newChatRefresh === 'function') window.__newChatRefresh();
            addBtn.textContent = '✓ 已加入';
            addBtn.style.color = 'var(--accent, #5b8def)';
          } catch (e) {
            alert('创建失败: ' + e.message);
            addBtn.disabled = false;
            addBtn.textContent = '+ 添加';
          }
        },
      }, alreadyAddedInGroup ? '✓ 已加入' : '+ 添加');
      row.appendChild(addBtn);
      listEl.appendChild(row);
      n++;
    }
    if (n === 0) {
      listEl.appendChild(el('div', {
        style: 'padding: 24px; text-align: center; color: var(--text-muted)',
      }, '没有匹配的 catalog 模板'));
    }
  };

  searchInput.oninput = renderList;
  categorySelect.onchange = renderList;
  renderList();

  overlay.appendChild(card);
  document.body.appendChild(overlay);
}

// v2.1.0: chat header 群名 inline 编辑
async function startEditChatName(chatId, currentName) {
  const newName = prompt('修改群名:', currentName || '');
  if (newName === null) return;  // 用户取消
  const trimmed = newName.trim();
  if (!trimmed || trimmed === currentName) return;
  try {
    await api.post(`/api/chats/${chatId}/rename`, { name: trimmed });
    // 立即更新前端状态
    if (state.activeChat && state.activeChat.id === chatId) {
      state.activeChat.name = trimmed;
    }
    for (const c of (state.chats || [])) {
      if (c.id === chatId) c.name = trimmed;
    }
    renderChatHeader();
    renderChatList();
  } catch (e) {
    alert('改名失败: ' + e.message);
  }
}

async function deleteChat() {
  if (!confirm('永久删除这场会话？包含所有历史记录，无法恢复。')) return;
  await api.post(`/api/chats/${state.activeChatId}/delete`, {});
  state.activeChatId = null;
  state.activeChat = null;
  state.messages = [];
  await loadChats();
  renderChatHeader();
  renderMessages();
  $('#composer').classList.add('hidden');
}

// ================ SSE ================

function startSse() {
  const src = new EventSource('/api/events');
  src.onmessage = (e) => {
    let event;
    try { event = JSON.parse(e.data); } catch { return; }
    handleEvent(event);
  };
  src.onerror = () => { /* 自动重连 */ };
}

function handleEvent(event) {
  if (event.chat_id && event.chat_id !== state.activeChatId) {
    // 不是当前活跃 chat，仅刷新左栏（更新顺序）
    loadChats();
    return;
  }
  const t = event.type;
  const p = event.payload || {};
  if (t === 'message_start') {
    appendStreamingMessage(p.message);
  } else if (t === 'message_chunk') {
    appendChunk(p.message_id, p.token);
  } else if (t === 'message_end') {
    finalizeStreamingMessage(p.message);
    // v2.1.0: 活跃 chat 收到新消息时,本地同步 updated_at 让左侧时间"刚刚"立即生效
    const active = state.chats.find(c => c.id === state.activeChatId);
    if (active) {
      active.updated_at = Date.now() / 1000;
      renderChatList();
    }
    // v2.1.0: 如果是 outline 关注的节点(consolidated/vote/final 等), 更新右侧大纲
    if (OUTLINE_KIND_META[p.message?.kind]) renderOutline();
    renderChatHeader();
    renderAwaitingDecision();
  } else if (t === 'system_notice') {
    // 已经被持久化了，message_end 会处理
  } else if (t === 'chat_state') {
    // 实时同步发送/停止按钮状态
    if (typeof p.running === 'boolean') {
      setRunningState(p.running);
    }
    if (p.state === 'awaiting_user_continue_or_vote') {
      renderChatHeader();
      renderAwaitingDecision();
    }
    // 投票后才会推 awaiting_user_after_vote，需要刷新整个 chat 拿 final_summary
    if (p.state === 'awaiting_user_after_vote') {
      openChat(state.activeChatId);
    }
  } else if (t === 'error') {
    console.warn('runtime error:', p);
    showToast(`⚠️ ${p.message || '运行时错误'}${p.hint || ''}`, 'error');
  }
}

function appendStreamingMessage(msg) {
  const box = $('#messages');
  const finalIds = (state.messages || []).filter(m => m.kind === 'final_summary').map(m => m.id);
  const elNode = renderMessageEl(msg, {
    currentFinalId: finalIds.length ? finalIds[finalIds.length - 1] : null,
    finalCount: finalIds.length,
  });
  // 为流式消息加一个 typing 光标
  const bubble = elNode.querySelector('.bubble');
  if (bubble) {
    bubble.appendChild(el('span', { class: 'typing-cursor' }));
  }
  box.appendChild(elNode);
  state.streamingMessages.set(msg.id, {
    msg,
    text: '',
    el: elNode,
    contentEl: bubble,
  });
  scrollToBottom();
}

function appendChunk(messageId, token) {
  const s = state.streamingMessages.get(messageId);
  if (!s) return;
  s.text += token;
  if (s.contentEl) {
    // 移除光标，更新文字，再加回光标
    const cursor = s.contentEl.querySelector('.typing-cursor');
    s.contentEl.innerHTML = renderMessageText(s.text, s.msg.mentioned || []);
    if (cursor) s.contentEl.appendChild(el('span', { class: 'typing-cursor' }));
  }
  scrollToBottom();
}

function finalizeStreamingMessage(msg) {
  // 如果已存在流式状态，直接更新；否则新插入（系统消息走这里）
  if (msg.id && state.streamingMessages.has(msg.id)) {
    const s = state.streamingMessages.get(msg.id);
    s.msg = msg;
    if (s.contentEl) {
      s.contentEl.innerHTML = renderMessageText(msg.text || s.text, msg.mentioned || []);
    }
    state.streamingMessages.delete(msg.id);
    state.messages.push(msg);
  } else {
    // 不是流式起头的消息，直接渲染
    state.messages.push(msg);
    const finalIds = (state.messages || []).filter(m => m.kind === 'final_summary').map(m => m.id);
    $('#messages').appendChild(renderMessageEl(msg, {
      currentFinalId: finalIds.length ? finalIds[finalIds.length - 1] : null,
      finalCount: finalIds.length,
    }));
  }
  // 如果是 final_summary，刷新 chat 头部以显示"推翻/归档"按钮
  if (msg.kind === 'final_summary') {
    setTimeout(() => openChat(state.activeChatId), 200);
  }
  scrollToBottom();
}

// ================ Bind events ================

function bindEvents() {
  $('#btn-new-chat').addEventListener('click', openNewChatModal);
  $('#btn-new-chat-2').addEventListener('click', openNewChatModal);
  $$('.close-modal').forEach(b => b.addEventListener('click', closeAllModals));
  // 发送按钮兼任停止键（VSCode 风格）：与回车键同一逻辑
  $('#btn-send').addEventListener('click', () => {
    const action = decideEnterAction();
    if (action === 'send') sendUserMessage();
    else if (action === 'stop') stopDiscussion();
  });
  // ESC 全局停止快捷键
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && state.isRunning && state.activeChatId) {
      // 如果 mention 下拉菜单开着，先让它处理
      if (mentionState.open) return;
      e.preventDefault();
      stopDiscussion();
    }
  });
  bindMentionAutocomplete();
  $('#input').addEventListener('paste', async (e) => {
    const items = e.clipboardData?.items || [];
    for (const it of items) {
      if (it.kind === 'file') {
        const f = it.getAsFile();
        if (f) await addAttachmentFromFile(f);
      }
    }
  });
  $('#file-input').addEventListener('change', async (e) => {
    const files = Array.from(e.target.files || []);
    for (const f of files) await addAttachmentFromFile(f);
    e.target.value = '';
  });
}

// ================ Mention autocomplete (@ 提示) ================

const mentionState = {
  open: false,
  triggerStart: -1,   // textarea 中 '@' 的位置
  query: '',
  candidates: [],
  selectedIndex: 0,
};

function getMentionCandidates() {
  if (!state.activeChat) return [];
  const list = [];
  const me = state.user?.nickname || '我';
  list.push({ id: '__user__', name: me, displayName: me, isUser: true });
  for (const m of state.activeChat.members) {
    list.push({ id: m.agent_id, name: m.name, displayName: m.name, isModerator: m.is_moderator });
  }
  return list;
}

function detectMentionTrigger(textarea) {
  const value = textarea.value;
  const pos = textarea.selectionStart;
  // 向左找最近的 '@'，遇到空白/换行/另一个 @ 就停
  for (let i = pos - 1; i >= 0; i--) {
    const c = value[i];
    if (c === '@') {
      // 任意位置都可触发；候选列表为空时 dropdown 自动隐藏
      // 邮箱场景（如 user@example.com）打字时会出现"匹配为空"的下拉，不影响发送
      return { triggerStart: i, query: value.slice(i + 1, pos) };
    }
    if (/\s/.test(c)) return null;  // 越过空白说明不是 @ 触发
  }
  return null;
}

function renderMentionDropdown() {
  const dd = $('#mention-dropdown');
  if (!mentionState.open) {
    dd.classList.add('hidden');
    return;
  }
  const list = mentionState.candidates;
  if (list.length === 0) {
    dd.innerHTML = '<div class="empty">没有匹配的成员</div>';
    dd.classList.remove('hidden');
    return;
  }
  dd.innerHTML = '';
  list.forEach((c, idx) => {
    const item = el('div', {
      class: 'item' + (idx === mentionState.selectedIndex ? ' active' : ''),
      onclick: () => insertMention(c),
    });
    const avatar = buildAvatarEl(c.id, c.displayName, c.isUser, c.isModerator, false);
    item.appendChild(avatar);
    // 高亮匹配
    const name = c.displayName;
    const q = mentionState.query.toLowerCase();
    let nameHtml = escapeHtml(name);
    if (q) {
      const re = new RegExp(`(${q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')})`, 'gi');
      nameHtml = escapeHtml(name).replace(re, '<span class="match">$1</span>');
    }
    item.appendChild(el('div', { class: 'name', html: nameHtml }));
    dd.appendChild(item);
  });
  dd.classList.remove('hidden');
}

function updateMentionDropdown() {
  const ta = $('#input');
  const t = detectMentionTrigger(ta);
  if (!t) {
    mentionState.open = false;
    renderMentionDropdown();
    return;
  }
  mentionState.triggerStart = t.triggerStart;
  mentionState.query = t.query;
  mentionState.open = true;
  // 过滤
  const all = getMentionCandidates();
  const q = t.query.toLowerCase();
  mentionState.candidates = q
    ? all.filter(c => c.displayName.toLowerCase().includes(q))
    : all;
  if (mentionState.selectedIndex >= mentionState.candidates.length) {
    mentionState.selectedIndex = 0;
  }
  renderMentionDropdown();
}

function insertMention(candidate) {
  const ta = $('#input');
  const value = ta.value;
  const before = value.slice(0, mentionState.triggerStart);
  const after = value.slice(ta.selectionStart);
  const inserted = `@${candidate.displayName} `;
  ta.value = before + inserted + after;
  const newPos = before.length + inserted.length;
  ta.setSelectionRange(newPos, newPos);
  mentionState.open = false;
  renderMentionDropdown();
  ta.focus();
}

function bindMentionAutocomplete() {
  const ta = $('#input');
  ta.addEventListener('input', () => {
    updateMentionDropdown();
    refreshSendButton();
  });
  ta.addEventListener('click', updateMentionDropdown);
  ta.addEventListener('keyup', (e) => {
    if (['ArrowUp', 'ArrowDown', 'Enter', 'Escape', 'Tab'].includes(e.key)) return;
    updateMentionDropdown();
  });
  ta.addEventListener('keydown', (e) => {
    if (mentionState.open) {
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        mentionState.selectedIndex = (mentionState.selectedIndex + 1) % Math.max(1, mentionState.candidates.length);
        renderMentionDropdown();
        return;
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault();
        mentionState.selectedIndex = (mentionState.selectedIndex - 1 + mentionState.candidates.length) % Math.max(1, mentionState.candidates.length);
        renderMentionDropdown();
        return;
      }
      if (e.key === 'Enter' || e.key === 'Tab') {
        if (mentionState.candidates.length > 0) {
          e.preventDefault();
          insertMention(mentionState.candidates[mentionState.selectedIndex]);
          return;
        }
      }
      if (e.key === 'Escape') {
        e.preventDefault();
        mentionState.open = false;
        renderMentionDropdown();
        return;
      }
    }
    // 回车（VSCode 风格）：有内容→发送；空+running→停止；空+空闲→无操作
    // Shift+Enter 换行
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      const action = decideEnterAction();
      if (action === 'send') sendUserMessage();
      else if (action === 'stop') stopDiscussion();
    }
  });
  // 失焦关闭（短延迟，让 click 事件能先触发）
  ta.addEventListener('blur', () => {
    setTimeout(() => {
      mentionState.open = false;
      renderMentionDropdown();
    }, 150);
  });
}


// ================ Toast ================

function showToast(text, kind = 'info') {
  let host = document.getElementById('toast-host');
  if (!host) {
    host = document.createElement('div');
    host.id = 'toast-host';
    host.className = 'toast-host';
    document.body.appendChild(host);
  }
  const t = document.createElement('div');
  t.className = `toast toast-${kind}`;
  t.textContent = text;
  host.appendChild(t);
  setTimeout(() => { t.classList.add('show'); }, 10);
  setTimeout(() => {
    t.classList.remove('show');
    setTimeout(() => t.remove(), 300);
  }, 8000);
}

// ================ Onboarding ================

const onboardingState = {
  step: 1,
  meta: null,  // { role_description, default_name, default_personality, has_custom_avatar }
  pendingAvatarDataUrl: null,  // 用户上传的头像 data URL（暂存到完成后一起 POST）
  removeAvatar: false,
};

function openOnboarding(secResp) {
  onboardingState.meta = secResp;
  onboardingState.step = 1;
  onboardingState.pendingAvatarDataUrl = null;
  onboardingState.removeAvatar = false;
  // 填充角色介绍
  const ul = $('#role-bullets');
  ul.innerHTML = '';
  const desc = secResp.role_description || '';
  // 解析以 emoji 开头的行作为 bullet
  const lines = desc.split('\n').filter(l => l.trim().startsWith('📋') ||
                                              l.trim().startsWith('🎯') ||
                                              l.trim().startsWith('👀') ||
                                              l.trim().startsWith('⚠️') ||
                                              l.trim().startsWith('✅') ||
                                              l.trim().startsWith('📦'));
  for (const line of lines) {
    ul.appendChild(el('li', {}, line.trim()));
  }
  // 默认值预填
  $('#ob-name').value = secResp.default_name || '智清';
  $('#ob-personality').value = secResp.default_personality || '';
  // 首席秘书默认模型选择器（默认空 → 显示"默认（senseaudio-s2）"）
  const obModelWrap = $('#ob-model-wrap');
  if (obModelWrap) {
    obModelWrap.innerHTML = '';
    obModelWrap.appendChild(renderSecretaryModelSelect(''));
  }
  $$('input[name="ob-gender"]').forEach(r => r.checked = (r.value === 'neutral'));
  $('#ob-name-conflict').classList.add('hidden');
  refreshObAvatarPreview();
  renderOnboardingStep();
  $('#modal-onboarding').classList.remove('hidden');
}

function refreshObAvatarPreview() {
  const box = $('#ob-avatar-preview');
  const clearBtn = $('#ob-avatar-clear');
  if (!box) return;
  if (onboardingState.pendingAvatarDataUrl) {
    box.innerHTML = `<img src="${onboardingState.pendingAvatarDataUrl}" alt="avatar">`;
    clearBtn?.classList.remove('hidden');
  } else {
    const name = ($('#ob-name')?.value || onboardingState.meta?.default_name || '主').trim();
    box.innerHTML = `<span class="ph">${escapeHtml(name.slice(0, 1))}</span>`;
    clearBtn?.classList.add('hidden');
  }
}

function renderOnboardingStep() {
  const step = onboardingState.step;
  $$('.onboarding-step').forEach(s => s.classList.toggle('active', s.dataset.step == step));
  $$('.onboarding-progress .dot').forEach((d, i) => {
    d.classList.toggle('active', (i + 1) === step);
  });
  $('#ob-back').classList.toggle('hidden', step === 1);
  $('#ob-next').textContent = step === 3 ? '完成 ✓' : (step === 2 ? '下一步 →' : '开始定制 →');
  if (step === 3) {
    const name = ($('#ob-name').value || '').trim();
    $('#ob-final-name').textContent = `首席秘书-${name || onboardingState.meta.default_name}`;
  }
}

async function onboardingNext() {
  const step = onboardingState.step;
  if (step === 1) {
    onboardingState.step = 2;
    renderOnboardingStep();
    return;
  }
  if (step === 2) {
    // 验证名字 + 检测重名
    const name = ($('#ob-name').value || '').trim();
    if (!name) {
      alert('请填写名字');
      return;
    }
    const r = await checkSecretaryNameConflict(name);
    if (r.conflicts && r.conflicts.length) {
      const warn = $('#ob-name-conflict');
      warn.innerHTML = '⚠️ 已存在同名 agent 实例：' +
        r.conflicts.map(c => `<b>${c.agent_name}</b>`).join('、') +
        '。继续使用此名称会与现有 agent 同名，建议换一个。';
      warn.classList.remove('hidden');
      return;
    } else {
      $('#ob-name-conflict').classList.add('hidden');
    }
    onboardingState.step = 3;
    renderOnboardingStep();
    return;
  }
  if (step === 3) {
    // 提交
    const name = ($('#ob-name').value || '').trim();
    const gender = (document.querySelector('input[name="ob-gender"]:checked') || {}).value || 'neutral';
    const personality = ($('#ob-personality').value || '').trim();
    const obModelSel = $('#ob-model-wrap select');
    const obModelId = obModelSel ? obModelSel.value : '';
    try {
      const r = await api.post('/api/secretary', {
        name, gender, personality, model_id: obModelId,
      });
      state.secretary = r.secretary;
      // 处理头像
      if (onboardingState.pendingAvatarDataUrl) {
        await api.post('/api/secretary/avatar', { data_url: onboardingState.pendingAvatarDataUrl });
      }
      $('#modal-onboarding').classList.add('hidden');
      await finishBoot();
    } catch (e) {
      alert('保存失败：' + e.message);
    }
  }
}

function onboardingBack() {
  if (onboardingState.step > 1) {
    onboardingState.step -= 1;
    renderOnboardingStep();
  }
}

// ================ Settings ================

const settingsState = { pendingAvatarDataUrl: null, removeAvatar: false, hasCurrentAvatar: false };

async function openSettings() {
  const r = await api.get('/api/secretary');
  const sec = r.secretary || {
    name: r.default_name, gender: 'neutral', personality: r.default_personality
  };
  $('#set-name').value = sec.name || '';
  $('#set-personality').value = sec.personality || '';
  const g = sec.gender || 'neutral';
  $$('input[name="set-gender"]').forEach(rd => rd.checked = (rd.value === g));
  $('#set-name-conflict').classList.add('hidden');
  // 默认模型下拉
  const setModelWrap = $('#set-model-wrap');
  if (setModelWrap) {
    setModelWrap.innerHTML = '';
    setModelWrap.appendChild(renderSecretaryModelSelect(sec.model_id || ''));
  }
  settingsState.pendingAvatarDataUrl = null;
  settingsState.removeAvatar = false;
  settingsState.hasCurrentAvatar = !!r.has_custom_avatar;
  refreshSetAvatarPreview();
  $('#modal-settings').classList.remove('hidden');
}

function refreshSetAvatarPreview() {
  const box = $('#set-avatar-preview');
  const clearBtn = $('#set-avatar-clear');
  if (!box) return;
  if (settingsState.pendingAvatarDataUrl) {
    box.innerHTML = `<img src="${settingsState.pendingAvatarDataUrl}" alt="avatar">`;
    clearBtn?.classList.remove('hidden');
  } else if (settingsState.hasCurrentAvatar && !settingsState.removeAvatar) {
    box.innerHTML = `<img src="/api/secretary/avatar?t=${Date.now()}" alt="avatar">`;
    clearBtn?.classList.remove('hidden');
  } else {
    const name = ($('#set-name')?.value || '主').trim();
    box.innerHTML = `<span class="ph">${escapeHtml(name.slice(0, 1))}</span>`;
    clearBtn?.classList.add('hidden');
  }
}

async function saveSettings() {
  const btn = $('#btn-save-settings');
  btn.disabled = true;
  try {
    const name = ($('#set-name').value || '').trim();
    const gender = (document.querySelector('input[name="set-gender"]:checked') || {}).value || 'neutral';
    const personality = ($('#set-personality').value || '').trim();
    if (!name) { alert('请填写名字'); btn.disabled = false; return; }
    // 只在名字变了时才检测冲突
    const cur = state.secretary || {};
    if (name !== cur.name) {
      const r = await checkSecretaryNameConflict(name);
      if (r.conflicts && r.conflicts.length) {
        const warn = $('#set-name-conflict');
        warn.innerHTML = '⚠️ 已存在同名 agent：' +
          r.conflicts.map(c => `<b>${c.agent_name}</b>`).join('、');
        warn.classList.remove('hidden');
        btn.disabled = false;
        return;
      }
    }
    const setModelSel = $('#set-model-wrap select');
    const setModelId = setModelSel ? setModelSel.value : '';
    const r = await api.post('/api/secretary', {
      name, gender, personality, model_id: setModelId,
    });
    state.secretary = r.secretary;
    // 头像处理
    if (settingsState.pendingAvatarDataUrl) {
      await api.post('/api/secretary/avatar', { data_url: settingsState.pendingAvatarDataUrl });
    } else if (settingsState.removeAvatar) {
      await api.post('/api/secretary/avatar/delete', {});
    }
    // bump 版本号，所有 <img src=/api/secretary/avatar?t=N> 自动重拉
    state.secretaryAvatarVersion = Date.now();
    closeAllModals();
    if (state.activeChatId) renderMessages();
  } catch (e) {
    alert('保存失败：' + e.message);
  } finally {
    btn.disabled = false;
  }
}

// ================ wire onboarding/settings events ================

function readFileAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(r.result);
    r.onerror = reject;
    r.readAsDataURL(file);
  });
}

document.addEventListener('DOMContentLoaded', () => {
  document.getElementById('ob-next')?.addEventListener('click', onboardingNext);
  document.getElementById('ob-back')?.addEventListener('click', onboardingBack);
  document.getElementById('btn-settings')?.addEventListener('click', openSettings);
  document.getElementById('btn-save-settings')?.addEventListener('click', saveSettings);
  // v2.1.0: outline handle (中部抽屉把手) 切换展开/折叠 + 首次启动应用状态
  document.getElementById('btn-toggle-outline')?.addEventListener('click', toggleOutline);
  applyOutlineVisibility(loadOutlineVisible());
  // v2.1.0: 把 HTML 里的 emoji 替换成 SVG 线性图标 (与 audioclaw 客户端风格统一)
  bootIcons();
  // v2.1.0: 每 30s 重 render 左侧 chat-list,让相对时间(刚刚→几分钟前→...)自然走
  setInterval(() => {
    if (state.chats && state.chats.length) renderChatList();
  }, 30000);
  // onboarding 中的输入变化时清掉 conflict 提示
  document.getElementById('ob-name')?.addEventListener('input', () => {
    $('#ob-name-conflict').classList.add('hidden');
    refreshObAvatarPreview();
  });
  document.getElementById('set-name')?.addEventListener('input', () => {
    $('#set-name-conflict').classList.add('hidden');
    refreshSetAvatarPreview();
  });
  // 头像上传 (onboarding)
  document.getElementById('ob-avatar-input')?.addEventListener('change', async (e) => {
    const f = e.target.files?.[0];
    if (!f) return;
    if (f.size > 5 * 1024 * 1024) { alert('图片超过 5 MB'); e.target.value = ''; return; }
    onboardingState.pendingAvatarDataUrl = await readFileAsDataUrl(f);
    refreshObAvatarPreview();
    e.target.value = '';
  });
  document.getElementById('ob-avatar-clear')?.addEventListener('click', () => {
    onboardingState.pendingAvatarDataUrl = null;
    refreshObAvatarPreview();
  });
  // 头像上传 (设置)
  document.getElementById('set-avatar-input')?.addEventListener('change', async (e) => {
    const f = e.target.files?.[0];
    if (!f) return;
    if (f.size > 5 * 1024 * 1024) { alert('图片超过 5 MB'); e.target.value = ''; return; }
    settingsState.pendingAvatarDataUrl = await readFileAsDataUrl(f);
    settingsState.removeAvatar = false;
    refreshSetAvatarPreview();
    e.target.value = '';
  });
  document.getElementById('set-avatar-clear')?.addEventListener('click', () => {
    settingsState.pendingAvatarDataUrl = null;
    settingsState.removeAvatar = true;
    settingsState.hasCurrentAvatar = false;
    refreshSetAvatarPreview();
  });
  setupSplitters();
});

// ================ Splitters (拖拽调整侧栏宽度 / 输入区高度) ================

const LAYOUT_KEY = 'mac_layout_v1';

function loadLayout() {
  try { return JSON.parse(localStorage.getItem(LAYOUT_KEY) || '{}'); }
  catch { return {}; }
}
function saveLayout(patch) {
  const cur = loadLayout();
  localStorage.setItem(LAYOUT_KEY, JSON.stringify({ ...cur, ...patch }));
}

function setupSplitters() {
  // 启动时恢复用户上次的尺寸
  const saved = loadLayout();
  if (typeof saved.sidebarW === 'number') {
    document.documentElement.style.setProperty('--sidebar-w', saved.sidebarW + 'px');
  }
  if (typeof saved.composerH === 'number') {
    document.documentElement.style.setProperty('--composer-h', saved.composerH + 'px');
    document.getElementById('composer')?.classList.add('manual-height');
  }

  bindVerticalSplitter('#splitter-sidebar', '--sidebar-w', 'sidebarW', {
    min: 200, maxRatio: 0.6, getCurrent: () =>
      document.querySelector('.sidebar')?.getBoundingClientRect().width || 296,
  });
  bindHorizontalSplitter('#splitter-composer', '--composer-h', 'composerH', {
    min: 60, maxRatio: 0.7, getCurrent: () => {
      const c = document.getElementById('composer');
      return c ? c.getBoundingClientRect().height : 80;
    },
    onStart: () => document.getElementById('composer')?.classList.add('manual-height'),
  });
}

function bindVerticalSplitter(selector, cssVar, storageKey, opts) {
  const sp = document.querySelector(selector);
  if (!sp) return;
  let dragging = false, startX = 0, startW = 0;
  sp.addEventListener('mousedown', (e) => {
    e.preventDefault();
    dragging = true;
    sp.classList.add('dragging');
    startX = e.clientX;
    startW = opts.getCurrent();
    document.body.style.cursor = 'col-resize';
    document.body.style.userSelect = 'none';
  });
  window.addEventListener('mousemove', (e) => {
    if (!dragging) return;
    const dx = e.clientX - startX;
    const max = window.innerWidth * opts.maxRatio;
    const w = Math.max(opts.min, Math.min(max, startW + dx));
    document.documentElement.style.setProperty(cssVar, w + 'px');
  });
  window.addEventListener('mouseup', () => {
    if (!dragging) return;
    dragging = false;
    sp.classList.remove('dragging');
    document.body.style.cursor = '';
    document.body.style.userSelect = '';
    const cur = parseFloat(getComputedStyle(document.documentElement).getPropertyValue(cssVar));
    if (!Number.isNaN(cur)) saveLayout({ [storageKey]: Math.round(cur) });
  });
}

function bindHorizontalSplitter(selector, cssVar, storageKey, opts) {
  const sp = document.querySelector(selector);
  if (!sp) return;
  let dragging = false, startY = 0, startH = 0;
  sp.addEventListener('mousedown', (e) => {
    e.preventDefault();
    dragging = true;
    sp.classList.add('dragging');
    startY = e.clientY;
    startH = opts.getCurrent();
    document.body.style.cursor = 'row-resize';
    document.body.style.userSelect = 'none';
    if (opts.onStart) opts.onStart();
  });
  window.addEventListener('mousemove', (e) => {
    if (!dragging) return;
    // 拖把手往下 → composer 变小；往上 → 变大
    const dy = startY - e.clientY;
    const max = window.innerHeight * opts.maxRatio;
    const h = Math.max(opts.min, Math.min(max, startH + dy));
    document.documentElement.style.setProperty(cssVar, h + 'px');
  });
  window.addEventListener('mouseup', () => {
    if (!dragging) return;
    dragging = false;
    sp.classList.remove('dragging');
    document.body.style.cursor = '';
    document.body.style.userSelect = '';
    const cur = parseFloat(getComputedStyle(document.documentElement).getPropertyValue(cssVar));
    if (!Number.isNaN(cur)) saveLayout({ [storageKey]: Math.round(cur) });
  });
}

boot();
