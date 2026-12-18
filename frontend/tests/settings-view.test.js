'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const rendererDir = path.resolve(__dirname, '..', 'renderer');
const html = fs.readFileSync(path.join(rendererDir, 'index.html'), 'utf8');
const appSource = fs.readFileSync(path.join(rendererDir, 'app.js'), 'utf8');

const DEFAULT_SETTINGS = {
  font_size: 'medium',
  reduced_motion: false,
  show_message_avatars: true,
  send_key: 'enter',
  show_avatar_stage: true,
};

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
    sendMessage: async () => ({ reply: '好的' }),
    startStream: async () => ({ ok: true }),
    abortStream: async () => ({ ok: true }),
    getSettings: async () => ({ settings: { ...DEFAULT_SETTINGS } }),
    updateSettings: async (userId, patch) => ({
      settings: { ...DEFAULT_SETTINGS, ...patch },
    }),
    getRelationship: async () => ({
      relationship: { status: 'dating', label: '已确认心意' },
    }),
    resetRelationship: async (userId) => ({
      relationship: {
        status: 'secret_crush',
        label: '心意藏在心里',
        reset: true,
        message: '关系进展已重置为尚未表白的状态',
      },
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

test('设置会应用到聊天字号、动效、消息头像、形象和发送提示', () => {
  const dom = createApp();
  const { window } = dom;
  const doc = window.document;

  window.applySettings({
    font_size: 'large',
    reduced_motion: true,
    show_message_avatars: false,
    send_key: 'ctrl_enter',
    show_avatar_stage: false,
  });

  assert.equal(doc.body.dataset.fontSize, 'large');
  assert.ok(doc.body.classList.contains('reduce-motion'));
  assert.ok(doc.body.classList.contains('hide-message-avatars'));
  assert.ok(doc.getElementById('avatar-stage').classList.contains('collapsed'));
  assert.match(doc.getElementById('input-hint').textContent, /Ctrl\+Enter/);
  assert.ok(doc.querySelector('[data-font-size-option="large"]').classList.contains('active'));
  assert.equal(
    doc.querySelector('[data-toggle-setting="reduced_motion"]').getAttribute('aria-checked'),
    'true'
  );
  assert.equal(
    doc.querySelector('[data-toggle-setting="show_message_avatars"]').getAttribute('aria-checked'),
    'false'
  );
  assert.equal(doc.getElementById('setting-send-key').value, 'ctrl_enter');
});

test('Ctrl+Enter 模式下 Enter 不发送，Ctrl+Enter 才发送', async () => {
  const dom = createApp();
  const { window } = dom;
  const doc = window.document;
  window.applySettings({ ...DEFAULT_SETTINGS, send_key: 'ctrl_enter' });

  let calls = 0;
  window.api.startStream = async () => {
    calls += 1;
    return { ok: true };
  };
  const input = doc.getElementById('message-input');
  input.value = '你好';

  input.dispatchEvent(new window.KeyboardEvent('keydown', {
    key: 'Enter',
    bubbles: true,
    cancelable: true,
  }));
  await tick();
  assert.equal(calls, 0);

  input.dispatchEvent(new window.KeyboardEvent('keydown', {
    key: 'Enter',
    ctrlKey: true,
    bubbles: true,
    cancelable: true,
  }));
  await tick();
  assert.equal(calls, 1);
});

test('设置保存会调用更新接口并采用后端返回结果', async () => {
  const dom = createApp();
  const { window } = dom;
  const doc = window.document;
  const calls = [];

  window.api.updateSettings = async (userId, patch) => {
    calls.push({ userId, patch });
    return { settings: { ...DEFAULT_SETTINGS, ...patch } };
  };

  await window.saveSettings({ font_size: 'small' });
  assert.deepEqual(calls, [{
    userId: 'default_user',
    patch: { font_size: 'small' },
  }]);
  assert.equal(doc.body.dataset.fontSize, 'small');
  assert.equal(doc.getElementById('settings-status').textContent, '已保存');
});

test('设置保存失败会回滚到原设置并提示错误', async () => {
  const dom = createApp();
  const { window } = dom;
  const doc = window.document;
  window.api.updateSettings = async () => ({ error: '后端未连接' });

  await window.saveSettings({ font_size: 'large' });
  assert.equal(doc.body.dataset.fontSize, 'medium');
  assert.match(doc.getElementById('settings-status').textContent, /保存失败/);
});

test('打开设置会关闭记忆面板，打开记忆会关闭设置', () => {
  const dom = createApp();
  const { window } = dom;
  const doc = window.document;

  window.toggleSettingsPanel();
  assert.equal(doc.getElementById('settings-panel').classList.contains('hidden'), false);

  window.toggleMemoryPanel();
  assert.equal(doc.getElementById('memory-panel').classList.contains('hidden'), false);
  assert.equal(doc.getElementById('settings-panel').classList.contains('hidden'), true);
});

test('关系进展徽章显示后端状态并支持三种标签回退', async () => {
  const dom = createApp();
  const { window } = dom;
  const badge = window.document.getElementById('relationship-badge');
  let askedUser = '';
  window.api.getRelationship = async (userId) => {
    askedUser = userId;
    return { relationship: { status: 'dating', label: '已确认心意' } };
  };

  await window.loadRelationship();
  assert.equal(askedUser, 'default_user');
  assert.equal(badge.textContent, '已确认心意');
  assert.equal(badge.dataset.status, 'dating');

  window.applyRelationshipMeta({ status: 'friends' });
  assert.equal(badge.textContent, '以朋友相处');
  assert.equal(badge.dataset.status, 'friends');
  window.applyRelationshipMeta({ status: 'secret_crush' });
  assert.equal(badge.textContent, '心意藏在心里');
  assert.equal(badge.dataset.status, 'secret_crush');
});

test('重置关系进展先二次确认，成功后只更新关系状态', async () => {
  const dom = createApp();
  const { window } = dom;
  const doc = window.document;
  const badge = doc.getElementById('relationship-badge');
  window.applyRelationshipMeta({ status: 'dating', label: '已确认心意' });
  const calls = [];
  window.api.resetRelationship = async (userId) => {
    calls.push(userId);
    return {
      relationship: { status: 'secret_crush', label: '心意藏在心里', reset: true },
    };
  };

  let confirmation = '';
  window.confirm = (message) => {
    confirmation = message;
    return false;
  };
  const cancelled = await window.resetRelationship();
  assert.equal(cancelled, null);
  assert.equal(calls.length, 0);
  assert.equal(badge.dataset.status, 'dating');
  assert.match(confirmation, /只会回到尚未表白的状态/);
  assert.match(confirmation, /聊天历史、长期记忆、固定人设和情绪仍会保留/);

  window.confirm = () => true;
  const result = await window.resetRelationship();
  assert.equal(calls.length, 1);
  assert.equal(calls[0], 'default_user');
  assert.equal(result.status, 'secret_crush');
  assert.equal(badge.textContent, '心意藏在心里');
  assert.equal(badge.dataset.status, 'secret_crush');
  assert.match(doc.getElementById('settings-status').textContent, /已重置为尚未表白的状态/);
  assert.equal(doc.getElementById('btn-reset-relationship').disabled, false);
});

test('重置关系进展失败时保留旧徽章并提示错误', async () => {
  const dom = createApp();
  const { window } = dom;
  const doc = window.document;
  const badge = doc.getElementById('relationship-badge');
  window.applyRelationshipMeta({ status: 'dating', label: '已确认心意' });
  window.api.resetRelationship = async () => ({ error: '后端未连接' });

  const result = await window.resetRelationship();
  assert.equal(result, null);
  assert.equal(badge.dataset.status, 'dating');
  assert.equal(badge.textContent, '已确认心意');
  assert.match(doc.getElementById('settings-status').textContent, /重置失败：后端未连接/);
  assert.equal(doc.getElementById('btn-reset-relationship').disabled, false);
});
