/**
 * Electron 主进程 - 创建窗口、管理后端进程
 */
const { app, BrowserWindow, ipcMain } = require('electron');
const path = require('path');
const fs = require('fs');
const { spawn } = require('child_process');
const { parseSseFrames } = require('./sse-parser.js');

// 后端地址集中在此，换端口只改这一行
const BASE_URL = 'http://127.0.0.1:8000';
const BACKEND_DIR = path.join(__dirname, '..', 'backend');

let mainWindow;
let backendProcess;

// requestId -> { controller: AbortController }
// 用于「停止生成」：按 id 找到对应请求并中止其 fetch
const activeStreams = new Map();

/**
 * 找到可用的 Python。
 * 关键：Windows 上 PATH 里的 `python` 可能是「Microsoft Store 应用执行别名」，
 * 被 spawn 时会直接打印 "Python was not found" 并以 9009 退出，
 * 表现就是前端窗口起来了、后端却没起来。
 * 因此优先使用启动脚本传入的 XIAOXING_PYTHON，其次项目内的虚拟环境。
 */
function resolvePython() {
  const candidates = [
    process.env.XIAOXING_PYTHON,
    path.join(BACKEND_DIR, '.venv', 'Scripts', 'python.exe'),
    path.join(BACKEND_DIR, 'venv', 'Scripts', 'python.exe'),
  ];
  for (const candidate of candidates) {
    if (!candidate) continue;
    try {
      if (fs.existsSync(candidate)) return candidate;
    } catch (_) {
      /* 忽略无权限的路径 */
    }
  }
  return process.platform === 'win32' ? 'python' : 'python3';
}

/**
 * 检查后端是否已经就绪（复用已有服务 / 等待启动完成）
 */
async function backendHealthy() {
  try {
    const response = await fetch(`${BASE_URL}/api/health`, {
      signal: AbortSignal.timeout(1500),
    });
    const data = await response.json();
    return data.status === 'ok';
  } catch (_) {
    return false;
  }
}

/**
 * 启动 Python 后端子进程
 */
function startBackend() {
  if (backendProcess) return;

  const pythonPath = resolvePython();
  console.log(`[Backend] 使用 Python: ${pythonPath}`);

  backendProcess = spawn(pythonPath, ['main.py'], {
    cwd: BACKEND_DIR,
    // windowsHide 必须为 true：否则 Electron 拉起的 Python 会弹出一个黑色控制台窗口
    windowsHide: true,
    stdio: ['pipe', 'pipe', 'pipe'],
    env: {
      ...process.env,
      PYTHONUTF8: '1',
      PYTHONIOENCODING: 'utf-8',
    },
  });

  backendProcess.stdout.on('data', (data) => {
    console.log(`[Backend] ${data.toString().trim()}`);
  });

  backendProcess.stderr.on('data', (data) => {
    console.error(`[Backend Error] ${data.toString().trim()}`);
  });

  backendProcess.on('error', (error) => {
    console.error(`[Backend] 启动失败: ${error.message}`);
    backendProcess = null;
  });

  backendProcess.on('close', (code) => {
    console.log(`[Backend] 进程退出，退出码: ${code}`);
    backendProcess = null;
  });
}

/**
 * 等待后端就绪，最多等待 timeoutMs 毫秒
 */
async function waitForBackend(timeoutMs = 30000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await backendHealthy()) return true;
    await new Promise((resolve) => setTimeout(resolve, 400));
  }
  return false;
}

/**
 * 关闭后端子进程
 */
function stopBackend() {
  if (!backendProcess) return;
  const processToKill = backendProcess;
  backendProcess = null;
  try {
    processToKill.kill();
  } catch (_) {
    /* 进程可能已经退出 */
  }
}

/**
 * 创建主窗口
 */
function createWindow() {
  mainWindow = new BrowserWindow({
    width: 480,
    height: 720,
    minWidth: 380,
    minHeight: 500,
    title: '小星 - AI 聊天',
    icon: path.join(__dirname, 'renderer', 'icon.ico'),
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
    },
    backgroundColor: '#0F131D',
    titleBarStyle: 'hiddenInset',
    frame: process.platform !== 'darwin',
  });

  mainWindow.loadFile(path.join(__dirname, 'renderer', 'index.html'));
}

// ===== IPC 通信 =====

ipcMain.handle('chat:send', async (event, { userId, message, turnId, retry }) => {
  try {
    const response = await fetch(`${BASE_URL}/api/chat`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ user_id: userId, message, turn_id: turnId, retry }),
    });
    if (response.status === 409) return { error: (await response.json()).detail, code: 'turn_unavailable' };
    return await response.json();
  } catch (error) {
    return { error: `无法连接后端: ${error.message}` };
  }
});

ipcMain.handle('chat:greeting', async (event, userId) => {
  try {
    const response = await fetch(
      `${BASE_URL}/api/greeting/${userId}`
    );
    return await response.json();
  } catch (error) {
    return { error: `无法连接后端: ${error.message}` };
  }
});

ipcMain.handle('chat:clear', async (event, userId) => {
  try {
    const response = await fetch(
      `${BASE_URL}/api/history/clear/${userId}`,
      { method: 'POST' }
    );
    return await response.json();
  } catch (error) {
    return { error: error.message };
  }
});

ipcMain.handle('health:check', async () => {
  try {
    const response = await fetch(`${BASE_URL}/api/health`);
    return await response.json();
  } catch (error) {
    return { status: 'error', message: error.message };
  }
});

// ===== 记忆管理 IPC =====

ipcMain.handle('memory:get', async (event, userId) => {
  try {
    const response = await fetch(
      `${BASE_URL}/api/memories/${userId}`
    );
    return await response.json();
  } catch (error) {
    return { error: error.message };
  }
});

ipcMain.handle('memory:edit', async (event, userId, memoryId, edit) => {
  try {
    const response = await fetch(
      `${BASE_URL}/api/memories/${encodeURIComponent(userId)}/${encodeURIComponent(memoryId)}`,
      { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(edit) }
    );
    const result = await response.json();
    if (response.ok && result.status === 'ok') return result;
    return {
      status: response.status === 409 ? 'conflict' : 'error',
      message: result.message || '修改未保存，请检查输入和服务版本。',
    };
  } catch {
    return { status: 'error', message: '没有收到保存结果，请刷新确认。' };
  }
});

ipcMain.handle('memory:delete', async (event, userId, memoryId) => {
  try {
    const response = await fetch(
      `${BASE_URL}/api/memories/${encodeURIComponent(userId)}/${encodeURIComponent(memoryId)}`,
      { method: 'DELETE' }
    );
    if (!response.ok) {
      return { status: 'error', message: `后端返回 HTTP ${response.status}` };
    }
    return await response.json();
  } catch (error) {
    return { status: 'error', message: error.message };
  }
});

ipcMain.handle('memory:clear', async (event, userId) => {
  try {
    const response = await fetch(
      `${BASE_URL}/api/memories/${userId}`,
      { method: 'DELETE' }
    );
    return await response.json();
  } catch (error) {
    return { error: error.message };
  }
});

// ===== 界面设置 IPC =====

ipcMain.handle('settings:get', async (event, userId) => {
  try {
    const response = await fetch(
      `${BASE_URL}/api/settings/${encodeURIComponent(userId)}`
    );
    if (!response.ok) {
      return { error: `后端返回 HTTP ${response.status}` };
    }
    return await response.json();
  } catch (error) {
    return { error: error.message };
  }
});

ipcMain.handle('settings:update', async (event, userId, patch) => {
  try {
    const response = await fetch(
      `${BASE_URL}/api/settings/${encodeURIComponent(userId)}`,
      {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(patch || {}),
      }
    );
    if (!response.ok) {
      let message = `后端返回 HTTP ${response.status}`;
      try {
        const data = await response.json();
        if (data && typeof data.detail === 'string') message = data.detail;
      } catch (_) {
        /* 保留 HTTP 状态信息 */
      }
      return { error: message };
    }
    return await response.json();
  } catch (error) {
    return { error: error.message };
  }
});

// ===== 情绪状态 IPC =====

ipcMain.handle('emotion:get', async (event, userId) => {
  try {
    const response = await fetch(
      `${BASE_URL}/api/emotion/${encodeURIComponent(userId)}`
    );
    if (!response.ok) {
      return { error: `后端返回 HTTP ${response.status}` };
    }
    return await response.json();
  } catch (error) {
    return { error: error.message };
  }
});

// ===== 主动消息 IPC =====

ipcMain.handle('proactive:poll', async (event, userId) => {
  try {
    const response = await fetch(
      `${BASE_URL}/api/proactive/${encodeURIComponent(userId)}`
    );
    if (!response.ok) return { message: null, reason: null };
    return await response.json();
  } catch (error) {
    return { message: null, reason: null, error: error.message };
  }
});

// ===== 关系进展 IPC =====

ipcMain.handle('relationship:get', async (event, userId) => {
  try {
    const response = await fetch(
      `${BASE_URL}/api/relationship/${encodeURIComponent(userId)}`
    );
    if (!response.ok) {
      return { error: `后端返回 HTTP ${response.status}` };
    }
    return await response.json();
  } catch (error) {
    return { error: error.message };
  }
});

ipcMain.handle('relationship:reset', async (event, userId) => {
  try {
    const response = await fetch(
      `${BASE_URL}/api/relationship/reset/${encodeURIComponent(userId)}`,
      { method: 'POST' }
    );
    if (!response.ok) {
      return { error: `后端返回 HTTP ${response.status}` };
    }
    return await response.json();
  } catch (error) {
    return { error: error.message };
  }
});

// ===== 短期历史回填 =====

ipcMain.handle('history:get', async (event, userId, limit) => {
  try {
    const response = await fetch(
      `${BASE_URL}/api/history/${userId}?limit=${limit || 40}`
    );
    return await response.json();
  } catch (error) {
    return { error: error.message };
  }
});

// ===== 流式对话（SSE 代理）=====
/**
 * 由主进程读取后端 SSE 流，逐 token 通过 IPC 事件推给渲染进程。
 * 好处：后端地址只存在于主进程，contextIsolation 的安全模型不被打破。
 *
 * 事件负载统一为 { requestId, type, ... }，type ∈ token | done | error | aborted
 */
ipcMain.handle('chat:stream', async (event, { requestId, userId, message, turnId, retry }) => {
  const controller = new AbortController();
  activeStreams.set(requestId, { controller });
  const sender = event.sender;

  const send = (payload) => {
    if (sender.isDestroyed()) return;
    sender.send('chat:event', Object.assign({ requestId }, payload));
  };

  try {
    const response = await fetch(`${BASE_URL}/api/chat/stream`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ user_id: userId, message, turn_id: turnId, retry }),
      signal: controller.signal,
    });

    if (!response.ok) throw new Error(`后端返回 HTTP ${response.status}`);

    const reader = response.body.getReader();
    const decoder = new TextDecoder('utf-8');
    let buffer = '';
    let fullText = '';
    let gotDone = false;
    let gotError = false;

    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;

      // 分片边界不等于帧边界，必须缓冲后交给 parseSseFrames
      buffer += decoder.decode(value, { stream: true });
      const parsed = parseSseFrames(buffer);
      buffer = parsed.rest;

      for (const frame of parsed.frames) {
        if (frame.type === 'token') {
          fullText += frame.token;
          send({ type: 'token', token: frame.token });
        } else if (frame.type === 'done') {
          gotDone = true;
          send({ type: 'done', fullText, emotion: frame.meta || null });
        } else if (frame.type === 'error') {
          // 后端明确告知模型调用失败（超时/网络/服务不可用）
          gotError = true;
          send({ type: 'error', code: frame.code, message: frame.message });
        }
      }
    }

    // 流断了却没收到 done：把已收到的内容当作结果交回去（失败事件除外）
    if (!gotDone && !gotError) send({ type: 'done', fullText });

    if (gotError) return { ok: false, error: 'model_unavailable' };
    return { ok: true, fullText };

  } catch (error) {
    // 点「停止」走这条分支
    if (controller.signal.aborted || (error && error.name === 'AbortError')) {
      send({ type: 'aborted' });
      return { ok: false, aborted: true };
    }
    send({ type: 'error', message: error.message });
    return { ok: false, error: error.message };
  } finally {
    activeStreams.delete(requestId);
  }
});

ipcMain.handle('chat:abort', (event, requestId) => {
  const entry = activeStreams.get(requestId);
  if (!entry) return { ok: false, message: '该请求已经结束了' };
  entry.controller.abort();
  activeStreams.delete(requestId);
  return { ok: true };
});

// ===== 应用生命周期 =====

const gotTheLock = app.requestSingleInstanceLock();

if (!gotTheLock) {
  // 已有实例在运行：直接退出，由已有实例聚焦窗口
  app.quit();
} else {
  app.on('second-instance', () => {
    if (mainWindow) {
      if (mainWindow.isMinimized()) mainWindow.restore();
      mainWindow.show();
      mainWindow.focus();
    }
  });

  app.whenReady().then(async () => {
    // 端口上已有健康的后端就直接复用，避免重复启动抢占 8000 端口
    if (!(await backendHealthy())) {
      startBackend();
      const ready = await waitForBackend(30000);
      if (!ready) {
        console.error('[Backend] 启动超时，窗口仍会打开，请查看 logs/launcher.log 排查');
      }
    }
    createWindow();
  });

  app.on('before-quit', () => {
    stopBackend();
  });

  app.on('window-all-closed', () => {
    stopBackend();
    if (process.platform !== 'darwin') {
      app.quit();
    }
  });

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      createWindow();
    }
  });
}
