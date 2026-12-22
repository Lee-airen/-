'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const rendererDir = path.resolve(__dirname, '..', 'renderer');
const html = fs.readFileSync(path.join(rendererDir, 'index.html'), 'utf8');
const appSource = fs.readFileSync(path.join(rendererDir, 'app.js'), 'utf8');

function createApp(memories) {
  const dom = new JSDOM(html, {
    url: 'http://localhost/',
    runScripts: 'outside-only',
    pretendToBeVisual: true,
  });
  const { window } = dom;
  window.api = {
    getMemories: async () => ({
      memories,
      count: memories.length,
      memory_enabled: true,
      memory_mode: 'fact',
      mem0_requested: false,
      mem0_error: '',
    }),
  };
  window.alert = () => {};
  window.confirm = () => true;
  const originalAdd = window.document.addEventListener.bind(window.document);
  window.document.addEventListener = (type, listener, options) => {
    if (type === 'DOMContentLoaded') return;
    return originalAdd(type, listener, options);
  };
  window.eval(appSource);
  return dom;
}

test('记忆面板展示每条记忆的来源、记录时间和来源原话', async () => {
  const memories = [
    {
      id: 'fact01',
      memory: '计划：准备期末考试',
      slot: 'goal',
      source: 'fact',
      origin: 'user_message',
      recorded_at: '2026-12-22T18:24:56+08:00',
      evidence: '我最近在准备期末考试',
    },
    {
      id: 'fact02',
      memory: '年份：2026',
      slot: 'year',
      source: 'fact',
      origin: 'system_auto',
      recorded_at: '2026-12-18T18:39:30+08:00',
      evidence: '系统自动维护当前年份',
    },
    {
      id: 'mem003',
      memory: '用户喜欢猫',
      slot: 'other',
      source: 'mem0',
    },
  ];
  const dom = createApp(memories);
  const { window } = dom;
  await window.loadMemories();
  const items = [...window.document.querySelectorAll('#memory-list .memory-item')];
  assert.equal(items.length, 3);

  assert.equal(items[0].querySelector('.memory-text').textContent, '计划：准备期末考试');
  const firstMeta = items[0].querySelector('.memory-meta-source');
  assert.equal(firstMeta.textContent, '结构化事实 · 对话原话 · 12-22 18:24');
  assert.equal(firstMeta.title, '来源原话：我最近在准备期末考试');

  const secondMeta = items[1].querySelector('.memory-meta-source');
  assert.equal(secondMeta.textContent, '结构化事实 · 系统维护 · 12-18 18:39');
  assert.equal(secondMeta.title, '来源原话：系统自动维护当前年份');

  const thirdMeta = items[2].querySelector('.memory-meta-source');
  assert.equal(thirdMeta.textContent, 'Mem0 语义');
  assert.equal(thirdMeta.title, '');
});

test('记录时间格式无效或缺失时只省略时间，不显示错误文本', () => {
  const dom = createApp([]);
  const { window } = dom;
  assert.equal(window.formatMemoryRecordedAt('2026-12-22T18:24:56+08:00'), '12-22 18:24');
  assert.equal(window.formatMemoryRecordedAt(''), '');
  assert.equal(window.formatMemoryRecordedAt('not-a-date'), '');
  assert.equal(window.formatMemoryRecordedAt(undefined), '');
});
