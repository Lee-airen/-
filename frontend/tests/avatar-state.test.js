'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { diffChatState } = require('../renderer/live2d.js');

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
