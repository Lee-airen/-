'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { parseSseFrames } = require('../sse-parser.js');

test('解析完整的 token 帧', () => {
  const result = parseSseFrames('data: {"token":"你好"}\n\n');
  assert.deepEqual(result.frames, [{ type: 'token', token: '你好' }]);
  assert.equal(result.rest, '');
});

test('未收到帧结束符时保留尾巴', () => {
  const result = parseSseFrames('data: {"token":"你');
  assert.deepEqual(result.frames, []);
  assert.equal(result.rest, 'data: {"token":"你');
});

test('一次读取中的多个帧都会解析', () => {
  const result = parseSseFrames('data: {"token":"你"}\n\ndata: {"token":"好"}\n\n');
  assert.deepEqual(result.frames.map((f) => f.token), ['你', '好']);
});

test('跨分片的帧可以拼接后解析', () => {
  const first = parseSseFrames('data: {"tok');
  const second = parseSseFrames(first.rest + 'en":"好"}\n\n');
  assert.deepEqual(second.frames, [{ type: 'token', token: '好' }]);
});

test('done 帧会被识别为结束', () => {
  const result = parseSseFrames('data: {"done":true}\n\n');
  assert.deepEqual(result.frames, [{ type: 'done' }]);
});

test('done 帧会保留情绪元数据', () => {
  const result = parseSseFrames('data: {"done":true,"meta":{"mood":"gentle","mood_label":"温柔"}}\n\n');
  assert.deepEqual(result.frames, [{
    type: 'done',
    meta: { mood: 'gentle', mood_label: '温柔' },
  }]);
});

test('忽略非 data 行和坏 JSON，不影响后续帧', () => {
  const result = parseSseFrames('event: message\ndata: not-json\n\ndata: {"token":"ok"}\n\n');
  assert.deepEqual(result.frames, [{ type: 'token', token: 'ok' }]);
});

test('error 帧会被识别为模型失败事件', () => {
  const result = parseSseFrames('data: {"error":{"code":"model_unavailable","message":"模型暂时没有响应"}}\n\n');
  assert.deepEqual(result.frames, [{
    type: 'error',
    code: 'model_unavailable',
    message: '模型暂时没有响应',
  }]);
});
