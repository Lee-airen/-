# 手机端自测指南（同一 Wi-Fi 网页版）

2026-12-22 新增：后端提供手机浏览器可用的聊天页 `/m`，同一 Wi-Fi 下手机直接打开即可测试小星。
手机页与桌面端共用同一套后端、模型、记忆与情绪逻辑，只是界面更简单（没有立绘、设置和关系重置）。

## 一、启动（在电脑上）

先**关闭正在运行的 Electron 窗口**（它会自己启动一个只监听 `127.0.0.1` 的后端并占用 8000 端口），然后在终端里单独启动后端并打开局域网监听：

**PowerShell：**

```powershell
cd C:\Users\lizon\Desktop\ai-chatbot-自用版\backend
$env:XIAOXING_HOST = "0.0.0.0"
$env:XIAOXING_MOBILE_TOKEN = "test1234"
D:\Anaconda3\envs\ai-chatbot\python.exe main.py
```

**cmd：**

```bat
cd /d C:\Users\lizon\Desktop\ai-chatbot-自用版\backend
set XIAOXING_HOST=0.0.0.0
set XIAOXING_MOBILE_TOKEN=test1234
D:\Anaconda3\envs\ai-chatbot\python.exe main.py
```

启动日志会直接打印手机访问地址，例如：

```
手机访问（同一 Wi-Fi）: http://192.168.1.23:8000/m?token=test1234
```

> 电脑本机的 Electron 仍可正常使用：后端已经跑在 127.0.0.1:8000 时，Electron 会直接复用，不会重复启动。

## 二、手机打开

1. 手机连上**和电脑同一个 Wi-Fi**（注意别连到访客网络，部分路由器开了 AP 隔离会互相访问不到）。
2. 手机浏览器打开启动日志里的地址：`http://<电脑局域网IP>:8000/m?token=test1234`。
3. 第一次打开 Windows 可能弹出“Windows 安全中心警报 / 允许 Python 访问网络”，勾选**专用网络**并允许。

如果手机打不开、电脑上 `http://127.0.0.1:8000/m` 能打开：

- 确认手机和电脑在同一网段；在电脑上执行 `ipconfig`，看“无线局域网适配器 WLAN”的 IPv4 地址是否和日志一致；
- 多半是防火墙没放行。用**管理员 PowerShell** 加一条入站规则：

```powershell
New-NetFirewallRule -DisplayName "Xiaoxing Mobile 8000" -Direction Inbound -Protocol TCP -LocalPort 8000 -Profile Private -Action Allow
```

## 三、环境变量说明

| 变量 | 默认 | 作用 |
|---|---|---|
| `XIAOXING_HOST` | `127.0.0.1` | 监听地址；设 `0.0.0.0` 才允许手机/局域网访问 |
| `XIAOXING_PORT` | `8000` | 后端端口；端口被占用时换一个 |
| `XIAOXING_MOBILE_TOKEN` | 空 | 手机访问口令。设置后，非本机请求访问 `/m` 与 `/api/*` 必须带口令（`?token=` 或请求头 `X-Mobile-Token`）；本机回环（Electron/本机浏览器）不受影响。不设置也能用，但同一 Wi-Fi 下任何人都能访问，启动日志会警告 |
| `XIAOXING_DATA_DIR` | `backend/data` | 可选，给手机测试单独指定数据目录，完全隔离桌面端的真实聊天记录与记忆 |

## 四、测试数据隔离

- 手机页默认使用 `user_id = mobile_test`，与桌面端的 `default_user` 分开保存聊天历史、长期记忆、关系进展和心情；页面标题下方的小字 `mobile_test` 点一下可以改成别的测试身份（会记在手机浏览器本地）。
- 想连桌面端同一份聊天记录测试：把身份改成 `default_user` 即可。
- 想彻底不碰真实数据：启动时加 `$env:XIAOXING_DATA_DIR = "C:\...\backend\data_mobile"`。

## 五、手机页能测什么

- 流式回复（逐字展示、句间停顿、停止按钮、失败重试、Enter 发送）；
- 历史回填与空历史时的开场白；清空对话（保留记忆与关系进展）；
- 右上角「记忆」面板：查看小星记住的事实、来源与记录时间（可用来验证记忆补记和“主动想起”）；
- 不包含：立绘/Live2D、情绪徽章、设置面板、关系重置——这些仍只在桌面端测试。

## 六、安全提醒

- 口令只防同一 Wi-Fi 下的误访问，**不要**把 8000 端口通过路由器端口映射或公网隧道直接暴露到互联网；需要外网测试时优先用 Tailscale 等私有网络。
- 测完在终端按 `Ctrl+C` 停掉后端即可；之后正常启动 Electron 不受影响。

## 七、实现位置

- `backend/mobile.html`：自包含手机聊天页（无外部 CDN 依赖）；
- `backend/mobile_access.py`：口令校验纯函数（本机回环豁免）；
- `backend/main.py`：`/m` 页面路由、`/` 重定向、口令中间件、`XIAOXING_HOST/PORT/MOBILE_TOKEN/DATA_DIR` 启动参数；
- `backend/tests/test_mobile_access.py`：口令策略、页面资产、TestClient 端到端用例。
