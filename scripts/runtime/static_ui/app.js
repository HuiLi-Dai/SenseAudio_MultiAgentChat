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
  const left = el('div', { class: 'left' });
  left.appendChild(el('div', { class: 'name' }, c.name));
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
  left.appendChild(members);
  header.appendChild(left);

  const actions = el('div', { class: 'actions' });
  actions.appendChild(el('button', { class: 'btn-secondary', onclick: openInviteModal }, '+ 邀请'));
  actions.appendChild(el('button', { class: 'btn-warn', onclick: requestVote }, '开始投票'));
  actions.appendChild(el('button', { class: 'btn-warn', onclick: forceClose }, '采纳当前讨论'));
  if (c.final_summary) {
    actions.appendChild(el('button', { class: 'btn-secondary', onclick: overturnVote }, '推翻 / 重新讨论'));
    actions.appendChild(el('button', { class: 'btn-secondary', onclick: archiveSummary }, '归档结论'));
  }
  actions.appendChild(el('button', { class: 'btn-danger', onclick: deleteChat, title: '永久删除该会话（连同历史记录）' }, '删除会话'));
  header.appendChild(actions);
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
    return;
  }
  box.classList.remove('empty');
  for (const m of state.messages) {
    box.appendChild(renderMessageEl(m));
  }
  // 切换 chat 等同重新进入,清掉 sticky 状态;首次渲染肯定要落底
  state.userScrolledUp = false;
  state.newMessageCount = 0;
  updateNewMsgIndicator();
  attachMessagesScrollListener();
  scrollToBottom(true);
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
      row.appendChild(el('span', { class: 'vote-tally-count' },
        `${count} 倾向 · ${(prefByAgent[cid] || []).join('、')}`));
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

function renderMessageEl(m) {
  const isUser = m.sender_id === 'user';
  const isMod = m.sender_id === '__moderator__';
  const isSys = m.sender_id === 'system';
  const fromCls = isUser ? 'from-user' : isMod ? 'from-moderator' : isSys ? 'from-system' : 'from-agent';
  const wrapper = el('div', {
    class: `msg ${fromCls} kind-${m.kind || 'message'} mode-${m.mode || 'chat'}`,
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
  body.appendChild(meta);

  const bubble = el('div', { class: 'bubble' });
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
    const content = el('span', {});
    content.innerHTML = renderMessageText(m.text || '', m.mentioned || []);
    bubble.appendChild(content);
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

  body.appendChild(bubble);
  wrapper.appendChild(body);

  return wrapper;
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
  // 初始化发送/停止按钮状态
  setRunningState(!!state.activeChat.is_running);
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
  const avail = $('#available-agents');
  const sel = $('#selected-agents');
  avail.innerHTML = '';
  sel.innerHTML = '';
  $('#selected-count').textContent = '(0)';

  // 每个被选中的 agent 各自的 model 选择:'auto' / '' / 真实 model_id
  // Map<agent_id, model_id_string>
  const memberModels = new Map();
  // "自动分配多模型"勾选状态——存在 modal 容器的 dataset 上,在 refresh 之间保留
  const autoAssignBox = $('#new-chat-auto-assign');
  if (autoAssignBox) {
    autoAssignBox.checked = true;
    autoAssignBox.onchange = () => refresh();
  }
  // v1.6.1 讨论模式三选一:每次打开默认快速模式
  const modeQuickRadio = document.querySelector('input[name="discussion-mode"][value="quick"]');
  if (modeQuickRadio) modeQuickRadio.checked = true;

  function refresh() {
    avail.innerHTML = '';
    sel.innerHTML = '';
    const isAuto = autoAssignBox ? autoAssignBox.checked : true;
    for (const a of state.agents) {
      const isSelected = memberModels.has(a.id);
      const onClick = () => {
        if (isSelected) memberModels.delete(a.id);
        else memberModels.set(a.id, isAuto ? 'auto' : '');
        refresh();
      };

      if (isSelected) {
        // 已选 — 一行 = 名字 + vibe + model 下拉
        const left = el('div', { class: 'sel-agent-info', onclick: onClick },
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
        const item = el('li', { class: 'sel-agent-row' },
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

  const btn = $('#btn-create-chat');
  btn.disabled = false;
  btn.textContent = '创建并开始';
  btn.onclick = async () => {
    if (btn.disabled) return;
    if (memberModels.size === 0) {
      alert('至少选 1 个 Agent');
      return;
    }
    btn.disabled = true;
    btn.textContent = '创建中...';
    const name = $('#new-chat-name').value.trim();
    const topic = $('#new-chat-topic').value.trim();
    const isAuto = autoAssignBox ? autoAssignBox.checked : true;
    // 把 'auto' 翻译成 后端可识别的 'auto'(后端会跑 round-robin)
    // 空字符串 = 跟随 audioclaw 全局,不设 override
    const member_models = {};
    for (const [aid, mid] of memberModels.entries()) {
      member_models[aid] = mid;  // 'auto' / '' / 真实 model_id
    }
    const modeRadio = document.querySelector('input[name="discussion-mode"]:checked');
    const discussionMode = modeRadio ? modeRadio.value : 'quick';
    try {
      const created = await api.post('/api/chats', {
        name,
        member_ids: Array.from(memberModels.keys()),
        initial_topic: topic,
        member_models,
        auto_assign_models: isAuto,
        discussion_mode: discussionMode,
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
          await openChat(state.activeChatId);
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

// ================ Chat actions ================

async function kickAgent(agentId) {
  if (!confirm('踢出该 agent？')) return;
  await api.post(`/api/chats/${state.activeChatId}/kick`, { agent_id: agentId });
  await openChat(state.activeChatId);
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
  } else if (t === 'system_notice') {
    // 已经被持久化了，message_end 会处理
  } else if (t === 'chat_state') {
    // 实时同步发送/停止按钮状态
    if (typeof p.running === 'boolean') {
      setRunningState(p.running);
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
  const elNode = renderMessageEl(msg);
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
    $('#messages').appendChild(renderMessageEl(msg));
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
  bindThoughtsToggle();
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

// ================ Thoughts toggle ================

function loadThoughtsVisible() {
  return localStorage.getItem('thoughts_visible') === '1';
}
function saveThoughtsVisible(v) {
  localStorage.setItem('thoughts_visible', v ? '1' : '0');
}

function applyThoughtsVisibility(visible) {
  document.body.classList.toggle('thoughts-hidden', !visible);
  const btn = $('#btn-toggle-thoughts');
  if (btn) {
    btn.setAttribute('aria-pressed', visible ? 'true' : 'false');
    // 两种状态用同长度同结构的文案，避免气泡宽度跳变
    const tip = visible
      ? '隐藏首席秘书路由思考（已开启）'
      : '显示首席秘书路由思考（已关闭）';
    btn.setAttribute('data-tip', tip);
    btn.setAttribute('aria-label', tip);
  }
}

function bindThoughtsToggle() {
  const btn = $('#btn-toggle-thoughts');
  if (!btn) return;
  applyThoughtsVisibility(loadThoughtsVisible());
  btn.addEventListener('click', () => {
    const next = !loadThoughtsVisible();
    saveThoughtsVisible(next);
    applyThoughtsVisibility(next);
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
