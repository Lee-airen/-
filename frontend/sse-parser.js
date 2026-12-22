/**
 * SSE 分帧解析（纯函数，供 Electron 主进程与单测共用）
 *
 * 为什么需要它：TCP 分片边界和 SSE 帧边界不一致。
 * 一次 read 可能只拿到半帧，也可能粘着好几帧，直接 JSON.parse 必炸。
 * 所以必须缓冲，按 \n\n 切帧，不完整的尾巴留到下一次拼接。
 */

'use strict';

/**
 * @param {string} buffer 累积的原始文本
 * @returns {{frames: Array, rest: string}}
 *   frames: [{type:'token',token}|{type:'done',meta?}] 已完整解析的帧
 *   rest:   尚未收到结束标记的尾巴，调用方下次带进来
 */
function parseSseFrames(buffer) {
  const frames = [];
  const text = String(buffer || '');

  // 按帧分隔符切开；最后一段一定是（可能不完整的）尾巴
  const parts = text.split('\n\n');
  const rest = parts.pop();

  for (const part of parts) {
    if (!part.trim()) continue;

    for (const line of part.split('\n')) {
      // 只认 data: 开头的字段，注释行和 event: 等字段忽略
      if (!line.startsWith('data:')) continue;

      const payload = line.slice(5).trim();
      if (!payload) continue;

      let obj;
      try {
        obj = JSON.parse(payload);
      } catch (e) {
        continue; // 单帧解析失败不影响后续帧
      }

      if (obj && obj.done) {
        const frame = { type: 'done' };
        if (obj.meta !== undefined) frame.meta = obj.meta;
        frames.push(frame);
      } else if (obj && obj.error) {
        // 模型调用失败等错误事件：交给渲染进程显示友好提示与“重试”
        frames.push({
          type: 'error',
          code: (obj.error && obj.error.code) || 'model_unavailable',
          message: (obj.error && obj.error.message) || '',
        });
      } else if (obj && typeof obj.token === 'string') {
        frames.push({ type: 'token', token: obj.token });
      }
    }
  }

  return { frames, rest };
}

// Electron 里以全局函数使用；Node 单测里以模块导出
if (typeof module !== 'undefined' && module.exports) {
  module.exports = { parseSseFrames };
}
