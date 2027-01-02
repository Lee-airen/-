# 小星的主动消息 / 惦记（Proactive Messaging）

2026-12-23 新增。目标：让小星从“随叫随到”变成“真的会惦记你”——在合适的时候主动发来一句问候，或跟进你之前提过的约定/近期事件。

**核心原则：克制、可关闭、不打扰。** 宁可少发，也不刷屏。

## 一、什么时候会主动发

| 规则 | 值 |
|---|---|
| 每天上限 | **1 条**（`last_sent_date` 记录在 `data/proactive_state.json`） |
| 安静时段 | 23:30–07:30 不发；允许时段 08:00–22:30 |
| 日常问候窗口 | 按 `user_id + 日期` 确定性分到「早上 08:30–10:30」或「晚上 20:00–22:00」其中一个窗口，同一天不会两个时段都发 |
| 距最后一条对话 | 日常问候需 ≥ 4 小时；跟进旧事需 ≥ 1 小时 |
| 跟进旧事的条件 | 长期记忆里的 `agreement`（约定）或 `recent_event`（近期事件），记录满 12 小时、7 天内、最近 8 条对话没提过、且没跟进过 |
| 开关 | 设置页「主动消息」`proactive_enabled`，默认开启，可随时关闭 |

两种触发按优先级：
1. **followup**：主动想起一件旧事 → “突然想起你之前提过的面试，后来怎么样了？”
2. **daily**：到日常窗口且满足间隔 → 早上/晚上一条简短问候（不固定模板）

## 二、怎么生成与落盘

- `ProactiveService.plan()`（`backend/proactive_service.py`）做确定性判断，不调模型。普通或流式聊天尚在进行时，该用户的轮询保持静默。
- 到点后 `ChatEngine.generate_proactive_message()`：
  - 使用主系统提示词、过滤后的资料卡、运行时时间与主动消息指令。不会附带聊天原文或摘要（`max_tokens=120`，不联网搜索）。
  - 与聊天回复同一套多气泡规则：想分两句时直接换行，**每条单独一行、最多 3 条**；清理引号/空行/清单行（清单行并入上一条）、只取正文，总长 ≤120 字；
  - 空回复、禁用内容、接口失败或涉及暂停事项时不发送，不占用当日额度。轮询提交前再次核对计划、用户活动版本及实际文案。
  - 通过 `_commit_assistant_history()` **只追加一条 assistant 消息**到历史（多条短消息用换行连接，没有对应用户消息），摘要/后续对话都能看到；
- 状态保存在 `data/proactive_state.json`：`last_sent_date`、`last_sent_ts`、`followed_up`（已跟进的记忆 id，最多 50 条）；生成失败/空消息不标记已发送。

## 三、怎么送到界面

- 后端：`GET /api/proactive/{user_id}` → `{"message": str|null, "reason": "daily"|"followup"|null, "emotion": {...}}`；`message` 可能包含换行（1–3 条短消息）；与其它 `/api/*` 一样受手机口令中间件保护（本机回环豁免）。
- 桌面端：`preload.js` 暴露 `window.api.pollProactive(userId)` → 主进程 `proactive:poll` → 后端；`app.js` 在初始化后每 60 秒轮询一次，窗口重新可见时也问一次；`addBotMessageWithPauses()` 把多行消息拆成多个小星气泡，后续气泡停顿 0.6–1.4 秒再弹出（“减少动效”时一次性全部显示）；有消息就更新心情；轮询失败静默忽略。
- 手机页（`backend/mobile.html`）：同样每 60 秒轮询 `/api/proactive/{user_id}`，`showProactiveMessage()` 按行拆成小星气泡并停顿 0.6–1.4 秒依次弹出。
- 只有应用/手机页面开着时才会收到（轮询触发，不做系统级推送、不常驻后台）。

## 四、设置

- `settings_store.DEFAULTS` 新增 `proactive_enabled: True`；
- `PATCH /api/settings/{user_id}` 接受 `proactive_enabled: bool`；
- 桌面设置面板「对话」分组新增「主动消息」开关（`data-toggle-setting="proactive_enabled"`）。

## 五、测试

- `backend/tests/test_proactive_message.py`（12 条）：关闭开关、安静/允许时段、日常窗口确定性、最近对话阻止、跟进旧事选中与只发一次、太新/太旧/刚提过跳过、生成空消息不标记已发、状态落盘重读、真实引擎生成清理与仅追加 assistant 消息、禁用词/空/接口异常兜底、设置默认值与校验；
- `frontend/tests/message-view.test.js`：轮询到主动消息追加小星气泡、无消息不打扰；
- `backend/tests/test_mobile_access.py`：手机页包含 `/api/proactive/` 轮询。

## 六、已知边界

- 主动消息依赖轮询：应用关着时不会发；下次打开时若仍在窗口内且满足间隔，会补发一条（当天仍只一条）。
- `followup` 依赖长期记忆里存在 `agreement`/`recent_event`（来自小模型补记）；没有这类记忆时只剩日常问候。
- 每天上限是全局 1 条（问候与跟进共用），避免同一天既问候又追问。
- 不读取真实聊天数据做训练或统计；状态文件只存在本地 `backend/data/`（已 gitignore）。
