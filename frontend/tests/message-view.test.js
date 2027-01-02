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

test('流式 token 先入队，按节奏逐字展示，flush 后显示完整文本', () => {
  const dom = createApp();
  const { window } = dom;
  const doc = window.document;

  window.addMessage('user', '在吗', '10:00');
  window.startStreamingBubble();
  window.appendToken('你');
  window.appendToken('好');

  const reply = doc.querySelector('#messages .message.bot');
  assert.ok(reply);
  // 拟人节奏：token 到达后先排队，不会瞬间把整段糊在气泡里
  assert.equal(reply.querySelector('.bubble').textContent, '');
  assert.equal(reply.dataset.streaming, '1');
  assert.equal(doc.querySelectorAll('#messages .message.bot').length, 1);

  window.flushPendingStream();
  assert.equal(reply.querySelector('.bubble').textContent, '你好');
  assert.equal(reply.dataset.streaming, '1');

  window.finishStreaming('');
  assert.equal(reply.hasAttribute('data-streaming'), false);
  assert.equal(reply.querySelector('.bubble').textContent, '你好');
});

test('打字停顿：句末 > 逗号 > 普通字，长句停顿更久，积压时自动加速', () => {
  const dom = createApp();
  const { window } = dom;
  const fixed = () => 0.5;   // 固定抖动，便于比较

  const plain = window.computePaceDelay('好', 3, 0, fixed);
  const comma = window.computePaceDelay('，', 3, 0, fixed);
  const sentenceShort = window.computePaceDelay('。', 4, 0, fixed);
  const sentenceLong = window.computePaceDelay('。', 20, 0, fixed);

  assert.ok(plain > 0);
  assert.ok(plain < comma, '逗号后应比普通字停得久');
  assert.ok(comma < sentenceShort, '句末应比逗号停得久');
  assert.ok(sentenceShort < sentenceLong, '句子越长，句末停顿应越久');
  assert.ok(window.computePaceDelay('', 0, 0, fixed) > 0, '开口前有轻微停顿');
  assert.ok(
    window.computePaceDelay('好', 3, 40, fixed) < plain,
    '积压超过阈值时应加速追上'
  );
});

test('开启“减少动效”时流式直接整段显示，不做逐字延迟', () => {
  const dom = createApp();
  const { window } = dom;
  window.applySettings({ reduced_motion: true });
  window.startStreamingBubble();
  window.appendToken('你好');
  window.appendToken('呀');

  const reply = window.document.querySelector('#messages .message.bot');
  assert.equal(reply.querySelector('.bubble').textContent, '你好呀');
  window.finishStreaming('');
});

test('done 到达时等队列按节奏播完再收尾，不截断也不抢跑', async () => {
  const dom = createApp();
  const { window } = dom;
  const doc = window.document;
  let captured = null;
  window.api.startStream = async (requestId) => {
    captured = requestId;
    return { ok: true };
  };

  const input = doc.getElementById('message-input');
  input.value = '在吗';
  window.sendMessage();
  await tick();
  await tick();
  assert.ok(captured);

  window.handleStreamEvent({ requestId: captured, type: 'token', token: '好。' });
  window.handleStreamEvent({ requestId: captured, type: 'done', fullText: '好。' });

  const reply = doc.querySelector('#messages .message.bot[data-streaming="1"]');
  assert.ok(reply);
  // done 已到但字还没播完：保持流式态，气泡暂时为空，不会被整段直接覆盖
  assert.equal(reply.querySelector('.bubble').textContent, '');
  assert.equal(reply.dataset.streaming, '1');

  // 等节奏播完（首字 + 字间 + 句末停顿，余量留足）
  await new Promise((resolve) => setTimeout(resolve, 700));
  assert.equal(reply.querySelector('.bubble').textContent, '好。');
  assert.equal(reply.hasAttribute('data-streaming'), false);
  assert.equal(doc.getElementById('typing-indicator'), null);
  assert.equal(doc.querySelectorAll('#messages .message.bot').length, 1);
});

test('限字失败提示可以沿用原轮次重试', async t => {
  const { window } = createApp();
  t.after(() => window.close());
  const doc = window.document;
  const calls = [];
  window.api.startStream = async (...args) => calls.push(args);
  doc.getElementById('message-input').value = '写一个五字以内的标题';
  await window.sendMessage();
  window.handleStreamEvent({ requestId: calls[0][0], type: 'error',
    code: 'draft_rejected', message: '短稿没有满足要求，可以重试。' });
  assert.match(doc.querySelector('.stream-error').textContent, /短稿/);
  doc.querySelector('.retry-btn').click();
  await tick();
  assert.equal(calls[1][3], calls[0][3]);
  assert.equal(calls[1][4], true);
  assert.equal(doc.querySelectorAll('.message.user').length, 1);
});

test('流式失败显示友好提示，点重试复用上一条用户消息且不重复追加气泡', async () => {
  const dom = createApp();
  const { window } = dom;
  const doc = window.document;
  const calls = [];
  window.api.startStream = async (requestId, userId, message, turnId, retry) => {
    calls.push({ requestId, userId, message, turnId, retry });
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
  assert.ok(calls[0].turnId);
  assert.notEqual(calls[0].requestId, calls[1].requestId);
  assert.equal(calls[0].turnId, calls[1].turnId);
  assert.equal(calls[0].retry, false);
  assert.equal(calls[1].retry, true);
  assert.equal(doc.querySelectorAll('#messages .message.user').length, 1);
  assert.equal(doc.querySelector('#messages .stream-error'), null);
  window.handleStreamEvent({ requestId: calls[1].requestId, type: 'error',
    code: 'turn_unavailable', message: '请重新发送。' });
  assert.equal(doc.querySelector('.retry-btn'), null);
  assert.match(doc.querySelector('.stream-error').textContent, /请重新发送/);
  input.value = '在吗';
  window.sendMessage();
  await tick();
  assert.notEqual(calls[0].turnId, calls[2].turnId);
  assert.equal(calls[2].retry, false);
});

test('多气泡：换行即下一条，最多 3 条，清单行并入同一条，空行忽略', () => {
  const dom = createApp();
  const { window } = dom;
  const parts = (text) => Array.from(window.splitBubbleTexts(text));
  assert.deepEqual(parts('你好呀。'), ['你好呀。']);
  assert.deepEqual(
    parts('\n……你是认真的吗？\n\n是不是我最近哪里让你不舒服了？\n'),
    ['……你是认真的吗？', '是不是我最近哪里让你不舒服了？']
  );
  assert.deepEqual(
    parts('你可以试试这样：\n1. 先放一放\n2. 再想想'),
    ['你可以试试这样：1. 先放一放2. 再想想']
  );
  assert.deepEqual(parts('一\n二\n三\n四'), ['一', '二', '三\n四']);
  const gap = window.bubbleGapDelay();
  assert.ok(gap >= 600 && gap <= 1400, '气泡间停顿应在 0.6–1.4 秒');
});

test('多气泡：小星连发两条时渲染为两个独立气泡（历史回填同样拆分）', () => {
  const dom = createApp();
  const { window } = dom;
  const doc = window.document;
  window.addMessage('bot', '……你是认真的吗？\n是不是我最近哪里让你不舒服了？', '23:58');
  const bots = doc.querySelectorAll('#messages .message.bot');
  assert.equal(bots.length, 2);
  assert.equal(bots[0].querySelector('.bubble').textContent, '……你是认真的吗？');
  assert.equal(bots[1].querySelector('.bubble').textContent, '是不是我最近哪里让你不舒服了？');
  assert.ok(bots[1].classList.contains('group-continued'), '连续两条小星消息应保持同组样式');
});

test('多气泡：流式遇到换行拆成新气泡，最多 3 条，超过的留在最后一条内换行', () => {
  const dom = createApp();
  const { window } = dom;
  const doc = window.document;
  window.startStreamingBubble();
  window.appendToken('……你是认真的吗？\n是不是我最近哪里让你不舒服了？');
  window.flushPendingStream();
  window.finishStreaming('');
  let bots = doc.querySelectorAll('#messages .message.bot');
  assert.equal(bots.length, 2);
  assert.equal(bots[0].querySelector('.bubble').textContent, '……你是认真的吗？');
  assert.equal(bots[1].querySelector('.bubble').textContent, '是不是我最近哪里让你不舒服了？');
  assert.equal(doc.querySelectorAll('[data-streaming="1"]').length, 0);

  // 超过 3 条：第四条并入第三条气泡内换行
  window.startStreamingBubble();
  window.appendToken('一\n二\n三\n四');
  window.flushPendingStream();
  window.finishStreaming('');
  bots = doc.querySelectorAll('#messages .message.bot');
  assert.equal(bots.length, 5);
  assert.equal(bots[4].querySelector('.bubble').textContent, '三\n四');
});

test('多气泡：清单行不拆成气泡，减少动效时同样按换行拆分', () => {
  const dom = createApp();
  const { window } = dom;
  const doc = window.document;
  window.applySettings({ reduced_motion: true });
  window.startStreamingBubble();
  window.appendToken('你可以试试这样：\n1. 先放一放\n2. 再想想');
  window.finishStreaming('');
  const bots = doc.querySelectorAll('#messages .message.bot');
  assert.equal(bots.length, 1);
  const text = bots[0].querySelector('.bubble').textContent;
  assert.ok(text.includes('1. 先放一放'));
  assert.ok(text.includes('2. 再想想'));
});

test('主动消息支持多气泡：先显示第一条，停顿后再弹出第二条', async () => {
  const dom = createApp();
  const { window } = dom;
  const doc = window.document;
  window.api.pollProactive = async () => ({
    message: '知夏，明天面试吧？\n东西都准备好了没，别熬太晚。',
    reason: 'followup',
    emotion: null,
  });
  await window.pollProactive();
  let bots = doc.querySelectorAll('#messages .message.bot');
  assert.equal(bots.length, 1);
  assert.equal(bots[0].querySelector('.bubble').textContent, '知夏，明天面试吧？');

  await new Promise((resolve) => setTimeout(resolve, 1600));
  bots = doc.querySelectorAll('#messages .message.bot');
  assert.equal(bots.length, 2);
  assert.equal(bots[1].querySelector('.bubble').textContent, '东西都准备好了没，别熬太晚。');
});

test('主动消息多气泡在减少动效时直接全部显示', async () => {
  const dom = createApp();
  const { window } = dom;
  const doc = window.document;
  window.applySettings({ reduced_motion: true });
  window.api.pollProactive = async () => ({
    message: '早呀。\n今天也慢慢来，不用急。',
    reason: 'daily',
    emotion: null,
  });
  await window.pollProactive();
  const bots = doc.querySelectorAll('#messages .message.bot');
  assert.equal(bots.length, 2);
  assert.equal(bots[0].querySelector('.bubble').textContent, '早呀。');
  assert.equal(bots[1].querySelector('.bubble').textContent, '今天也慢慢来，不用急。');
});

test('轮询到主动消息时追加为小星气泡，没有消息时不打扰', async () => {
  const dom = createApp();
  const { window } = dom;
  const doc = window.document;
  let payload = { message: null, reason: null, emotion: null };
  window.api.pollProactive = async () => payload;

  await window.pollProactive();
  assert.equal(doc.querySelectorAll('#messages .message.bot').length, 0);

  payload = { message: '突然想起你说的面试，后来怎么样啦？', reason: 'followup', emotion: null };
  await window.pollProactive();
  const bots = doc.querySelectorAll('#messages .message.bot');
  assert.equal(bots.length, 1);
  assert.equal(bots[0].querySelector('.bubble').textContent, '突然想起你说的面试，后来怎么样啦？');
});

test('主动消息并发轮询、重复回执和历史恢复只显示一次', async () => {
  const { window } = createApp();
  let calls = 0;
  window.api.pollProactive = async () => {
    calls++;
    return { message: '早呀。', message_id: 'one' };
  };
  await Promise.all([window.pollProactive(), window.pollProactive()]);
  assert.equal(calls, 1);
  await window.pollProactive();
  window.api.getHistory = async () => ({
    messages: [{ role: 'assistant', content: '早呀。', message_id: 'one' }],
  });
  await window.loadHistory();
  assert.equal(window.document.querySelectorAll('#messages .message.bot').length, 1);
  window.close();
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
