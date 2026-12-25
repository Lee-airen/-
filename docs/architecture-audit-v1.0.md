# 小星 Chatbot 全项目架构与数据流审计报告 V1.0

- 审计日期：2026-12-25
- 审计基线：`main` 分支本地提交 `e5bba18`（含 `1d5244e`；因本机代理 `127.0.0.1` 无法连 GitHub，本地提交待推送）
- 审计范围：`backend/`（运行时模块 21 个、验收框架 12 个、测试 19 个文件）、`frontend/`（Electron 主进程/预加载/渲染层/Live2D/样式）、`backend/mobile.html`、`backend/data/` 真实运行数据（只统计结构与数量，不摘录聊天原文）、`docs/` 与验收记录
- 审计方法：代码与接口清单核对 → 数据文件实证 → 测试与验收记录对照 → 按“是否接入运行时主链 / 是否有真实运行证据”分级
- 结论口径：
  - **已真正实现并投入运行**：接入主链、有接口或持久化/前端入口、有测试或真实数据证据
  - **已实现但未形成有效协作**：代码在、入口在，但没被启用/缺素材/没数据沉淀/与上下游脱节
  - **只是 Prompt 层面模拟**：没有独立状态、校验或执行机制，主要靠系统提示词、样本与少量正则自检约束模型

> **审计后更新（2026-12-25 21:20 之后）**
> - 21:09 主动消息首次真实触发（`proactive_state.json` 已生成，`last_sent_date=2026-12-25`），机制链路已实测跑通；但 `followup` 仍依赖长期记忆事实沉淀（当前每人仅 1 条 `year`）。
> - 发现并修复“兜底模板复读”：`DATING_GREETING_FALLBACKS` 等硬编码兜底句落进历史后被模型照抄（真实历史 347 条中 8 条命中兜底池、4 种句式）；现已给兜底回复打 `source="fallback"` 标记、在模型上下文中替换为占位说明（历史/界面保留原文）、去重窗口 6→40、兜底池扩到 12 条，并在验收汇总增加 `duplicate_reply_turns` 诊断。
> - 本地提交已成功推送（`2690d7c`、`afcb751`）；本报告其余数据快照仍以审计时点为准。

---

## 一、系统全景与数据流

### 1.1 分层架构

```
┌───────────────────────────── 交互层 ─────────────────────────────┐
│ Electron 桌面端                         手机网页版（/m，mobile.html）│
│  renderer/app.js（流式/多气泡/设置/记忆/主动轮询）  同源 HTML+JS      │
│  renderer/live2d.js（立绘⇄Live2D 探测）                             │
│  preload.js（contextIsolation）→ main.js（16 个 IPC + SSE 代理）    │
└───────────────┬───────────────────────────────┬──────────────────┘
                │ IPC（仅主进程持有后端地址）      │ HTTP / SSE（token 口令）
┌───────────────▼───────────────────────────────▼──────────────────┐
│                     接入层：backend/main.py (FastAPI)             │
│  手机口令中间件（局域网需口令，本机回环豁免） / 17 个 HTTP 路由        │
│  /api/chat（非流式兜底） /api/chat/stream（SSE，支持中断）            │
│  /api/memories /api/relationship /api/emotion /api/proactive        │
│  /api/settings /api/history /api/greeting /api/health / /m          │
└───────────────────────────────┬───────────────────────────────────┘
                                ▼
┌───────────────────────── 对话编排层 ChatEngine ────────────────────┐
│ _build_messages：关系候选→分类→情绪 prepare_turn→记忆检索→摘要→     │
│   主动想起(recall_hint)→跨会话接续(handoff_hint)→系统提示词+样本→    │
│   逐轮策略(response_policy)→事实边界→用户消息                       │
│ chat_stream：句级硬约束自检 → 首句不过关整段重写一次 → 违规句丢弃 →   │
│   兜底修复 → 保留换行/多气泡 → 成对落盘历史 → 同步/异步记忆 → 摘要    │
│ chat：非流式同链路；generate_proactive_message：主动消息生成          │
└───────┬───────────────┬───────────────┬───────────────┬──────────┘
        ▼               ▼               ▼               ▼
  人格/表达模块     状态与记忆模块     情绪与关系模块     外部模型
  persona            history_store      emotion_manager   DeepSeek chat
  persona_profile    summary_store      relationship_     （流式/非流式，
  tone_samples       memory_manager      events + store     web_search 工具，
  response_policy    fact_extractor     boundary_guard     小模型分类/抽取/
  moment_state       proactive_recall   persona_state_store 摘要）
  session_handoff    proactive_service  settings_store
        │               │               │
        ▼               ▼               ▼
┌──────────────────────── 存储层 backend/data/（本地 JSON）──────────┐
│ histories.json（default_user 330 条）/ conversation_summaries.json │
│ memory_facts.json（每人 1 条 year）/ emotion_state.json（playful 0.2）│
│ relationship_state.json（dating）/ persona_state.json / settings.json │
│ proactive_state.json（尚未生成）/ chroma_db（空，Mem0 未启用）        │
└───────────────────────────────────────────────────────────────────┘
```

### 1.2 一轮对话的端到端数据流

1. 渲染层 `app.js` 组装用户气泡 → `window.api.startStream` → `preload.js` → `main.js` 的 `chat:stream` IPC → 主进程读取后端 `/api/chat/stream` SSE，按 `requestId` 转发 `token/done/error/aborted` 事件（`abort` 可中断上游）。
2. FastAPI 校验请求 → `ChatEngine.chat_stream`：
   - `_maybe_update_relationship`：仅对关系事件候选句调用小模型分类，高置信且合法迁移才写 `relationship_state`；
   - `emotion_manager.prepare_turn`：规则识别用户情绪 + 心情衰减/事件更新，产出 `emotion_meta`（进提示词 + 回传前端）；
   - `memory_manager.retrieve`：结构化事实按 bigram/槽位提示检索，取最多 8 条（Mem0 语义层仅在启用时追加）；
   - `_history_for_model`：取最近原文 + 60 条触发一次的滚动摘要（后台线程，带 epoch 防清空回写）；
   - `proactive_recall_hint`（旧事主动想起）与 `session_handoff`（跨会话“上次聊到哪”）生成可选提示；
   - 组装 system prompt（固定人格 + 用户资料卡 + 语气样本 + 关系进展 + 此刻参考）、逐轮策略、情绪上下文、权威时间、用户消息；
   - 调 DeepSeek（`deepseek-flash`，temperature 0.8，max_tokens 500，thinking disabled；除纯本地时间外携带 `deepseek_web_search` 工具）。
3. 流式返回：按句切分 → 句级硬约束自检（`fact_overreach`、`low_energy_question`、`dating_greeting_cold` 等）→ 首句违规整段重写一次、已有内容后违规句丢弃、仍不合格走兜底修复 → 保留换行（多气泡）→ SSE 输出。
4. 落盘与后处理：`finally` 中成对写历史（用户 + 规范化后的 assistant 文本，多气泡用换行连接）；规则记忆同步写入；候选门控的小模型记忆补记与 Mem0 写入异步执行；历史达阈值时后台更新摘要。
5. 前端 `app.js` 字符队列按打字节奏展示，遇 `\n` 收尾当前气泡、停顿 0.6–1.4 秒开下一条（最多 3 条，清单行并入，超出并入最后一条）；`done` 等队列播完再收尾；失败走非流式兜底或重试入口。
6. 主动消息独立链路：`app.js` / `mobile.html` 每 60 秒（及窗口可见时）轮询 `GET /api/proactive/{user_id}` → `ProactiveService.plan`（每天最多 1 条、安静时段不发、允许 08:00–22:30、间隔 ≥4h/跟进 ≥1h、daily 按 user+日期确定性分早/晚窗口、followup 取 12h–7d 内未跟进的约定/近期事件）→ `generate_proactive_message` 生成 1–3 条短消息 → 仅追加一条 assistant 历史 → 前端逐条停顿弹出 → 写 `proactive_state.json`。

### 1.3 运行时模块与文件规模

| 层 | 文件 | 行数 |
|---|---|---:|
| 接入 | `backend/main.py` | 336 |
| 编排 | `backend/chat_engine.py` | 1489 |
| 人格/表达 | `persona.py` / `persona_profile.py` / `tone_samples.py` / `response_policy.py` / `moment_state.py` | 322 / 167 / 108 / 517 / 52 |
| 记忆 | `memory_manager.py` / `fact_extractor.py` / `proactive_recall.py` / `session_handoff.py` / `summary_store.py` / `history_store.py` | 896 / 187 / 146 / 135 / 102 / 92 |
| 情绪/关系/边界 | `emotion_manager.py` / `relationship_events.py` / `relationship_state_store.py` / `boundary_guard.py` / `persona_state_store.py` | 575 / 171 / 161 / 63 / 135 |
| 主动/设置/入口 | `proactive_service.py` / `settings_store.py` / `mobile_access.py` | 211 / 128 / 50 |
| 桌面端 | `frontend/main.js` / `preload.js` / `renderer/app.js` / `live2d.js` / `style.css` / `index.html` | 482 / 92 / 1312 / 424 / 1328 / 233 |
| 手机端 | `backend/mobile.html` | 670 |
| 验收 | `backend/acceptance/*.py` | 1940 |

---

## 二、模块状态总表

图例：● 已真正实现并投入运行　◐ 已实现但未形成有效协作　○ 只是 Prompt 层面模拟

| 模块 | 状态 | 运行时接入与证据 |
|---|---|---|
| 流式对话 / SSE / 中断 / 非流式兜底 | ● | `/api/chat/stream`、`main.js` SSE 代理、`app.js` 队列、`sse-parser.js`；测试覆盖停止/首句先到/错误 |
| 多气泡连发（聊天 + 主动消息） | ● | `chat_engine._split_bubbles/_normalize_bubbles_text`、前端 `splitBubbleTexts`/`openNextStreamingBubble`、手机 `showProactiveMessage`；真实回复已出现两行 |
| 短期历史持久化 | ● | `history_store`，`histories.json` 330 条（165 用户 / 165 assistant） |
| 滚动摘要 | ● | `summary_store` + 后台线程，`conversation_summaries.json` 已生成（default_user 577 字） |
| 结构化长期记忆（存储/过期/冲突/检索） | ● | `memory_manager` JSON 持久化 + bigram 检索；但真实沉淀极少（每人仅 1 条 `year`，见 Q2） |
| 小模型记忆补记 | ◐ | `fact_extractor` + 候选门控异步写入已接主链；真实数据几乎无新增事实，候选/门控与规则覆盖需复核 |
| Mem0 语义记忆层 | ◐ | 代码/检索/写入接入点齐全，但 `.env` 未开启、`chroma_db` 为空，实际 `mode=structured`，语义召回未生效 |
| 主动想起旧事 | ◐ | `proactive_recall` 已进策略与 grounding；依赖长期记忆，但真实事实只有 `year`，基本无旧事可想起 |
| 跨会话接续（上次聊到哪） | ● | `session_handoff` 进策略/grounding；已过滤纯确认/纯问时间；有真实数据与验收用例 |
| 关系状态 + 事件分类 | ● | `relationship_state_store`（真实为 dating）+ 候选门控小模型分类；测试覆盖迁移与误升级 |
| 情绪状态（心情/强度/衰减/用户情绪参考） | ● | `emotion_manager` 规则更新 + 进提示词 + 前端 `applyEmotionMeta`；真实 `playful 0.2` |
| 立绘 + 3×2 表情贴图 | ● | `assets/xiaoxing-*.png` + `app.js`/`avatar-state` 映射，前端测试覆盖 |
| Live2D 加载与状态桥 | ◐ | Cubism Core + pixi-live2d-display + 探测逻辑齐全，但无 `models/xiaoxing/*.moc3`，实际走 portrait 兜底 |
| 边界保护（越界冷却） | ● | `boundary_guard` + `persona_state_store.cooldown_turns` 进策略与测试 |
| 人格提示词 + 语气样本 | ● | `persona` / `tone_samples` 注入每轮系统提示词；样本含线上聊天约束；有长度预算测试 |
| 逐轮表达策略 | ● | `response_policy`（寒暄/低能量/道别/退场三分/普通/连发/关系切换/事实边界/最近过短提醒） |
| 输出自检 / 重写 / 兜底 | ● | 句级硬约束正则 + 一次重写 + 兜底修复；验收有重写/兜底诊断 |
| 纯本地时间快答 | ● | `_is_pure_local_time_question` 控制联网工具与提示词；模型仍会生成报时 |
| 联网搜索 | ◐ | 除纯时间外每轮传 `deepseek_web_search` 工具，由模型自行决定调用；无本地调用日志/结果留存/引用核验 |
| 主动消息（触发/状态/接口/轮询） | ◐ | `proactive_service` + `/api/proactive` + 桌面/手机轮询 + 设置开关；但真实 `proactive_state.json` 不存在，未真正发出过 |
| 手机网页版 `/m` + 口令 | ● | `mobile.html` + 中间件；`mobile_test` 用户 20 条真实消息 |
| 设置（字号/动效/头像/发送键/形象/主动消息） | ● | `/api/settings` + 桌面设置面板 + 测试；真实 settings 无 `proactive_enabled` 键（默认开） |
| 验收框架（用例/盲评/采样/自检） | ◐ | 本地可运行（fixed+scene 63、warmth 20、real dev16/holdout8、self-check）；未纳入启动/提交门禁，报告不入库，holdout 未跑 |
| 人格/情绪/共情/事实边界的语义判断 | ○ | 主要靠提示词+样本+少量正则自检，无独立语义评估/事实核验 |
| 退场/独处意图 | ○ | 关键词软标签 + 提示模型结合上下文判断，不是分类器/跨轮状态机 |
| 未完成话头跟踪 / 延迟补发 B | ○（未实现） | 无事件时间抽取、无延迟补发队列；`recent_event` 仅靠小模型补记 |

---

## 三、三个问题的直接回答

### Q1：哪些模块已经真正实现并投入运行？

**结论：交互主链、状态持久化与多气泡/主动消息的“机制层”已经真正跑起来。**

1. **对话主链**：Electron IPC → FastAPI `/api/chat/stream` → `ChatEngine` → DeepSeek 流式 → 句级自检/重写/兜底 → SSE → 前端节奏展示。真实数据 330 条消息、验收 63 条全量回归 pass 27 / fail 0 / error 0、TTFT 约 620ms。
2. **多气泡连发**：后端保留换行 + 规范化，桌面/手机前端换行拆气泡、停顿 0.6–1.4 秒、最多 3 条、清单合并、超限并入最后一条；历史仍存一条 assistant（换行连接）；真实回复与前端测试（48 条）均覆盖。
3. **短期历史 + 滚动摘要**：`histories.json` 330 条；`conversation_summaries.json` 已生成 577 字摘要（60 条阈值后台触发），清空历史有 epoch 防回写。
4. **关系状态与事件分类**：真实 `relationship_state.json = dating`；关系候选 → 小模型分类 → 高置信合法迁移 → 落盘；误升级/失败保持原状态。
5. **情绪状态与前端联动**：`emotion_manager` 规则更新 + 衰减（真实 playful 0.2）→ 进提示词；`/api/emotion` → 前端心情文案与 3×2 表情贴图映射。
6. **边界保护与冷却**：`boundary_guard` + `persona_state_store` 冷却轮数，进入策略并在真实状态文件中存在。
7. **结构化记忆存储/检索/管理**：`memory_facts.json` 可读写、过期裁剪、冲突覆盖、记忆面板增删清；检索为 bigram + 槽位提示（真实数据仅 1 条 `year`，存储链路是通的，但沉淀量见 Q2）。
8. **跨会话接续**：`session_handoff` 已接入并过滤纯确认/纯问时间；真实对话出现过“昨天你说知道了之后……”（当时未过滤，现已修）。
9. **主动消息机制**：`ProactiveService` 的每日上限、安静时段、间隔、确定性早晚窗口、状态落盘、`/api/proactive` 接口、桌面/手机 60 秒轮询、设置开关、多气泡展示全部实现；**但真实数据中 `proactive_state.json` 不存在，尚未产生一次真实主动消息**（见 Q2）。
10. **手机端**：`/m` + 口令中间件 + 移动端流式/多气泡/主动轮询；`mobile_test` 用户 20 条真实消息。
11. **桌面设置/记忆面板/重试/减少动效**：前端测试 48 条覆盖。
12. **验收与自检工具**：`--suite fixed/scene/warmth/real-dev/soak`、`--self-check`、`blind_eval`、真实采样脱敏与 dev/holdout 划分均可运行（属开发期工具，不在运行时主链）。

### Q2：哪些模块已经实现，但还没有形成有效协作？

**结论：最明显的断点在“长期记忆沉淀 → 主动想起/主动消息”这条线，其次是 Mem0、Live2D、联网搜索与验收闭环。**

1. **长期记忆 → 主动想起 / 主动消息跟进（最严重）**
   - 证据：`memory_facts.json` 中 `default_user` 只有 1 条事实（槽位 `year`），`mobile_test` 也只有 1 条 `year`；330 条真实聊天没有沉淀出姓名、城市、学校、喜好、约定、近期事件等可用事实。
   - 后果：`proactive_recall`（主动想起）几乎无素材；`ProactiveService` 的 `followup` 依赖 `agreement/recent_event` 记忆，实际无法触发；小模型补记（`fact_extractor` 候选门控）在真实数据中几乎没产出。
   - 性质：不是代码没接，而是“写入覆盖率/候选门控/规则抽取”与“下游使用”没有形成闭环，属于 Q2。
2. **主动消息服务没有真实运行记录**
   - 证据：`backend/data/proactive_state.json` 不存在；`settings.json` 无 `proactive_enabled` 键（默认开）。
   - 原因：触发依赖客户端在窗口内保持打开并轮询（桌面端/手机页），且 daily 窗口按 user+日期只落在早或晚之一、要求距上条消息 ≥4h；真实使用时间不匹配就没有发出过。
   - 性质：机制已实现，但与真实使用节奏未对齐，尚未验证。
3. **Mem0 语义记忆层**
   - 证据：`.env` 只有 DeepSeek 相关键，无 `XIAOXING_ENABLE_MEM0`；`data/chroma_db` 为空；`MemoryManager.mode` 实际为 `structured`。
   - 后果：检索仅 bigram 关键词匹配，换说法/近义表达召回不到；语义层代码与接入点闲置。
4. **Live2D**
   - 证据：`vendor/` 有 `live2dcubismcore.min.js`、`pixi.min.js`、`pixi-live2d-display`，但 `frontend/renderer/models/` 不存在；`live2d.js` 探测失败走 portrait，立绘+表情贴图生效。
   - 后果：Live2D 模型、口型/动作与情绪联动未生效；系统实际上只有“立绘模式”。
5. **联网搜索**
   - 证据：`_completion_kwargs` 除纯时间外都传 `tools=[{"type":"deepseek_web_search"}]`，但是否调用由模型决定，本地无调用记录/结果缓存/引用落地。
   - 后果：能力不可观测、不可验收，也无法纳入事实边界核验。
6. **摘要与长期记忆 / 主动消息未联动**
   - 证据：摘要只作为 `_history_for_model` 的早期上下文进提示词；记忆抽取、主动想起、主动消息都不读取摘要。
   - 后果：长对话里总结出的事件/情绪不会沉淀为长期事实或后续跟进素材。
7. **验收框架未进入门禁**
   - 证据：`acceptance/` 只能手动跑，报告/盲评表在本地 `acceptance/`（gitignore），holdout 8 条未跑；无 CI/提交钩子。
   - 后果：每次改动靠人工记得跑，容易回归。

### Q3：哪些能力目前只是 Prompt 层面的模拟，尚未成为系统级能力？

**结论：人格、共情/温度、事实边界、退场判断、关系/情绪对表达的影响、主动消息内容、联网行为——大多是“提示词 + 样本 + 少量正则”驱动，没有独立状态机、语义校验或可验证约束。**

1. **人格与口吻**：固定档案 + 语气样本 + 逐轮策略；没有独立人格约束校验（除了长度预算/少量禁词）。回复是否“像小星”靠模型模仿。
2. **情绪价值/共情/主体性**：v5.6 通过策略与样本恢复“该有反应时有反应”，但没有语义评分或在线校验；盲评显示新旧 9:9 持平，温度仍是模型行为而非系统保证。
3. **事实边界（防脑补）**：系统提示词 + 正则自检（`fact_overreach` 等） + 兜底修复；不是 claim 级语义核验，换种说法的脑补可能漏过。
4. **退场/独处意图**：`detect_exit_intent` 只是关键词软标签，最终靠模型结合上下文判断；没有分类器或跨轮状态机（“先不聊了”这类边界表达仍可能误判）。
5. **关系认知对表达的影响**：关系状态存储与迁移是系统级，但“怎么按关系说话”主要靠提示词（如恋人口吻/朋友分寸）；除少量检查外没有行为约束。
6. **情绪对回复的影响**：情绪状态/衰减/用户情绪参考是规则系统级，但影响方式是提示词一句“当前心情：…”，强度 0.2 时几乎只剩标签；用户情绪识别是关键词规则（`detect_user_emotion`），不是语义模型。
7. **长期记忆的“想起与跟进”**：存储/检索是系统级，但“什么时候想起、怎么自然说”是规则 hint + prompt；没有重要性/情绪权重/事件日历，也没有“未完成话头跟踪”与“延迟补发 B”（均未实现）。
8. **主动消息内容**：触发与上限是系统级；内容生成、是否自然、是否像惦记是 prompt；`recent_event/agreement` 依赖小模型抽取，目前真实数据几乎为空。
9. **防提示词注入 / 安全边界**：injection 靠规则第 10 条 + 样本（“你在说什么呀”）；`boundary_guard` 虽是规则状态，但大量边界仍靠提示词。
10. **联网信息**：工具声明给模型，无系统级检索管线/引用/核验。
11. **多气泡/流式节奏**：这一项已经是系统级（协议 + 前端队列 + 历史规范化），不属于 prompt 模拟；同理纯报时的“准确时间”由本地注入保障，但语气仍是 prompt。

---

## 四、数据流中的风险与薄弱点

| 风险 | 现状 | 影响 |
|---|---|---|
| 记忆沉淀率极低 | 330 条真实消息 → 每人 1 条事实 | 主动想起/跟进/个性化几乎失效 |
| 主动消息未实测 | 无 `proactive_state.json` | 机制正确性只在单测验证，真实窗口/间隔/多气泡未验证 |
| 检索仅关键词 bigram | Mem0 未启用 | 换说法召回不到，长期记忆“记了但想不起” |
| 情绪强度低 | playful 0.2 | 情绪上下文对语气影响弱 |
| 提示词膨胀 | dating 主提示词约 4.96k 字，整轮约 6.4k 字 | 成本/TTFT 上升，长上下文注意力稀释 |
| 自检覆盖有限 | 仅少量正则硬约束 | 温度/共情/脑补换说法无法自动拦截 |
| 本地 JSON 明文 | histories/memory/emotion 等 | 隐私数据无加密/备份；多进程并发写无文件锁 |
| 验收靠手动 | 报告不入库、holdout 未跑 | 回归依赖人工记忆 |
| 客户端轮询 | 主动消息需页面/应用打开 | 关闭时无推送，可能错过窗口 |
| 联网不可观测 | web_search 由模型决定 | 无法审计是否查、查了什么 |

---

## 五、建议路线（按投入产出）

**P0：先修协作断点（1–2 天）**
1. 诊断记忆沉淀：统计 330 条真实消息里哪些本应成事实（姓名/城市/学校/喜好/约定/近期事件），检查 `memory_extraction_candidate` 门控与规则槽位覆盖；目标是真实对话能稳定沉淀 ≥5 类事实。
2. 让主动消息真正跑通：提供本地调试触发（不改变线上克制规则）或在窗口内实际验证一次，确认 `proactive_state.json` 写入、每日上限、followup 依赖的事实到位。
3. 明确 Mem0 去留：要么开启并评估召回/成本，要么在文档与健康检查里明确“仅结构化记忆”，避免误以为有语义记忆。
4. Live2D 明确决策：补 `models/xiaoxing/*.moc3` 或把“立绘模式”定为正式形态，避免半启用。
5. 摘要联动：把摘要里的事件/偏好/约定纳入记忆抽取候选（不是直接当事实，仍走门控）。

**P1：把关键 prompt 能力升级为系统能力（1 周）**
6. 未完成话头/事件跟踪：识别带时间或开放话题（“明天面试”“等会儿告诉你”“周末约电影”）→ 写入带时间事件 → 到期由主动消息跟进；这是“惦记闭环”的核心。
7. 延迟补发 B：回复后 20–90 秒低频补一句（与主动消息共用每日上限/安静时段/可关）。
8. 温度/人格的可验证约束：小模型或人工盲评作为诊断，不做硬拦截；关键场景（退场/拒绝/分手/防注入）保留硬检查。
9. 退场意图升级：从软标签升级为“上下文+历史”的小模型判断（或规则+上一轮状态），明确拒绝/独处不误判。
10. 情绪历史与关系事件记忆：记录重要情绪事件/关系节点，供后续自然引用（仍守事实边界）。

**P2：工程与验收（持续）**
11. 验收脚本化/门禁：`--suite all` + `--suite warmth` + self-check 一键跑；holdout 正式验收后解封使用；盲评常态化。
12. 数据安全：JSON 备份/导出；并发写保护（文件锁或 SQLite）；手机口令避免放 URL（改 header/一次性码）。
13. 可观测性：记录 web_search 调用、重写/兜底次数、主动消息触发日志；成本/TTFT 监控。

**暂不建议**：继续堆提示词小补丁；在记忆沉淀与主动消息未跑通前上语音/Live2D 大改；过早做 Electron 打包/PWA（除非日常使用已受阻）。

---

## 六、附录

### A. HTTP 接口（17 个）

`GET /`（跳转 `/m`）、`GET /m`（手机页）、`GET /api/health`、`POST /api/chat`、`POST /api/chat/stream`、`GET /api/greeting/{user_id}`、`GET /api/history/{user_id}`、`POST /api/history/clear/{user_id}`、`GET /api/memories/{user_id}`、`DELETE /api/memories/{user_id}/{memory_id}`、`DELETE /api/memories/{user_id}`、`GET /api/relationship/{user_id}`、`POST /api/relationship/reset/{user_id}`、`GET /api/emotion/{user_id}`、`GET /api/proactive/{user_id}`、`GET /api/settings/{user_id}`、`PATCH /api/settings/{user_id}`

### B. 桌面 IPC（16 个）

`chat:send`、`chat:greeting`、`chat:clear`、`chat:stream`、`chat:abort`、`health:check`、`history:get`、`memory:get`、`memory:delete`、`memory:clear`、`settings:get`、`settings:update`、`emotion:get`、`relationship:get`、`relationship:reset`、`proactive:poll`

### C. 真实数据快照（`backend/data/`，2026-12-25）

- `histories.json`：`default_user` 330 条（user 165 / assistant 165）；`mobile_test` 20 条
- `conversation_summaries.json`：`default_user` 摘要 577 字（`covered_ts`/`updated_at` 存在）
- `memory_facts.json`：`default_user` 1 条（槽位 `year`）；`mobile_test` 1 条（`year`）
- `emotion_state.json`：`default_user` playful / 强度约 0.20
- `relationship_state.json`：`default_user` = dating
- `persona_state.json`：冷却轮数 0
- `settings.json`：无 `proactive_enabled` 键（走默认开）
- `proactive_state.json`：不存在
- `chroma_db/`：空

### D. 测试与验收现状

- 后端单测：333 条通过（19 个测试文件，约 5370 行）
- 前端单测：48 条通过（6 个测试文件）
- 验收用例：`all`（fixed + scene）63 条，最近 v56 全量 pass 27 / fail 0 / manual 36 / error 0；`warmth` 20 条；`soak` 50 轮长对话；`real-dev` 16 条 / `real-holdout` 8 条（封存）
- 盲评：基线 vs v55（59 条）新 30 / 旧 26 / 双方不合适 3；v5.6 温度改前 vs 改后（评测时 21 条，删除“只回一个嗯”后为 20 条）新 9 / 旧 9 / 重写 2（已重写并定稿）/ 删除 1
- 框架自检：通过

### E. 文档索引

`docs/response-style.md`、`docs/warmth-and-exit.md`、`docs/proactive-messages.md`、`docs/memory-module.md`、`docs/emotion.md`、`docs/relationship-progress.md`、`docs/acceptance.md`、`docs/role-boundaries.md`、`docs/realtime.md`、`docs/mobile-test.md`、`docs/xiaoxing-live2d-spec.md`、`docs/xiaoxing-persona.md`、`docs/context-summary.md`、`docs/memory-quality.md`
