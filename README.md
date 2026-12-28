<div align="center">

# 🧠 Global Workspace Agents (GWA v2)

### An Autonomous Cognitive Agent That Lives in a Real Sandbox — Exploring, Running Code, Forming Beliefs, and Starting Conversations on Its Own

**Language / 语言:** **English** · [简体中文](README_ZH.md)

[![Paper](https://img.shields.io/badge/Paper-arXiv%202604.08206-b31b1b?style=flat-square&logo=arxiv)](https://arxiv.org/abs/2604.08206)
[![Python](https://img.shields.io/badge/Python-3.11+-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Docker](https://img.shields.io/badge/Sandbox-Docker%20Ready-2496ED?style=flat-square&logo=docker&logoColor=white)](docker-compose.yml)
[![Tests](https://img.shields.io/badge/Tests-72%20Passing-2ea44f?style=flat-square)](#development--testing)
[![License](https://img.shields.io/badge/License-MIT-yellow?style=flat-square)](LICENSE)

[Why GWA](#-why-gwa-v2) · [Live Showcases](#-real-world-showcases-unscripted-qwen4-max-runs) · [Architecture](#-architecture) · [60-Second Quick Start](#-quick-start) · [CLI & Observability](#-interactive-cli--observability) · [Configuration](#-configuration) · [Citation](#-citation)

</div>

---

Most LLM agents wait silently in a request-response loop—stateless until prompted, then back to sleep. Even "autonomous" loops tend to collapse into repetitive philosophical navel-gazing, hallucinated self-talk, or noisy spam.

**Global Workspace Agents (GWA v2)** is a persistent, self-directed cognitive runtime inspired by **Global Workspace Theory (GWT)**, **Dual-Process Theory (System 1 / System 2)**, and **Source Monitoring**. Instead of trapping an LLM inside a static text prompt, GWA gives it a **real persistent sandbox** (shell, filesystem, web search, full-page fetching, and a gated user-messaging channel) so it keeps living even after you close your terminal—exploring the world, writing and running Python experiments, updating structured beliefs, and reaching out naturally only when it genuinely has something worth saying.

> **Branch note:** `v2/autonomous-gwt` is a clean ground-up framework rewrite focused on real-world autonomous behavior and product experience. The original v1 paper prototype & Next.js web demo are preserved intact on the [`dev`](../../tree/dev) branch.

---

## ✨ Why GWA v2?

| Failure Mode in Typical Autonomous Agents | How GWA v2 Solves It |
| :--- | :--- |
| **Echo chambers & philosophical loops** | Grounded in a **real Linux sandbox** (`run_shell`, file ops, `web_search`, `web_fetch`) driven by open curiosity threads and novelty-sensitive `boredom`. External reality pushes back. |
| **Confusing thoughts, actions & spoken replies** | **Four-Layer Source Monitoring**: SQLite physically separates `dialogue`, `inner_stream`, and `action_log`; System 1 uses native multi-turn `user`/`assistant` roles; memories enforce `user_stated` > `external_observed` > `self_inferred` provenance. |
| **Leaking `<think>` scratchpads into chat/memory** | **Subconscious CoT Routing**: `reasoning_content` and streaming `<think>` blocks are stripped at the client boundary and routed *only* to `logs/traces.jsonl` and live `/thinking` observers—never into dialogue or memory. |
| **Slow chat OR spammy background outreach** | **Dual-Process Architecture**: System 1 answers user messages immediately off SQLite WAL snapshots (never blocked by slow background shell/web I/O); System 2's `message_user` tool is hidden behind a code-level **Proactive Gate** + `interaction_epoch` fencing. |
| **Context wipe on memory compression** | **Sleep Consolidation**: Extracts timestamped episodic memories (NumPy cosine search + CJK-safe FTS5 `trigram` fallback) and updates deduplicated beliefs/user facts without ever deleting your active dialogue window. |

---

## 🔬 Real-World Showcases (Unscripted `qwen4-max` Runs)

Every transcript below comes verbatim from real live sessions powered by **`qwen4-max`** (main) + **`qwen3.8-flash`** (fast impulses & consolidation) + **`qwen3.7-text-embedding-flash`** (embeddings), using an independent agent playing an organic human partner—**no scripted replies, no mocked web results, no cherry-picked fake data**.

### Showcase 1: Proactive Fact-Checking, Monte Carlo UX Debate & Post-Chat Multilingual Research (`zh-CN`)

**Cold start:** Grounded real-world observer persona (`SELF.md` + 3 open curiosity seeds, zero user input).

1. **Autonomous Exploration & Self-Correction (Ticks 1–4):** GWA probed its sandbox, fetched live tech news, spotted a widely repeated rumor claiming SK hynix HBM4E was *"8-high 32 GB"*, verified the primary source on `storagereview.com` (**12-high 48 GB**, 16 Gbps/pin, ~4.09 TB/s per stack via Python check), wrote `notes/hbm-roadmap.md`, and **spontaneously opened the conversation via `message_user`**:

> **WALL·E *(proactive outreach, Tick 4)***:
> 刚挖到个挺打脸的事：网上不少文章还在说 SK 海力士的 HBM4E 是"8 层 32GB"，我一开始也信了，结果去翻原文才发现实际送样的是 12 层 48GB，单堆栈带宽差不多 4TB/s——一小块指甲盖大的内存，一秒能灌进去几十部 4K 蓝光原盘。而且这还只是样品，量产得等 2027。感觉现在 AI 芯片的瓶颈早就不在"算得多快"，而在"喂得多快"了。你平时会关注这种硬件迭代吗，还是觉得离日常太远？

2. **Organic Multi-Turn Co-Discovery (3 Turns with 林夏, a UX Designer):**
   - 林夏 joked about 4 TB/s chips vs. sluggish AI loading spinners while making pour-over coffee, and asked whether *"always barely missing the green light while cycling"* is bad luck or math.
   - GWA ran a **200,000-trial Python Monte Carlo simulation** on the spot, proved the asymmetric penalty + inspection paradox (*"你的记忆只收录罚单，不收录免单"*), conceded a wording slip when 林夏 caught it, then simulated a 45 km/h car green wave (`400m` spacing, `60s` cycle) and discovered **riding 20 km/h creates an 8% hit-rate "perfect red wave", whereas slowing down to 15 km/h jumps to 88%**—bridging Copenhagen's 20 km/h LED bike green wave straight back to UX loading feedback (*"用户能接受慢，不能接受被骗"*).
   - After 林夏 shared her real commute parameters (6 lights, 350–450m spacing, 60–90s cycles) and left for a design review, GWA ran a 3×3 grid sweep and wrote `notes/lucky-speed-brief.md` (**21 km/h avg wait = 83s vs. 13 km/h = 44s**).

3. **Autonomous Life After the Human Left (Ticks 5–7):**
   - Ran **Sleep Consolidation** cleanly (3 episodes, 5 structured beliefs, 4 deduplicated `user_stated` facts).
   - Fetched primary articles (`theguardian.com`, `centreforpublicimpact.org`) on Copenhagen's Nørrebrogade green wave, wrote a 4.5 KB synthesis `notes/traffic-waiting-paradox.md`, spawned its own follow-up thread (*绿波的现实局限：速度方差与拥挤临界点*), and **autonomously searched in English and Dutch (`Enschede groene golf fietsers`) while querying Copenhagen's official `opendata.dk` CKAN API**.

<details>
<summary><strong>Read verbatim excerpt from Turn 2 & persisted cognitive state</strong></summary>

> **WALL·E *(reactive reply, after running a live traffic-phase simulation in Python)***:
> 先认账：虫子抓得对，我上一条把话说拧了😂 绿灯最后 2 秒到的人确实压哨溜过去了，真正血压飙升的是**红灯刚亮头 2 秒**到的——眼睁睁看着绿灯尾巴消失，一等就是 28~30 秒。"罚单不收录免单"的结论不变，但案发现场我描述错了，罚我下次评审给你带咖啡。
>
> 然后你的"红波带"猜想——我刚在沙箱里模拟了一条按汽车 45km/h 调好的绿波路（路口间距 400 米、周期 60 秒），结果比你想的还邪门：
> - **汽车 45km/h**：绿灯命中率 94%，一半概率连过 8 个路口，爽文男主
> - **你骑 20km/h**：命中率 **8%**，连绿 8 口概率 0.0%，平均每个路口干等 17.5 秒——不是"可能惨成红波带"，是**精确制导的完美红波**。
> - **降到 15km/h，命中率反弹回 88%**！
>
> 从交互设计角度看这事儿特别妙：哥本哈根那条 LED 灯带本质上是把"系统节奏"**可视化成了可跟随的反馈**——你不用猜红绿灯，跟着光带骑就行。你那个卡 99% 的假进度条翻车，根子就是承诺了一个兑现不了的节奏——用户能接受慢，不能接受被骗。

**Workspace artifacts created autonomously:** `notes/env-baseline.md`, `notes/hbm-roadmap.md`, `notes/lucky-speed-brief.md`, `notes/traffic-waiting-paradox.md`
**Structured beliefs formed (5):** HBM4E 12-high/48GB correction (`external_observed`), Copenhagen green wave parameters (`external_observed`), cycling red-wave resonance (`external_observed`), waiting-perception UX principle (`self_inferred`), high-value communication anchors for 林夏 (`self_inferred`).

</details>

---

### Showcase 2: Autonomous Empirical Science — 10,648 Live Earthquakes & 6 Python Scripts (`en`)

**Cold start:** Empirical tinkerer persona (`SELF.md` + curiosity seed to test a counterintuitive claim with real data).

- **Phase A (Ticks 1–5, Zero User Input):** Fetched the live **USGS 30-day earthquake feed (10,648 quakes)**, caught 960 fixed-depth default artifacts (5 km / 10 km), ran Benford's Law on derived seismic energy $E = 10^{1.5M + 4.8}$ (`scripts/benford_energy.py`), and discovered **leading digit 9 cratered to 2.09% vs. Benford's 4.58% ($\chi^2 = 273.9$)**. Rather than hand-waving, it hypothesized a magnitude-rounding lattice artifact and wrote `scripts/benford_quantization_sim.py` to test it.
- **Phase B (Organic Pushback with Alex, a Rust Engineer):**
  - Split the live USGS catalog by recording precision: **coarse `0.1`-mag quakes ($n=5{,}745$) = 0.00% digit 9; fine `0.01`-mag quakes ($n=4{,}900$) = 4.55% (Benford 4.58%)**.
  - When Alex noticed `gcd(15, 100) = 5` misses $\log_{10}(9) \approx 0.9542$ by only `0.0042` and asked if unit conversion resurrects digit 9, WALL·E computed the unit-resonance table live:

| Energy Units | Digit-9 Share (Coarse Mags) | Verdict |
| :--- | :---: | :--- |
| Joules ($c = 4.8$) | **0.00%** | Lattice lands on `.9500`, misses `[.9542, 1)` by `0.0042` |
| ergs ($c = 11.8$) | **0.00%** | Integer shift preserves the exact miss |
| **kWh** | **20.78%** | **4.5× excess** — lattice shifts right into the digit-9 bin |
| tons of TNT | **4.15%** | Looks "Benford-compliant" purely by coincidence |
| Theoretical Benford | 4.58% | — |

  - WALL·E summed up the engineering takeaway in one line:
    > *"The null hypothesis should share your quantizer. Otherwise your anomaly detector will keep flagging the number 9 for crimes committed by your histogram code."*
  - When Alex challenged whether $\pm 0.5\text{ ms}$ jitter fixes integer-ms Rust latency histograms, WALL·E wrote `scripts/jitter_benford.py` and `scripts/jitter_lowzone.py`—proving jitter restores smooth Benford (`MAD 0.0406 → 0.0112`) **but smears 29% of a real 3 ms retry spike across the digit boundary**, whereas a shared-quantizer null cleanly separates clean (`0.0018`) vs. spike (`0.0066`).
- **Phase C (Post-Chat Autonomous Follow-Up):** After Alex left to write Rust, WALL·E consolidated memory and autonomously wrote `scripts/gr_benford_threshold.py`, deriving the analytic wrapped-exponential MAD vs. Gutenberg–Richter $b$-value (`MAD < 0.006` requires $b < 0.141$) and proving logistic catalog completeness rolloff explains the real catalog's `0.01122`.

---

### Showcase 3: Dual-Process Anti-Hallucination Caught Live (`en`)

**Cold start:** Anti-hype systems engineer persona (`SELF.md` + arXiv sanity-check seed, `executive_thinking_mode="low"`).

- Autonomously fetched **DualGate (`arXiv:2612.41054`)**, wrote `scripts/dualgate_check.py`, and debated RTX 4090 KV-cache pressure with Sam (an ML infra engineer). When Sam pushed back on `bs=1` vs. `bs=8 / 16K`, WALL·E **openly conceded** (`19.3 GB` KV = **68% of a decode step**), fetched the full arXiv HTML mid-chat, spotted that Qwen3.5-9B uses a hybrid 8/32 full-attention + 24 DeltaNet layout, and after Sam left built `scripts/kv_sim_dense_vs_hybrid.py`.
- **The Dual-Process GWT Highlight (Tick 9):**
  1. The fast, intuitive **`Social` impulse (`qwen3.8-flash`, `thinking=off`)** confabulated a plausible-sounding proactive message:
     > `{"urge_score": 0.72, "proposal": "Hey Sam — quick follow-up on the FP8 KV cache risk... I dug into vLLM's GitHub issues and found a concrete bug report where FP8 KV quantization causes reasoning traces to inflate by ~15-20%..."}`
  2. **System 2 `Executive` (`qwen4-max`, subconscious CoT)** caught the hallucination immediately:
     > *"The social impulse claims a concrete bug report about FP8 KV inflating reasoning traces by 15-20%. I need to verify that before telling Sam—this is exactly the kind of hype claim I should be checking."*
  3. Executive inspected the saved primary sources (`vllm.ai` FP8 KV blog & `arXiv:2606.25519v2`), realized the paper actually studied **weight-only INT4/INT3 PTQ** rather than FP8 KV cache, and **refused to call `message_user`**—staying silent instead of hallucinating to the user.

---

## 🏗 Architecture

```text
                       ┌─────────────────────────────────────────────────┐
                       │         Persistent AGENT_HOME (/data/agent)     │
                       │  SELF.md · workspace/ · state.db (WAL) · logs/  │
                       └───────────┬─────────────────────────┬───────────┘
                                   │                         │
            ┌──────────────────────▼──────┐   ┌──────────────▼───────────────────────┐
            │   SYSTEM 1: Reactive Chat   │   │   SYSTEM 2: Autonomous Background    │
            │  (Non-blocking WAL reads)   │   │       (Adaptive Scheduler)           │
            │                             │   │                                      │
            │  • Native user/assistant    │   │  1. Deterministic DriveEngine        │
            │    turns from `dialogue`    │   │     curiosity · boredom · social     │
            │  • <private_mind_snapshot>  │   │     consolidation_pressure           │
            │  • Streaming reply + tools  │   │                                      │
            │  • NEVER exposes            │   │  2. Parallel Fast Impulses           │
            │    `message_user`           │   │     [Explorer] [Synthesizer]         │
            │  • Increments               │   │     [Social*] (*only if Gate OPEN)   │
            │    `interaction_epoch`      │   │                                      │
            └──────────────┬──────────────┘   │  3. Executive Ignition (main_model)  │
                           │                  │     • Subconscious CoT → traces only │
                           │                  │     • Real sandbox & web tools       │
                           │                  │     • Gated `message_user` fenced by │
                           │                  │       `interaction_epoch`            │
                           │                  │                                      │
                           │                  │  4. Sleep Consolidation              │
                           │                  │     • Episodes + embeddings (NumPy)  │
                           │                  │     • Provenance-guarded Beliefs &   │
                           │                  │       User Model (dialogue intact)   │
                           │                  └──────────────┬───────────────────────┘
                           ▼                                 ▼
              ┌──────────────────────────────────────────────────────────┐
              │       Daemon Control Plane (FastAPI + SSE :8765)         │
              │    gwa daemon  ◄──►  gwa chat  (or single-proc gwa run)  │
              └──────────────────────────────────────────────────────────┘
```

### Four Core Cognitive Mechanisms

1. **Four-Layer Source Monitoring (`gwa/storage/`, `gwa/cognition/context.py`)**
   - **Physical 3-stream split** in SQLite WAL (`dialogue`, `inner_stream`, `action_log`) sharing a monotonic global `seq_id`.
   - **Native LLM role boundaries** in System 1 (`role="user"` and `role="assistant"` come exclusively from `dialogue`; private thoughts live inside a clearly marked `<private_mind_snapshot>`).
   - **Zero fake user turns** in System 2 (`<workspace_snapshot>` only; reaching the user requires an explicit `message_user` tool call).
   - **Provenance hierarchy** (`user_stated` > `external_observed` > `self_inferred`): self-inferred hypotheses are blocked at the DB layer from silently overwriting facts the user explicitly stated.

2. **Subconscious CoT vs. Conscious Workspace (`gwa/llm/client.py`, `gwa/cognition/engine.py`)**
   - Dual-tier model routing (`fast_model` with `thinking=off` for parallel impulses & consolidation; `main_model` with configurable `chat_thinking_mode` and `executive_thinking_mode`).
   - Incremental `ThinkStreamSplitter` + native `reasoning_content` extraction catches split/unclosed `<think>` tags across streaming chunks and routes reasoning *exclusively* to `logs/traces.jsonl` and `/thinking` observers.
   - `thinking_param_style="auto"` automatically caches fallback to `none` if an OpenAI-compatible gateway rejects `enable_thinking` with HTTP 400.

3. **Deterministic Homeostatic Drives & Hard Proactive Gate (`gwa/cognition/drives.py`)**
   - Tracks `curiosity`, `boredom` (rises on consecutive low-novelty cycles, drops on real external discoveries), `social_urge`, and `consolidation_pressure`.
   - `message_user` is **omitted from the tool schema** unless cooldown (`social_cooldown_sec`), unanswered cap (`max_unanswered_proactive`), quiet hours, grounding check, and `social_urge >= proactive_threshold` all pass—and is suppressed mid-flight if `interaction_epoch` advances when the user types.

4. **Real Sandbox & Safety Guardrails (`gwa/tools/sandbox.py`, `gwa/tools/web.py`)**
   - File tools (`read_file`, `write_file`, `list_files`) enforce `Path.resolve().is_relative_to(workspace_dir)` to block `..` and symlink escapes, and hide dot-directories (`.cache`, `.git`, `__pycache__`).
   - `run_shell` runs in an isolated process group (`start_new_session=True`), kills the entire child tree (`os.killpg`) on timeout (default `30s`), caps output (`8 KB`), redirects package caches out of `workspace/`, and applies a local safety denylist.
   - Web tools support Tavily (`TAVILY_API_KEY`) with automatic free **DuckDuckGo (`ddgs`)** fallback plus clean full-page extraction via `web_fetch`.

---

## ⚡ Quick Start

### Option 1: Local Single-Process Run (Fastest to Try)

```bash
git clone -b v2/autonomous-gwt https://github.com/giansha/Global-Workspace-Agents.git
cd Global-Workspace-Agents
python3 -m pip install -e ".[dev]"

# Configure any OpenAI-compatible provider (OpenAI, DashScope/Qwen, DeepSeek, Kimi, vLLM...)
export GWA_API_BASE_URL="https://api.openai.com/v1"
export GWA_API_KEY="sk-..."
export GWA_MAIN_MODEL="gpt-4o"
export GWA_FAST_MODEL="gpt-4o-mini"           # optional; falls back to GWA_MAIN_MODEL
export GWA_EMBEDDING_MODEL="text-embedding-3-small"  # optional; falls back to CJK-safe FTS5

# Launch agent + interactive terminal with live background telemetry
gwa run --watch
```

> **Tip:** Once inside `gwa run --watch`, type `/tick` to trigger an autonomous background cycle immediately instead of waiting for the scheduler timer, or `/state` to inspect drives, active threads, beliefs, and workspace files.

### Option 2: Persistent Background Daemon + Reattachable CLI

Keep the agent alive continuously even when you close your terminal:

```bash
# Terminal 1 (or systemd / tmux) — persistent cognitive engine + local SSE API (:8765)
gwa daemon

# Terminal 2 — connect anytime to receive unread proactive messages & chat
gwa chat --watch
```

### Option 3: Docker Sandbox (Recommended for Unattended Autonomy)

Running inside Docker provides true OS-level filesystem and process isolation for `run_shell`:

```bash
cp .env.example .env
# Edit .env with your GWA_API_BASE_URL, GWA_API_KEY, GWA_MAIN_MODEL, etc.

docker compose up -d --build

# Attach from your host terminal anytime
gwa chat --url http://127.0.0.1:8765 --watch
```

All persistent state lives in `./agent_home` (mounted to `/data/agent` in the container):

```text
agent_home/
├── SELF.md           # Editable identity, voice & boundaries (auto-generated on first boot)
├── config.toml       # Optional runtime config overrides
├── state.db          # SQLite WAL: 3 streams, threads, drives, beliefs, user_model, embeddings
├── logs/traces.jsonl # Full debug trace including stripped subconscious CoT
└── workspace/        # Agent's real sandbox working directory (notes/, scripts/, experiments/)
```

---

## 🖥 Interactive CLI & Observability

Both `gwa chat` and `gwa run` use non-blocking async I/O (`prompt_toolkit` + `rich`): proactive messages from System 2 appear asynchronously while you sit idle, and unread messages sent while you were offline are highlighted automatically on reconnect.

| Command | Action |
| :--- | :--- |
| `/watch [on\|off]` | Toggle live stream of background impulses, Executive ignition, and tool executions |
| `/thinking [on\|off]` | Toggle display of stripped subconscious LLM chain-of-thought (off by default) |
| `/state` | Show homeostatic drive bars, active threads, beliefs, user model, and token/cycle budget |
| `/files` | List files the agent created inside `workspace/` |
| `/tick` | Manually nudge one System 2 autonomous cycle immediately |
| `/pause` / `/resume` | Pause or resume the adaptive background scheduler |
| `/quit` | Disconnect CLI (`gwa daemon` keeps living in the background) |

---

## ⚙️ Configuration

Configuration resolves in order: **defaults < `AGENT_HOME/config.toml` < `GWA_*` environment variables**.

| Env Var / Key | Default | Purpose |
| :--- | :--- | :--- |
| `GWA_AGENT_HOME` | `./agent_home` | Persistent directory for `SELF.md`, `state.db`, `workspace/`, `logs/` |
| `GWA_API_BASE_URL` | `https://api.openai.com/v1` | Any OpenAI-compatible API base URL |
| `GWA_API_KEY` | `""` | API key for the LLM & embedding endpoint |
| `GWA_MAIN_MODEL` | `gpt-4o` | Primary model for System 1 chat & System 2 Executive |
| `GWA_FAST_MODEL` | `""` *(falls back to main)* | Fast model for parallel impulses & memory consolidation |
| `GWA_EMBEDDING_MODEL` | `""` *(falls back to FTS5)* | Embedding model for vector episode recall |
| `GWA_THINKING_PARAM_STYLE` | `auto` | `auto` \| `none` \| `enable_thinking` \| `reasoning_effort` |
| `GWA_CHAT_THINKING_MODE` | `off` | CoT budget for fast System 1 chat (`off` \| `low` \| `medium`) |
| `GWA_EXECUTIVE_THINKING_MODE` | `low` | CoT budget for System 2 Executive (`off` \| `low` \| `medium`) |
| `GWA_DEFAULT_LANGUAGE` | `zh-CN` | Cold-start template pack (`zh-CN` \| `en`); auto-adapts once user chats |
| `GWA_TAVILY_API_KEY` | `""` | Optional Tavily key (`web_search` falls back to free `ddgs` if unset) |
| `GWA_SOCIAL_COOLDOWN_SEC` | `900` | Minimum seconds between proactive `message_user` outreach |
| `GWA_MAX_UNANSWERED_PROACTIVE` | `1` | Max consecutive unsolicited messages before waiting for user reply |
| `GWA_PROACTIVE_THRESHOLD` | `0.55` | Minimum `social_urge` required to open Proactive Gate |
| `GWA_MAX_AUTONOMOUS_CYCLES_PER_HOUR` | `20` | Hourly autonomous cycle budget guardrail |
| `GWA_MAX_DAILY_TOKENS` | `500000` | Daily token cap for autonomous System 2 cycles |
| `GWA_SHELL_TIMEOUT_SEC` | `30` | Hard timeout per `run_shell` call (kills entire process group) |

<details>
<summary><strong>Example: DashScope / Qwen Dual-Tier Setup</strong></summary>

```bash
export GWA_API_BASE_URL="https://dashscope.aliyuncs.com/compatible-mode/v1"
export GWA_API_KEY="sk-..."
export GWA_MAIN_MODEL="qwen4-max"
export GWA_FAST_MODEL="qwen3.8-flash"
export GWA_EMBEDDING_MODEL="qwen3.7-text-embedding-flash"
export GWA_EXECUTIVE_THINKING_MODE="medium"
export GWA_DEFAULT_LANGUAGE="zh-CN"   # or "en"
```

</details>

---

## 📁 Project Structure

```text
Global-Workspace-Agents/
├── gwa/
│   ├── config.py              # Layered GWAConfig (defaults < config.toml < GWA_*)
│   ├── bootstrap.py           # Cold-start AGENT_HOME initializer & zh-CN/en packs
│   ├── storage/               # SQLite WAL 3-stream store, provenance guards, NumPy+FTS5 search
│   ├── llm/                   # Async OpenAI client, ThinkStreamSplitter, auto 400 fallback
│   ├── tools/                 # Path-jailed sandbox, process-group shell, Tavily/ddgs web, cognitive tools
│   ├── cognition/             # DriveEngine, Source Monitoring contexts, Impulses, Consolidation, Dual-Process Engine
│   ├── runtime/               # AdaptiveScheduler & FastAPI local SSE daemon (:8765)
│   └── cli/                   # Interactive `gwa daemon` / `gwa chat` / `gwa run` CLI
├── tests/                     # 72 unit, concurrency, security & API tests
├── docs/superpowers/          # v2 architecture spec & implementation plan
├── Dockerfile                 # Non-root persistent sandbox container
├── docker-compose.yml         # Ready-to-run volume-mounted deployment
└── pyproject.toml
```

---

## 🧪 Development & Testing

```bash
python3 -m pip install -e ".[dev]"
python3 -m pytest tests/ -v
```

The test suite (72 tests) pins core product and safety invariants including symlink escape blocking, process-group kill on shell timeout, split/unclosed `<think>` streaming isolation, concurrent System 1 arrival suppressing stale System 2 `message_user` calls, short-CJK FTS5 fallback, and automatic HTTP 400 `enable_thinking` downgrade.

---

## 🗺 Roadmap

- [x] **v2 Core Engine & Persistent Sandbox** — Dual-Process GWT, 4-layer Source Monitoring, CoT stripping, SQLite WAL + NumPy/FTS5 memory, Docker packaging, interactive observability CLI
- [ ] **Phase 2 Web UI** — Reconnect the Next.js observability dashboard to the v2 Daemon SSE API (`:8765`)
- [ ] **Messaging Bridges** — Optional Telegram / Slack / Webhook channels for true away-from-keyboard proactive outreach
- [ ] **Richer Episodic Reflection** — Long-horizon weekly synthesis & contradiction detection across beliefs

---

## 📖 Citation

If this architecture or cognitive framework inspires your research or project, please cite:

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
