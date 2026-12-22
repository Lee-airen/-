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
    sendMessage: async () => ({ reply: '好的' }),
    startStream: async () => ({ ok: true }),
    abortStream: async () => ({ ok: true }),
  };
  window.confirm = () => true;
  window.alert = () => {};

  // 测试只验证渲染函数，不触发 init 的异步健康检查流程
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

test('连续同发送者消息按组渲染，头像与元信息只在组首显示', () => {
  const dom = createApp();
  const { window } = dom;

  window.addMessage('bot', '第一句', '10:00');
  window.addMessage('bot', '第二句', '10:01');
  window.addMessage('user', '你好', '10:02');

  const messages = [...window.document.querySelectorAll('#messages .message')];
  assert.equal(messages.length, 3);
  assert.ok(messages[0].classList.contains('group-start'));
  assert.ok(messages[1].classList.contains('group-continued'));
  assert.ok(messages[2].classList.contains('group-start'));
  assert.equal(window.document.querySelectorAll('#messages .message.bot').length, 2);
  assert.equal(messages[0].querySelectorAll('.message-avatar').length, 1);
  assert.equal(messages[0].querySelector('.bubble').textContent, '第一句');
  assert.equal(messages[1].querySelector('.bubble').textContent, '第二句');
});

test('清空对话后重新渲染的第一条机器人消息重新成为组首', async () => {
  const dom = createApp();
  const { window } = dom;
  const doc = window.document;

  window.addMessage('bot', '旧消息', '10:00');
  doc.getElementById('btn-clear').click();
  await tick();
  await tick();

  assert.equal(doc.querySelectorAll('#messages .message.bot').length, 0);
  assert.ok(doc.querySelector('#messages .message.system'));

  window.addMessage('bot', '清空后的新消息', '10:02');
  const last = doc.querySelector('#messages .message.bot');
  assert.ok(last);
  assert.ok(last.classList.contains('group-start'));
  assert.equal(last.querySelector('.bubble').textContent, '清空后的新消息');
});

test('流式 token 追加更新同一个气泡并保留消息计数', () => {
  const dom = createApp();
  const { window } = dom;
  const doc = window.document;

  window.addMessage('user', '在吗', '10:00');
  window.startStreamingBubble();
  window.appendToken('你');
  window.appendToken('好');

  const reply = doc.querySelector('#messages .message.bot');
  assert.ok(reply);
  assert.equal(reply.querySelector('.bubble').textContent, '你好');
  assert.equal(reply.dataset.streaming, '1');
  assert.equal(doc.querySelectorAll('#messages .message.bot').length, 1);

  window.finishStreaming('');
  assert.equal(reply.hasAttribute('data-streaming'), false);
  assert.equal(reply.querySelector('.bubble').textContent, '你好');
});

test('流式失败显示友好提示，点重试复用上一条用户消息且不重复追加气泡', async () => {
  const dom = createApp();
  const { window } = dom;
  const doc = window.document;
  const calls = [];
  window.api.startStream = async (requestId, userId, message) => {
    calls.push({ requestId, userId, message });
    return { ok: true };
  };

  const input = doc.getElementById('message-input');
  input.value = '在吗';
  window.sendMessage();
  await tick();
  await tick();
  assert.equal(calls.length, 1);

  window.handleStreamEvent({
    requestId: calls[0].requestId,
    type: 'error',
    code: 'model_unavailable',
    message: '模型暂时没有响应',
  });

  const errorBox = doc.querySelector('#messages .stream-error');
  assert.ok(errorBox);
  assert.match(errorBox.textContent, /刚才没接上/);
  assert.equal(doc.querySelectorAll('#messages .message.user').length, 1);
  assert.equal(doc.getElementById('typing-indicator'), null);

  errorBox.querySelector('.retry-btn').click();
  await tick();
  await tick();

  assert.equal(calls.length, 2);
  assert.equal(calls[1].message, '在吗');
  assert.equal(doc.querySelectorAll('#messages .message.user').length, 1);
  assert.equal(doc.querySelector('#messages .stream-error'), null);
});

test('中文输入法组合态 Enter 不触发发送，普通 Enter 正常发送', async () => {
  const dom = createApp();
  const { window } = dom;
  const input = window.document.getElementById('message-input');
  let calls = 0;
  window.api.startStream = async () => {
    calls += 1;
    return { ok: true };
  };

  input.value = 'nihao';
  const composing = new window.KeyboardEvent('keydown', {
    key: 'Enter',
    bubbles: true,
    cancelable: true,
  });
  Object.defineProperty(composing, 'isComposing', { value: true });
  input.dispatchEvent(composing);
  await tick();
  assert.equal(calls, 0);

  const normal = new window.KeyboardEvent('keydown', {
    key: 'Enter',
    bubbles: true,
    cancelable: true,
  });
  input.dispatchEvent(normal);
  await tick();
  assert.equal(calls, 1);
});
