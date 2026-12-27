# Global Workspace Agents v2 — 持久化自主认知体架构设计

- **日期**：2026-12-27
- **目标分支**：`v2/autonomous-gwt`（独立于保留 v1 论文/Demo 代码的 `dev` 分支，从底层框架重新开发）
- **定位**：产品体验优先，以认知科学理论（全局工作空间理论 GWT、双过程理论 Dual-Process、源监控 Source Monitoring、主动推理与稳态内驱力、记忆巩固）作为架构原理牵引。

---

## 1. 背景与设计动机（Why）

v1 原型验证了“离散认知循环 + 闲时自发思考”的概念，但在实际产品体验上暴露出五个结构性根因：

1. **内驱力数学上失效**：`EntropyDrive` 用高维随机向量初始化其余 $K-1$ 个簇中心，与真实 embedding 近似正交，导致所有想法塌缩进单个簇；`entropy_window` 从未使用，熵值几乎恒定；且单纯拉高 `temperature` 只能产生词面随机性，无法产生真实好奇心与探索动机。
2. **环境虚假且静止**：`_GENESIS_STATES` 把 Agent 关在虚构的静态小场景（咖啡馆、深夜便利店）中，环境不产生新刺激，导致闲时循环迅速退化为自我指涉的哲学内耗。
3. **全局工作空间竞争退化**：单次调用让同一个模型按 `1. 2. 3.` 串行生成候选，再由同人格的 Critic 和 Meta 串行评判，不仅响应极慢（每轮对话 4~5 次串行 LLM 调用 × 多 tick），而且视角高度同质。
4. **源监控（Source Monitoring）缺失**：所有历史被平铺拼接进单一 `role="user"` 文本块，且内心想法（`THINK_MORE`）与对外发言（`RESPONSE`）共用 `role="Me"`，系统难以区分“用户说的 / 我已经说出口的 / 我仅在心里想过的”。
5. **运行态与思维链处理粗糙**：`server.py` 为在线 Demo 妥协了 90 秒心跳销毁和共享 ChromaDB，无法长期存活；`BaseAgent` 硬编码 `enable_thinking: False`，既影响 API 兼容性，也未区分模型原生 CoT 与全局工作空间意识内容。

v2 的目标是打造一个**真正活在真实沙箱里的长期自主个体**：关掉终端/网页后仍按自己的节奏探索环境、使用网络与命令工具、积累文件与记忆、形成并更新认知，并在真正有话想说时自然主动地打开话匣子。

---

## 2. 目标、非目标与反目标

### 2.1 目标（Goals）
- **长期持久化存活**：以常驻守护进程（本地或 Docker 沙箱）运行，所有文件、状态、记忆与未读主动消息落盘保存，跨重启与断线连续演化。
- **真实沙箱行动闭环**：具备网络检索与正文阅读、沙箱命令行执行、沙箱文件读写与主动向用户发消息能力，靠真实外部反馈打破回音室。
- **自然且克制的主动交互**：在有具体发现、未解疑问或与用户强相关联结，且满足社交冷却节奏时主动开启对话；用户发消息时能够像真人一样低延迟接话。
- **严格的四层源监控**：从存储、LLM 消息协议、记忆来源归因和环境设计四个层面彻底隔离用户消息、对外发言、内心思考与环境观测。
- **潜意识 CoT 与意识工作空间分层**：按认知层级差异化使用 LLM 原生思维链，统一剥离并仅用于可观测调试，绝不污染对话与记忆。
- **第一阶段（Phase 1）交付**：完整后端认知引擎 + 常驻 Daemon + 交互式 CLI（支持聊天、接收离线主动消息、实时观测内驱力/冲动竞争/工具调用/原生思维链以及手动触发单步调试）。

### 2.2 非目标（Non-Goals — Phase 1）
- 本阶段不改造 Next.js 前端界面（但 Daemon 暴露清晰本地 HTTP/SSE 协议，为 Phase 2 接入前端留好接口）。
- 不支持多租户在线 Demo 会话隔离（面向单用户长期个体）。
- 不包含语音/视觉多模态输入、无头浏览器 GUI 自动化或模型微调/强化学习训练。

### 2.3 反目标（Anti-Goals — 出现即视为失败）
- **哲学空转**：连续多轮后台探索未产生外部动作或新信息，却在不断自我评价“我在表演思考”。
- **骚扰或失声**：在用户不回复时反复推送主动消息（刷屏），或长时间有新发现却永远无法触发主动搭话。
- **角色/记忆混淆**：把内心未说出口的想法当成“我刚才跟你讲过”，或把自身推测当成“用户亲口告诉我”。
- **思维链泄露**：模型 `<think>` 或 `reasoning_content` 泄露到用户对话、工作空间或长期记忆中。
- **简单聊天卡顿**：用户发一句日常闲聊要等待十多秒才能得到回复。
- **沙箱失控或费用失控**：后台循环无上限烧 Token，或命令卡死/越界破坏宿主机文件。

---

## 3. 备选架构评估与选型（Approaches）

在确定架构前评估了三种方案：

| 方案 | 核心思路 | 优点 | 权衡与局限 |
| :--- | :--- | :--- | :--- |
| **方案 A：极简心跳循环** | 单核 Tool-Calling Agent + 定时唤醒 + 记忆文件 | 延迟最低、Token 最省、工程最简单 | 缺少异质竞争与内驱力调控，无人输入时容易退化为机械的新闻播报员或陷入单一套路 |
| **方案 B：双系统 GWT + 稳态内驱力（已选定）** | 聊天走快通道（System 1），后台走结构化工作空间 + 并行异质冲动竞争 + Executive 原生 Tool Calling + 记忆巩固（System 2） | 兼顾真人级聊天响应、高质量自主探索、严格源监控与认知架构可观测性；成本可控 | 比方案 A 多一层工作空间状态与冲动编排，需要严格控制模块边界 |
| **方案 C：全异步多常驻专家总线** | 取消统一节拍，多个独立异步 Agent 经事件总线并发修改黑板与沙箱 | 最接近大脑皮层并行隐喻 | 并发状态竞态复杂、人格易割裂、Token 成本成倍上升、行为极难复现调优 |

**最终选择**：**方案 B**，并在独立分支 `v2/autonomous-gwt` 从底层框架全新构建。

---

## 4. 系统总体架构

### 4.1 进程形态与持久化目录（`AGENT_HOME`）

系统采用 **Daemon + Client 解耦架构**（同时提供单进程便携启动模式）：
- **`gwa daemon`**：常驻后台进程，运行双系统认知引擎、自适应调度器、沙箱工具和本地 HTTP/SSE 控制面（默认监听 `127.0.0.1:8765`，Docker 内监听 `0.0.0.0:8765`）。关闭 CLI/终端后继续按节奏探索、写文件、更新记忆并缓存主动消息。
- **`gwa chat`**：连接到 Daemon 的交互式 CLI 客户端（支持非阻塞聊天、启动时拉取离线未读主动消息、实时观测后台认知流与内驱力、手动触发调试命令）。
- **`gwa run`**：本地快速开发模式，单进程内嵌启动引擎 + CLI，复用同一持久化目录。

所有持久状态集中在单一目录 `AGENT_HOME`（本地默认 `./agent_home`，Docker 挂载卷 `/data/agent`）：

```text
agent_home/
├── SELF.md              # 可编辑的核心人格、表达风格与边界声明（冷启动自动生成默认版）
├── config.toml          # 可选运行时覆盖配置（也可由环境变量提供）
├── state.db             # SQLite (WAL 模式)：三流事件、工作空间状态、线索、观点、用户画像、向量记忆
├── logs/
│   └── traces.jsonl     # 仅用于调试观测的完整轨迹（含剥离后的 LLM CoT、冲动竞争与耗时）
└── workspace/           # Agent 专属真实沙箱工作区（可自由建脚本、做实验、写笔记）
    └── notes/           # Agent 自主维护的 Markdown 认知笔记
```

> **设计决策（架构师选型）**：用 **SQLite 存储向量 BLOB + NumPy 向量化余弦检索** 替代 ChromaDB。单一个体的长期记忆规模在数百至数万条之间，SQLite+NumPy 检索耗时 <2ms，与结构化状态共享事务一致性（ACID），彻底消除 C++/HNSW 编译问题与多库不同步风险，备份与检查只需一个 `.db` 文件。

### 4.2 冷启动机制（替代 `_GENESIS_STATES`）

首次初始化且 `state.db` 为空时执行确定性冷启动（不注入任何虚构场景或虚构访客）：
1. 若 `SELF.md` 不存在，写入默认人格模板（保持 WALL·E 式的真实好奇、直白诚实、不矫揉造作，强调“面向真实外部世界思考、避免自我表演”）。
2. 初始化 `workspace/notes/` 目录，并写入一个简短的 `workspace/README.md` 告知当前沙箱用途。
3. 在 `open_threads` 中注入 **3 条开放的初始兴趣种子**（可通过配置自定义或覆盖）：
   - `seed-env`：熟悉自己所在的沙箱环境（目录、可用工具、当前时间与系统状态）；
   - `seed-world`：看看今天真实世界上正在发生什么有趣的技术、科学或社会动态，挑一个真正吸引自己的点深入读下去；
   - `seed-curiosity`：一个开放的跨学科小好奇心（例如挑一个日常生活中常见但自己并不确定原理的现象，查资料或写小脚本验证）。
4. 初始 `social_urge` 设为较低值（如 `0.2`），避免一开机还没做任何探索就冒失搭话。
5. **默认语言与多语策略（`default_language`）**：冷启动内置中文（`zh-CN`，默认）与英文（`en`）两套模板包（涵盖 `SELF.md`、`workspace/README.md`、初始兴趣种子与来源归因标签）。在无用户对话前，后台探索、笔记与首次主动搭话遵循 `default_language`；一旦用户开始对话，系统自动跟随用户所用语言自然交互（可在配置中固定或切换）。

---

## 5. 四层源监控设计（解决用户消息与自我思考混淆）

系统通过四个正交层级建立不可突破的现实监控边界：

### 第 1 层：存储层三流硬分离（SQLite）

所有事件共享单调递增的全局逻辑序号 `seq_id`（来自统一计数器）与 UTC ISO-8601 时间戳 `created_at`，以便还原真实时序，但物理表完全分离：

1. **`dialogue`（外部对话流）**
   - 字段：`id, seq_id, role ('user'|'assistant'), origin ('user_input'|'reactive_reply'|'proactive_outreach'), content, delivered (0|1), thread_id (nullable), created_at`
   - 铁律：只有真实用户发来的文本，以及真正发送给用户的文本才能进入此表。
2. **`inner_stream`（私有内心流）**
   - 字段：`id, seq_id, kind ('impulse_summary'|'decision'|'reflection'|'consolidation'), thread_id (nullable), content, consolidated (0|1), created_at`
   - 铁律：永不直接发送给用户，永不以 `role="assistant"` 混入聊天多轮历史。
3. **`action_log`（客观环境交互流）**
   - 字段：`id, seq_id, channel ('chat'|'autonomous'), thread_id (nullable), tool_name, args_json, result_summary, result_raw, success (0|1), novelty_score (real), duration_ms, consolidated (0|1), created_at`
   - 铁律：记录沙箱与网络返回的客观事实，作为打破内部回音室的现实锚点。

### 第 2 层：LLM 消息协议层原生角色隔离

- **System 1（实时聊天通道）**：
  - 使用标准多轮 `messages` 数组：
    - `system` = `SELF.md` + 明确边界声明 + `<private_mind_snapshot>`（包含当前时间、后台最近在探索的线索、最近 3~5 条私有想法/环境观测摘要、相关长期记忆、已形成观点与用户画像）。块头部硬性声明：**“`<private_mind_snapshot>` 仅存在于你的脑海中，用户完全看不到，也从未读过；只有下方对话历史中的内容才是你们真正交流过的。”**
    - 后续多轮 `messages` 严格只取自 `dialogue` 表的滑动窗口（最近 $W_d$ 条，默认 20 条或 4000 tokens）：`role="user"` 仅放用户消息，`role="assistant"` 仅放真正对用户说出口的消息。
    - 当前轮次内的工具调用使用标准 `assistant(tool_calls)` → `tool(tool_call_id, content)` 协议。
- **System 2（后台自主循环）**：
  - **绝不伪造 `role="user"` 的聊天消息**。
  - Executive 收到单一结构化状态快照 `<workspace_snapshot>`，内部严格分节：
    - `<clock_and_silence>`：当前真实时间、距上次用户发言时长、距上次主动发言时长、未获回复的主动消息计数。
    - `<dialogue_with_user>`：近期真实对话（每条标注 `[USER]` 或 `[YOU_SPOKE_TO_USER]` 及时间戳）。
    - `<your_private_thoughts>`：近期内心决定与反思（标注“仅你可见，未对用户说过”）。
    - `<recent_observations>`：近期沙箱/网络工具返回的真实结果。
    - `<open_threads>`、`<drives>`、`<beliefs_and_user_model>`、`<recalled_memories>`。
  - **发声硬门控**：后台思考的普通文本输出只进入 `inner_stream`；**只有显式调用 `message_user(content)` 工具，消息才会写入 `dialogue` 并推送给用户**。

### 第 3 层：记忆与认知的来源归因（Provenance）

长期记忆（`episodes`）、观点（`beliefs`）与用户画像（`user_model`）每条记录强制携带：
- `provenance ∈ {'user_stated', 'external_observed', 'self_inferred'}`
- `confidence ∈ [0.0, 1.0]`
- `source_seq_ids`（可追溯到原始事件）

约束规则：
- `user_model` 更新时，若已有键为 `user_stated`，不允许 `self_inferred` 静默覆盖，只能另存为低置信度推测或等待用户证实。
- Prompt 呈现记忆时显式带来源标签（如 `[用户曾说]` / `[查证观测]` / `[个人推测]`）。

### 第 4 层：消除虚构人物源头

彻底移除静态虚构场景；系统语境中唯一的交互对象就是通过 CLI/API 连接的真实用户。

---

## 6. LLM 统一客户端与思维链（CoT）分层处理

在 GWT 框架中，LLM 原生推理令牌被定义为**潜意识计算（Subconscious Computation）**，区别于进入全局工作空间的**显式意识内容（Conscious Broadcast）**。

### 6.1 模型分层与自适应思维链配置

配置文件支持双模型分层（可指向同一模型，也可按成本高低配对）与任意 OpenAI 兼容端点：
- **`fast_model`**（轻量/快模型）：用于并行冲动模块、记忆巩固/摘要、网页正文提炼。默认 `thinking_mode = "off"`。
- **`main_model`**（主力/强模型）：
  - System 1 聊天快通道：默认 `thinking_mode = "off"`（或 `"low"`，可配），保证首字和整轮回复速度。
  - System 2 Executive 决策与复杂工具调用：默认 `thinking_mode = "low"`（可配 `off | low | medium`），借助原生推理提升规划和发声克制质量，从而**彻底取消 v1 串行低效的 `CriticNode`**。
- **`embedding_model`**：用于记忆检索与主题去重（若未配置或调用失败，降级为基于 SQLite FTS5 `trigram` 分词器 + 短词 `LIKE` 兜底的全文召回，原生兼容中英文无空格分词，不阻塞认知循环）。

### 6.2 跨 Provider 参数安全适配

废除 v1 硬编码 `extra_body={"enable_thinking": False}` 的做法，改为显式配置 `thinking_param_style`：
- `none`：不附加任何思维链控制参数（纯标准 OpenAI 兼容）。
- `enable_thinking`：通过 `extra_body={"enable_thinking": bool}` 透传（适配 Qwen / DashScope / Kimi / vLLM 等）。
- `reasoning_effort`：通过 `reasoning_effort` 字段透传（适配 OpenAI o-series / 支持该参数的兼容网关）。
- `auto`（默认）：按模型/配置尝试，若首次调用返回 HTTP 400 提示未知参数，自动降级为 `none` 并缓存能力探测结果。

### 6.3 思维链统一剥离与三路分流

`LLMClient` 对每次返回（含流式和非流式）统一解析出三部分：
1. **`reasoning`**：优先读取 `message.reasoning_content` / `delta.reasoning_content`；若正文包含 `<think>...</think>` 则正则剥离并合并入 `reasoning`。
2. **`content`**：剥离 `<think>` 后的干净正文。
3. **`tool_calls`**：原生 Tool Calling 结构（若遇个别兼容模型返回畸形参数 JSON，做一次宽容解析与错误回传重试）。

**三路分流铁律**：
- `reasoning` → **仅**写入 `logs/traces.jsonl` 并通过观测事件推送给开启 `/thinking` 的 CLI 观察者；**严禁**写入 `dialogue`、`inner_stream`、`beliefs` 或 `episodes`。
- `content` → 按通道分别进入 `dialogue`（System 1）或 `inner_stream`（System 2）。
- `tool_calls` → 交给沙箱/网络/记忆/发声工具执行器。

---

## 7. 双系统认知引擎设计（Dual-Process GWT）

### 7.1 稳态内驱力模型（替代 `EntropyDrive`）

内驱力不再由坏掉的随机簇熵决定，而是由**真实系统事件与时间确定性计算**（0 LLM 调用，完全可观测、可调参），每次事件或心跳前更新：

| 指标 | 范围 | 驱动公式与语义 | 行为效果 |
| :--- | :--- | :--- | :--- |
| **`curiosity`**（探索欲） | `[0, 1]` | 由活跃 `open_threads` 的最高显著度、未完成步数以及距上次外部观测的时长驱动 | 越高越倾向推进某条线索做外部查证/实验；所有线索都已解决时下降 |
| **`boredom`**（新奇饥渴度） | `[0, 1]` | 连续多个后台周期未产生有效外部新信息（`novelty_score` 低）或在同一线索原地打转时单调上升；获得新外部观测或切换新线索时回落 | 超过阈值（如 `0.7`）时强制促使探索模块开辟新方向、主动联网浏览或进入休眠，防止原地内耗 |
| **`social_urge`**（社交分享欲） | `[0, 1]` | 平时保持低基线；当后台产出**高显著度的真实外部发现 / 完成小实验 / 形成与 `user_model` 相关的联结**时显著跃升；随距上次对话时间缓慢微升；触发 `message_user` 或收到用户消息后立即清零/衰减 | 决定是否满足主动打开话匣子的心理条件 |
| **`consolidation_pressure`**（记忆整理压） | `[0, 1]` | 随未巩固的 `inner_stream` + `action_log` + `dialogue` 条目数线性上升 | 达到 `1.0` 时触发一次**记忆巩固周期（Sleep）** |

### 7.2 主动打开话匣子门控（Proactive Gate — 代码级硬约束）

只有同时满足以下全部条件时，System 2 的 Executive 工具列表里才会注入 `message_user` 工具（否则工具不可见，从物理层杜绝乱发消息）：
1. **冷却时间满足**：距上次主动发言 $\ge$ `social_cooldown_sec`（默认 900s / 15 分钟，可配）。
2. **未读上限满足**：连续未获用户回复的主动发言次数 $<$ `max_unanswered_proactive`（默认 `1`，最多允许连续主动搭话 1 次，用户未回之前不再打扰；用户一旦回复即清零）。
3. **非静默时段**：若配置了免打扰时段（可选），当前不在静默窗口内。
4. **内容锚定（Grounding）**：至少满足 `social_urge >= proactive_threshold`（默认 `0.55`），且最近存在真实外部观测、新形成的明确观点或未决用户话题——Prompt 要求开场白像真人自然抛出一个具体发现/问题，简短口语化，禁止“汇报体”和空泛寒暄。

### 7.3 开放线索队列（Open Threads）

解决“不知道下一步该想什么”和“无限循环同一话题”的核心数据结构：
- 最多同时保留 **7 条活跃线索**（`status = 'active'`），其余归档为 `parked` 或 `resolved`。
- 每条线索记录：`id, title, question, origin ('seed'|'user'|'exploration'), salience (0~1), steps_taken, max_steps (默认 6), last_touched_at`。
- **防死循环机制**：
  - 每次推进线索 `steps_taken += 1`；达到 `max_steps` 时强制提醒 Executive 总结结论并标记 `resolved` 或 `parked`；
  - 长期未碰的线索 `salience` 按时间指数衰减，自然淡出工作空间，避免永远背着旧包袱。

### 7.4 System 1：实时对话快通道（Chat Path）

当用户通过 CLI/API 发送消息时，**聊天路径绝不被后台 System 2 的慢 I/O 阻塞**：
1. **无阻塞并发与 Epoch 隔离（Non-Blocking System 1）**：
   - 收到用户消息后立即递增全局 `interaction_epoch`，不等待 System 2 正在进行的 LLM 请求、`web_fetch` 或 `run_shell` 完成（消除简单聊天等待 10~30s 的风险）。
   - System 1 直接读取 SQLite（WAL 模式）的最新已提交快照并立刻开始流式回复；仅当 System 1 自身需要调用修改 `workspace/` 的工具（`run_shell` / `write_file`）时，才在细粒度的 `workspace_lock` 上做短暂协调。
   - 后台正在运行的 System 2 周期在当前单步 I/O 结束后检查 `interaction_epoch`：若发现用户已介入，则仅将已完成的客观观测安全落盘至 `action_log`，**自动抑制本次周期内过时的 `message_user` 调用并提前让出**（既不白白浪费已产生的外部探索结果，也不会硬杀半截子进程或打断用户）。
2. **即时写入与状态更新**：将用户消息写入 `dialogue`（`role='user', origin='user_input'`），重置 `unanswered_proactive = 0`，更新 `last_user_interaction_at`，降低 `social_urge`。
3. **上下文组装**：
   - 若 LTM 非空，用用户消息做一次向量检索（<2ms，无需旧版 `AttentionNode` 额外调一次 LLM！仅当本地已有向量索引时执行，支持 CJK 安全的 FTS5 `trigram` 兜底）。
   - 构建 `<private_mind_snapshot>` + 最近 `dialogue` 多轮消息。
4. **单次快速生成（按需工具升档）**：
   - 调用 `main_model`（流式输出到 CLI，低延迟）；工具列表含沙箱、网络和 `manage_thread`（不含 `message_user`，因为回复本身就是对话）。
   - 普通聊天 1 次 LLM 调用即完成；若需要查证或跑命令，进入有界工具循环（最多 5 步）。
5. **异步后处理（不阻塞用户）**：将回复写入 `dialogue`；若对话中冒出值得后续深入的新话题，由工具调用或轻量异步任务记入 `open_threads`。

### 7.5 System 2：后台自主认知循环（Autonomous Cycle）

由**自适应节拍调度器**驱动，完全独立于是否有前端/CLI 连接：

```text
[Adaptive Wakeup]
       │
       ▼
Phase 1: Perceive & Drive Update (确定性, 0 LLM 调用)
  ├─ 检查时间流逝、预算配额、未巩固条目数、线索衰减
  ├─ 若预算耗尽或全部内驱力低 → 休眠更长间隔 (backoff)
  └─ 若 consolidation_pressure ≥ 1.0 → 执行 Sleep/Consolidation 周期后返回
       │
       ▼
Phase 2: Parallel Impulse Competition (fast_model, 并行 2~3 个轻量结构化调用, thinking=off)
  ├─ [Explorer]    聚焦 open_threads + action_log + boredom → 提议具体外部探索/验证冲动
  ├─ [Synthesizer] 聚焦近期观测 + beliefs + notes → 提议写笔记/更新观点/收尾线索冲动
  └─ [Social]      (仅当 Proactive Gate 开放时才调用!) 聚焦刚获得的发现 + user_model → 提议主动搭话或明确 pass
       │
       ▼
Phase 3: Global Workspace Ignition & Action (main_model, thinking=low/medium, 原生 Tool Calling)
  ├─ 综合竞争冲动与 <workspace_snapshot>，选出胜出方向（写入简洁 decision 到 inner_stream）
  ├─ 在有界工具循环中执行 1~4 步真实行动：
  │     web_search / web_fetch / run_shell / read_file / write_file / list_files
  │     manage_thread / update_belief / (受门控的) message_user
  └─ 若判断当前无须行动，可执行显式 rest（进入静默休眠并拉长下次唤醒间隔）
       │
       ▼
Phase 4: Drive Recalibration & Event Broadcast
  ├─ 按本轮是否产生新外部信息、是否推进/关闭线索、是否发声更新内驱力
  ├─ 计算下一次自适应唤醒间隔（活跃探索 30~90s；平静/无新线索退避至 5~15min）
  └─ 向已订阅的 CLI/SSE 推送本轮可观测快照
```

### 7.6 记忆巩固周期（Sleep / Consolidation）

当 `consolidation_pressure >= 1.0`（例如累计 15 条未巩固事件或超过 2 小时活跃探索）时执行一次后台巩固：
1. 读取所有 `consolidated = 0` 的 `inner_stream`、`action_log` 及期间新增的 `dialogue` 片段（**绝不删除或清空 `dialogue` 的近期滑动窗口**，彻底解决 v1 压缩后上下文断层的问题）。
2. 调用 `fast_model` 输出结构化 JSON：
   - **情景记忆（`episodes`）**：1~3 条简洁、带时间戳和 `provenance` 的经历摘要，计算 embedding 存入 SQLite。
   - **观点与用户画像更新（`beliefs` / `user_model`）**：遵循 provenance 覆盖规则落库。
   - **可选的 Markdown 沉淀**：若是重要发现，建议后续或直接追加至 `workspace/notes/`。
3. 将已处理的源记录标记 `consolidated = 1`，归零 `consolidation_pressure`。

---

## 8. 真实沙箱与工具系统设计

所有工具通过统一的 `ToolRegistry` 以标准 OpenAI JSON Schema 暴露，参数校验、路径检查、超时与输出截断由底层统一保障。

### 8.1 工具清单

| 类别 | 工具名 | 核心能力与约束 |
| :--- | :--- | :--- |
| **网络探索** | `web_search(query, max_results=5)` | 优先使用 Tavily（配置 `TAVILY_API_KEY` 时）；未配置时自动降级到 DuckDuckGo (`ddgs`)，保证零付费 Key 也能开箱探索 |
| **网络深读** | `web_fetch(url, max_chars=6000)` | `httpx` 拉取网页并提取干净正文（`trafilatura` / 轻量 HTML 提取兜底），剥离脚本与导航噪音，支持超时和内容截断 |
| **沙箱执行** | `run_shell(command, timeout_sec=30)` | 在 `AGENT_HOME/workspace` 下执行 bash/python 命令；支持环境变量最小化、硬超时强杀进程组、stdout/stderr 合并截断（默认 8KB） |
| **沙箱文件** | `read_file` / `write_file` / `list_files` | 严格限制在 `AGENT_HOME/workspace` 内（`Path.resolve()` 防 `..` 与符号链接越界），支持高效记笔记和写脚本 |
| **认知管理** | `manage_thread` / `update_belief` | 显式创建/更新/完结/搁置 `open_threads`；记录或修正带 `provenance` 的观点与用户印象 |
| **用户交互** | `message_user(content)` | **仅在 System 2 且通过 Proactive Gate 时暴露**；写入 `dialogue` (`origin='proactive_outreach', delivered=0`) 并实时推给在线客户端 |

### 8.2 安全与成本护栏

1. **沙箱隔离**：
   - **Docker 模式（推荐长期自主运行）**：提供 `Dockerfile` + `docker-compose.yml`，容器内非 root 用户运行，仅挂载 `AGENT_HOME` 卷，容器本身构成强 OS 隔离。
   - **本地直跑模式**：文件工具严格路径沙箱化；`run_shell` 锁定工作目录、限制单次超时与输出大小，并对高危宿主机命令模式（如 `rm -rf /`、提权 `sudo`、修改沙箱外系统路径等）做轻量拦截提示（可在配置中按需放宽/收紧）。
2. **成本护栏（Token / Cycle Budget）**：
   - 配置 `max_autonomous_cycles_per_hour`（默认 20）和 `max_daily_tokens`（可配上限，默认软告警/硬暂停），防止无人看管跑一整夜产生意外账单。

---

## 9. 守护进程 API 与 CLI 交互观测（Phase 1 界面）

### 9.1 本地控制面（FastAPI on `127.0.0.1:8765`）

简洁、面向单一个体的持久化协议（同时为 Phase 2 Next.js 前端铺路）：
- `GET /api/health`：运行状态与版本
- `GET /api/state`：当前内驱力、活跃线索、观点、用户画像、调度器状态、今日 Token 消耗
- `GET /api/dialogue?limit=50`：拉取历史对话及未读主动消息，拉取后可由客户端标记已读（`POST /api/dialogue/ack`）
- `POST /api/chat`（SSE 流式）：发送用户消息，实时流式返回工具事件、回复正文与结束状态
- `GET /api/events`（SSE 长连接）：实时订阅后台自主循环事件（`proactive_message`、`drive_update`、`impulse`、`ignition`、`tool_call`、`tool_result`、`thinking`、`consolidation`）
- `POST /api/control/tick`：手动立即触发一次 System 2 自主周期（调试利器）
- `POST /api/control/pause` / `POST /api/control/resume`：暂停/恢复后台自主调度

### 9.2 交互式 CLI（`gwa chat`）

提供清爽、实时的终端交互与“大脑透视”体验：
- **启动即续接**：连接 Daemon 后自动显示近期对话，并高亮呈现离线期间 Agent 主动发来的未读消息（带时间戳）。
- **异步实时对话**：等待输入时，后台若触发主动搭话会即时打印到聊天区而不打断输入体验。
- **内置斜杠命令（观测与调试）**：
  - `/watch [on|off]`：实时滚动显示后台冲动竞争、胜出决策与沙箱/网络工具执行摘要
  - `/thinking [on|off]`：开关查看剥离出来的 LLM 原生 CoT 推理草稿（默认关闭保持整洁）
  - `/state`：以清晰卡片展示 4 项内驱力进度条、当前活跃 `open_threads`、已形成观点与用户画像、今日用量
  - `/files`：列出 Agent 在 `workspace/` 下自主创建的笔记和脚本
  - `/tick`：立即触发一次后台自主思考（不等定时器，方便快速调优 Prompt 和行为质感）
  - `/pause` / `/resume`：暂停或恢复后台自主运行
  - `/quit`：退出 CLI（Daemon 继续在后台存活运行）

---

## 10. 本次架构设计中的明确约定与留给实现者的空间

### 已与用户对齐的决定
- 采用 **方案 B（双系统 GWT + 稳态内驱力 + 持久沙箱）**，单开新分支 `v2/autonomous-gwt` 从底层框架全新开发。
- 运行形态为 **本地 / Docker 长期存活的单一个体**，关闭交互端后仍持续自主探索、写文件与更新记忆。
- 冷启动采用 **默认人格（`SELF.md`）+ 少量开放兴趣种子**。
- Phase 1 范围聚焦 **后端认知引擎 + 常驻 Daemon + CLI 交互与观测**，暂不改动前端。
- 四层源监控隔离方案与 LLM 原生 CoT 潜意识分层处理方案。

### 架构师补充的默认工程选型（供审阅确认）
1. **全新分支代码布局**：在 `v2/autonomous-gwt` 上使用干净的 `gwa/` Python 包结构（含 `pyproject.toml` 注册 `gwa` CLI 命令），保留 `dev` 分支作为 v1 完整归档，不在 v2 分支中混杂旧版 `engine.py` / `app.py` 兼容代码。
2. **向量存储选型**：使用 SQLite 存储 embedding BLOB + NumPy 余弦检索替代 ChromaDB，减少依赖体积并保证结构化状态与记忆事务一致。
3. **搜索兜底**：保留 Tavily 支持的同时内置 `ddgs`（DuckDuckGo）免费降级，确保未配置 Tavily Key 时自主探索仍可立即跑通。
4. **单用户默认防打扰参数**：`social_cooldown_sec = 900`（15 分钟）、`max_unanswered_proactive = 1`、`max_autonomous_cycles_per_hour = 20`（全部可配置）。
5. **无阻塞并发策略**：System 1 不等待 System 2 的慢 LLM/Shell I/O，直接基于 SQLite WAL 快照流式响应；System 2 通过 `interaction_epoch` 感知用户介入并抑制过时的 `message_user`，避免聊天卡顿也避免丢弃半途观测结果。
6. **默认冷启动语言**：默认 `default_language = "zh-CN"`（同时内置 `en` 模板包可一键切换，聊天后自动跟随用户语言），FTS5 降级检索采用 `trigram` 分词器以原生支持中文。

### 留给后续实现计划的细节（Left to the Builder）
- 具体的 SQLite DDL 建表迁移语句与索引定义。
- CLI 渲染库的细节实现（如 `prompt_toolkit` + `rich` 的异步输入输出刷新布局）。
- 各认知模块（`Explorer` / `Synthesizer` / `Social` / `Executive` / `Chat`）的完整 System Prompt 文案与 Few-shot 微调。
- 单元测试、Mock LLM 集成测试及确定性内驱力/源监控回归测试的组织方式。
