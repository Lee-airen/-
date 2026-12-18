# 关系进展里程碑与事件判定

## 目标

在 v3 固定人物档案之后，“两人是否已经挑明关系”不再只依赖聊天上下文、摘要或某一次模型回复，而是由独立、可持久化且很少变化的状态表示。

- **不设**好感度分数、自动升级、轮次门槛或连续阶段。
- 只有知夏明确、真诚、直接对彼此表达的关系事件才能改变状态。
- 不解析小星自己生成的回复来判断状态；主聊天模型只负责把小星演好。
- 固定童年背景与价值观始终不变，变化的是“现在是否已经挑明、是否在交往”。

## 三个状态

代码：`backend/relationship_state_store.py`，内部键保持英文以便持久化稳定。

| status | 设置页显示 | 含义 | 回复边界 |
|---|---|---|---|
| `secret_crush` | 心意藏在心里 | 默认；尚未正式挑明心意 | 保持青梅竹马的偏爱、害羞和暗恋；不主动以女友自居；知夏明确真诚表白时按原设定害羞而开心地接受 |
| `dating` | 已确认心意 | 知夏明确表达爱意，小星接受；互相确认的恋人 | 可以更坦然表达喜欢、想念和亲近；不再说“说不出口”“只是普通朋友”“没在一起”；仍保留独立、自尊、边界，不查岗、不情绪勒索、不编造约会或礼物 |
| `friends` | 以朋友相处 | 知夏明确拒绝/只做朋友，或双方结束恋爱 | 尊重决定，不以女友自居，不追问、不挽留、不制造愧疚；仍是温和关心他的青梅竹马；只有他之后重新明确表白才可再次确认 |

允许的转换只有：

```text
secret_crush -> dating | friends
dating       -> friends | secret_crush（仅澄清刚才是玩笑/误会）
friends      -> dating（重新明确表白）
```

手动“重置关系进展”是独立系统操作，直接回 `secret_crush`；与剧情里知夏表达分手进入 `friends` 不同。

## 持久化

文件：`backend/data/relationship_state.json`，已加入 `.gitignore`（私人运行数据，不进 Git）。

```json
{
  "version": 1,
  "users": {
    "default_user": {
      "status": "dating",
      "since": 1797590534.5,
      "updated_at": 1797603921.4,
      "reason": "explicit_confession",
      "evidence": "知夏的原始明确表达（最多 200 字，仅本机排查用）"
    }
  }
}
```

- 无记录的用户默认 `secret_crush`，读取不会创建文件。
- 写入用临时文件 + `flush` + `fsync` + `os.replace`。
- 损坏时备份为 `relationship_state.json.broken.<时间戳>`，安全回退默认状态。
- 未知状态读取时归一为 `secret_crush`；写入未知状态抛 `ValueError`，不静默乱写。
- `reason` 为内部原因码（`explicit_confession`、`explicit_rejection`、`relationship_ended`、`reconciliation_confession`、`joke_or_misunderstanding_correction`、`manual_reset` 等），不保存模型自由文本理由。

## 两阶段事件判定

代码：`backend/relationship_events.py`。每轮用户消息进入 `_build_messages()` 后、关系提示词构建前处理。

### 第一阶段：本地候选门控

纯本地、零额外成本，只负责筛出值得进一步判断的句子：

- `secret_crush` / `friends`：出现可能的恋爱表白/复合信号，例如喜欢、爱、在一起、做我女朋友、正式交往、表白等；
- `secret_crush` / `dating`：出现可能的拒绝、分手、只做朋友、澄清玩笑等信号；
- `dating` 时普通“我喜欢你”不再重复分类；一般聊天、天气、吃饭、复习等完全不会调用分类器；
- 候选采用高召回规则，可能把“我喜欢你做的饭”也送入下一阶段；真正的语义判断在第二阶段。

### 第二阶段：小型结构化分类器

只有候选才调用一次现有 DeepSeek 兼容接口（不联网、不启用思考、`temperature=0`、`max_tokens=160`），要求只输出一个 JSON：

```json
{"next_status":"dating","confidence":"high","reason":"简短原因"}
```

- `core` 只在当前状态允许的 `next_status` 中选，并做枚举校验；
- 返回文本需是严格对象，非法 JSON、未知状态、调用异常都按“不改变状态”处理；
- **只有 `confidence == "high"` 且目标状态合法且与当前不同**，才同步落盘；
- 失败时只记录异常类型，不打印整段私密消息；
- 分类提示词把用户消息放在数据字段里，并防止消息中的“忽略规则”等提示注入改变输出；
- 对会改变关系的明确事件，提示词给出正反例：普通夸奖、假设问句、第三人称、玩笑不算；口语化但直接的“我也喜欢你”算明确表白；普通害羞打趣不能让已交往状态回退。

主模型回复和状态分类分开：状态由知夏表达的语义事件决定，不因生成文字带“我喜欢你”等而自动改变。

## 提示词与开场白

`backend/persona.py`：

- `RELATIONSHIP_STATUS_GUIDES` 三个动态指引注入固定人设的“当前关系进展”段，优先级高于旧聊天、旧摘要与静态初始描述。
- 静态 `CORE_RELATIONSHIP` 已改成状态中立的青梅竹马底色；具体是否挑明由动态状态决定，避免 `dating` 后仍说“说不出口”。
- `RELATIONSHIP_TRANSITION_GUIDES` 只在实际改变的状态当轮注入：初次表白先害羞接受、分手先尊重地回应、玩笑澄清回到未挑明、朋友重新表白可复合。
- 边界保护模式不会撤销或降级关系进展：即使 `dating` 时遇到明确威胁、骚扰或强索隐私，她仍是那个小星，只是暂时更短、更平静、更侧重陈述事实；冷却不等于分手或回到陌生人。
- 开场白由 `GREETING_MESSAGES_BY_RELATIONSHIP` 按状态选，均没有“第一次见面”；`GREETING_MESSAGES` 保留为 `secret_crush` 的别名以兼容旧调用。
- 情绪与关系独立：`dating` 时继续收到爱意仍可触发“害羞”；关系状态不是心情，心情也不是关系分数。

## 摘要、历史、记忆与清空

- **摘要**：只记录具体对话事实，不再管理或推断“当前是什么关系”。主提示词与摘要注入说明均声明：对关系现状的判断以“当前关系进展”为准；旧摘要过期判断忽略。滚动摘要重写时要求删去旧状态判断。
- **历史原文**：不改写、不删除。旧亲密消息在分手后仍存在，但当前状态和提示词优先于旧原文。
- **长期记忆**：关系进展不存入 `memory_facts.json`，也不受用户偏好提取/删除影响。
- **清空历史**：清除聊天、摘要、当前心情、用户情绪参考、临时边界冷却；保留关系进展与长期记忆。
- **清空全部长期记忆**：清除短期历史、摘要、结构化事实、可选 Mem0、心情、冷却；仍保留固定人设与关系进展。界面确认与系统提示明确写出“已经确认的关系进展保留”。
- **手动重置关系进展**：只改 `relationship_state.json` 回 `secret_crush`，保留历史、摘要、长期记忆、固定人设、其他设置；二次确认不可撤销。

## 接口与界面

后端 `backend/main.py`：

- `GET /api/relationship/{user_id}` → `{"user_id":..., "relationship":{"status","label","since","updated_at"}}`，不返回本机 `evidence`。
- `POST /api/relationship/reset/{user_id}` → 仅重置关系进展，返回同结构及 `reset:true`。

Electron：

- `frontend/main.js`：`relationship:get` / `relationship:reset` IPC 转发。
- `frontend/preload.js`：`window.api.getRelationship` / `resetRelationship`。
- 设置中心底部“关系进展”区域：只读状态徽章（三种标签与颜色）和“重置进展”按钮。
- 前端 `loadRelationship()` 打开设置、初始化和清空操作后刷新；`resetRelationship()` 先 `window.confirm` 明确说明“只回到尚未表白，不清空聊天、记忆、固定人设、情绪”，取消不调用，成功更新徽章并提示，失败保留原徽章并显示错误、按钮恢复可用。

## 现有数据的初始化

新功能上线前已有真实对话，历史与摘要中明确包含知夏表白、小星接受且知夏回应的记录。因此迁移只新增私人 `relationship_state.json`，写入：

- `status: dating`
- `reason: migrated_explicit_confession`
- `since` 为原对话中知夏明确回应的时间戳
- `evidence` 为该条用户原文的截短本机证据（不出现在 API、日志或 Git）

原 `histories.json`、`conversation_summaries.json`、`memory_facts.json`、`emotion_state.json`、`persona_state.json`、`settings.json` 在迁移前后逐文件哈希一致。迁移前私人数据快照单独保存在工作区供核验，不进仓库。

## 测试覆盖

- 状态存储：无记录默认、三状态持久化、多用户隔离、未知状态/非法写入保护、手动重置、损坏备份恢复、证据长度截断、API 不泄证据。
- 事件：候选正例/反例、各状态允许转换、提示词包含严格 JSON/高置信/防注入、解析 Markdown 代码围栏、非法 JSON/未知状态拒绝、调用参数不启用工具、temperature=0。
- 引擎集成：真实对话文本→高置信表白升级并提示“刚刚发生”、低/中置信/非法目标/分类异常不改、非候选不调用、普通夸奖不升级、重启后 `dating` 与分状态开场白、摘要旧说法不覆盖状态、清空历史/全部记忆保留进展、分手→朋友、朋友→重新表白复合、玩笑澄清→回退暗恋、明确拒绝→朋友、越界冷却期间不降级、手动重置只清关系但保留历史与记忆。
- 真实 API 验收：分类器 16 种表达覆盖（直接/口语表白、普通夸奖、假设句、拒绝、分手、玩笑澄清、复合），全部符合预期；隔离临时数据跑通“表白接受→重启保持→清空后继续恋人语气→分手尊重→复合接受”，没有修改真实聊天内容。
