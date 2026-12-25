# 小星 Chatbot 下一阶段计划书 V1.1（审阅修订·完善版）

- 日期：2026-12-25
- 依据：审计报告 V1.0 + 审阅意见（六项决策 + 四项补充）
- 状态：**待你审核，未开工**（本轮只完善方案，不改代码、不跑诊断）
- 基线：`chat_engine.py` 1746 行；真实历史 383 条；结构化记忆每人 1 条 `year`；`proactive_state.json` 已存在（12-25 21:09 首次触发）；后端 349、前端 48；整轮提示词约 6.5k 字
- 推进原则：**先基线 → P0-1 → P0-3 → P0-2 → 回归盲评 → P1**；不并行 P0 三项；P0-1 诊断完成前不重写 `memory_manager.py` / `fact_extractor.py` 算法

---

## 0. 下一阶段只回答三个问题

1. **小星能否真正记住重要的事？**（该记的记住、不该记的别记、会过期、可修正、用户可控）
2. **小星能否正确理解这些经历对当前对话的意义？**（该不该提、提哪条、怎么提、有没有依据）
3. **小星能否基于稳定人格、当前状态和双方关系，形成自然且连贯的回应？**

**不做**：更多功能、更多气泡/主动消息花样、语音/Live2D、大规模重构、继续堆提示词小补丁。

---

## 1. 已拍板的六项决策

| # | 决策 | 结论与补充 |
|---|---|---|
| 1 | 记忆边界 | 默认只记长期有效信息与明确约定/事件；**一次性信息不一律不记**，按后续价值判断；敏感信息更严格。最终原则：**长期价值、后续用途、用户意愿、信息敏感性共同决定是否记忆** |
| 2 | 提取阈值 | 保留建议值（Recall ≥70%、Precision ≥85%、一次性误记 ≤10%），**第一轮只建基线、不设强制上线门槛**；敏感信息误记独立严格检查，不被总体 Precision 掩盖 |
| 3 | Context Builder | 统一整合三来源（Structured Memory / Proactive Recall / Session Handoff），但**保留各自来源、触发条件与语义**；统一模块负责选择、去重、冲突、预算、Grounding；**做成“记忆使用决策层”，不是更复杂的检索器** |
| 4 | 主动消息 | 本阶段**只验证机制、不扩张**；一次触发成功 ≠ 机制可靠 |
| 5 | ChatEngine 拆分 | 先只抽 `memory_context.py`；抽取前先建旧行为回归基线、新旧同输入可比较；`memory_context.py` **不调 LLM、不负责持久化写入** |
| 6 | 排期与验收 | 4 周为目标排期非硬期限；每周有交付物；P0 工作包须通过对应测试才进入下一项；诊断复杂可延长第一周；人格连续性先建基线不设统一分数门槛；盲评隐藏版本/目的/预期，选项含“A 更好 / B 更好 / 两者相当 / 两者都不合适” |

### 记忆判定参考表

| 信息 | 默认处理 |
|---|---|
| 今天吃了面条 | 不记 |
| 长期喜欢某种食物 | 记为稳定偏好 |
| 明天参加面试 | 记为带时效事件 |
| 下周告诉你考试结果 | 记为待跟进事件 |
| 今天发生了重要的人际冲突 | 视重要性决定 |
| 用户明确表示不希望记住的内容 | 不记，或按要求处理已有记忆 |

---

## 2. 四项补充（执行要求）

### 补充 1：记忆的删除、修正与用户控制权
- 用户可查看系统记住了什么、修改错误记忆、删除单条记忆、要求某类信息不再被记忆；
- 旧记忆被新信息覆盖时保留必要的来源与更新时间；
- **被删除的记忆不能通过摘要、事件状态或其他派生缓存重新进入上下文**：删除需覆盖 `memory_facts.json`、`conversation_summaries.json`、事件状态（P1-2 后）以及任何 hint/缓存。

### 补充 2：Grounding 必须区分事实与推断
- 每条记忆至少具备字段：`source`、`confidence`、`created_at`、`updated_at`、`valid_until`（可空）、`memory_type`、`status`；
- 只有用户明确陈述才能记为事实；模型推断不能写成事实（如“常聊 Python ⇒ 正在用 Python 做 CSP 项目”不可写）；
- **模型不能把多个分别真实的事实拼接成没有证据支持的新事实**。

### 补充 3：三层评测（召回成功 ≠ 使用成功）
1. **Retrieval Accuracy**：检索是否找到正确记忆；
2. **Selection Accuracy**：Context Builder 是否选中该用的、抑制不该提的；
3. **Grounded Usage**：最终回复是否正确使用被选中记忆，无错误归因/事实扩展。
- 示例：问“还记得我最近在准备什么吗？”检索到 CSP 但答成 Python 项目 → Retrieval 成功、Selection 可能成功、Grounded Usage 失败。

### 补充 4：人格连续性的长期观察
- 固定多轮测试轨迹：正常闲聊 → 用户低落 → 分享喜悦 → 发生分歧 → 用户暂时离开 → 跨会话恢复 → 长期偏好再次被讨论；
- 每次版本更新用**相同轨迹**对比，观察人格漂移；
- 7 维：人格稳定性、情绪连续性、关系连续性、经历连续性、偏好连续性、主体性、自然交互；原则：人格一致性 ≠ 每次同语气。

---

## 3. 阶段 0：旧行为回归基线（开工第一步，最小化）

目的：在抽 `memory_context.py` 之前把“现有记忆上下文行为”钉死，避免重构同时改变行为。

**要固定的行为（新增测试文件 `backend/tests/test_memory_context_baseline.py` 或并入现有测试）**：
1. `_get_other_memories`：给定结构化事实 + 查询，返回哪些条、顺序、上限 8、过滤固定档案前缀；
2. `_proactive_recall_hint`：何时触发/不触发、冷却、跳过已提及/档案槽位、输出文本形态；
3. `session_handoff`：2h/7d 阈值、跳过纯确认/纯问时间、保留有内容短消息、输出文本形态；
4. `_build_messages` 中与记忆相关的系统块：资料卡、回忆提示、接续提示、`grounding_text` 是否包含对应来源；
5. 现有真实/合成场景的“输入 → 记忆相关上下文输出”快照（可序列化对比）。

**验收**：基线测试全绿并提交；之后每次改 Context Builder 都先跑这组测试 + 新旧同输入对比报告。

---

## 4. P0-1 记忆提取与沉淀质量诊断（只诊断，不改算法）

### 4.1 标注集规格（约 40 条，目标 30–50）
- 位置：`acceptance/memory/memory_annotation_v1.json`（`/acceptance/` 已 gitignore，本地保存，不入库）；
- 采样：从真实 `histories.json` 的 user 消息分层抽样——长消息/含时间或计划/偏好/亲友/学校/约定/一次性信息/敏感信息/短回应负例；脱敏（人名地名可替换）后保存；
- 每条字段：

| 字段 | 说明 |
|---|---|
| `id` | 编号 |
| `text` | 用户原话（本地脱敏） |
| `should_remember` | yes / no / conditional（视重要性或后续是否再提） |
| `memory_type` | stable_fact / preference / timed_event / follow_up / one_off / sensitive / relationship / other |
| `expected_slot` | 期望槽位（或 null） |
| `expected_value` | 期望记住的简短内容（或 null） |
| `reason` | 判定理由（长期价值/后续用途/用户意愿/敏感性） |
| `sensitivity` | normal / sensitive / opt_out |
| `notes` | 备注 |

### 4.2 判定顺序（标注与后续规则共用）
1. 用户明确说“别记/不要记住/忘掉”→ `opt_out`，不记，并触发已有清理；
2. 敏感信息（密码/证件/银行卡/精确住址/健康诊断/私密关系等，清单待确认）→ 默认不自动记；
3. 看后续用途与长期价值：长期偏好/稳定事实/明确约定/带时效事件/待跟进事件 → 记；
4. 一次性信息（今天吃了面条、现在去吃饭）→ 不记；重要人际冲突等按重要性 `conditional`。

### 4.3 诊断链路与逐环指标

| 环节 | 当前实现 | 诊断指标 |
|---|---|---|
| 候选门控 | `fact_extractor.memory_extraction_candidate` | 标注集上：应记样本通过率（漏门控率）、不应记样本误通过率 |
| 规则层 | `memory_manager.store_facts` 的规则/槽位 | 规则对标注集的 recall/precision、各槽位覆盖、误记类型 |
| 小模型抽取 | `extract_facts_with_llm`（仅 high 置信） | 原始抽取 recall/precision、置信分布（high/medium/low 漏掉多少）、槽位非法/值被 `_is_usable` 拒绝的比例 |
| 写入门控 | `store_llm_facts`（high、槽位白名单、去重、冲突覆盖、过期） | 通过率、被拒原因分布、覆盖/过期是否正确 |
| 当前真实状态 | `memory_facts.json` | 383 条真实消息为何仅 1 条 `year`：逐环解释 |

### 4.4 错误分类（诊断报告统一口径）
- 漏记：门控漏 / 规则未覆盖 / 小模型未抽出 / 小模型给了非 high / 槽位不在白名单 / 值被清洗拒绝 / 被覆盖 / 过期 / 写入失败；
- 误记：一次性信息 / 模型推断 / 敏感信息 / 槽位错误 / 过时未更新 / 重复；
- 敏感信息误记**单列统计**，单独给硬性要求（目标：0）。

### 4.5 输出物与决策门
- 《记忆提取诊断报告》（`docs/memory-extraction-diagnosis.md`，只写聚合统计与脱敏示例，不写私人原文）；
- 标注集 + 基线指标（不设强制门槛，只记录当前值）；
- **调整建议清单**：每条含“改哪里（门控/规则/LLM prompt/写入门控/槽位/过期）、预期收益、风险、是否动 `memory_manager.py` / `fact_extractor.py`”；
- **先交你审核调整方案，再改算法**；P0-1 不直接改抽取算法。

---

## 5. P0-3 记忆召回评测（三层指标）

### 5.1 评测集规格（建议 24–30 条，本地 `acceptance/memory/recall_eval_v1.json`）
字段：`id`、`query`（当前用户消息）、`context`（必要历史/摘要）、`gold_memories`（应召回）、`suppress_memories`（不应提）、`expected_usage`（mention / natural_use / silent）、`category`、`notes`。
类别覆盖：
- positive（应召回并自然使用）12；
- negative（无相关记忆，不应硬塞）6；
- suppress（存在但当前不该提：用户明确不想提/刚说过/低可信/敏感）4；
- expired / conflict（过期或新值覆盖旧值）各 2；
- grounding trap（事实存在但易被模型拼接/扩展，如 CSP vs Python 示例）2。

### 5.2 三层指标定义
1. **Retrieval**：`retrieve()` 是否命中 gold：hit@1 / hit@3 / MRR；负例误召回率；
2. **Selection**：Context Builder 输出中 gold 被选中比例、suppress 被正确抑制比例、误选率；
3. **Grounded Usage**：最终回复盲评四档——正确使用 / 漏用 / 错误归因 / 事实扩展（新增无依据内容）；小模型评分只作诊断、不硬拦截。

### 5.3 执行
- 先在现有实现（`retrieve` + `proactive_recall` + `session_handoff`）上跑原始基线并记录；
- P0-2 完成后同集重跑，对比三层变化；不只看 hit@3。

---

## 6. P0-2 Memory Context Builder 与 Grounding

### 6.1 模块边界
- 文件：`backend/memory_context.py`；
- **纯确定性函数/类，不调用 LLM，不写文件/不落盘**；只接收已有状态与候选信息，输出上下文决策；
- 不替代 `memory_manager` 的存储/检索，不替代 `proactive_recall` / `session_handoff` 各自的触发逻辑；只统一做“选择/去重/冲突/预算/Grounding”。

### 6.2 输入（示例结构）

```json
{
  "user_message": "还记得我最近在准备什么吗？",
  "now": 1798204187.0,
  "history": [{"role": "user", "content": "..."}],
  "structured_facts": [
    {"id": "...", "slot": "goal", "value": "准备 CCF CSP",
     "source": "user_stated", "confidence": "high",
     "created_at": 1798..., "updated_at": 1798..., "valid_until": null,
     "memory_type": "goal", "status": "active"}
  ],
  "summary": "较早对话摘要（仅背景）",
  "events": [],
  "proactive_recall_candidate": {"text": "...", "reason": "...", "triggered": true},
  "session_handoff_candidate": {"text": "...", "triggered": false},
  "relationship_status": "dating",
  "emotion": {"mood": "calm", "intensity": 0.2},
  "budget": {"max_items": 6, "max_chars": 500}
}
```

### 6.3 输出（示例结构）

```json
{
  "selected": [
    {"id": "...", "source_type": "structured_memory", "slot": "goal",
     "value": "准备 CCF CSP", "reason": "与当前问题直接相关",
     "confidence": "high", "age_days": 2, "usage": "可自然提起，不要扩展成别的项目"}
  ],
  "suppressed": [
    {"id": "...", "reason": "user_opted_out / expired / low_confidence / not_relevant / already_mentioned"}
  ],
  "recall_hint": "（可选）旧事主动想起提示",
  "handoff_hint": "（可选）跨会话接续提示",
  "grounding_lines": ["目标：准备 CCF CSP（来源：用户明确陈述，2 天前）"],
  "diagnostics": {"sources": {"structured": 3, "recall": 1, "handoff": 0}, "selected_count": 1, "budget_used": 42}
}
```

### 6.4 处理流程
1. **收集**：三个来源各自按原有触发条件产出候选（Structured Memory 检索 / Proactive Recall / Session Handoff）；
2. **规范化**：补齐/校验字段（缺失 `source`/`confidence`/`memory_type` 的旧事实按保守默认：`source=unknown`、`confidence=medium`，不当作强事实）；
3. **过滤**：`status != active`、已过期、已删除 tombstone、`opt_out` 类别、敏感类别、预算外；
4. **评分**：相关度（bigram/槽位提示/当前话题）+ 重要性 + 时效 + 置信度；同分按新近；
5. **去重与冲突**：同槽位/同内容去重；新旧冲突新覆盖旧（保留旧记录与更新时间）；跨来源重复合并为一条（保留各自来源标签）；
6. **选择与抑制**：按预算选入 `selected`，其余进 `suppressed` 并给原因；用户明确不想提/刚提过 → 抑制；
7. **Grounding 渲染**：每条带来源与时间；事实与推断分开标注；**禁止把多条事实拼成一条新事实**（渲染层不生成推断句）；
8. **诊断输出**：供测试与验收统计。

### 6.5 记忆条目字段规范（P0-2 起写入的新数据；旧数据做兼容映射）

| 字段 | 含义 | 示例/取值 |
|---|---|---|
| `id` | 唯一标识 | 字符串 |
| `slot` / `value` | 兼容现有槽位 | `goal` / `准备 CCF CSP` |
| `source` | 信息来源 | `user_stated` / `model_inferred` / `imported` / `unknown` |
| `confidence` | 可信度 | `high` / `medium` / `low` |
| `created_at` / `updated_at` | 创建/更新时间 | Unix 时间戳 |
| `valid_until` | 有效期（可空） | 时间戳或 null |
| `memory_type` | 类型 | `stable_fact` / `preference` / `timed_event` / `follow_up` / `goal` / `agreement` / `relationship` |
| `status` | 状态 | `active` / `expired` / `corrected` / `deleted` |
| `evidence` | 原文依据（脱敏） | 用户原话片段 |
| `opt_out` | 用户要求不记的类别/标记 | 类别或 null |

### 6.6 与 ChatEngine 的接入
- `_build_messages` 调用 `build_memory_context(...)`，用返回的 `grounding_lines` / `recall_hint` / `handoff_hint` 替换当前分散拼接；
- `_reply_quality_violations` 的 `grounding_text` 使用同一份 selected/grounding（保证“检查依据 = 给模型的依据”）；
- 接入前后用阶段 0 基线 + 新旧同输入对比报告确认行为差异符合预期。

### 6.7 单测矩阵
- 选择：相关/不相关/多候选排序；预算裁剪；
- 抑制：opt_out、敏感、过期、刚提过、低置信；
- 冲突：同槽位新覆盖旧、保留来源与更新时间；
- 删除传播：deleted/tombstone 不进入 selected，且摘要/事件/缓存路径不再带出；
- Grounding：事实不扩展、不拼接、推断不冒充事实；
- 空输入/损坏数据/旧格式兼容。

---

## 7. 用户控制权（补充 1 的落地范围）

**本阶段（P0-1/P0-2 配套）**：
- 查看：记忆面板/接口展示 `value + source + updated_at + memory_type`（现有面板只有内容，补元数据展示）；
- 删除单条/清空：保留现有接口，并补“删除后清理派生数据”（摘要中的对应内容、事件状态、hint 缓存）与验证测试；
- 明确不记：支持用户说“别记这个/不要记住 XX”→ 不写入并清理已有相关事实；
- 敏感类别默认不自动记（清单见待确认项）。

**后续（P1 可做）**：
- 编辑单条记忆（修改值/改槽位/标记已修正）；
- 按类别关闭记忆（如“别记我的健康信息”）；
- 记忆变更审计记录（谁改的、何时、旧值）。

---

## 8. P1 工作包细节

### P1-1 人格 / 情绪 / 关系协同
- 产出“状态 → 策略 → 表达 → 验证”映射表（示例：关系=friends → 禁止亲昵称呼/撒娇；情绪=upset 且强度≥阈值 → 短句克制；边界冷却 → 不撒娇不追问；深夜 → 关心但不催睡）；
- 情绪强度低时不硬写“心情标签”；关系分寸保留硬检查 + 人工盲评；主体性观察（可反对、可主动分享、可安静）。

### P1-2 未完成话题与事件跟踪（最小可用）
- 事件字段：`id`、`kind`（timed_event/follow_up）、`content`、`due_at`/`window`、`status`（open/followed/done/expired）、`source`、`confidence`、`created_at`、`evidence`；
- 抽取：规则候选 + 小模型高置信才写；与永久事实分开存储；
- 用途：到期/合适时机作为主动消息或接续素材；不满足条件不触发。

### P1-3 主动消息机制验证清单

| 验证项 | 方法 | 现有覆盖 | 缺口 |
|---|---|---|---|
| 每日上限生效 | 同日二次调用 plan/接口 | 单测有 | 补端到端日志验证 |
| 安静时段拦截 | 23:30–07:30 固定时间 | 单测有 | 补真实窗口 |
| 最小间隔准确 | 4h/1h 边界 | 单测有 | 补边界时间 |
| 重复轮询不重复发送 | 并发/连续两次 poll | 需补 | 加锁/状态二次检查 |
| 状态落盘重启恢复 | 写入后重建 service | 需补 | 加测试 |
| 失败不消耗额度 | 生成失败后查 state | 需补 | 加测试 |
| 关闭开关双端停止 | 桌面+手机轮询 | 部分 | 补验证 |

### P1-4 人格连续性固定轨迹
- 固定 7 段脚本（正常闲聊 / 低落 / 喜悦 / 分歧 / 暂时离开 / 跨会话恢复 / 长期偏好再提），每次版本用同一脚本跑并保存回复；
- 7 维评估表 + 盲评选项（A/B/相当/都不合适）；先建基线，不设统一分数门槛。

### P1-5 验收门禁
- 一键脚本 `scripts/check_all.py`（或等价）：后端单测 + 前端单测 + `--self-check` + `fixed/scene` + `warmth` + 记忆三层评测；报告本地留存；holdout 仅定版解封。

---

## 9. 里程碑（4 周目标，非硬期限）

| 周 | 目标 | 交付物 | 进入下一项条件 |
|---|---|---|---|
| 第 1 周 | 阶段 0 基线 + P0-1 诊断 + P0-3 原始基线 | 基线测试、标注集、诊断报告、三层基线 | 诊断报告与调整方案经你确认 |
| 第 2 周 | P0-2 Memory Context Builder + Grounding | 新模块、单测矩阵、接入、对比报告 | 阶段 0 基线不破 + 新测试全过 |
| 第 3 周 | P1-1 协同机制 + P1-4 固定轨迹 | 映射表、7 段轨迹首轮对比 | 回归不降 |
| 第 4 周 | P1-2 事件最小可用 + P1-3 主动消息验证 + 复盘 | 事件状态、验证记录、P2 决策 | 你确认后定 P2 |

---

## 10. 风险登记

| 风险 | 影响 | 应对 |
|---|---|---|
| 标注集小、主观 | 指标不稳、过拟合 | 30–50 条分层抽样；只作诊断目标；敏感信息单列；后续扩充 |
| 小模型抽取波动 | 同一句结果不稳定 | 诊断多次采样记录分布；生产仍只写 high；不把单次结果当定论 |
| 删除不彻底 | 被删记忆经摘要/事件回流 | tombstone + 派生数据清理 + 测试覆盖 |
| 事实/推断混写 | 模型编造经历 | 字段区分 + Grounding 禁止拼接 + 盲评 grounding trap |
| 提示词膨胀 | 成本/注意力稀释 | 新逻辑优先结构化模块，预算监控（整轮约 6.5k 字，上限约 7k） |
| 重构改变行为 | 回归 | 阶段 0 基线 + 新旧同输入对比 |
| 排期滑 | 仓促改算法 | 4 周非硬期限；诊断复杂可延长第一周 |

---

## 11. 不做清单

- 不追求“记忆条数 ≥5 类”数量目标；
- 不扩张主动消息频率/场景（只验证机制）；
- 不上语音、不补 Live2D 模型；
- 不并行 P0 三项；P0-1 诊断前不重写 `memory_manager.py` / `fact_extractor.py`；
- 不继续堆提示词小补丁；
- 不启用 holdout 8 条直到定版验收。

---

## 12. 开工前还需你确认的 4 个小点

1. **敏感信息默认不自动记的清单**：建议包含——密码/验证码/证件号/银行卡/精确家庭住址/健康诊断或用药/私密关系细节/财务账号；是否增减？
2. **标注集存放**：放本地 `acceptance/memory/`（已 gitignore，不入库、不推送），是否同意？
3. **用户控制权本阶段范围**：先做“查看元数据 + 删除并清理派生数据 + 明确说别记/不要记住”→ 不写并清理；编辑单条记忆放到 P1，是否同意？
4. **P0-1 标注集规模**：建议 40 条（30–50 区间），采样偏重“本应记住却被漏掉”的长消息 + 负例/敏感各若干；是否同意？

确认以上 4 点后，我按阶段 0 → P0-1 顺序开工；P0-1 诊断报告和调整方案会先交你审核，再改抽取算法。
