/**
 * 前端逻辑 - 对话 + 记忆面板
 */

const DEFAULT_SETTINGS = Object.freeze({
  font_size: 'medium',
  reduced_motion: false,
  show_message_avatars: true,
  send_key: 'enter',
  show_avatar_stage: true,
  proactive_enabled: true,
});

const MOOD_LABELS = Object.freeze({
  calm: '平静',
  happy: '开心',
  gentle: '温柔',
  playful: '俏皮',
  shy: '害羞',
  worried: '担心',
  tired: '疲惫',
  upset: '生气',
});

const RELATIONSHIP_LABELS = Object.freeze({
  secret_crush: '心意藏在心里',
  dating: '已确认心意',
  friends: '以朋友相处',
});

const MEMORY_ORIGIN_LABELS = Object.freeze({
  user_message: '对话原话',
  user_reply: '回答追问补记',
  user_edit: '手动修改',
  system_auto: '系统维护',
  legacy: '旧版记录',
  llm_extract: '小模型补记',
});

// ===== 状态管理 =====
const state = {
  userId: 'default_user',
  isSending: false,
  messageCount: 0,
  memoryPanelOpen: false,
  memoryEnabled: false,
  settingsPanelOpen: false,
  settings: { ...DEFAULT_SETTINGS },
  relationship: { status: 'secret_crush', label: RELATIONSHIP_LABELS.secret_crush },

  // ===== 流式对话 =====
  requestId: 0,           // 自增序号，用于把事件匹配到对应请求
  activeRequestId: null,  // 当前正在进行的那一次（无进行中则为 null）
  streaming: null,        // { messageDiv, bubble }
  fullText: '',           // 本次已接收的完整回复
  revealedText: '',       // 已经按打字节奏展示出来的部分
  pendingChars: [],       // 还没展示的字符队列（拟人打字节奏）
  paceTimer: null,        // 打字节奏定时器
  paceLastChar: '',       // 上一个展示出的字符，决定下一次停顿
  paceSentenceLen: 0,     // 当前句已展示字数，决定句末停顿长短
  paceResetNext: false,   // 刚展示完句末标点：下一字开始时重置句长
  pendingFinish: null,    // { suffix }：上游已结束，等队列播完再收尾
  bubbleCount: 0,         // 本轮已创建的小星气泡数（最多 3 条）
  pendingBreakCheck: false, // 遇到换行，等下一行开头再决定是否开新气泡
  paceAfterBreak: false,  // 新气泡弹出前的停顿（0.6–1.4 秒）
  unsubStream: null,      // 取消事件订阅的函数
  lastUserMessage: '',    // 最近一次用户消息，失败后“重试”复用
  lastTurnId: null,
  proactiveTimer: null,   // 主动消息轮询定时器
};

// ===== DOM 元素 =====
const elements = {
  messages: document.getElementById('messages'),
  chatContainer: document.getElementById('chat-container'),
  input: document.getElementById('message-input'),
  sendBtn: document.getElementById('send-btn'),
  btnClear: document.getElementById('btn-clear'),
  btnStatus: document.getElementById('btn-status'),
  btnMemory: document.getElementById('btn-memory'),
  btnSettings: document.getElementById('btn-settings'),
  btnAvatarToggle: document.getElementById('btn-avatar-toggle'),
  inputHint: document.getElementById('input-hint'),
  moodBadge: document.getElementById('mood-badge'),
  // 记忆面板
  memoryPanel: document.getElementById('memory-panel'),
  memoryList: document.getElementById('memory-list'),
  memoryModeBadge: document.getElementById('memory-mode-badge'),
  memoryCountBadge: document.getElementById('memory-count-badge'),
  btnCloseMemory: document.getElementById('btn-close-memory'),
  btnRefreshMemory: document.getElementById('btn-refresh-memory'),
  btnClearMemory: document.getElementById('btn-clear-memory'),
  // 设置面板
  settingsPanel: document.getElementById('settings-panel'),
  btnCloseSettings: document.getElementById('btn-close-settings'),
  settingsStatus: document.getElementById('settings-status'),
  relationshipBadge: document.getElementById('relationship-badge'),
  btnResetRelationship: document.getElementById('btn-reset-relationship'),
};

// ===== 工具函数 =====

const MEMORY_TYPES = Object.freeze({
  stable_fact: '基本资料', preference: '偏好', goal: '目标', agreement: '约定',
  timed_event: '近期事件', follow_up: '待跟进', semantic: '语义记忆',
});

function formatMemoryRecordedAt(value) {
  const match = String(value || '').match(/^\d{4}-(\d{2})-(\d{2})T(\d{2}):(\d{2})/);
  return match ? `${match[1]}-${match[2]} ${match[3]}:${match[4]}` : '';
}

// 带时效的记忆（近期事件/约定）显示“有效至 几月几日 几点”
function formatExpiresAt(ts) {
  if (typeof ts !== 'number' || !Number.isFinite(ts)) return '';
  const date = new Date(ts * 1000);
  if (Number.isNaN(date.getTime())) return '';
  const hh = String(date.getHours()).padStart(2, '0');
  const mm = String(date.getMinutes()).padStart(2, '0');
  return `${date.getMonth() + 1}月${date.getDate()}日 ${hh}:${mm}`;
}

function getTimeStr() {
  return new Date().toLocaleTimeString('zh-CN', {
    hour: '2-digit',
    minute: '2-digit',
  });
}

// 历史消息使用后端保存的时间戳，避免重启后全部显示成“现在”
function getTimeFromTs(ts) {
  if (typeof ts !== 'number' || !Number.isFinite(ts)) return getTimeStr();
  const date = new Date(ts * 1000);
  if (Number.isNaN(date.getTime())) return getTimeStr();

  const now = new Date();
  const sameDay =
    date.getFullYear() === now.getFullYear() &&
    date.getMonth() === now.getMonth() &&
    date.getDate() === now.getDate();
  const hh = String(date.getHours()).padStart(2, '0');
  const mm = String(date.getMinutes()).padStart(2, '0');
  if (sameDay) return `${hh}:${mm}`;
  return `${date.getMonth() + 1}月${date.getDate()}日 ${hh}:${mm}`;
}

function normalizeSettings(raw) {
  const settings = { ...DEFAULT_SETTINGS };
  if (!raw || typeof raw !== 'object') return settings;
  if (['small', 'medium', 'large'].includes(raw.font_size)) {
    settings.font_size = raw.font_size;
  }
  if (['enter', 'ctrl_enter'].includes(raw.send_key)) {
    settings.send_key = raw.send_key;
  }
  ['reduced_motion', 'show_message_avatars', 'show_avatar_stage', 'proactive_enabled'].forEach((key) => {
    if (typeof raw[key] === 'boolean') settings[key] = raw[key];
  });
  return settings;
}

function applySettings(settings) {
  if (settings) state.settings = normalizeSettings(settings);
  const current = state.settings;

  document.body.dataset.fontSize = current.font_size;
  document.body.classList.toggle('reduce-motion', current.reduced_motion);
  document.body.classList.toggle('hide-message-avatars', !current.show_message_avatars);

  const avatarStage = document.getElementById('avatar-stage');
  if (avatarStage) {
    avatarStage.classList.toggle('collapsed', !current.show_avatar_stage);
  }

  if (elements.inputHint) {
    elements.inputHint.textContent = current.send_key === 'ctrl_enter'
      ? '按 Ctrl+Enter 发送，Enter 换行'
      : '按 Enter 发送，Shift+Enter 换行';
  }

  if (elements.btnAvatarToggle) {
    const label = current.show_avatar_stage ? '收起形象' : '展开形象';
    elements.btnAvatarToggle.title = label;
    elements.btnAvatarToggle.setAttribute('aria-label', label);
  }

  document.querySelectorAll('[data-font-size-option]').forEach((btn) => {
    const active = btn.dataset.fontSizeOption === current.font_size;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-pressed', active ? 'true' : 'false');
  });
  document.querySelectorAll('[data-toggle-setting]').forEach((btn) => {
    const key = btn.dataset.toggleSetting;
    btn.setAttribute('aria-checked', current[key] ? 'true' : 'false');
  });
  const sendKeySelect = document.getElementById('setting-send-key');
  if (sendKeySelect) sendKeySelect.value = current.send_key;
}

function setSettingsStatus(text, kind) {
  if (!elements.settingsStatus) return;
  elements.settingsStatus.textContent = text || '';
  elements.settingsStatus.classList.toggle('is-ok', kind === 'ok');
  elements.settingsStatus.classList.toggle('is-error', kind === 'error');
}

async function loadSettings() {
  if (!window.api || typeof window.api.getSettings !== 'function') {
    applySettings();
    return;
  }
  try {
    const result = await window.api.getSettings(state.userId);
    if (result && result.settings) {
      state.settings = normalizeSettings(result.settings);
    }
  } catch (error) {
    /* 后端暂时不可用时保留默认设置 */
  }
  applySettings();
}

async function saveSettings(patch) {
  const previous = { ...state.settings };
  state.settings = normalizeSettings({ ...state.settings, ...patch });
  applySettings();
  setSettingsStatus('正在保存…', '');
  try {
    if (!window.api || typeof window.api.updateSettings !== 'function') {
      throw new Error('当前版本不支持保存设置');
    }
    const result = await window.api.updateSettings(state.userId, patch);
    if (!result || result.error) {
      throw new Error((result && result.error) || '保存失败');
    }
    if (result.settings) state.settings = normalizeSettings(result.settings);
    applySettings();
    setSettingsStatus('已保存', 'ok');
  } catch (error) {
    state.settings = previous;
    applySettings();
    setSettingsStatus(`保存失败：${error.message}`, 'error');
  }
  return state.settings;
}

function applyEmotionMeta(meta) {
  if (!elements.moodBadge || !meta || !meta.mood) return;
  const label = meta.mood_label || MOOD_LABELS[meta.mood] || '平静';
  elements.moodBadge.textContent = `心情 · ${label}`;
  elements.moodBadge.dataset.mood = meta.mood;
  // 情绪 → 立绘表情：形象模块可能尚未加载完成，缺失时静默跳过
  if (window.XiaoXingAvatar && typeof window.XiaoXingAvatar.setMood === 'function') {
    window.XiaoXingAvatar.setMood(meta.mood);
  }
}

async function loadEmotion() {
  if (!window.api || typeof window.api.getEmotion !== 'function') return;
  try {
    const result = await window.api.getEmotion(state.userId);
    if (result && !result.error) {
      applyEmotionMeta(result.emotion || result);
    }
  } catch (error) {
    /* 后端暂时不可用时保留默认徽章 */
  }
}

function applyRelationshipMeta(meta) {
  if (!elements.relationshipBadge || !meta || !meta.status) return;
  const label = meta.label || RELATIONSHIP_LABELS[meta.status] || '未知状态';
  state.relationship = { status: meta.status, label };
  elements.relationshipBadge.textContent = label;
  elements.relationshipBadge.dataset.status = meta.status;
}

async function loadRelationship() {
  if (!window.api || typeof window.api.getRelationship !== 'function') return;
  try {
    const result = await window.api.getRelationship(state.userId);
    const meta = result && (result.relationship || result);
    if (meta && !meta.error && meta.status) applyRelationshipMeta(meta);
  } catch (error) {
    /* 后端暂时不可用时保留默认状态文案 */
  }
}

async function resetRelationship() {
  if (!window.api || typeof window.api.resetRelationship !== 'function') {
    setSettingsStatus('当前版本不支持重置关系进展', 'error');
    return null;
  }
  const confirmed = window.confirm(
    '确定重置关系进展吗？\n这只会回到尚未表白的状态；聊天历史、长期记忆、固定人设和情绪仍会保留。此操作不可撤销。'
  );
  if (!confirmed) return null;
  const button = elements.btnResetRelationship;
  if (button) button.disabled = true;
  setSettingsStatus('正在重置关系进展…', '');
  try {
    const result = await window.api.resetRelationship(state.userId);
    const meta = result && (result.relationship || result);
    if (!meta || result.error || !meta.status) {
      throw new Error((result && result.error) || '重置失败');
    }
    applyRelationshipMeta(meta);
    setSettingsStatus('关系进展已重置为尚未表白的状态', 'ok');
    return meta;
  } catch (error) {
    setSettingsStatus(`重置失败：${error.message}`, 'error');
    return null;
  } finally {
    if (button) button.disabled = false;
  }
}

function scrollToBottom() {
  setTimeout(() => {
    elements.chatContainer.scrollTop = elements.chatContainer.scrollHeight;
  }, 50);
}

function createAvatarBadge(extraClass) {
  const badge = document.createElement('span');
  badge.className = `avatar-badge ${extraClass || ''}`.trim();
  badge.setAttribute('aria-hidden', 'true');

  const img = document.createElement('img');
  img.className = 'avatar-img';
  img.alt = '';
  img.draggable = false;
  img.addEventListener('error', () => {
    badge.classList.add('is-broken');
    img.hidden = true;
  });
  img.src = 'assets/xiaoxing-avatar.png';

  const fallback = document.createElement('span');
  fallback.className = 'avatar-fallback';
  badge.appendChild(img);
  badge.appendChild(fallback);
  return badge;
}

function setupAvatarFallbacks() {
  const markBroken = (img) => {
    const badge = img.closest('.avatar-badge');
    if (badge) badge.classList.add('is-broken');
    img.hidden = true;
  };

  document.querySelectorAll('img.avatar-img').forEach((img) => {
    if (img.complete && img.naturalWidth === 0) markBroken(img);
  });
  document.addEventListener('error', (event) => {
    const target = event.target;
    if (
      target instanceof HTMLImageElement &&
      target.classList.contains('avatar-img')
    ) {
      markBroken(target);
    }
  }, true);
}

function getLastGroupSender() {
  const children = elements.messages.children;
  for (let i = children.length - 1; i >= 0; i -= 1) {
    const node = children[i];
    if (node.id === 'typing-indicator') continue;
    if (!node.classList || !node.classList.contains('message')) return null;
    if (node.classList.contains('bot')) return 'bot';
    if (node.classList.contains('user')) return 'user';
    return null;
  }
  return null;
}

function applyMessageGrouping(messageDiv, role) {
  const sender = role === 'bot' || role === 'user' ? role : null;
  const previousSender = sender ? getLastGroupSender() : null;
  const continued = Boolean(sender && previousSender === sender);
  messageDiv.classList.toggle('group-start', !continued);
  messageDiv.classList.toggle('group-continued', continued);
}

function createMessageShell(role) {
  const messageDiv = document.createElement('div');
  messageDiv.className = `message ${role}`;

  const avatar = role === 'bot' ? createAvatarBadge('message-avatar') : null;

  const body = document.createElement('div');
  body.className = 'message-body';

  const bubble = document.createElement('div');
  bubble.className = 'bubble';

  const meta = document.createElement('div');
  meta.className = 'meta';

  body.appendChild(bubble);
  body.appendChild(meta);

  if (avatar) messageDiv.appendChild(avatar);
  messageDiv.appendChild(body);
  return { messageDiv, bubble, meta };
}

function addMessage(role, content, timeStr) {
  const time = timeStr || getTimeStr();
  // 小星的多条消息在历史里存成一条（换行连接），展示时按“一行一条”还原成多个气泡
  const parts = role === 'bot' ? splitBubbleTexts(content) : [];
  const texts = parts.length ? parts : [content];
  let lastDiv = null;
  texts.forEach((text) => {
    const { messageDiv, bubble, meta } = createMessageShell(role);
    bubble.textContent = text;
    meta.textContent = role === 'bot' ? `小星 · ${time}` : time;
    applyMessageGrouping(messageDiv, role);
    elements.messages.appendChild(messageDiv);
    state.messageCount++;
    lastDiv = messageDiv;
  });
  scrollToBottom();
  return lastDiv;
}

function addSystemMessage(text, options = {}) {
  const messageDiv = document.createElement('div');
  messageDiv.className = 'message system group-start';
  const bubble = document.createElement('div');
  bubble.className = 'bubble';
  bubble.textContent = text;
  messageDiv.appendChild(bubble);
  elements.messages.appendChild(messageDiv);
  scrollToBottom();

  if (options.autoDismiss) {
    // 先完整展示 3 秒，再用 0.8 秒渐隐并从 DOM 移除。
    messageDiv.classList.add('auto-dismiss');
    setTimeout(() => {
      messageDiv.classList.add('fading');
      setTimeout(() => messageDiv.remove(), 900);
    }, 3000);
  }
}

function showTypingIndicator() {
  const indicator = document.createElement('div');
  indicator.className = 'message bot';
  indicator.id = 'typing-indicator';
  const bubble = document.createElement('div');
  bubble.className = 'bubble';
  bubble.innerHTML = `
    <div class="typing-indicator">
      <div class="dot"></div><div class="dot"></div><div class="dot"></div>
    </div>`;
  indicator.appendChild(bubble);
  elements.messages.appendChild(indicator);
  scrollToBottom();
}

function removeTypingIndicator() {
  const el = document.getElementById('typing-indicator');
  if (el) el.remove();
}

// ===== 发送消息 =====

// 发送按钮的原始图标，流式结束后要还原
const SEND_BTN_HTML = elements.sendBtn.innerHTML;

function setStopMode(on) {
  if (on) {
    elements.sendBtn.classList.add('stopping');
    elements.sendBtn.innerHTML = '停止';
    elements.sendBtn.disabled = false;   // 停止必须可点
    elements.sendBtn.title = '停止生成';
    elements.sendBtn.setAttribute('aria-label', '停止生成');
  } else {
    elements.sendBtn.classList.remove('stopping');
    elements.sendBtn.innerHTML = SEND_BTN_HTML;
    elements.sendBtn.disabled = false;
    elements.sendBtn.title = '发送';
    elements.sendBtn.setAttribute('aria-label', '发送消息');
  }
}

// 滚动节流：token 到达极快，逐条滚动会拖慢渲染
let scrollScheduled = false;
function scheduleScroll() {
  if (scrollScheduled) return;
  scrollScheduled = true;
  requestAnimationFrame(() => {
    scrollScheduled = false;
    elements.chatContainer.scrollTop = elements.chatContainer.scrollHeight;
  });
}

// ===== 拟人打字节奏 =====
// 真人在微信上不是一次吐一整段：字与字之间有间隔，逗号略停，句末停顿更久，
// 句子越长停顿越明显；积压太多时自动加速追上，避免回复越拖越久。
// 设置里开启“减少动效”时不做逐字延迟，直接整段显示。
const STREAM_PACING = Object.freeze({
  charMs: 26,             // 普通字之间的基础间隔
  commaMs: 110,           // 逗号/顿号后的短停
  sentenceBaseMs: 260,    // 句末基础停顿
  sentencePerCharMs: 14,  // 句子每多一个字增加的停顿
  sentenceMaxMs: 800,     // 单次句末停顿上限
  firstCharMs: 90,        // 开口前的轻微停顿（保留“正在输入”的感觉）
  jitterMin: 0.75,        // 随机抖动下限
  jitterMax: 1.25,        // 随机抖动上限
  catchUpBacklog: 24,     // 积压超过这个字数开始加速
  catchUpFactor: 0.5,     // 加速时的时间倍率
});
const SENTENCE_END_RE = /[。！？!?…\n]/;
const CLAUSE_PAUSE_RE = /[，,、；;：:]/;

// 多气泡（方案 2）：小星的回复按“一行一条消息”展示，最多 3 条，条间停顿 0.6–1.4 秒
const MAX_BUBBLES_PER_REPLY = 3;
const BUBBLE_GAP_MIN_MS = 600;
const BUBBLE_GAP_MAX_MS = 1400;
const LIST_LINE_RE = /^(?:\d+[.、)）]|[-•*·](?=\s))\s*/;

function bubbleGapDelay() {
  return Math.round(BUBBLE_GAP_MIN_MS + Math.random() * (BUBBLE_GAP_MAX_MS - BUBBLE_GAP_MIN_MS));
}

// 纯函数：与后端 _split_bubbles 同一套规则（过滤空行、清单行并入上一条、最多 3 条）
function splitBubbleTexts(text, maxBubbles = MAX_BUBBLES_PER_REPLY) {
  const lines = [];
  String(text || '').replace(/\r\n?/g, '\n').split('\n').forEach((raw) => {
    const line = raw.trim();
    if (!line) return;
    if (lines.length && LIST_LINE_RE.test(line)) {
      lines[lines.length - 1] += line;
      return;
    }
    lines.push(line);
  });
  if (!lines.length) return [];
  if (lines.length <= maxBubbles) return lines;
  return lines.slice(0, maxBubbles - 1).concat([lines.slice(maxBubbles - 1).join('\n')]);
}

// 纯函数：算出展示下一个字之前该等多久（测试可注入 rng）。
function computePaceDelay(prevChar, sentenceLen, backlog, rng) {
  const random = typeof rng === 'function' ? rng : Math.random;
  const jitter = STREAM_PACING.jitterMin
    + random() * (STREAM_PACING.jitterMax - STREAM_PACING.jitterMin);
  let delay;
  if (!prevChar) {
    delay = STREAM_PACING.firstCharMs;
  } else if (SENTENCE_END_RE.test(prevChar)) {
    const pause = Math.min(
      STREAM_PACING.sentenceMaxMs,
      STREAM_PACING.sentenceBaseMs + Math.max(0, sentenceLen) * STREAM_PACING.sentencePerCharMs
    );
    delay = pause;
  } else if (CLAUSE_PAUSE_RE.test(prevChar)) {
    delay = STREAM_PACING.commaMs;
  } else {
    delay = STREAM_PACING.charMs;
  }
  if (backlog > STREAM_PACING.catchUpBacklog) {
    delay *= STREAM_PACING.catchUpFactor;
  }
  return Math.round(delay * jitter);
}

function stopPaceTimer() {
  if (state.paceTimer) {
    clearTimeout(state.paceTimer);
    state.paceTimer = null;
  }
}

function resetPaceState() {
  stopPaceTimer();
  state.revealedText = '';
  state.pendingChars = [];
  state.paceLastChar = '';
  state.paceSentenceLen = 0;
  state.paceResetNext = false;
  state.pendingFinish = null;
  state.bubbleCount = 0;
  state.pendingBreakCheck = false;
  state.paceAfterBreak = false;
}

// 把队列里还没展示的字一次性显示出来（收尾/停止/减少动效时用）；换行同样会拆成新气泡
function applyPendingImmediately() {
  if (!state.streaming) return;
  while (state.pendingChars.length) {
    const ch = state.pendingChars.shift();
    if (ch === '\n') {
      while (state.pendingChars[0] === '\n') state.pendingChars.shift();
      if (!state.revealedText || !state.pendingChars.length) continue; // 开头/末尾换行忽略
      const upcoming = state.pendingChars.slice(0, 8).join('');
      if (LIST_LINE_RE.test(upcoming)) {
        state.revealedText += ' ';
        continue;
      }
      if (state.bubbleCount < MAX_BUBBLES_PER_REPLY) {
        state.streaming.bubble.textContent = state.revealedText;
        openNextStreamingBubble();
        continue;
      }
      state.revealedText += '\n';
      continue;
    }
    state.revealedText += ch;
  }
  state.pendingBreakCheck = false;
  state.paceAfterBreak = false;
  state.streaming.bubble.textContent = state.revealedText;
  scheduleScroll();
}

function flushPendingStream() {
  stopPaceTimer();
  if (state.streaming) applyPendingImmediately();
}

function revealNextChars() {
  if (!state.streaming || !state.pendingChars.length) return;
  // 积压很多时一次多吐几个字，避免回复比生成还慢太多
  const step = state.pendingChars.length > STREAM_PACING.catchUpBacklog * 2 ? 2 : 1;
  for (let i = 0; i < step && state.pendingChars.length; i += 1) {
    const ch = state.pendingChars.shift();
    if (ch === '\n') {
      while (state.pendingChars[0] === '\n') state.pendingChars.shift();
      if (!state.revealedText) continue;   // 开头空行忽略
      state.pendingBreakCheck = true;      // 等下一行开头再决定：新气泡 or 清单并入
      break;
    }
    if (state.paceResetNext) {
      state.paceSentenceLen = 0;
      state.paceResetNext = false;
    }
    state.revealedText += ch;
    state.paceLastChar = ch;
    if (SENTENCE_END_RE.test(ch)) {
      // 句末：先保留本句长度用于计算停顿，下一个字开始时再清零
      state.paceResetNext = true;
    } else {
      state.paceSentenceLen += 1;
    }
  }
  state.streaming.bubble.textContent = state.revealedText;
  scheduleScroll();
}

// 换行之后：清单行并入当前气泡；否则开新气泡（最多 3 条，超出留在当前气泡内换行）
function resolvePendingBreak() {
  state.pendingBreakCheck = false;
  if (!state.streaming || !state.pendingChars.length) return;
  const upcoming = state.pendingChars.slice(0, 8).join('');
  if (LIST_LINE_RE.test(upcoming)) {
    state.revealedText += ' ';
    state.streaming.bubble.textContent = state.revealedText;
    return;
  }
  if (state.bubbleCount < MAX_BUBBLES_PER_REPLY) {
    openNextStreamingBubble();
    state.paceAfterBreak = true;
    return;
  }
  state.revealedText += '\n';
  state.streaming.bubble.textContent = state.revealedText;
}

function pumpStreamPacing() {
  if (state.paceTimer || !state.streaming) return;
  if (state.paceAfterBreak) {
    state.paceAfterBreak = false;
    state.paceTimer = setTimeout(() => {
      state.paceTimer = null;
      revealNextChars();
      pumpStreamPacing();
    }, bubbleGapDelay());
    return;
  }
  if (state.pendingBreakCheck) {
    // 下一行还没到：等更多 token（appendToken 会再次触发 pump）；流已结束则由 done/finish 收尾
    if (!state.pendingChars.length) return;
    resolvePendingBreak();
    if (state.paceAfterBreak) {
      pumpStreamPacing();
      return;
    }
  }
  if (!state.pendingChars.length) {
    if (state.pendingFinish) {
      const { suffix } = state.pendingFinish;
      state.pendingFinish = null;
      finishStreaming(suffix);
    }
    return;
  }
  const delay = computePaceDelay(
    state.paceLastChar,
    state.paceSentenceLen,
    state.pendingChars.length
  );
  state.paceTimer = setTimeout(() => {
    state.paceTimer = null;
    revealNextChars();
    pumpStreamPacing();
  }, delay);
}

// 创建一个小星流式气泡（首个气泡与后续连发气泡共用）
function openStreamingBubble() {
  const { messageDiv: div, bubble, meta } = createMessageShell('bot');
  div.dataset.streaming = '1';
  bubble.textContent = '';
  meta.textContent = `小星 · ${getTimeStr()}`;

  applyMessageGrouping(div, 'bot');
  elements.messages.appendChild(div);

  state.streaming = { div, bubble };
  state.revealedText = '';
  state.paceLastChar = '';
  state.paceSentenceLen = 0;
  state.paceResetNext = false;
  state.bubbleCount += 1;
  state.messageCount++;
  scheduleScroll();
}

// 创建一个空的气泡，后续往里增量追加（本轮第一条）
function startStreamingBubble() {
  openStreamingBubble();
  state.pendingChars = [];
  state.pendingBreakCheck = false;
  state.paceAfterBreak = false;
}

// 同一轮里的下一条连发：把上一个气泡收尾，再开一个新气泡
function openNextStreamingBubble() {
  if (state.streaming) delete state.streaming.div.dataset.streaming;
  openStreamingBubble();
}

function appendToken(token) {
  if (!token) return;
  state.fullText += token;
  if (!state.streaming) startStreamingBubble();
  state.pendingChars.push(...Array.from(token));
  if (state.settings.reduced_motion) {
    // 减少动效：不做逐字延迟，直接整段显示
    flushPendingStream();
    return;
  }
  pumpStreamPacing();
}

// 收尾：清掉流式标记，恢复按钮，允许下一次发送
function finishStreaming(suffix) {
  removeTypingIndicator();
  stopPaceTimer();
  state.pendingFinish = null;
  state.pendingBreakCheck = false;
  state.paceAfterBreak = false;

  if (state.streaming) {
    // 队列里没来得及播完的内容也一并补齐（可能还会拆出新气泡），避免丢字
    if (state.pendingChars.length) applyPendingImmediately();
    delete state.streaming.div.dataset.streaming;
    state.streaming.bubble.textContent = state.revealedText + (suffix || '');
    state.streaming = null;
  }
  state.fullText = '';
  state.revealedText = '';
  state.pendingChars = [];
  state.paceLastChar = '';
  state.paceSentenceLen = 0;
  state.paceResetNext = false;
  state.bubbleCount = 0;
  state.activeRequestId = null;
  state.isSending = false;
  setStopMode(false);
  elements.input.focus();
}

function nextRequestId() {
  state.requestId += 1;
  return `${Date.now()}-${state.requestId}`;
}

// 模型/网络失败时的友好提示 + 重试入口（不把技术错误直接甩给用户）
function showStreamError(detail, code) {
  const div = document.createElement('div');
  div.className = 'message system group-start stream-error';
  const bubble = document.createElement('div');
  bubble.className = 'bubble';

  const text = document.createElement('span');
  text.className = 'stream-error-text';
  text.textContent = ['turn_unavailable', 'draft_rejected'].includes(code) ? detail : '刚才没接上，可能是网络或服务暂时不太稳。';
  if (detail) bubble.title = String(detail);
  bubble.appendChild(text);

  if (state.lastUserMessage && code !== 'turn_unavailable') {
    const failedTurn = state.lastTurnId;
    const retryBtn = document.createElement('button');
    retryBtn.type = 'button';
    retryBtn.className = 'retry-btn';
    retryBtn.textContent = '重试';
    retryBtn.addEventListener('click', () => {
      if (state.isSending || state.lastTurnId !== failedTurn) return;
      div.remove();
      retryLastMessage();
    });
    bubble.appendChild(retryBtn);
  }

  div.appendChild(bubble);
  elements.messages.appendChild(div);
  scrollToBottom();
}

// 流式失败时退回非流式，保证聊天不断
async function sendViaFallback(message, retry) {
  try {
    const result = await window.api.sendMessage(state.userId, message, state.lastTurnId, retry);
    removeTypingIndicator();
    if (result && result.emotion) applyEmotionMeta(result.emotion);
    if (result && result.error) showStreamError(result.error, result.code);
    else addMessage('bot', (result && result.reply) || '我不太清楚');
  } catch (error) {
    removeTypingIndicator();
    showStreamError(error && error.message);
  } finally {
    state.activeRequestId = null;
    state.isSending = false;
    setStopMode(false);
    elements.input.focus();
  }
}

async function dispatchMessage(message, options = {}) {
  if (!message || state.isSending) return;
  const appendUserBubble = options.appendUserBubble !== false;
  state.lastUserMessage = message;
  if (appendUserBubble) addMessage('user', message);

  state.isSending = true;
  state.fullText = '';
  resetPaceState();
  setStopMode(true);
  showTypingIndicator();

  const requestId = nextRequestId();
  if (appendUserBubble) {
    document.querySelectorAll('.stream-error .retry-btn').forEach(button => button.remove());
    state.lastTurnId = 'desktop-' + requestId;
  }
  state.activeRequestId = requestId;

  try {
    await window.api.startStream(requestId, state.userId, message, state.lastTurnId, !appendUserBubble);
  } catch (error) {
    if (state.activeRequestId !== requestId) return;   // 已被新的流程接管
    await sendViaFallback(message, !appendUserBubble);
  }
}

async function sendMessage() {
  const message = elements.input.value.trim();
  if (!message || state.isSending) return;
  elements.input.value = '';
  elements.input.style.height = 'auto';
  dispatchMessage(message, { appendUserBubble: true });
}

// 失败后重试：复用上一条用户消息，不再追加一个重复的用户气泡
function retryLastMessage() {
  if (!state.lastUserMessage || state.isSending) return;
  dispatchMessage(state.lastUserMessage, { appendUserBubble: false });
}

// 点「停止」：中断本次生成，已输出的内容保留
async function stopStreaming() {
  if (!state.activeRequestId) return;
  const requestId = state.activeRequestId;
  try {
    await window.api.abortStream(requestId);
  } catch (e) {
    finishStreaming(' …');
  }
}

// 按钮复用：空闲时发送，流式中停止
function handleSendClick() {
  if (state.isSending && state.activeRequestId) stopStreaming();
  else sendMessage();
}

// 主进程推来的流式事件统一入口
function handleStreamEvent(evt) {
  if (!evt || !evt.requestId || evt.requestId !== state.activeRequestId) return;

  switch (evt.type) {
    case 'token':
      appendToken(evt.token);
      break;

    case 'done': {
      // 以主进程累计的完整文本为准，避免本地拼接与它不一致
      if (typeof evt.fullText === 'string' && evt.fullText.length > state.fullText.length) {
        const missing = evt.fullText.slice(state.fullText.length);
        state.fullText = evt.fullText;
        if (!state.streaming) startStreamingBubble();
        state.pendingChars.push(...Array.from(missing));
      } else if (!state.streaming && state.fullText) {
        startStreamingBubble();
      }
      if (evt.emotion) applyEmotionMeta(evt.emotion);
      if (state.settings.reduced_motion) {
        flushPendingStream();
        finishStreaming('');
        break;
      }
      // 队列里还有没播完的字：按节奏播完再收尾；没有积压就立刻结束
      state.pendingFinish = { suffix: '' };
      if (state.pendingChars.length) pumpStreamPacing();
      else finishStreaming('');
      break;
    }

    case 'aborted':
      finishStreaming(' …（已停止）');
      break;

    case 'error':
      finishStreaming('');
      showStreamError(evt.message, evt.code);
      break;
  }
}

// ===== 主动消息轮询 =====
// 后端按“每天最多一条 + 安静时段不发 + 距上次对话足够久”决定是否到点；
// 这里只负责定时问一下，有消息就当作小星新发来的气泡展示。
const PROACTIVE_POLL_MS = 60_000;

// 主动消息：可能包含 1–3 条短消息（换行分隔），后续气泡停顿 0.6–1.4 秒再弹出
function addBotMessageWithPauses(text, timeStr) {
  const parts = splitBubbleTexts(text);
  const list = parts.length ? parts : [text];
  if (state.settings.reduced_motion || list.length <= 1) {
    list.forEach((part) => addMessage('bot', part, timeStr));
    return;
  }
  addMessage('bot', list[0], timeStr);
  let elapsed = 0;
  list.slice(1).forEach((part) => {
    elapsed += bubbleGapDelay();
    setTimeout(() => addMessage('bot', part, timeStr), elapsed);
  });
}

const proactiveIds = new Set();
let pollingProactive = false;

async function pollProactive() {
  if (pollingProactive || state.settings?.proactive_enabled === false) return;
  if (state.isSending || !window.api || typeof window.api.pollProactive !== 'function') return;
  if (typeof document !== 'undefined' && document.hidden) return;
  try {
    pollingProactive = true;
    const userId = state.userId;
    const result = await window.api.pollProactive(userId);
    if (!result || !result.message) return;
    if (userId !== state.userId || state.settings?.proactive_enabled === false) return;
    if (result.message_id && proactiveIds.has(result.message_id)) return;
    if (result.message_id) proactiveIds.add(result.message_id);
    addBotMessageWithPauses(result.message, getTimeStr());
    if (result.emotion) applyEmotionMeta(result.emotion);
  } catch (error) {
    /* 轮询失败不打扰用户，下次再试 */
  } finally {
    pollingProactive = false;
  }
}

// 重启后端后回填聊天区，让界面和模型的上下文一致
async function loadHistory() {
  try {
    const result = await window.api.getHistory(state.userId, 40);
    if (!result || !Array.isArray(result.messages) || result.messages.length === 0) {
      return 0;
    }
    for (const m of result.messages) {
      if (m.message_id && proactiveIds.has(m.message_id)) continue;
      if (m.message_id) proactiveIds.add(m.message_id);
      if (m.role === 'user' || m.role === 'assistant') {
        addMessage(
          m.role === 'user' ? 'user' : 'bot',
          m.content,
          getTimeFromTs(m.ts)
        );
      }
    }
    addSystemMessage(`已接上上次对话（${result.messages.length} 条）`, {
      autoDismiss: true,
    });
    return result.messages.length;
  } catch (error) {
    return 0;
  }
}

// ===== 记忆面板 =====

function closeMemoryPanel() {
  state.memoryPanelOpen = false;
  elements.memoryPanel.classList.add('hidden');
}

function toggleMemoryPanel() {
  if (state.memoryPanelOpen) {
    closeMemoryPanel();
    return;
  }
  closeSettingsPanel();
  state.memoryPanelOpen = true;
  elements.memoryPanel.classList.remove('hidden');
  loadMemories();
}

// ===== 设置面板 =====

function closeSettingsPanel() {
  state.settingsPanelOpen = false;
  if (elements.settingsPanel) {
    elements.settingsPanel.classList.add('hidden');
  }
}

function toggleSettingsPanel() {
  if (state.settingsPanelOpen) {
    closeSettingsPanel();
    return;
  }
  closeMemoryPanel();
  state.settingsPanelOpen = true;
  setSettingsStatus('', '');
  applySettings();
  elements.settingsPanel.classList.remove('hidden');
  loadRelationship();
}

function addMemoryEditor(card, item, deleteBtn) {
  const editBtn = document.createElement('button');
  editBtn.type = 'button';
  editBtn.className = 'memory-edit';
  editBtn.textContent = '修改';
  editBtn.setAttribute('aria-expanded', 'false');
  card.appendChild(editBtn);
  editBtn.addEventListener('click', () => {
    const form = document.createElement('form');
    form.className = 'memory-editor';
    form.innerHTML = `
      <label>新值<input name="value" maxlength="64" autocomplete="off" required></label>
      <fieldset>
        <legend>修改原因</legend>
        <label><input type="radio" name="kind" value="corrected" required>当时记错了</label>
        <label><input type="radio" name="kind" value="superseded">现在变了</label>
      </fieldset>
      <output aria-live="polite"></output>
      <p class="memory-edit-hint"></p>
      <p class="memory-edit-error" role="alert"></p>
      <div class="memory-edit-actions">
        <button type="button">取消</button>
        <button type="submit" disabled>保存修改</button>
      </div>`;
    const input = form.elements.namedItem('value');
    const preview = form.querySelector('output');
    const hint = form.querySelector('.memory-edit-hint');
    const error = form.querySelector('[role="alert"]');
    const save = form.querySelector('[type="submit"]');
    const cancel = form.querySelector('button[type="button"]');
    const reason = () => form.querySelector('[name="kind"]:checked')?.value;
    let saving = false;
    function update() {
      const value = input.value.trim();
      preview.textContent = `预览　${item.value} → ${value || '（未填写）'}`;
      hint.textContent = !reason() ? '请选择修改原因。原聊天记录会保留。'
        : reason() === 'corrected' ? '旧值视为误记，不作为过去的经历。原聊天记录会保留。'
        : '新值从保存时起生效，旧值标记为过去的信息。原聊天记录会保留。';
      error.textContent = '';
      save.disabled = saving || !reason() || !value || value === item.value;
    }
    function close() {
      if (saving) return;
      form.remove();
      editBtn.hidden = false;
      editBtn.setAttribute('aria-expanded', 'false');
      deleteBtn.disabled = false;
      editBtn.focus();
    }
    cancel.addEventListener('click', close);
    form.addEventListener('keydown', event => {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        close();
      }
    });
    form.addEventListener('input', update);
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (saving || save.disabled) return;
      const edit = { value: input.value.trim(), kind: reason(), version: item.edit_version };
      saving = true;
      const controls = form.querySelectorAll('input, button');
      controls.forEach(control => { control.disabled = true; });
      save.textContent = '保存中…';
      let result;
      try {
        result = await window.api.editMemory(state.userId, item.id, edit);
      } catch {
        result = { message: '未收到保存结果，请刷新核对。' };
      }
      if (result?.status === 'ok' || result?.status === 'conflict') {
        const refreshed = await loadMemories();
        if (!refreshed) window.alert(result.status === 'ok'
          ? '修改已保存，但列表刷新失败，请稍后刷新。' : '这条记忆已经变化，修改未保存。请稍后刷新再核对。');
        else if (result.status === 'conflict') window.alert('记忆已变化，已重新读取。请核对最新内容后再修改。');
        else if (result.warning) window.alert(result.warning);
        return;
      }
      saving = false;
      controls.forEach(control => { control.disabled = false; });
      save.textContent = '保存修改';
      error.textContent = result?.message || '未能保存，请刷新核对。';
      input.focus();
    });
    input.value = item.value;
    update();
    card.appendChild(form);
    editBtn.hidden = true;
    editBtn.setAttribute('aria-expanded', 'true');
    deleteBtn.disabled = true;
    input.focus();
    input.select();
  });
}

async function loadMemories() {
  let result;
  try {
    result = await window.api.getMemories(state.userId);
  } catch {
    result = { error: '未能连接记忆服务。' };
  }

  if (!Array.isArray(result?.memories) || result.error) {
    elements.memoryList.textContent = `加载失败：${result?.error || '未收到记忆列表。'}`;
    return false;
  }

  const memories = result.memories || [];
  state.memoryEnabled = result.memory_enabled || false;

  // 更新状态标签（fact = 结构化事实层，mem0 = 额外启用语义层）
  const mode = result.memory_mode || (result.memory_enabled ? 'mem0' : 'fact');
  if (mode === 'mem0') {
    elements.memoryModeBadge.textContent = 'Mem0 语义记忆';
    elements.memoryModeBadge.className = 'mem0';
  } else if (mode === 'fact') {
    elements.memoryModeBadge.textContent = '结构化记忆';
    elements.memoryModeBadge.className = '';
  } else {
    elements.memoryModeBadge.textContent = '记忆未启用';
    elements.memoryModeBadge.className = '';
  }
  elements.memoryCountBadge.textContent = `${memories.length} 条`;

  // 渲染记忆列表
  if (memories.length === 0) {
    elements.memoryList.innerHTML = '<div class="memory-empty">还没有记忆，聊聊天让我记住你吧～</div>';
    return true;
  }

  elements.memoryList.innerHTML = '';
  memories.forEach((item, index) => {
    const div = document.createElement('div');
    div.className = 'memory-item';

    const text = document.createElement('div');
    text.className = 'memory-text';
    text.textContent = item.memory || '';

    const meta = document.createElement('div');
    meta.className = 'memory-meta';
    const indexEl = document.createElement('span');
    indexEl.textContent = `#${index + 1}`;
    const sourceEl = document.createElement('span');
    sourceEl.className = 'memory-meta-source';
    if (item.source === 'mem0') {
      sourceEl.textContent = ['Mem0 语义', item.updated_at && formatMemoryRecordedAt(item.updated_at)].filter(Boolean).join(' · ');
    } else {
      const provenance = [
        MEMORY_TYPES[item.memory_type] || '结构化事实',
        item.edit_kind === 'corrected' ? '手动纠错' : item.edit_kind === 'superseded' ? '手动更新'
          : MEMORY_ORIGIN_LABELS[item.origin] || '来源未知',
        typeof item.updated_at === 'number' ? `更新于 ${formatExpiresAt(item.updated_at)}` : formatMemoryRecordedAt(item.recorded_at),
        item.expires_at ? `有效至 ${formatExpiresAt(item.expires_at)}` : '',
      ].filter(Boolean);
      sourceEl.textContent = provenance.join(' · ');
      if (item.evidence) sourceEl.title = item.edit_kind ? `手动填写：${item.evidence}` : `来源原话：${item.evidence}`;
    }
    meta.appendChild(indexEl);
    meta.appendChild(sourceEl);

    const deleteBtn = document.createElement('button');
    deleteBtn.type = 'button';
    deleteBtn.className = 'memory-delete';
    deleteBtn.title = '删除这条记忆';
    deleteBtn.setAttribute('aria-label', '删除这条记忆');
    deleteBtn.textContent = '×';
    deleteBtn.addEventListener('click', async () => {
      if (!window.confirm('删除这条长期记忆？原聊天记录仍会保留。此操作不可撤销。')) return;
      deleteBtn.disabled = true;
      try {
        const result = await window.api.deleteMemory(state.userId, item.id);
        if (result && result.status === 'ok') {
          await loadMemories();
        } else {
          deleteBtn.disabled = false;
          window.alert((result && result.message) || '删除失败');
        }
      } catch (error) {
        deleteBtn.disabled = false;
        window.alert(`删除失败：${error.message}`);
      }
    });

    div.appendChild(text);
    div.appendChild(meta);
    if (item.source === 'fact' && item.edit_version && item.value) addMemoryEditor(div, item, deleteBtn);
    div.appendChild(deleteBtn);
    elements.memoryList.appendChild(div);
  });
  return true;
}

async function clearAllMemories() {
  if (!window.confirm('确定清空对话历史和全部长期记忆吗？小星的固定人设与已经确认的关系进展会保留。聊天记录、长期记忆和话题暂停清单会删除，当前心情与临时边界冷却会重置。此操作不可撤销。')) return;
  const result = await window.api.clearMemories(state.userId);
  if (result.status === 'ok' || result.memory === 'ok') {
    elements.messages.innerHTML = '';
    state.messageCount = 0;
    addSystemMessage('对话历史、长期记忆和话题暂停清单已清空。当前心情与临时边界冷却已重置，小星的固定人设与关系进展保留。');
    await loadEmotion();
    await loadRelationship();
    if (state.memoryPanelOpen) {
      loadMemories();
    }
  }
}

// ===== 事件绑定 =====

// 空闲时发送，流式中变为「停止」
elements.sendBtn.addEventListener('click', handleSendClick);

elements.input.addEventListener('keydown', (e) => {
  if (e.key !== 'Enter') return;
  // 中文输入法拼音组合期间，Enter 只用于确认候选词，不能发送消息
  if (e.isComposing || e.keyCode === 229) return;

  if (state.settings.send_key === 'ctrl_enter') {
    if (e.ctrlKey || e.metaKey) {
      e.preventDefault();
      sendMessage();
    }
    return;
  }

  if (!e.shiftKey) {
    e.preventDefault();
    sendMessage();
  }
});

elements.input.addEventListener('input', () => {
  elements.input.style.height = 'auto';
  elements.input.style.height = Math.min(elements.input.scrollHeight, 120) + 'px';
});

elements.btnClear.addEventListener('click', async () => {
  if (state.messageCount === 0) return;
  if (!window.confirm('确定清空对话历史吗？小星的固定人设与已经确认的关系进展不会改变。长期记忆会保留，你说过先别提的话题也会继续暂停，等你主动聊起再恢复。当前心情与临时边界冷却会重置。此操作不可撤销。')) return;
  const result = await window.api.clearHistory(state.userId);
  if (result.status === 'ok') {
    elements.messages.innerHTML = '';
    state.messageCount = 0;
    addSystemMessage('对话已清空，长期记忆和话题暂停清单已保留。小星的固定人设与关系进展保留。');
    await loadEmotion();
    await loadRelationship();
  }
});

elements.btnMemory.addEventListener('click', toggleMemoryPanel);
elements.btnCloseMemory.addEventListener('click', toggleMemoryPanel);
elements.btnRefreshMemory.addEventListener('click', loadMemories);
elements.btnClearMemory.addEventListener('click', clearAllMemories);

if (elements.btnSettings) {
  elements.btnSettings.addEventListener('click', toggleSettingsPanel);
}
if (elements.btnCloseSettings) {
  elements.btnCloseSettings.addEventListener('click', closeSettingsPanel);
}
if (elements.btnResetRelationship) {
  elements.btnResetRelationship.addEventListener('click', resetRelationship);
}

document.querySelectorAll('[data-font-size-option]').forEach((btn) => {
  btn.addEventListener('click', () => {
    const value = btn.dataset.fontSizeOption;
    if (state.settings.font_size === value) return;
    saveSettings({ font_size: value });
  });
});

document.querySelectorAll('[data-toggle-setting]').forEach((btn) => {
  btn.addEventListener('click', () => {
    const key = btn.dataset.toggleSetting;
    if (!(key in DEFAULT_SETTINGS)) return;
    saveSettings({ [key]: !state.settings[key] });
  });
});

const settingSendKey = document.getElementById('setting-send-key');
if (settingSendKey) {
  settingSendKey.addEventListener('change', () => {
    if (state.settings.send_key === settingSendKey.value) return;
    saveSettings({ send_key: settingSendKey.value });
  });
}

// 顶部形象开关由 live2d.js 实际切换，这里在切换后把新状态写入设置
if (elements.btnAvatarToggle) {
  elements.btnAvatarToggle.addEventListener('click', () => {
    setTimeout(() => {
      const stage = document.getElementById('avatar-stage');
      const visible = Boolean(stage && !stage.classList.contains('collapsed'));
      if (state.settings.show_avatar_stage === visible) return;
      saveSettings({ show_avatar_stage: visible });
    }, 0);
  });
}

document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && state.settingsPanelOpen) {
    closeSettingsPanel();
  }
});

// ===== 初始化 =====

async function init() {
  setupAvatarFallbacks();
  applySettings();

  const health = await window.api.healthCheck();
  if (health.status === 'ok') {
    setConnectionStatus(true);
    await loadSettings();
    await loadEmotion();
    await loadRelationship();

    if (health.memory_available) {
      elements.btnMemory.style.opacity = '1';
    }

    if (!health.api_key_set) {
      addSystemMessage('⚠️ 请先在 backend/.env 中设置 DEEPSEEK_API_KEY');
      return;
    }

    // 订阅流式事件（只订阅一次，所有请求共用，按 requestId 过滤）
    if (!state.unsubStream && window.api.onStreamEvent) {
      state.unsubStream = window.api.onStreamEvent(handleStreamEvent);
    }

    // 先回填历史：有上文就接上，没有才打招呼，避免重启后"失忆式"问候
    const restored = await loadHistory();

    if (restored === 0) {
      const greeting = await window.api.getGreeting(state.userId);
      if (greeting.greeting) {
        addMessage('bot', greeting.greeting);
      }
    }

    // 定时轮询主动消息（切回窗口时也问一次）
    if (!state.proactiveTimer) {
      state.proactiveTimer = setInterval(pollProactive, PROACTIVE_POLL_MS);
    }
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden) pollProactive();
    });

    // 如果记忆系统可用，显示提示
    if (health.memory_available) {
      addSystemMessage('长期记忆已启用，点击顶部按钮查看', {
        autoDismiss: true,
      });
    }

    if (health.mem0_requested && health.mem0_error) {
      const reason = String(health.mem0_error).slice(0, 200);
      addSystemMessage(`⚠️ Mem0 未启用，当前仍使用结构化记忆：${reason}`);
    }
  } else {
    setConnectionStatus(false);
    addSystemMessage('后端服务未启动，请先启动 Python 后端');
  }
}

function setConnectionStatus(online) {
  if (!elements.btnStatus) return;
  elements.btnStatus.classList.toggle('is-online', online);
  elements.btnStatus.classList.toggle('is-offline', !online);
  elements.btnStatus.title = online ? '后端已连接' : '后端未连接';
  elements.btnStatus.setAttribute(
    'aria-label',
    online ? '后端已连接' : '后端未连接'
  );
}

document.addEventListener('DOMContentLoaded', init);
