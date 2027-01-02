'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const rendererDir = path.resolve(__dirname, '..', 'renderer');
const html = fs.readFileSync(path.join(rendererDir, 'index.html'), 'utf8');
const appSource = fs.readFileSync(path.join(rendererDir, 'app.js'), 'utf8');

function createApp() {
  const dom = new JSDOM(html, {
    url: 'http://localhost/',
    runScripts: 'outside-only',
    pretendToBeVisual: true,
  });
  const { window } = dom;

  window.api = {
    healthCheck: async () => ({
      status: 'ok',
      api_key_set: true,
      memory_available: true,
      memory_mode: 'fact',
      mem0_requested: false,
      mem0_error: '',
    }),
    getHistory: async () => ({ messages: [], count: 0, total: 0 }),
    getGreeting: async () => ({ greeting: '你好呀' }),
    getMemories: async () => ({
      memories: [],
      count: 0,
      memory_enabled: true,
      memory_mode: 'fact',
      mem0_requested: false,
      mem0_error: '',
    }),
    clearHistory: async () => ({ status: 'ok' }),
    clearMemories: async () => ({ memory: 'ok', history: 'ok', persona: 'preserved', cooldown: 'reset' }),
    sendMessage: async () => ({ reply: '好的' }),
    startStream: async () => ({ ok: true }),
    abortStream: async () => ({ ok: true }),
    getSettings: async () => ({ settings: {} }),
    updateSettings: async () => ({ settings: {} }),
    getEmotion: async () => ({
      mood: 'calm',
      mood_label: '平静',
      intensity_level: '无',
      user_emotion_ref: { label: 'neutral', confidence: 0 },
    }),
  };
  window.confirm = () => true;
  window.alert = () => {};

  const originalAdd = window.document.addEventListener.bind(window.document);
  window.document.addEventListener = (type, listener, options) => {
    if (type === 'DOMContentLoaded') return;
    return originalAdd(type, listener, options);
  };

  window.eval(appSource);
  return dom;
}

function tick() {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

test('心情徽章默认显示平静并应用情绪元数据', () => {
  const dom = createApp();
  const { window } = dom;
  const badge = window.document.getElementById('mood-badge');

  assert.equal(badge.textContent, '心情 · 平静');
  window.applyEmotionMeta({
    mood: 'gentle',
    mood_label: '温柔',
    intensity_level: '比较',
    user_emotion_ref: { label: 'affectionate', confidence: 0.85 },
  });
  assert.equal(badge.textContent, '心情 · 温柔');
  assert.equal(badge.dataset.mood, 'gentle');
  assert.doesNotMatch(badge.textContent, /亲昵/);
});

test('loadEmotion 从后端读取当前心情并更新徽章', async () => {
  const dom = createApp();
  const { window } = dom;
  window.api.getEmotion = async (userId) => {
    assert.equal(userId, 'default_user');
    return {
      mood: 'worried',
      mood_label: '担心',
      intensity_level: '略微',
      user_emotion_ref: { label: 'sad', confidence: 0.85 },
    };
  };

  await window.loadEmotion();
  const badge = window.document.getElementById('mood-badge');
  assert.equal(badge.textContent, '心情 · 担心');
  assert.equal(badge.dataset.mood, 'worried');
});

test('心情徽章支持新版害羞与克制生气标签', () => {
  const dom = createApp();
  const { window } = dom;
  const badge = window.document.getElementById('mood-badge');

  window.applyEmotionMeta({
    mood: 'shy',
    intensity_level: '略微',
    user_emotion_ref: { label: 'affectionate', confidence: 0.85 },
  });
  assert.equal(badge.textContent, '心情 · 害羞');
  assert.equal(badge.dataset.mood, 'shy');

  window.applyEmotionMeta({
    mood: 'upset',
    intensity_level: '略微',
    user_emotion_ref: { label: 'neutral', confidence: 0 },
  });
  assert.equal(badge.textContent, '心情 · 生气');
  assert.equal(badge.dataset.mood, 'upset');
});

test('情绪元数据更新时同步通知立绘表情模块', () => {
  const dom = createApp();
  const { window } = dom;
  const moods = [];
  window.XiaoXingAvatar = { setMood: (mood) => moods.push(mood) };

  window.applyEmotionMeta({ mood: 'shy', mood_label: '害羞' });
  window.applyEmotionMeta({ mood: 'calm', mood_label: '平静' });

  assert.deepEqual(moods, ['shy', 'calm']);
});

test('清空对话的确认和提示都说明固定人设与关系进展保留', async () => {
  const dom = createApp();
  const { window } = dom;
  let confirmation = '';
  window.confirm = (message) => {
    confirmation = message;
    return true;
  };
  window.addMessage('user', '旧消息', '10:00');

  window.document.getElementById('btn-clear').click();
  await tick();
  await tick();

  assert.match(confirmation, /固定人设与已经确认的关系进展不会改变/);
  assert.match(confirmation, /继续暂停/);
  assert.match(confirmation, /不会回到初识|不会改变/);
  assert.doesNotMatch(confirmation, /关系状态会重置为初识/);
  const systemText = window.document.querySelector('#messages .message.system').textContent;
  assert.match(systemText, /固定人设与关系进展保留/);
  assert.doesNotMatch(systemText, /关系状态已回到初识/);
});

test('清空全部记忆的确认和提示都说明固定人设与关系进展保留', async () => {
  const dom = createApp();
  const { window } = dom;
  let confirmation = '';
  window.confirm = (message) => {
    confirmation = message;
    return true;
  };
  window.addMessage('user', '旧消息', '10:00');

  await window.clearAllMemories();

  assert.match(confirmation, /固定人设与已经确认的关系进展会保留/);
  assert.match(confirmation, /话题暂停清单会删除/);
  assert.doesNotMatch(confirmation, /关系会回到初识/);
  const systemText = window.document.querySelector('#messages .message.system').textContent;
  assert.match(systemText, /固定人设与关系进展保留/);
  assert.doesNotMatch(systemText, /关系状态已全部清空/);
});
