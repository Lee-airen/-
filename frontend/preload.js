/**
 * 预加载脚本 - 在渲染进程中安全暴露 IPC 接口
 */
const { contextBridge, ipcRenderer } = require('electron');

// 暴露安全的 API 给前端页面
contextBridge.exposeInMainWorld('api', {
  // 发送消息（非流式，等待完整回复）
  sendMessage: (userId, message, turnId, retry) =>
    ipcRenderer.invoke('chat:send', { userId, message, turnId, retry }),

  // 获取开场白
  getGreeting: (userId) =>
    ipcRenderer.invoke('chat:greeting', userId),

  // 清空对话历史
  clearHistory: (userId) =>
    ipcRenderer.invoke('chat:clear', userId),

  // 健康检查
  healthCheck: () =>
    ipcRenderer.invoke('health:check'),

  // ===== 记忆管理 API =====

  // 获取所有记忆
  getMemories: (userId) =>
    ipcRenderer.invoke('memory:get', userId),

  editMemory: (userId, memoryId, edit) =>
    ipcRenderer.invoke('memory:edit', userId, memoryId, edit),

  // 删除单条记忆
  deleteMemory: (userId, memoryId) =>
    ipcRenderer.invoke('memory:delete', userId, memoryId),

  // 清空所有记忆
  clearMemories: (userId) =>
    ipcRenderer.invoke('memory:clear', userId),

  // ===== 界面设置 =====

  // 获取界面设置
  getSettings: (userId) =>
    ipcRenderer.invoke('settings:get', userId),

  // 局部更新界面设置
  updateSettings: (userId, patch) =>
    ipcRenderer.invoke('settings:update', userId, patch),

  // ===== 情绪状态 =====

  getEmotion: (userId) =>
    ipcRenderer.invoke('emotion:get', userId),

  // ===== 主动消息 =====

  // 轮询小星的主动消息（到点才会生成一条，否则 message 为 null）
  pollProactive: (userId) =>
    ipcRenderer.invoke('proactive:poll', userId),

  // ===== 关系进展 =====

  getRelationship: (userId) =>
    ipcRenderer.invoke('relationship:get', userId),

  resetRelationship: (userId) =>
    ipcRenderer.invoke('relationship:reset', userId),

  // ===== 流式对话 =====

  // 发起一次流式请求；结果通过 onStreamEvent 推送，返回值只用于收尾状态
  startStream: (requestId, userId, message, turnId, retry) =>
    ipcRenderer.invoke('chat:stream', { requestId, userId, message, turnId, retry }),

  // 中止本次生成
  abortStream: (requestId) =>
    ipcRenderer.invoke('chat:abort', requestId),

  /**
   * 订阅流式事件。回调只收到纯数据对象，不外泄 IpcRendererEvent，
   * 以维持 contextIsolation 的安全边界。
   * @returns 取消订阅的函数
   */
  onStreamEvent: (callback) => {
    const listener = (_event, payload) => callback(payload);
    ipcRenderer.on('chat:event', listener);
    return () => ipcRenderer.removeListener('chat:event', listener);
  },

  // ===== 短期历史 =====

  getHistory: (userId, limit) =>
    ipcRenderer.invoke('history:get', userId, limit),
});
