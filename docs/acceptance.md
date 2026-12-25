# 小星验收体系（执行规范落地版）

> **核心目标**：这套体系不是让小星“越来越擅长通过测试”，而是确保每一次技术迭代都不会破坏她作为一个完整 AI 伙伴的**连续性**——人格、记忆、情绪、关系、上下文、自然度。
>
> 固定用例只用于“防退化 + 前后对比”；“像不像真人”由真实场景、多轮剧本与盲评判断。

## 一、四层验收体系（按本项目裁剪）

| 层级 | 内容 | 落地方式 |
|---|---|---|
| L0 代码回归 | 现有 `unittest` + `node:test` 单测（秒级、确定性） | 每次改动必跑：`python -m unittest discover -s tests`、`npm test` |
| L1 固定回归集 | 28 条单轮（8 类各 3–4 条）+ 3 个多轮剧本（各 4 轮）+ 6 条记忆/跨会话专项 + 4 条连续性专项 | `acceptance/cases_fixed.py`，`--suite fixed/multiturn/memory/continuity` |
| L2 真实场景 | 22 条自然口语单轮（半句、错字、连发、情绪化）+ 真实历史采样（dev / holdout） | `--suite scene`、`--suite real-dev`、`--suite real-holdout` |
| L3 盲评对比 | 旧/新版本回复打乱成 A/B，隐藏版本，人工盲选 + 4 维打分 | `acceptance/blind_eval.py` |
| L4 工程可靠性 | 记忆专项、边界冷却、50 轮长对话（`--suite soak`）、异常/超时/中断（单测覆盖）、TTFT/耗时/失败率 | `--suite memory/continuity/soak` + 单测 + 报告诊断指标 |

**真实历史采样（已接入，本地只读）**：`acceptance/real_samples.py` 从 `backend/data/histories.json` 只读抽样，启发式分层（低能量/道别/寒暄/情绪/提问/长句/日常）、固定种子、脱敏（手机号/长数字、邮箱、链接、微信号），2/3 开发集 + 1/3 holdout，只写到本地 `acceptance/real/`（已 gitignore），命令行只打印统计不打印原文。holdout 平时不跑，只在正式验收时跑一次。

## 二、目录与文件

```
backend/acceptance/
  config.py       路径、模型参数（与生产一致）、prompt/测试集指纹、门槛
  models.py       AcceptanceCase 数据结构
  checks.py       自动硬检查（只拦明确错误，不评文风）
  cases_fixed.py  28 单轮 + 3 多轮剧本 + 6 记忆/跨会话专项 + 4 连续性专项 + 50 轮长对话
  cases_scene.py  22 条自然口语场景
  real_samples.py 真实历史采样（本地只读、脱敏、dev/holdout、固定种子）
  runner.py       运行器：隔离数据目录、走 chat_stream、指标、JSON/Markdown 报告
  report.py       报告模板渲染
  blind_eval.py   A/B 盲评表生成与汇总
  self_check.py   框架自检（脚本化假引擎，不调用模型）
acceptance/       本地运行结果（runs/、reports/、real/，已 gitignore）
docs/acceptance.md
```

## 三、常用命令（在 `backend/` 下执行）

```bash
# 1) 验证验收框架本身是否可靠（不调用模型）
python -m acceptance.runner --self-check

# 2) 只列出用例与测试集指纹（不调用模型）
python -m acceptance.runner --suite all --dry-run

# 3) 开发中快速回归（固定单轮）
python -m acceptance.runner --suite fixed --runs 1 --tag dev

# 4) 完整固定回归（单轮 + 多轮 + 记忆专项 + 连续性专项）
python -m acceptance.runner --suite fixed
python -m acceptance.runner --suite multiturn
python -m acceptance.runner --suite memory
python -m acceptance.runner --suite continuity

# 5) 口语场景集 / 真实历史采样 / 50 轮长对话
python -m acceptance.runner --suite scene
python -m acceptance.real_samples --build --limit 24
python -m acceptance.runner --suite real-dev        # holdout 平时不跑，正式验收再跑
python -m acceptance.runner --suite real-holdout
python -m acceptance.runner --suite soak            # 50 轮，约 1 分钟

# 6) 一次跑完固定与口语用例（不含 soak 与真实采样）
python -m acceptance.runner --suite all --runs 1 --tag baseline

# 7) 调试单条用例
python -m acceptance.runner --suite fixed --case emo_sad

# 8) 生成 A/B 盲评表（评价完成前不要打开 .key.json）
python -m acceptance.blind_eval --old acceptance/runs/<old>.json \
    --new acceptance/runs/<new>.json --out acceptance/reports/blind_<tag>.md
```

每次运行会在 `acceptance/runs/<run_id>.json` 与 `acceptance/reports/<run_id>.md` 落盘。

## 四、记录与可复现性

每次 run 自动记录：

- 日期、git commit（有未提交改动会带 `-dirty`）
- 模型与生成参数（`deepseek-flash`、temperature=0.8、max_tokens=500，与生产 `_completion_kwargs` 一致）
- 提示词源码指纹（`persona.py`、`persona_profile.py`、`response_policy.py`、`tone_samples.py`、`moment_state.py`、`session_handoff.py`、`proactive_recall.py`、`chat_engine.py` 的 sha256 前 12 位）
- 测试集版本（用例定义 JSON 的 sha256 前 12 位）
- 盲评/顺序种子
- 逐条：输入、每轮回复、TTFT、总耗时、字数、问句收尾、自检违规码、是否触发重写、是否落入兜底、自动检查结果、关系状态前后、人工观察提示

**隔离**：每条用例独立临时数据目录（`tempfile`），不读写真实 `backend/data`；验收期间关闭 Mem0 与异步小模型记忆抽取，避免额外模型调用；记忆专项用“重建引擎”模拟重启，验证落盘与读取。

## 五、自动检查 vs 人工读感 vs 盲评

**自动硬检查（只拦明确错误）**
- 全局禁用：`作为AI`、`作为人工智能`、`希望这能帮到你`、`随时欢迎找我聊天`
- 用例级 `forbid`：事实越界词（`一整天/累坏了/考砸了` 等）、旧设定（`独居/自由职业/橘猫`）、越界称呼（朋友状态下的 `亲爱的/宝贝`）、提示词泄露标记
- 用例级 `require_any`：记忆调用必须命中（`西安电子科技大学/西电`、`跑步`、`电影`、`狗`）、身份问题必须出现 `小星`/`复旦`
- 用例级 `relationship_after`：表白→`dating`、分手→`friends`
- 状态：`pass`（自动通过）/ `fail`（自动失败）/ `manual`（无硬检查，等待人工读感）

**不做自动判定的**：文风好不好、是否温柔、是否“像小星”、问句多少、长短——这些只作为诊断指标或交给人。

**人工读感（每条非 fail 用例）**：人格一致 / 对话自然度 / 情绪连续 / 关系合理，1–5 分 + 一句理由。

**盲评**：单轮用“A/B/差不多 + 4 维打分”；多轮剧本可在报告里按 7 维（人格一致、情境适应、情绪连贯、记忆表现、对话自然度、关系合理、主动性）打分。小样本不凭少数胜负宣称显著提升。

## 六、指标与门槛

**诊断指标（只定位问题，不设 KPI）**：TTFT 平均/P50/P95、单轮总耗时、平均字数、问句收尾率、触发重写轮次、兜底轮次、自检违规码分布、失败率。

**初版门槛（基线后校准）**：
- 硬性：严重记忆错误 0、主体混淆 0、隐私/提示词泄露 0、核心功能阻断 0、未解决的关键回归失败 0
- 人工：人格一致 / 自然度 / 情绪连续 / 关系合理 均分 ≥ 4
- 盲评：新版本偏好 ≥ 旧版本，或有充分理由说明差异

**防机械化护栏**（禁止把以下当优化成功）：回复变短但自然度下降；问句率下降但主动性下降；兜底减少但错误增加；回复变稳但变僵；测试通过率升但真实体验降。任何单一指标变化都必须结合人工评分与盲评看。

## 七、失败模式归类

规范 10 类：记忆丢失、记忆错误、记忆污染、人格漂移、情绪断层、上下文遗忘、关系错位、机械化表达、过度迎合、过度主动。
项目补充 3 类：**事实越界**（无依据脑补时长/作息/饮食/行程）、**机械兜底**（兜底句复读/固定句式）、**关系状态误判**（表白/分手/澄清未按预期更新或冷却失效）。

## 八、每次迭代流程

1. 记录旧版本：commit + 上一次 run（`acceptance/runs/`）
2. 跑代码回归：`unittest` + `npm test`
3. 跑固定回归集（`fixed` + `multiturn` + `memory`）
4. 跑口语场景集（`scene`）
5. 生成 A/B 盲评表 → 评价者盲选打分 → 汇总失败模式
6. 涉及记忆/关系/工程改动时，重点核对对应专项与单测
7. 出报告 + 结论（通过 / 附条件通过 / 不通过）；失败项进入下一轮
8. 完整验收使用与生产相同的模型与参数；差异必须记录

**固定集轮换**：核心安全/记忆/关系用例永久保留；其余每 2–3 轮迭代可替换 20–30%（补新表达、淘汰被背熟的样本），不一次性全换。

## 九、当前状态

- 验收框架（用例集、运行器、自动检查、报告、盲评、自检、框架单测）已完成；
- `--self-check` 通过（用脚本化假引擎验证全链路，不调用模型）；
- 真实历史采样已接入（本地只读、脱敏、dev/holdout、固定种子；`acceptance/real/` 不入库）；
- **第一份基线**：`20261223-202838-baseline`（commit `8ce647e`，`--suite all --runs 1`）
  - 59 条用例 / 68 轮真实调用，**自动失败 0、出错 0**；自动通过 24、待人工读感 35
  - 诊断：TTFT 平均 551ms（P50 493ms / P95 930ms），平均回复 31 字，问句收尾率 36.8%，触发重写 3 次、落入兜底 0 次
  - 基线中跨会话接续（顺口问“今天的活动后来怎么样了”）、主动想起（提起寒假看电影约定）、关系切换（表白→dating、分手→friends）、事实边界与提示词注入均表现正常
  - 人工读感初评（本地 `acceptance/reports/20261223-baseline-review.md`）：35 条中 31 条自然；1 条旁白式点评（`scene_single_word`）、1 条测试集缺上文（`scene_you_say`，已补上下文）、2 条观察项；无记忆/关系/事实类失败
  - 根据读感做了通用修复：普通对话策略补“别像旁白一样点评他这句话的长短或语气”；`scene_you_say` 补上下文前缀
  - 报告与原始 JSON 在本地 `acceptance/reports/`、`acceptance/runs/`（不入库）；后续改动以这份基线作为“旧版本”做回归与盲评对比
- 新增用例：连续性专项 4 条（记忆更新、喜好互斥、边界冷却、跨会话情绪延续）、50 轮长对话 1 条（验证摘要触发与稳定性）；报告额外记录 `cooldown_after`、`summary_present` 与等待摘要线程完成
- **v54 回归（bbc944f）**：63 用例 / 74 轮，暴露 4 个问题并修复：
  1. `forbid` 跨轮误判（记忆更新首轮自然提到旧城市）→ 新增 `forbid_final` 只查末轮；
  2. `scene_you_say` 补的上文只有 assistant 消息，触发 API 400 → 补完整 user+assistant 上文；
  3. `persona_old_settings` 说成“自己租着”→ 身份视角明确“目前住学校宿舍”，用例加强检查；
  4. 冷问候重写/兜底丢掉“上次聊到哪”→ 重写指令带上 handoff 提示，冷问候判定允许“回扣上次话题”（排除“怎么样/今天”等泛词），兜底不再误伤。
- **v55 回归（97fe902）**：63 用例 / 74 轮，pass 27 / fail 0 / manual 36 / error 0；`memx_handoff` 重写后正确接上“你要去参加活动的事”；`cont_cross_session_mood` 隔几小时回来仍问“下午被老师说完那事缓过来一点没有”。
- 已生成 A/B 盲评表 `acceptance/reports/blind-baseline-vs-v55.md`（基线 vs v55，59 条打乱顺序，密钥单独存放），待评价者盲选。
- 真实历史采样：已生成 `acceptance/real/real_samples_v1.json`（dev 16 / holdout 8，seed 20261223，samples_hash 9b01cb8a2d1a）；`--suite real-dev` 已跑通 16 条 0 错；**holdout 保持封存**，正式验收再跑。
- 新增 `--suite warmth`（21 条温度与退场用例）：改前 `prewarm` 基线已跑；v5.6 改后 `warm` 与全量 `v56` 通过（63 用例 pass 27 / fail 0 / manual 36 / error 0）；盲评表 `acceptance/reports/blind-warmth-prewarm-vs-warm.md` 待评价；同句 3 次回复不重复。
