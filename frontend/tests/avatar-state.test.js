'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');
const { diffChatState, expressionForMood, expressionPosition } = require('../renderer/live2d.js');

test('打字指示出现时进入思考状态', () => {
  assert.deepEqual(diffChatState(2, 2, true, '', ''), { count: 2, action: 'thinking' });
});

test('新的机器人回复进入说话状态', () => {
  assert.deepEqual(diffChatState(1, 2, false, '你好呀', '你好'), { count: 2, action: 'talking' });
});

test('清空对话后消息数下降会重置计数', () => {
  assert.deepEqual(diffChatState(5, 0, false, '', ''), { count: 0, action: 'idle' });
});

test('清空对话后仍能响应新回复（回归）', () => {
  const cleared = diffChatState(5, 0, false, '', '');
  const next = diffChatState(cleared.count, 1, false, '我在呢', '');
  assert.equal(next.action, 'talking');
  assert.equal(next.count, 1);
});

test('流式输出时消息条数不变但文本变长仍算说话', () => {
  assert.deepEqual(diffChatState(2, 2, false, '我正在说', '我正'), { count: 2, action: 'talking' });
});

test('无变化时不切换状态', () => {
  assert.deepEqual(diffChatState(2, 2, false, '一样', '一样'), { count: 2, action: null });
});

test('心情映射到立绘表情，未知心情回退为 neutral', () => {
  assert.equal(expressionForMood('calm'), 'neutral');
  assert.equal(expressionForMood('happy'), 'smile');
  assert.equal(expressionForMood('gentle'), 'smile');
  assert.equal(expressionForMood('playful'), 'wink');
  assert.equal(expressionForMood('shy'), 'surprise');
  assert.equal(expressionForMood('worried'), 'sad');
  assert.equal(expressionForMood('tired'), 'sad');
  assert.equal(expressionForMood('upset'), 'neutral');
  assert.equal(expressionForMood('unknown-mood'), 'neutral');
});

test('表情名换算成 3×2 贴图的 background-position 百分比', () => {
  const grid = { cols: 3, rows: 2 };
  const map = { neutral: 0, smile: 1, talk: 2, surprise: 3, sad: 4, wink: 5 };
  assert.deepEqual(expressionPosition('neutral', grid, map), { x: 0, y: 0 });
  assert.deepEqual(expressionPosition('talk', grid, map), { x: 100, y: 0 });
  assert.deepEqual(expressionPosition('surprise', grid, map), { x: 0, y: 100 });
  assert.deepEqual(expressionPosition('wink', grid, map), { x: 100, y: 100 });
  assert.deepEqual(expressionPosition('missing', grid, map), { x: 0, y: 0 });
});

test('立绘模式：没有 moc3 模型时不加载运行时脚本，setMood 切换表情贴图', async () => {
  const rendererDir = path.resolve(__dirname, '..', 'renderer');
  const html = fs.readFileSync(path.join(rendererDir, 'index.html'), 'utf8');
  const live2dSource = fs.readFileSync(path.join(rendererDir, 'live2d.js'), 'utf8');
  const config = JSON.parse(fs.readFileSync(path.join(rendererDir, 'avatar-config.json'), 'utf8'));

  const dom = new JSDOM(html, {
    url: 'http://localhost/',
    runScripts: 'outside-only',
    pretendToBeVisual: true,
  });
  const { window } = dom;
  const requested = [];
  window.fetch = async (url) => {
    requested.push(String(url));
    if (String(url).includes('avatar-config.json')) {
      return { ok: true, json: async () => config };
    }
    return { ok: false };
  };

  window.eval(live2dSource);
  await new Promise((resolve) => setTimeout(resolve, 30));

  assert.equal(window.XiaoXingAvatar.mode(), 'portrait');
  assert.equal(requested.some((url) => url.includes('pixi.min.js')), false);
  assert.equal(requested.some((url) => url.includes('cubism')), false);

  const expr = window.document.getElementById('avatar-expression');
  window.XiaoXingAvatar.setMood('shy');
  assert.equal(expr.classList.contains('is-visible'), true);
  assert.equal(expr.dataset.expression, 'surprise');
  assert.equal(expr.style.backgroundPosition, '0% 100%');

  window.XiaoXingAvatar.setMood('calm');
  assert.equal(expr.classList.contains('is-visible'), false);
  assert.equal(expr.dataset.expression, 'neutral');

  window.close();
});
