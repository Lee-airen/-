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

const editable = {
  id: 'fact1', source: 'fact', origin: 'user_message', slot: 'hobby',
  value: '骑车', memory: '喜好：骑车', edit_version: 'version-1',
};

const settle = () => new Promise(resolve => setImmediate(resolve));

function openEditor(window, value, kind) {
  const doc = window.document;
  doc.querySelector('.memory-edit').click();
  const form = doc.querySelector('.memory-editor');
  const input = form.elements.namedItem('value');
  input.value = value;
  input.dispatchEvent(new window.Event('input', { bubbles: true }));
  assert.ok(form.querySelector('[type=submit]').disabled);
  form.querySelector('[value="' + kind + '"]').click();
  return form;
}

test('只为普通事实提供修改，预览只显示文本，取消不写入', async t => {
  const { window } = createApp([editable, { id: 'year', memory: '年份：2027', source: 'fact' },
    { id: 'event', memory: '明天排练', source: 'fact' }, { id: 'semantic', source: 'mem0' }]);
  t.after(() => window.close());
  await window.loadMemories();
  assert.equal(window.document.querySelectorAll('.memory-edit').length, 1);
  const form = openEditor(window, '<b>骑马</b>', 'corrected');
  assert.equal(form.querySelector('output').textContent, '预览　骑车 → <b>骑马</b>');
  assert.equal(form.querySelector('b'), null);
  assert.match(form.textContent, /不作为过去的经历/);
  form.querySelector('button[type=button]').click();
  assert.equal(window.document.querySelector('.memory-editor'), null);
  assert.equal(window.document.querySelector('.memory-delete').disabled, false);
});

test('现在变了提交版本和新值，只提交一次并刷新来源', async t => {
  const items = [{ ...editable }];
  const { window } = createApp(items);
  t.after(() => window.close());
  const requests = [];
  window.api.editMemory = async (...args) => {
    requests.push(args);
    items[0] = { ...editable, id: 'fact2', value: '游泳', memory: '喜好：游泳', edit_kind: 'superseded' };
    return { status: 'ok' };
  };
  await window.loadMemories();
  const form = openEditor(window, '  游泳  ', 'superseded');
  assert.match(form.textContent, /保存时起生效/);
  const submit = form.querySelector('button[type=submit]');
  submit.click();
  submit.click();
  await settle();
  assert.deepEqual(JSON.parse(JSON.stringify(requests)), [['default_user', 'fact1',
    { value: '游泳', kind: 'superseded', version: 'version-1' }]]);
  assert.equal(window.document.querySelector('.memory-text').textContent, '喜好：游泳');
  assert.match(window.document.querySelector('.memory-meta-source').textContent, /手动更新/);
});

test('保存失败保留输入，冲突时重新读取且不覆盖新值', async t => {
  const items = [{ ...editable }];
  const { window } = createApp(items);
  t.after(() => window.close());
  await window.loadMemories();
  const form = openEditor(window, '爬山', 'corrected');
  window.api.editMemory = async () => ({ status: 'error', message: '保存失败' });
  form.querySelector('button[type=submit]').click();
  await settle();
  assert.equal(form.querySelector('[role=alert]').textContent, '保存失败');
  assert.equal(form.elements.namedItem('value').value, '爬山');
  assert.equal(window.document.querySelector('.memory-text').textContent, editable.memory);
  window.api.editMemory = async () => {
    items[0] = { ...editable, memory: '喜好：跑步', value: '跑步' };
    return { status: 'conflict' };
  };
  form.querySelector('button[type=submit]').click();
  await settle();
  assert.equal(window.document.querySelector('.memory-text').textContent, '喜好：跑步');
  assert.equal(window.document.querySelector('.memory-editor'), null);
});

test('版本冲突后若读取失败，明确提示未保存，不能声称已刷新', async t => {
  const { window } = createApp([editable]);
  t.after(() => window.close());
  await window.loadMemories();
  let message;
  window.alert = text => { message = text; };
  window.api.editMemory = async () => ({ status: 'conflict' });
  window.api.getMemories = async () => { throw new Error('offline'); };
  openEditor(window, '游泳', 'corrected').querySelector('button[type=submit]').click();
  await settle();
  assert.match(message, /未保存/);
  assert.doesNotMatch(message, /已重新读取/);
  assert.match(window.document.querySelector('#memory-list').textContent, /加载失败/);
});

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

test('记忆面板展示待跟进事项、来源及更新时间', async () => {
  const dom = createApp([{id: 'event', source: 'fact', origin: 'user_message',
    memory_type: 'follow_up', memory: '约定：等比赛结束再告诉你', updated_at: 1798459200}]);
  await dom.window.loadMemories();
  const item = dom.window.document.querySelector('.memory-item');
  assert.match(item.querySelector('.memory-meta-source').textContent, /^待跟进 · 对话原话 · 更新于 /);
  assert.match(item.querySelector('.memory-text').textContent, /等比赛结束再告诉你/);
});

test('记录时间格式无效或缺失时只省略时间，不显示错误文本', () => {
  const dom = createApp([]);
  const { window } = dom;
  assert.equal(window.formatMemoryRecordedAt('2026-12-22T18:24:56+08:00'), '12-22 18:24');
  assert.equal(window.formatMemoryRecordedAt(''), '');
  assert.equal(window.formatMemoryRecordedAt('not-a-date'), '');
  assert.equal(window.formatMemoryRecordedAt(undefined), '');
});

test('手机重试保留轮次，失效后重新发送同一句会创建新轮次', async (t) => {
  const mobile = fs.readFileSync(path.resolve(__dirname, '../../backend/mobile.html'), 'utf8');
  const { window } = new JSDOM(mobile, { url: 'http://localhost/m?user=u1', runScripts: 'outside-only' });
  t.after(() => window.close());
  const calls = [];
  window.TextDecoder = TextDecoder;
  window.fetch = async (url, opts) => {
    if (url !== '/api/chat/stream') return { ok: true, json: async () => ({ messages: [] }) };
    calls.push(JSON.parse(opts.body));
    const code = calls.length === 1 ? 'model_unavailable' : 'turn_unavailable';
    return new Response('data: ' + JSON.stringify({ error: { code, message: '失败' } }) + '\n\n');
  };
  window.eval(window.document.querySelector('script').textContent);
  const send = async () => {
    window.document.querySelector('#input').value = '在吗';
    window.document.querySelector('#send').click();
    await new Promise(resolve => setImmediate(resolve));
  };
  await send();
  const button = window.document.querySelector('#btn-retry');
  button.click();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(button.hidden, true);
  await send();
  assert.ok(calls[0].turn_id);
  assert.equal(calls[0].turn_id, calls[1].turn_id);
  assert.notEqual(calls[0].turn_id, calls[2].turn_id);
  assert.deepEqual(calls.map(c => c.retry), [false, true, false]);
});

test('手机记忆面板展示元数据，确认删除后重新读取', async (t) => {
  const mobile = fs.readFileSync(path.resolve(__dirname, '../../backend/mobile.html'), 'utf8');
  const dom = new JSDOM(mobile, { url: 'http://localhost/m?user=u1', runScripts: 'outside-only' });
  const { window } = dom;
  t.after(() => window.close());
  let removed = false;
  const calls = [];
  window.fetch = async (url, opts) => {
    if (opts.method === 'DELETE') {
      calls.push(url);
      removed = true;
    }
    return { ok: true, json: async () => ({ status: 'ok', messages: [], memories: removed ? [] :
      [{ id: 'm1', memory: '偏好：下棋', memory_type: 'preference', origin: 'user_message', updated_at: 1798459200 }] }) };
  };
  window.eval(window.document.querySelector('script').textContent);
  window.document.querySelector('#btn-memory').click();
  await new Promise(resolve => setImmediate(resolve));
  const item = window.document.querySelector('.mem-item');
  assert.match(item.textContent, /下棋.*偏好 · 对话原话 · 更新于/);
  window.confirm = () => false;
  item.querySelector('button').click();
  assert.deepEqual(calls, []);
  window.confirm = () => true;
  item.querySelector('button').click();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(calls, ['/api/memories/u1/m1']);
  assert.equal(window.document.querySelector('.mem-item'), null);
});
