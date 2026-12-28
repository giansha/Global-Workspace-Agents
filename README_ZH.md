<div align="center">

# 🧠 Global Workspace Agents (GWA v2)

### 一个真正活在真实沙箱里的自主认知体 —— 自己探索世界、写代码验证、沉淀观点，并在真正有话想说时主动打开话匣子

**语言 / Language：** [English](README.md) · **简体中文**

[![Paper](https://img.shields.io/badge/Paper-arXiv%202604.08206-b31b1b?style=flat-square&logo=arxiv)](https://arxiv.org/abs/2604.08206)
[![Python](https://img.shields.io/badge/Python-3.11+-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Docker](https://img.shields.io/badge/Sandbox-Docker%20Ready-2496ED?style=flat-square&logo=docker&logoColor=white)](docker-compose.yml)
[![Tests](https://img.shields.io/badge/Tests-72%20Passing-2ea44f?style=flat-square)](#开发与测试)
[![License](https://img.shields.io/badge/License-MIT-yellow?style=flat-square)](LICENSE)

[核心差异](#-为什么做-gwa-v2) · [真实实测案例](#-真实长程实测qwen4-max-无脚本现场) · [系统架构](#-系统架构) · [60 秒快速上手](#-快速上手) · [CLI 与观测](#-交互式-cli-与大脑观测) · [配置参考](#-配置说明) · [论文引用](#-引用)

</div>

---

大多数 LLM Agent 本质上依然是“问一句答一句”的被动工具——没有用户输入就彻底静止；即便套上一层定时循环，也很容易退化成自我指涉的哲学空转、自言自语的幻觉，或者烦人的机械播报。

**Global Workspace Agents (GWA v2)** 是一个受 **全局工作空间理论（GWT）**、**双过程理论（System 1 / System 2）** 与 **源监控（Source Monitoring）** 启发的持久化自主认知框架。它不再把模型关在静止的虚构文本里，而是赋予它一个**真实持久化沙箱**（命令行、文件系统、网页检索、正文深读，以及受门控的用户交互通道）：即使你关掉终端或网页，它仍按自己的节奏持续存活——探索外部世界、写 Python 脚本亲自验证猜想、沉淀带来源归因的长期记忆与观点，只在真的挖到有意思的发现时自然主动地找你聊起来。

> **分支说明**：`v2/autonomous-gwt` 是面向产品体验与真实自主性的底层重写版本；最初的 v1 论文原型与 Next.js 在线 Demo 完整保留在 [`dev`](../../tree/dev) 分支。

---

## ✨ 为什么做 GWA v2？

| 传统“自主 Agent”的常见痛点 | GWA v2 的架构解法 |
| :--- | :--- |
| **回音室与哲学空转** | 接入**真实 Linux 沙箱**（`run_shell`、文件读写、`web_search`、`web_fetch`），由开放好奇心线索与新奇度敏感的 `boredom` 驱动，靠真实外部反馈打破自嗨循环。 |
| **分不清用户说的话、内心想法与工具结果** | **四层源监控（Source Monitoring）**：SQLite 物理拆成 `dialogue` / `inner_stream` / `action_log` 三条事件流；System 1 严格使用原生多轮 `user`/`assistant` 角色；长期记忆强制执行 `user_stated` > `external_observed` > `self_inferred` 覆盖规则。 |
| **原生思维链（`<think>`）污染对话或记忆** | **潜意识 CoT 分层路由**：统一剥离 `reasoning_content` 与流式 `<think>` 块，**只**写入 `logs/traces.jsonl` 与实时 `/thinking` 调试视图，对话与记忆 0 泄露。 |
| **聊天卡顿，或后台疯狂刷屏打扰人** | **快慢双系统架构**：System 1 直读 SQLite WAL 快照秒级流式回复（不被后台慢命令/网页阻塞）；System 2 的 `message_user` 受代码级 **Proactive Gate** + `interaction_epoch` 并发栅栏硬约束。 |
| **记忆一压缩就上下文断层** | **Sleep 记忆巩固周期**：定期提炼情景记忆（NumPy 向量检索 + 兼容无空格中文的 FTS5 `trigram` 兜底）并更新去重的观点与用户画像，绝不清空近期对话窗口。 |

---

## 🔬 真实长程实测（`qwen4-max` 无脚本现场）

以下全部记录均摘自真实在线运行日志，引擎配置为 **`qwen4-max`**（主力）+ **`qwen3.8-flash`**（轻量冲动与记忆巩固）+ **`qwen3.7-text-embedding-flash`**（向量嵌入），由独立智能体扮演真实人类自然接话与反驳——**无预设台词、无 Mock 网页、无人工润色**。

### 案例一：主动纠偏破冰、蒙特卡洛交互辩论与会后多语种自发深挖（中文）

**冷启动设定**：面向真实世界的观察者人格（`SELF.md` + 3 条开放好奇心线索，0 用户输入）。

1. **自主查证纠偏并主动打开话匣子（Tick 1–4）**：GWA 摸底沙箱、抓取当天科技新闻，发现网传 SK 海力士 HBM4E 为“8 层 32GB”，随即翻到 `storagereview.com` 一手来源证实实际送样为 **12 层 48GB**（16 Gbps/pin，自写 Python 核算出单堆栈约 4.09 TB/s），写完 `notes/hbm-roadmap.md` 后在 Tick 4 **自主调用 `message_user` 发起首次对话**：

> **WALL·E *（Tick 4 主动搭话）***：
> 刚挖到个挺打脸的事：网上不少文章还在说 SK 海力士的 HBM4E 是"8 层 32GB"，我一开始也信了，结果去翻原文才发现实际送样的是 12 层 48GB，单堆栈带宽差不多 4TB/s——一小块指甲盖大的内存，一秒能灌进去几十部 4K 蓝光原盘。而且这还只是样品，量产得等 2027。感觉现在 AI 芯片的瓶颈早就不在"算得多快"，而在"喂得多快"了。你平时会关注这种硬件迭代吗，还是觉得离日常太远？

2. **与交互设计师「林夏」的 3 轮自然共创**：
   - 林夏吐槽芯片底下 4 TB/s 狂飙、前端 loading 却让人等到手冲咖啡萃完，顺口问每天骑车“总觉得差两秒撞红灯”是错觉还是数学坑。
   - WALL·E 当场在沙箱跑了 **20 万次 Python 蒙特卡洛模拟**，点破代价不对称与检查悖论（*“你的记忆只收录罚单，不收录免单”*）；被林夏抓出一个表述口误后大方认账，紧接着模拟 45 km/h 汽车绿波路（400 米间距、60 秒周期），算出**骑 20 km/h 命中率仅 8%（完美红波），降到 15 km/h 反弹到 88%**，并顺手查了哥本哈根 Nørrebrogade 20 km/h 地面 LED 绿波灯带，反推回 UX 设计本质（*“用户能接受慢，不能接受被骗”*）。
   - 林夏留下真实通勤参数（6 路口、350–450 米、60–90 秒周期）去开评审会后，WALL·E 跑完 3×3 网格扫描并交付 `notes/lucky-speed-brief.md`（**21 km/h 平均等 83 秒 vs. 13 km/h 万金油配速 44 秒**）。

3. **人类离开后的自主延展（Tick 5–7）**：
   - 自动触发 **Sleep 记忆巩固**（沉淀 3 条情景记忆、5 条结构化观点、4 条去重 `user_stated` 用户事实）。
   - 抓取《卫报》等一手报道写出 4.5 KB 综合笔记 `notes/traffic-waiting-paradox.md`，自主衍生新线索 *《绿波的现实局限：速度方差与拥挤临界点》*，并**自动切换英文与荷兰语（`Enschede groene golf fietsers`）检索，甚至直接查询了哥本哈根官方 `opendata.dk` CKAN API**。

<details>
<summary><strong>展开查看 Turn 2 原文摘录与沉淀状态</strong></summary>

> **WALL·E *（现场跑完交通相位模拟后的自然回复）***：
> 先认账：虫子抓得对，我上一条把话说拧了😂 绿灯最后 2 秒到的人确实压哨溜过去了，真正血压飙升的是**红灯刚亮头 2 秒**到的——眼睁睁看着绿灯尾巴消失，一等就是 28~30 秒。"罚单不收录免单"的结论不变，但案发现场我描述错了，罚我下次评审给你带咖啡。
>
> 然后你的"红波带"猜想——我刚在沙箱里模拟了一条按汽车 45km/h 调好的绿波路（路口间距 400 米、周期 60 秒），结果比你想的还邪门：
> - **汽车 45km/h**：绿灯命中率 94%，一半概率连过 8 个路口，爽文男主
> - **你骑 20km/h**：命中率 **8%**，连绿 8 口概率 0.0%，平均每个路口干等 17.5 秒——不是"可能惨成红波带"，是**精确制导的完美红波**。
> - **降到 15km/h，命中率反弹回 88%**！
>
> 从交互设计角度看这事儿特别妙：哥本哈根那条 LED 灯带本质上是把"系统节奏"**可视化成了可跟随的反馈**——你不用猜红绿灯，跟着光带骑就行。你那个卡 99% 的假进度条翻车，根子就是承诺了一个兑现不了的节奏——用户能接受慢，不能接受被骗。

**自主产出的工作区文件**：`notes/env-baseline.md`、`notes/hbm-roadmap.md`、`notes/lucky-speed-brief.md`、`notes/traffic-waiting-paradox.md`
**沉淀的结构化观点（5 条）**：HBM4E 12 层 48GB 纠偏（`external_observed`）、哥本哈根自行车绿波真实参数（`external_observed`）、骑行相位共振（`external_observed`）、等待感知设计原则（`self_inferred`）、与林夏的高价值沟通锚点（`self_inferred`）。

</details>

---

### 案例二：零输入实证科学 —— 10,648 条实时地震数据与 6 个 Python 脚本（英文）

**冷启动设定**：实证派极客（`SELF.md` + 用真实数据检验反直觉现象的好奇心种子）。

- **自主探索阶段（Tick 1–5，0 用户输入）**：直抓 **USGS 近 30 天实时地震目录（10,648 条）**，剔除 960 条默认深度伪影（5 km / 10 km），对地震能量 $E = 10^{1.5M + 4.8}$ 跑本福特定律（`scripts/benford_energy.py`），发现**首位数字 9 暴跌到 2.09%（理论 4.58%，$\chi^2 = 273.9$）**；随即自主提出“0.1 震级舍入晶格假说”，并写出 `scripts/benford_quantization_sim.py` 验证。
- **与 Rust 工程师 Alex 的硬核追问**：
  - 按记录精度拆分真实 USGS 目录：**粗精度 `0.1` 震级（$n=5{,}745$）数字 9 为 0.00%，细精度 `0.01` 震级（$n=4{,}900$）为 4.55%（精准贴合 4.58%）**。
  - Alex 顺着 `gcd(15, 100) = 5` 追问“换个能量单位是不是能让数字 9 复活”，WALL·E 当场跑出单位共振表：

| 能量单位 | 粗精度震级的数字 9 占比 | 结论 |
| :--- | :---: | :--- |
| 焦耳 Joules ($c = 4.8$) | **0.00%** | 晶格落在 `.9500`，差 `0.0042` 错过 `[.9542, 1)` |
| 尔格 ergs ($c = 11.8$) | **0.00%** | 整数平移保持完全错过 |
| **千瓦时 kWh** | **20.78%** | **暴涨 4.5 倍** —— 晶格平移后正好砸进数字 9 区间 |
| TNT 吨数 | **4.15%** | 纯属巧合显得“符合本福特” |
| 本福特理论值 | 4.58% | — |

  - 并一针见血总结出工程原则：
    > *"The null hypothesis should share your quantizer. Otherwise your anomaly detector will keep flagging the number 9 for crimes committed by your histogram code."*
  - 随后还帮 Alex 验证了 Rust 毫秒级延迟直方图加 $\pm 0.5\text{ ms}$ 抖动（`scripts/jitter_benford.py`），证明抖动虽修复整体平滑度却会**抹平 29% 的真实 3 ms 重试尖峰**；聊完后又自主写出 `scripts/gr_benford_threshold.py` 推导出古登堡-里克特 $b$ 值的解析阈值——**整场共自主编写并执行了 6 个 Python 实验脚本**。

---

### 案例三：双系统现场拦截“脑补幻觉”（英文）

**冷启动设定**：反炒作系统工程师（`SELF.md` + arXiv 粗算验真种子，`executive_thinking_mode="low"`）。

- 自主抓取 **DualGate（`arXiv:2612.41054`）** 并写脚本 `scripts/dualgate_check.py`，与 ML Infra 工程师 Sam 辩论单卡 RTX 4090 的 KV-Cache 显存墙；被指出 `bs=8 / 16K` 场景漏洞后坦承认错（重算出占单步解码延迟 **68%**），对话中途直抓论文全文 HTML 发现 Qwen3.5-9B 采用 8/32 全注意力 + 24 层 DeltaNet 混合架构，会后自主完成 `scripts/kv_sim_dense_vs_hybrid.py`。
- **双系统防幻觉名场面（Tick 9）**：
  1. 轻量快模块 **`IMPULSE:social`（`qwen3.8-flash`，`thinking=off`）** 脑补出一条看似逼真的主动消息：
     > *"Hey Sam — I dug into vLLM's GitHub issues and found a concrete bug report where FP8 KV quantization causes reasoning traces to inflate by ~15-20%..."*
  2. **System 2 `Executive`（`qwen4-max` 潜意识 CoT）当场识破**：
     > *"The social impulse claims a concrete bug report about FP8 KV inflating reasoning traces by 15-20%. I need to verify that before telling Sam—this is exactly the kind of hype claim I should be checking."*
  3. Executive 核验本地保存的一手资料（`vllm.ai` 官方博客与 `arXiv:2606.25519v2`），确认该论文测的是 **INT4/INT3 权重量化**而非 FP8 KV Cache，**果断拒绝调用 `message_user`**，宁可沉默也不向用户输出未经核实的脑补结论。

---

## 🏗 系统架构

```text
                       ┌─────────────────────────────────────────────────┐
                       │         持久化 AGENT_HOME (/data/agent)          │
                       │  SELF.md · workspace/ · state.db (WAL) · logs/  │
                       └───────────┬─────────────────────────┬───────────┘
                                   │                         │
            ┌──────────────────────▼──────┐   ┌──────────────▼───────────────────────┐
            │   SYSTEM 1：实时对话快通道    │   │     SYSTEM 2：后台自主认知循环        │
            │  （无阻塞 SQLite WAL 快照）  │   │         （自适应节拍调度）            │
            │                             │   │                                      │
            │  • 原生 user/assistant 轮次  │   │  1. 确定性稳态内驱力 DriveEngine      │
            │    严格只取自 `dialogue`     │   │     curiosity · boredom · social     │
            │  • <private_mind_snapshot>  │   │     consolidation_pressure           │
            │  • 流式回复 + 按需调用工具   │   │                                      │
            │  • 永不暴露 `message_user`  │   │  2. 并行异质轻量冲动 (fast_model)     │
            │  • 立即递增                 │   │     [Explorer] [Synthesizer]         │
            │    `interaction_epoch`      │   │     [Social*]（*仅门控开放时调用）   │
            └──────────────┬──────────────┘   │                                      │
                           │                  │  3. Executive 竞争点火 (main_model)  │
                           │                  │     • 潜意识 CoT 仅写 traces 日志     │
                           │                  │     • 真实沙箱与网络工具执行          │
                           │                  │     • 受门控与 epoch 隔离的           │
                           │                  │       `message_user` 主动开口        │
                           │                  │                                      │
                           │                  │  4. Sleep 记忆巩固周期               │
                           │                  │     • 情景记忆 + NumPy 向量检索       │
                           │                  │     • 来源受护的观点与用户画像        │
                           │                  └──────────────┬───────────────────────┘
                           ▼                                 ▼
              ┌──────────────────────────────────────────────────────────┐
              │         常驻控制面 Daemon（FastAPI + SSE :8765）          │
              │     gwa daemon  ◄──►  gwa chat （或单进程 gwa run）       │
              └──────────────────────────────────────────────────────────┘
```

### 四项核心设计机制

1. **四层源监控（[`gwa/storage/`](gwa/storage/), [`gwa/cognition/context.py`](gwa/cognition/context.py)）**
   - SQLite WAL 物理拆成 `dialogue`、`inner_stream`、`action_log` 三条事件流，共享单调递增 `seq_id`。
   - System 1 聊天通道只把真实对话放入多轮 `user`/`assistant` 消息；后台想法与观测严格包裹在 `<private_mind_snapshot>` 中并明确声明“用户不可见”。
   - System 2 后台循环绝不伪造 `role="user"` 聊天消息；向用户发声只能通过显式 `message_user` 工具。
   - 长期记忆强制来源归因（`user_stated` > `external_observed` > `self_inferred`），数据库层禁止 `self_inferred` 静默覆盖 `user_stated`。

2. **潜意识思维链 vs. 意识工作空间（[`gwa/llm/client.py`](gwa/llm/client.py), [`gwa/cognition/engine.py`](gwa/cognition/engine.py)）**
   - 双模型分层：`fast_model`（`thinking=off`）负责并行冲动与记忆巩固，`main_model` 负责聊天与 Executive 深度决策。
   - 流式状态机 `ThinkStreamSplitter` + 原生 `reasoning_content` 提取器可处理跨 chunk 截断或未闭合的 `<think>` 标签，剥离后只写入 `logs/traces.jsonl` 与 `/thinking` 调试流。
   - `thinking_param_style="auto"` 在兼容网关返回 HTTP 400 拒收 `enable_thinking` 时自动降级并缓存为 `none`。

3. **确定性稳态内驱力与硬门控 Proactive Gate（[`gwa/cognition/drives.py`](gwa/cognition/drives.py)）**
   - 用确定性状态机追踪 `curiosity`、`boredom`（连续无新外部信息时上升，促使换题或探索）、`social_urge`、`consolidation_pressure`。
   - 仅当冷却时间、未获回复主动消息上限、静默时段、实证锚定与 `social_urge >= proactive_threshold` 全部通过时，才把 `message_user` 暴露进工具列表；且若用户在后台执行中途介入，通过 `interaction_epoch` 自动抑制过时发声。

4. **真实沙箱与安全护栏（[`gwa/tools/sandbox.py`](gwa/tools/sandbox.py), [`gwa/tools/web.py`](gwa/tools/web.py)）**
   - 文件工具通过 `Path.resolve().is_relative_to()` 阻止 `..` 与符号链接越狱，自动过滤 `.cache` / `.git` / `__pycache__`。
   - `run_shell` 在独立进程组执行（`start_new_session=True`），超时（默认 `30s`）用 `os.killpg` 强杀整棵子进程树，输出截断至 `8 KB`，将包管理器缓存重定向到 `workspace/` 之外并内置本地危险命令拦截。
   - 网络工具支持 Tavily（配置 `GWA_TAVILY_API_KEY`）与零 Key 免费的 **DuckDuckGo（`ddgs`）** 自动降级，配合 `web_fetch` 干净抽取网页正文。

---

## ⚡ 快速上手

### 方式一：单进程快速试跑（最快体验）

```bash
git clone -b v2/autonomous-gwt https://github.com/giansha/Global-Workspace-Agents.git
cd Global-Workspace-Agents
python3 -m pip install -e ".[dev]"

# 配置任意 OpenAI 兼容端点（OpenAI / DashScope 千问 / DeepSeek / Kimi / vLLM 等）
export GWA_API_BASE_URL="https://api.openai.com/v1"
export GWA_API_KEY="sk-..."
export GWA_MAIN_MODEL="gpt-4o"
export GWA_FAST_MODEL="gpt-4o-mini"                  # 可选，默认回退到 GWA_MAIN_MODEL
export GWA_EMBEDDING_MODEL="text-embedding-3-small"  # 可选，不配则自动降级中文安全的 FTS5

# 启动引擎并进入带实时认知观测的交互终端
gwa run --watch
```

> **小技巧**：进入后直接输入 `/tick` 可立即触发一次后台自主探索（不用等定时器），输入 `/state` 查看四项内驱力、活跃线索、已形成观点与工作区文件。

### 方式二：后台常驻 Daemon + 随时重连 CLI

关闭终端后 Agent 依然继续探索、写笔记并缓存主动消息：

```bash
# 终端 1（或 systemd / tmux）—— 常驻认知引擎 + 本地 SSE 控制面 (:8765)
gwa daemon

# 终端 2 —— 随时连接，自动高亮离线期间的主动消息并实时聊天
gwa chat --watch
```

### 方式三：Docker 持久化沙箱（推荐长期无人值守运行）

容器本身提供真正的操作系统级文件系统与进程隔离：

```bash
cp .env.example .env
# 编辑 .env 填入 GWA_API_BASE_URL、GWA_API_KEY、GWA_MAIN_MODEL 等

docker compose up -d --build

# 在宿主机随时连接聊天与观测
gwa chat --url http://127.0.0.1:8765 --watch
```

所有持久状态集中在 `./agent_home`（容器内挂载至 `/data/agent`）：

```text
agent_home/
├── SELF.md           # 可编辑的人格、表达风格与边界（首次启动自动生成默认中文/英文版）
├── config.toml       # 可选运行时配置文件
├── state.db          # SQLite WAL：三流事件、线索、内驱力、观点、用户画像、向量记忆
├── logs/traces.jsonl # 完整调试轨迹（含剥离后的潜意识 CoT）
└── workspace/        # Agent 专属真实沙箱工作区（notes/、scripts/、experiments/）
```

---

## 🖥 交互式 CLI 与大脑观测

`gwa chat` 与 `gwa run` 基于 `prompt_toolkit` + `rich` 实现异步无阻塞终端交互：后台触发的主动搭话会在空闲时自然弹出且不打断输入，重连时自动展示离线期间未读的主动消息。

| 斜杠命令 | 作用 |
| :--- | :--- |
| `/watch [on\|off]` | 开关实时滚动显示后台冲动竞争、Executive 决策与工具执行摘要 |
| `/thinking [on\|off]` | 开关查看剥离出来的潜意识原生思维链 CoT（默认关闭保持界面清爽） |
| `/state` | 卡片展示 4 项内驱力进度条、活跃线索、已形成观点、用户画像与今日 Token/周期用量 |
| `/files` | 列出 Agent 在 `workspace/` 中自主创建的笔记与脚本 |
| `/tick` | 手动立即触发一次 System 2 自主探索周期 |
| `/pause` / `/resume` | 暂停或恢复后台自适应调度 |
| `/quit` | 退出 CLI（`gwa daemon` 继续在后台存活运行） |

---

## ⚙️ 配置说明

配置优先级：**代码默认值 < `AGENT_HOME/config.toml` < `GWA_*` 环境变量**。

| 环境变量 / 配置键 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `GWA_AGENT_HOME` | `./agent_home` | 持久化数据目录 |
| `GWA_API_BASE_URL` | `https://api.openai.com/v1` | 任意 OpenAI 兼容接口地址 |
| `GWA_API_KEY` | `""` | API 密钥 |
| `GWA_MAIN_MODEL` | `gpt-4o` | 主力模型（System 1 聊天 + System 2 Executive） |
| `GWA_FAST_MODEL` | `""` *（回退至主力）* | 轻量模型（并行冲动竞争 + 记忆巩固） |
| `GWA_EMBEDDING_MODEL` | `""` *（降级 FTS5）* | 向量嵌入模型（不配时自动启用中文安全的 FTS5 `trigram` 检索） |
| `GWA_THINKING_PARAM_STYLE` | `auto` | `auto` \| `none` \| `enable_thinking` \| `reasoning_effort` |
| `GWA_CHAT_THINKING_MODE` | `off` | System 1 实时聊天思考预算（`off` \| `low` \| `medium`） |
| `GWA_EXECUTIVE_THINKING_MODE` | `low` | System 2 Executive 思考预算（`off` \| `low` \| `medium`） |
| `GWA_DEFAULT_LANGUAGE` | `zh-CN` | 冷启动默认语言包（`zh-CN` \| `en`），用户发言后自动跟随用户语言 |
| `GWA_TAVILY_API_KEY` | `""` | 可选 Tavily 密钥（未配置自动降级免费 `ddgs` 搜索） |
| `GWA_SOCIAL_COOLDOWN_SEC` | `900` | 两次主动搭话的最小冷却间隔（秒） |
| `GWA_MAX_UNANSWERED_PROACTIVE` | `1` | 用户未回复前允许连续主动搭话的最大次数 |
| `GWA_PROACTIVE_THRESHOLD` | `0.55` | 开放 Proactive Gate 所需的最低 `social_urge` |
| `GWA_MAX_AUTONOMOUS_CYCLES_PER_HOUR` | `20` | 后台自主探索每小时最大周期数护栏 |
| `GWA_MAX_DAILY_TOKENS` | `500000` | 每日 Token 上限护栏 |
| `GWA_SHELL_TIMEOUT_SEC` | `30` | 单次 `run_shell` 硬超时（秒，超时强杀进程组） |

<details>
<summary><strong>示例：阿里云百炼 DashScope / Qwen 双模型分层配置</strong></summary>

```bash
export GWA_API_BASE_URL="https://dashscope.aliyuncs.com/compatible-mode/v1"
export GWA_API_KEY="sk-..."
export GWA_MAIN_MODEL="qwen4-max"
export GWA_FAST_MODEL="qwen3.8-flash"
export GWA_EMBEDDING_MODEL="qwen3.7-text-embedding-flash"
export GWA_EXECUTIVE_THINKING_MODE="medium"
export GWA_DEFAULT_LANGUAGE="zh-CN"   # 或 "en"
```

</details>

---

## 📁 项目结构

```text
Global-Workspace-Agents/
├── gwa/
│   ├── config.py              # 分层配置加载（defaults < config.toml < GWA_*）
│   ├── bootstrap.py           # AGENT_HOME 冷启动初始化与中/英模板包
│   ├── storage/               # SQLite WAL 三流存储、来源归因护栏、NumPy + FTS5 混合检索
│   ├── llm/                   # 异步 OpenAI 客户端、流式 CoT 剥离、HTTP 400 自动降级
│   ├── tools/                 # 路径沙箱文件工具、进程组超时 Shell、Tavily/ddgs 联网与正文提取、认知工具
│   ├── cognition/             # 稳态内驱力、四层源监控上下文、并行冲动、记忆巩固、双系统引擎
│   ├── runtime/               # 自适应后台调度器与 FastAPI 本地 SSE 控制面 (:8765)
│   └── cli/                   # 交互式 `gwa daemon` / `gwa chat` / `gwa run` 终端客户端
├── tests/                     # 72 个单元测试、并发竞争、沙箱安全与 API 回归测试
├── docs/superpowers/          # v2 架构设计规范与分步实施计划
├── Dockerfile                 # 非 root 持久化沙箱容器
├── docker-compose.yml         # 开箱即用的挂载卷部署配置
└── pyproject.toml
```

---

## 🧪 开发与测试

```bash
python3 -m pip install -e ".[dev]"
python3 -m pytest tests/ -v
```

测试套件（共 72 项）覆盖了核心认知与安全边界：符号链接越狱拦截、子进程树超时强杀、流式跨 chunk 与未闭合 `<think>` 剥离、聊天并发到达瞬间抑制过时 `message_user`、短中文词（`<3` 字符）FTS5/LIKE 兜底检索，以及网关拒收 `enable_thinking` 时的自动降级缓存。

---

## 🗺 演进路线

- [x] **v2 核心引擎与持久化沙箱** —— 双系统 GWT、四层源监控、潜意识 CoT 隔离、SQLite WAL + NumPy/FTS5 混合记忆、Docker 打包与交互式 CLI 观测
- [ ] **Phase 2 Web 控制台** —— 将 Next.js 可观测面板接入 v2 Daemon SSE 接口（`:8765`）
- [ ] **即时通讯桥接** —— 可选接入 Telegram / Slack / Webhook，实现真正离屏触达的主动开聊
- [ ] **长程情景反思** —— 周期性跨天复盘与观点矛盾自动检测

---

## 📖 引用

如果本项目的架构或认知框架对你的研究或工程有所启发，欢迎引用：

```bibtex
@misc{shang2026theatermindllmscognitive,
      title={"Theater of Mind" for LLMs: A Cognitive Architecture Based on Global Workspace Theory},
      author={Wenlong Shang},
      year={2026},
      eprint={2604.08206},
      archivePrefix={arXiv},
      primaryClass={cs.MA},
      url={https://arxiv.org/abs/2604.08206},
}
```
