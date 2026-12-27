# Global Workspace Agents v2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the Global Workspace Agents v2 persistent autonomous cognitive engine, daemon control plane, and interactive observability CLI on branch `v2/autonomous-gwt`.

**Architecture:** Dual-Process GWT engine backed by a single persistent `AGENT_HOME` directory (`SELF.md`, `workspace/`, SQLite WAL `state.db`, `logs/traces.jsonl`). System 1 provides non-blocking streaming chat with native multi-turn `dialogue` isolation and `<private_mind_snapshot>` framing; System 2 runs an adaptive background loop of deterministic homeostatic drives, parallel lightweight impulses (`Explorer`, `Synthesizer`, gate-conditional `Social`), Executive native tool calling with `interaction_epoch` fencing, and periodic Sleep memory consolidation.

**Tech Stack:** Python 3.11+, `pydantic>=2.7`, `openai>=1.50`, `httpx>=0.27`, `numpy>=1.26`, `fastapi>=0.115`, `uvicorn[standard]>=0.30`, `sse-starlette>=2.1`, `click>=8.1`, `rich>=13.7`, `prompt_toolkit>=3.0`, `beautifulsoup4>=4.12`, `ddgs>=9.0`, `tavily-python>=0.5`, `pytest>=8.0`, `pytest-asyncio>=0.24`.

**Spec:** `docs/superpowers/specs/2026-12-27-autonomous-gwt-v2-design.md`

## Global Constraints

- Target branch: `v2/autonomous-gwt`; `dev` remains untouched as the v1 archive.
- Python >= 3.11; installable as package `gwa` via `pyproject.toml` exposing `gwa` CLI (`gwa daemon`, `gwa chat`, `gwa run`).
- Single persistent directory `AGENT_HOME` (default `./agent_home` locally, `/data/agent` in Docker) containing `SELF.md`, `config.toml` (optional), `state.db` (SQLite WAL), `logs/traces.jsonl`, and `workspace/`.
- Strict four-layer Source Monitoring: physical 3-stream separation (`dialogue`, `inner_stream`, `action_log`) sharing global monotonic `seq_id`; native `user`/`assistant`/`tool` messages in System 1; `<workspace_snapshot>` without fake `user` chat turns in System 2; `provenance ∈ {'user_stated', 'external_observed', 'self_inferred'}` where `self_inferred` never silently overwrites `user_stated`.
- Subconscious CoT routing: `reasoning` (from `reasoning_content` or `<think>...</think>`) is logged ONLY to `logs/traces.jsonl` and live debug events — NEVER written to `dialogue`, `inner_stream`, `beliefs`, `user_model`, or `episodes`.
- Vector storage uses SQLite embedding BLOBs + NumPy cosine similarity (no ChromaDB), with SQLite FTS5 `trigram` + short-query `LIKE` fallback for CJK-safe retrieval when embeddings are unavailable.
- Proactive outreach (`message_user`) is architecturally gated: tool is only exposed to System 2 when `social_cooldown_sec` (default 900s), `max_unanswered_proactive` (default 1), quiet-hours check, and `social_urge >= proactive_threshold` (default 0.55) all pass.
- Non-blocking System 1: user chat reads latest committed SQLite WAL snapshot immediately without waiting on System 2's in-flight LLM/shell/web I/O; System 2 checks `interaction_epoch` to suppress stale `message_user` calls.
- Cold-start default language is `zh-CN` with built-in `zh-CN` and `en` template packs; auto-adapts to user language once dialogue starts.
- Default safety/budget guardrails: `run_shell` default timeout 30s, output cap 8192 bytes, `max_autonomous_cycles_per_hour = 20`, configurable `max_daily_tokens`.

## Review Focus

1. **Symlink escape & runaway process trees in sandbox tools**: A symlink inside `workspace/` pointing outside `workspace/`, or a shell command spawning a background child (`sleep 60 &`), must be blocked via `Path.resolve().is_relative_to()` and killed cleanly via `os.killpg()` on timeout. *(Pinned in Task 4)*
2. **Split/unclosed `<think>` tags during streaming**: Streaming chunks splitting `<thi` + `nk>secret</th` + `ink>visible` (or an unclosed `<think>`) must never leak reasoning text into visible chat output or `dialogue`. *(Pinned in Task 3)*
3. **Concurrent System 1 arrival mid-System 2 `message_user`**: When a user message increments `interaction_epoch` while System 2 is mid-Executive call and returns a `message_user` tool call, the stale proactive message MUST be suppressed while already-completed `action_log` observations persist safely. *(Pinned in Task 7)*
4. **Short CJK memory queries (<3 chars) without embeddings**: SQLite FTS5 `trigram` returns zero rows for 1–2 character queries like `"量子"`; short-query `LIKE` fallback must return matching Chinese memories. *(Pinned in Task 2)*
5. **Gateway HTTP 400 on `enable_thinking` & malformed tool-call JSON**: An OpenAI-compatible gateway rejecting `extra_body={"enable_thinking": ...}` with HTTP 400 must auto-downgrade `thinking_param_style` to `none` (cached) and retry; malformed tool arguments must be repaired or returned as a tool error rather than crashing the cycle. *(Pinned in Task 3)*

---

## File Map

```text
pyproject.toml                         # Package config, dependencies, `gwa` entrypoint
.env.example                           # Example environment configuration
.gitignore                             # Updated so `tests/` and `docs/superpowers/` are tracked
Dockerfile                             # Non-root Docker image running `gwa daemon`
docker-compose.yml                     # Persistent volume mount for /data/agent
gwa/
├── __init__.py                        # Package version
├── config.py                          # GWAConfig model, env + config.toml loader
├── bootstrap.py                       # AGENT_HOME initializer + zh-CN/en cold-start packs
├── storage/
│   ├── __init__.py
│   ├── models.py                      # Dataclasses for all persisted entities & events
│   ├── db.py                          # SQLite WAL store, migrations, 3-stream CRUD, provenance guards
│   └── vector.py                      # NumPy cosine search + FTS5 trigram / short-CJK LIKE fallback
├── llm/
│   ├── __init__.py
│   └── client.py                      # Async OpenAI client, CoT extractor, streaming parser, auto-fallback, traces
├── tools/
│   ├── __init__.py
│   ├── registry.py                    # ToolSpec, ToolRegistry, OpenAI schema export, dispatch
│   ├── sandbox.py                     # Path-jailed file tools + process-group timeout run_shell
│   ├── web.py                         # Tavily + ddgs web_search, httpx + bs4 web_fetch
│   └── cognitive.py                   # manage_thread, update_belief, update_user_model, message_user
├── cognition/
│   ├── __init__.py
│   ├── drives.py                      # Deterministic DriveEngine, Proactive Gate, adaptive interval
│   ├── context.py                     # System 1 & System 2 four-layer Source Monitoring prompt builders
│   ├── impulses.py                    # Parallel Explorer, Synthesizer, gated Social impulse modules
│   ├── consolidation.py               # Sleep/Consolidation cycle extracting episodes/beliefs/user_model
│   └── engine.py                      # Dual-Process CognitiveEngine (non-blocking S1, epoch-fenced S2)
├── runtime/
│   ├── __init__.py
│   ├── scheduler.py                   # Adaptive background loop, pause/resume, manual tick, budgets
│   └── server.py                      # FastAPI daemon control plane & SSE endpoints
└── cli/
    ├── __init__.py
    └── main.py                        # Click CLI: `gwa daemon`, `gwa chat`, `gwa run` + slash commands
tests/
├── test_config_and_bootstrap.py
├── test_storage_and_vector.py
├── test_llm_client.py
├── test_tools_sandbox_web.py
├── test_drives_and_context.py
├── test_impulses_and_consolidation.py
├── test_engine_dual_process.py
├── test_daemon_api.py
└── test_cli.py
```

---

### Task 1: Project Scaffolding, Configuration & Cold-Start Bootstrap

**Files:**
- Remove (on `v2/autonomous-gwt` only; preserved on `dev`): legacy v1 files (`app.py`, `config.py`, `engine.py`, `entropy_drive.py`, `server.py`, `workspace.py`, `agents/`, `memory/`, `tools/`, `frontend/`, `requirements.txt`, `requirements_server.txt`)
- Modify: `.gitignore` (allow tracking `tests/` and `docs/superpowers/`, ignore `agent_home/`)
- Create: `pyproject.toml`, `.env.example`, `gwa/__init__.py`, `gwa/config.py`, `gwa/bootstrap.py`
- Test: `tests/test_config_and_bootstrap.py`

**Interfaces:**
- Consumes: standard library, `pydantic`, `tomllib`
- Produces:
  - `GWAConfig` (Pydantic `BaseModel`) with `load_config(agent_home: Path | None = None) -> GWAConfig`
  - `ColdStartPack` dataclass & `get_cold_start_pack(language: str) -> ColdStartPack`
  - `bootstrap_agent_home(config: GWAConfig) -> Path` (idempotently creates `AGENT_HOME`, `SELF.md`, `workspace/notes/`, `workspace/README.md`, `logs/`)

- [ ] **Step 1: Clean v2 branch layout, create `pyproject.toml`, `.env.example`, update `.gitignore`, and install editable dev dependencies**

Remove legacy v1 source directories/files from the `v2/autonomous-gwt` working tree, update `.gitignore` to untrack `agent_home/` while allowing `tests/` and `docs/superpowers/`, create `pyproject.toml` with all Tech Stack dependencies plus `[project.scripts] gwa = "gwa.cli.main:cli"` and `[project.optional-dependencies] dev = ["pytest>=8.0", "pytest-asyncio>=0.24"]`, and run `python3 -m pip install -e ".[dev]"`.

Verify: `python3 -m pytest --version` exits 0.

- [ ] **Step 2: Write the failing tests in `tests/test_config_and_bootstrap.py`**

```python
from pathlib import Path
from gwa.config import GWAConfig, load_config
from gwa.bootstrap import bootstrap_agent_home, get_cold_start_pack


def test_load_config_defaults_and_toml_override(tmp_path, monkeypatch):
    monkeypatch.setenv("GWA_API_KEY", "sk-test")
    monkeypatch.setenv("GWA_AGENT_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir(parents=True)
    (tmp_path / "home" / "config.toml").write_text(
        'default_language = "en"\nsocial_cooldown_sec = 300\n', encoding="utf-8"
    )
    cfg = load_config()
    assert cfg.api_key == "sk-test"
    assert cfg.default_language == "en"
    assert cfg.social_cooldown_sec == 300
    assert cfg.max_unanswered_proactive == 1
    assert cfg.max_autonomous_cycles_per_hour == 20
    assert cfg.thinking_param_style == "auto"


def test_cold_start_packs_and_idempotent_bootstrap(tmp_path):
    cfg = GWAConfig(agent_home=tmp_path / "agent", default_language="zh-CN")
    home = bootstrap_agent_home(cfg)
    assert (home / "SELF.md").exists()
    assert (home / "workspace" / "notes").is_dir()
    assert (home / "workspace" / "README.md").exists()
    assert (home / "logs").is_dir()
    # User edit to SELF.md must survive subsequent bootstrap calls
    (home / "SELF.md").write_text("custom self", encoding="utf-8")
    bootstrap_agent_home(cfg)
    assert (home / "SELF.md").read_text(encoding="utf-8") == "custom self"
    zh_pack = get_cold_start_pack("zh-CN")
    en_pack = get_cold_start_pack("en")
    assert len(zh_pack.seed_threads) == 3
    assert len(en_pack.seed_threads) == 3
    assert "convenience store" not in en_pack.self_md.lower()
```

- [ ] **Step 3: Run test to verify it fails**

Run: `python3 -m pytest tests/test_config_and_bootstrap.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'gwa.config'`

- [ ] **Step 4: Implement `gwa/__init__.py`, `gwa/config.py`, and `gwa/bootstrap.py`**

- `gwa/config.py`: `GWAConfig` with fields:
  - `agent_home: Path = Path("./agent_home")`
  - `api_base_url: str = "https://api.openai.com/v1"`, `api_key: str = ""`
  - `main_model: str = "gpt-4o"`, `fast_model: str = ""`, `embedding_model: str = ""` (properties `resolved_fast_model` -> `fast_model or main_model`)
  - `thinking_param_style: Literal["auto", "none", "enable_thinking", "reasoning_effort"] = "auto"`
  - `chat_thinking_mode: Literal["off", "low", "medium"] = "off"`
  - `executive_thinking_mode: Literal["off", "low", "medium"] = "low"`
  - `tavily_api_key: str = ""`
  - `default_language: Literal["zh-CN", "en"] = "zh-CN"`
  - `social_cooldown_sec: int = 900`, `max_unanswered_proactive: int = 1`, `proactive_threshold: float = 0.55`, `quiet_hours: str = ""` (optional `"HH:MM-HH:MM"`)
  - `min_idle_interval_sec: int = 30`, `max_idle_interval_sec: int = 900`
  - `max_autonomous_cycles_per_hour: int = 20`, `max_daily_tokens: int = 500_000`
  - `shell_timeout_sec: int = 30`, `shell_max_output_bytes: int = 8192`, `shell_allow_unsafe: bool = False`
  - `dialogue_window_messages: int = 20`, `consolidation_event_threshold: int = 15`, `max_active_threads: int = 7`, `default_thread_max_steps: int = 6`
  - `daemon_host: str = "127.0.0.1"`, `daemon_port: int = 8765`
  - `load_config(agent_home: Path | None = None) -> GWAConfig`: precedence `defaults < config.toml < env vars (GWA_*)` (explicit `agent_home` argument takes priority for locating `config.toml`).
- `gwa/bootstrap.py`: `ColdStartPack(language, self_md, workspace_readme, seed_threads, provenance_labels)` with grounded `zh-CN` and `en` templates (3 seed threads: `seed-env`, `seed-world`, `seed-curiosity`; zero fictional scenes/visitors); `bootstrap_agent_home(config: GWAConfig) -> Path`.

- [ ] **Step 5: Run test to verify it passes**

Run: `python3 -m pytest tests/test_config_and_bootstrap.py -v`
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add -A
git commit -m "feat(v2): scaffold gwa package, config loader, and cold-start bootstrap"
```

---

### Task 2: SQLite Three-Stream Storage, Provenance Enforcement & Hybrid Vector/FTS5 Search

**Files:**
- Create: `gwa/storage/__init__.py`, `gwa/storage/models.py`, `gwa/storage/db.py`, `gwa/storage/vector.py`
- Test: `tests/test_storage_and_vector.py`

**Interfaces:**
- Consumes: `GWAConfig`, `ColdStartPack` from Task 1; `sqlite3`, `numpy`
- Produces:
  - Dataclasses in `gwa/storage/models.py`: `Provenance = Literal["user_stated", "external_observed", "self_inferred"]`, `DialogueEntry`, `InnerEntry`, `ActionEntry`, `OpenThread`, `Belief`, `UserFact`, `Episode`, `DriveState`
  - `StateStore(db_path: Path)`:
    - `initialize(seed_threads: list[dict] | None = None) -> None` (sets `PRAGMA journal_mode=WAL`, creates tables + FTS5 trigram index, seeds initial threads only if DB empty)
    - `append_dialogue(role, origin, content, delivered=True, thread_id=None) -> DialogueEntry`
    - `get_recent_dialogue(limit=20) -> list[DialogueEntry]`
    - `get_undelivered_proactive() -> list[DialogueEntry]`
    - `ack_dialogue(ids: list[int]) -> int`
    - `append_inner(kind, content, thread_id=None) -> InnerEntry`
    - `get_recent_inner(limit=10) -> list[InnerEntry]`
    - `append_action(channel, tool_name, args_json, result_summary, result_raw, success, novelty_score=0.0, duration_ms=0, thread_id=None) -> ActionEntry`
    - `get_recent_actions(limit=10) -> list[ActionEntry]`
    - `get_unconsolidated_events() -> dict[Literal["inner", "actions"], list]` (keys `"inner"` and `"actions"`) and `mark_consolidated(inner_ids: list[int], action_ids: list[int]) -> None`
    - `upsert_thread(...) -> OpenThread`, `list_threads(status: str | None = "active") -> list[OpenThread]`, `update_thread_status(thread_id, status, ...) -> OpenThread | None`
    - `upsert_belief(topic, statement, provenance, confidence, source_seq_ids=None) -> Belief`, `list_beliefs(limit=30) -> list[Belief]`
    - `upsert_user_fact(key, value, provenance, confidence, source_seq_ids=None) -> tuple[UserFact, bool]` (returns `(fact, updated)`; enforces provenance guard: `self_inferred` NEVER overwrites existing `user_stated`!)
    - `list_user_facts(limit=30) -> list[UserFact]`
    - `add_episode(summary, provenance, confidence, source_seq_ids=None, embedding: list[float] | None = None) -> Episode`
    - `get_drives() -> DriveState` & `save_drives(drives: DriveState) -> None`
    - `record_token_usage(prompt_tokens: int, completion_tokens: int) -> int` & `get_daily_tokens() -> int`
    - `record_autonomous_cycle() -> int` & `get_cycles_last_hour() -> int`
  - `MemoryRetriever(store: StateStore)`:
    - `search(query: str, query_embedding: list[float] | None = None, top_k: int = 5, min_score: float = 0.25) -> list[Episode]` (NumPy cosine over embedding BLOBs when available, else FTS5 `trigram` with short-query `< 3 chars` SQL `LIKE` fallback)

- [ ] **Step 1: Write the failing tests in `tests/test_storage_and_vector.py`**

```python
import numpy as np
from gwa.storage.db import StateStore
from gwa.storage.vector import MemoryRetriever


def test_three_streams_share_monotonic_seq_id_and_stay_isolated(tmp_path):
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    d = store.append_dialogue("user", "user_input", "你好")
    i = store.append_inner("decision", "我准备去查一下量子计算")
    a = store.append_action("autonomous", "web_search", '{"query":"qc"}', "found 3 results", "raw", True, 0.8, 120)
    assert d.seq_id < i.seq_id < a.seq_id
    assert [x.content for x in store.get_recent_dialogue()] == ["你好"]
    assert [x.content for x in store.get_recent_inner()] == ["我准备去查一下量子计算"]
    assert [x.tool_name for x in store.get_recent_actions()] == ["web_search"]


def test_provenance_prevents_self_inferred_overwriting_user_stated(tmp_path):
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    fact1, updated1 = store.upsert_user_fact("city", "Tokyo", "user_stated", 0.95)
    assert updated1 is True and fact1.value == "Tokyo"
    fact2, updated2 = store.upsert_user_fact("city", "Osaka", "self_inferred", 0.9)
    assert updated2 is False and fact2.value == "Tokyo" and fact2.provenance == "user_stated"
    fact3, updated3 = store.upsert_user_fact("city", "Kyoto", "user_stated", 1.0)
    assert updated3 is True and fact3.value == "Kyoto"


def test_vector_search_and_short_cjk_fts_fallback(tmp_path):
    """Covers Review Focus #4: short CJK queries (<3 chars) without embeddings."""
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    store.add_episode("用户提到自己很喜欢量子力学和科普书", "user_stated", 0.9, embedding=[1.0, 0.0, 0.0])
    store.add_episode("今天在沙箱里写了一个爬虫脚本", "external_observed", 0.8, embedding=[0.0, 1.0, 0.0])
    retriever = MemoryRetriever(store)
    # Vector path
    vec_hits = retriever.search("quantum", query_embedding=[0.98, 0.02, 0.0], top_k=1)
    assert len(vec_hits) == 1 and "量子" in vec_hits[0].summary
    # Fallback path (no embedding) with 2-char CJK query (< 3 chars breaks bare FTS5 trigram)
    cjk_short = retriever.search("量子", query_embedding=None, top_k=3)
    assert len(cjk_short) == 1 and "量子" in cjk_short[0].summary
    # Fallback path with >= 3-char CJK query via FTS5 trigram
    cjk_long = retriever.search("爬虫脚本", query_embedding=None, top_k=3)
    assert len(cjk_long) == 1 and "爬虫脚本" in cjk_long[0].summary
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/test_storage_and_vector.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'gwa.storage'`

- [ ] **Step 3: Implement `gwa/storage/models.py`, `gwa/storage/db.py`, and `gwa/storage/vector.py`**

- Use `sqlite3` with `PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000;` and thread-safe short connections / internal write lock so concurrent async reads from System 1 never block on System 2.
- Maintain `meta_kv` table holding `seq_counter` incremented atomically inside transactions.
- Store embeddings as `float32` raw bytes (`np.asarray(vec, dtype=np.float32).tobytes()`); create `episodes_fts` virtual table using `fts5(summary, content='episodes', content_rowid='id', tokenize='trigram')` kept in sync via triggers or `add_episode`.
- In `MemoryRetriever.search()`: when `query_embedding` is supplied and episodes have embeddings, compute vectorized normalized dot-product via NumPy and filter by `min_score`; otherwise if `len(query.strip()) < 3` use `WHERE summary LIKE ?`, else query `episodes_fts MATCH ?` with `LIKE` fallback if FTS returns empty.

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 -m pytest tests/test_storage_and_vector.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add gwa/storage tests/test_storage_and_vector.py
git commit -m "feat(v2): add SQLite WAL three-stream store, provenance guards, and hybrid memory search"
```

---

### Task 3: Unified Async LLM Client & Subconscious CoT Extraction

**Files:**
- Create: `gwa/llm/__init__.py`, `gwa/llm/client.py`
- Test: `tests/test_llm_client.py`

**Interfaces:**
- Consumes: `GWAConfig` from Task 1; `openai.AsyncOpenAI`
- Produces:
  - `ToolCallRequest(id: str, name: str, arguments: dict, raw_arguments: str, parse_error: str | None = None)`
  - `LLMResponse(content: str, reasoning: str, tool_calls: list[ToolCallRequest], prompt_tokens: int, completion_tokens: int, model: str)`
  - `ThinkStreamSplitter`: incremental state machine splitting `<think>...</think>` across arbitrary token boundaries into `(visible_chunk, reasoning_chunk)`
  - `TraceLogger(log_path: Path)`: `write(event_type: str, payload: dict) -> None` (append-only JSONL to `logs/traces.jsonl`)
  - `LLMClient(config: GWAConfig, trace_logger: TraceLogger | None = None)`:
    - `async chat(messages: list[dict], *, tier: Literal["fast", "main"] = "main", thinking_mode: Literal["off", "low", "medium"] = "off", tools: list[dict] | None = None, temperature: float = 0.7, max_tokens: int = 1024, on_content: Callable[[str], Awaitable[None] | None] | None = None, on_reasoning: Callable[[str], Awaitable[None] | None] | None = None, trace_tag: str = "") -> LLMResponse`
    - `async embed(texts: list[str]) -> list[list[float]] | None` (returns `None` cleanly if `embedding_model` is empty or endpoint errors)

- [ ] **Step 1: Write the failing tests in `tests/test_llm_client.py`**

```python
import pytest
from openai import BadRequestError
from gwa.config import GWAConfig
from gwa.llm.client import LLMClient, ThinkStreamSplitter, parse_tool_arguments, TraceLogger


def test_think_stream_splitter_handles_split_and_unclosed_tags():
    """Covers Review Focus #2: split/unclosed <think> across chunks never leaks."""
    splitter = ThinkStreamSplitter()
    chunks = ["Hello ", "<thi", "nk>secret ", "plan</th", "ink>World", "<think>dangling"]
    vis_parts, think_parts = [], []
    for c in chunks:
        v, t = splitter.feed(c)
        vis_parts.append(v)
        think_parts.append(t)
    v_end, t_end = splitter.flush()
    vis_parts.append(v_end)
    think_parts.append(t_end)
    assert "".join(vis_parts) == "Hello World"
    assert "secret plan" in "".join(think_parts)
    assert "dangling" in "".join(think_parts)


def test_parse_tool_arguments_repairs_trailing_comma_and_reports_unfixable():
    """Covers Review Focus #5 (part 2): malformed tool-call JSON repair."""
    parsed, err = parse_tool_arguments('{"query": "test",}')
    assert err is None and parsed == {"query": "test"}
    parsed2, err2 = parse_tool_arguments("not json at all")
    assert parsed2 == {} and err2 is not None


@pytest.mark.asyncio
async def test_client_auto_downgrades_on_400_unknown_thinking_param(tmp_path, monkeypatch):
    """Covers Review Focus #5 (part 1): HTTP 400 on enable_thinking caches fallback to none."""
    cfg = GWAConfig(agent_home=tmp_path, api_key="sk-test", thinking_param_style="auto")
    trace = TraceLogger(tmp_path / "traces.jsonl")
    client = LLMClient(cfg, trace_logger=trace)
    seen_calls = []

    class FakeMsg:
        content = "<think>hidden</think>Visible reply"
        reasoning_content = "extra reason"
        tool_calls = None

    class FakeUsage:
        prompt_tokens = 10
        completion_tokens = 5

    class FakeResp:
        choices = [type("C", (), {"message": FakeMsg()})()]
        usage = FakeUsage()

    async def fake_create(**kwargs):
        seen_calls.append(kwargs)
        if "extra_body" in kwargs:
            raise BadRequestError("unknown parameter enable_thinking", response=type("R", (), {"status_code": 400, "headers": {}, "request": None})(), body=None)
        return FakeResp()

    monkeypatch.setattr(client._client.chat.completions, "create", fake_create)
    resp = await client.chat([{"role": "user", "content": "hi"}], thinking_mode="off", trace_tag="test")
    assert resp.content == "Visible reply"
    assert "hidden" in resp.reasoning and "extra reason" in resp.reasoning
    assert client.effective_thinking_style == "none"
    assert len(seen_calls) == 2
    # Subsequent call should not pass extra_body
    await client.chat([{"role": "user", "content": "hi2"}], thinking_mode="off")
    assert "extra_body" not in seen_calls[-1]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/test_llm_client.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'gwa.llm'`

- [ ] **Step 3: Implement `gwa/llm/__init__.py` and `gwa/llm/client.py`**

- Implement `ThinkStreamSplitter` buffering up to `len("</think>")` tail characters whenever a partial tag prefix (`<`, `<t`, ..., `</think`) is seen so partial tag fragments never leak into visible output.
- Implement `parse_tool_arguments(raw: str) -> tuple[dict, str | None]` attempting `json.loads`, then stripping markdown fences & trailing commas before falling back to `({}, error_msg)`.
- Implement `LLMClient` with retry backoff (3 attempts on connection/rate limit), streaming support when `on_content` or `on_reasoning` is passed, `thinking_param_style` auto-fallback caching on `BadRequestError`, and JSONL logging to `TraceLogger`.

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 -m pytest tests/test_llm_client.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add gwa/llm tests/test_llm_client.py
git commit -m "feat(v2): add async LLMClient with CoT stream splitter and auto thinking fallback"
```

---

### Task 4: Sandbox, Web & Cognitive Tools + Registry

**Files:**
- Create: `gwa/tools/__init__.py`, `gwa/tools/registry.py`, `gwa/tools/sandbox.py`, `gwa/tools/web.py`, `gwa/tools/cognitive.py`
- Test: `tests/test_tools_sandbox_web.py`

**Interfaces:**
- Consumes: `GWAConfig` (Task 1), `StateStore` (Task 2)
- Produces:
  - `ToolResult(success: bool, output: str, summary: str, novelty_score: float = 0.0, mutates_workspace: bool = False, data: dict | None = None)`
  - `ToolSpec(name, description, parameters, handler, mutates_workspace=False)`
  - `ToolRegistry`: `register(spec)`, `openai_schemas(allowed_names: set[str] | None = None) -> list[dict]`, `async execute(name: str, arguments: dict) -> ToolResult`, `is_workspace_mutating(name: str) -> bool`
  - `build_sandbox_tools(workspace_dir: Path, config: GWAConfig) -> list[ToolSpec]` (`read_file`, `write_file`, `list_files`, `run_shell`)
  - `build_web_tools(config: GWAConfig) -> list[ToolSpec]` (`web_search`, `web_fetch`)
  - `build_cognitive_tools(store: StateStore, on_proactive_message: Callable[[DialogueEntry], Awaitable[None]] | None = None) -> list[ToolSpec]` (`manage_thread`, `update_belief`, `update_user_model`, `message_user`)

- [ ] **Step 1: Write the failing tests in `tests/test_tools_sandbox_web.py`**

```python
import os
import pytest
from gwa.config import GWAConfig
from gwa.storage.db import StateStore
from gwa.tools.registry import ToolRegistry
from gwa.tools.sandbox import build_sandbox_tools
from gwa.tools.web import extract_readable_text
from gwa.tools.cognitive import build_cognitive_tools


@pytest.mark.asyncio
async def test_sandbox_blocks_traversal_and_symlink_escape(tmp_path):
    """Covers Review Focus #1 (part 1): symlink escape blocked via Path.resolve()."""
    ws = tmp_path / "workspace"
    ws.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("TOP_SECRET", encoding="utf-8")
    os.symlink(outside, ws / "escape_link.txt")

    reg = ToolRegistry()
    for t in build_sandbox_tools(ws, GWAConfig(agent_home=tmp_path)):
        reg.register(t)

    r1 = await reg.execute("read_file", {"path": "../secret.txt"})
    assert r1.success is False
    r2 = await reg.execute("read_file", {"path": "escape_link.txt"})
    assert r2.success is False
    r3 = await reg.execute("write_file", {"path": "notes/hi.md", "content": "hello"})
    assert r3.success is True
    r4 = await reg.execute("read_file", {"path": "notes/hi.md"})
    assert r4.success is True and r4.output == "hello"


@pytest.mark.asyncio
async def test_run_shell_kills_process_group_on_timeout_and_blocks_denylist(tmp_path):
    """Covers Review Focus #1 (part 2): timeout kills child process tree cleanly."""
    ws = tmp_path / "workspace"
    ws.mkdir()
    cfg = GWAConfig(agent_home=tmp_path, shell_timeout_sec=1, shell_max_output_bytes=200)
    reg = ToolRegistry()
    for t in build_sandbox_tools(ws, cfg):
        reg.register(t)

    blocked = await reg.execute("run_shell", {"command": "rm -rf /"})
    assert blocked.success is False and "blocked" in blocked.output.lower()

    timed_out = await reg.execute("run_shell", {"command": "python3 -c 'import time; time.sleep(10)' & wait", "timeout_sec": 1})
    assert timed_out.success is False and "timeout" in timed_out.output.lower()

    ok = await reg.execute("run_shell", {"command": "python3 -c 'print(2+2)'"})
    assert ok.success is True and "4" in ok.output


def test_web_fetch_extract_readable_text_strips_scripts_and_truncates():
    html = "<html><head><style>body{}</style><script>alert(1)</script></head><body><nav>Menu</nav><main><h1>Title</h1><p>Real article text.</p></main></body></html>"
    text = extract_readable_text(html, max_chars=100)
    assert "Real article text." in text
    assert "alert(1)" not in text


@pytest.mark.asyncio
async def test_cognitive_tools_manage_threads_and_proactive_message(tmp_path):
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    delivered = []

    async def on_msg(entry):
        delivered.append(entry)

    reg = ToolRegistry()
    for t in build_cognitive_tools(store, on_proactive_message=on_msg):
        reg.register(t)

    res = await reg.execute("manage_thread", {"action": "create", "title": "Rust", "question": "Why borrow checker?"})
    assert res.success is True and len(store.list_threads("active")) == 1
    msg_res = await reg.execute("message_user", {"content": "刚看到个有意思的对比，想听听你怎么看"})
    assert msg_res.success is True and len(delivered) == 1
    assert store.get_undelivered_proactive()[0].origin == "proactive_outreach"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/test_tools_sandbox_web.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'gwa.tools'`

- [ ] **Step 3: Implement `gwa/tools/registry.py`, `gwa/tools/sandbox.py`, `gwa/tools/web.py`, and `gwa/tools/cognitive.py`**

- `sandbox.py`: `_resolve_in_workspace(workspace_dir, rel_path)` uses `Path.resolve()` and enforces `resolved.is_relative_to(workspace_dir.resolve())`. `run_shell` uses `asyncio.create_subprocess_shell(..., cwd=workspace_dir, start_new_session=True)` and calls `os.killpg(proc.pid, signal.SIGKILL)` on timeout; truncates output to `shell_max_output_bytes`; blocks dangerous host patterns (`rm -rf /`, `sudo `, `mkfs`, `dd if=`, `:(){`) unless `shell_allow_unsafe=True`.
- `web.py`: `web_search` tries `TavilyClient` if `config.tavily_api_key` is set, otherwise runs `ddgs.DDGS().text()` in `asyncio.to_thread` (returning graceful error text if network unavailable); `web_fetch` uses `httpx.AsyncClient(follow_redirects=True, timeout=15)` + `extract_readable_text` via `BeautifulSoup` stripping `script/style/nav/footer/noscript`.
- `cognitive.py`: exposes `manage_thread`, `update_belief`, `update_user_model` (respecting provenance guard and returning clear message if `self_inferred` was blocked from overwriting `user_stated`), and `message_user` (writes `dialogue` with `origin='proactive_outreach', delivered=False`).

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 -m pytest tests/test_tools_sandbox_web.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add gwa/tools tests/test_tools_sandbox_web.py
git commit -m "feat(v2): implement sandbox, web, and cognitive tools with safety guards"
```

---

### Task 5: Deterministic Homeostatic Drives, Proactive Gate & Four-Layer Context Builders

**Files:**
- Create: `gwa/cognition/__init__.py`, `gwa/cognition/drives.py`, `gwa/cognition/context.py`
- Test: `tests/test_drives_and_context.py`

**Interfaces:**
- Consumes: `GWAConfig` (Task 1), `StateStore`, `DriveState`, `OpenThread`, `DialogueEntry`, `InnerEntry`, `ActionEntry`, `Belief`, `UserFact`, `Episode` (Task 2)
- Produces:
  - `ProactiveGateStatus(allowed: bool, reason: str)`
  - `DriveEngine(config: GWAConfig)`:
    - `update_before_cycle(store: StateStore, now: datetime | None = None) -> DriveState` (deterministic update of `curiosity`, `boredom`, `social_urge`, `consolidation_pressure`, plus time-based thread salience decay)
    - `recalibrate_after_cycle(store: StateStore, *, max_novelty: float, spoke_to_user: bool, took_action: bool, now: datetime | None = None) -> DriveState`
    - `on_user_message(store: StateStore, now: datetime | None = None) -> DriveState`
    - `check_proactive_gate(drives: DriveState, has_grounded_discovery: bool, now: datetime | None = None) -> ProactiveGateStatus`
    - `compute_next_interval_sec(drives: DriveState, took_action: bool) -> float`
  - `build_system1_messages(self_md: str, store: StateStore, recalled: list[Episode], language: str, now: datetime | None = None) -> list[dict]`
  - `build_system2_snapshot(self_md: str, store: StateStore, recalled: list[Episode], drives: DriveState, language: str, now: datetime | None = None) -> str`

- [ ] **Step 1: Write the failing tests in `tests/test_drives_and_context.py`**

```python
from datetime import datetime, timedelta, timezone
from gwa.config import GWAConfig
from gwa.storage.db import StateStore
from gwa.cognition.drives import DriveEngine
from gwa.cognition.context import build_system1_messages, build_system2_snapshot


def test_proactive_gate_enforces_cooldown_unanswered_cap_and_threshold(tmp_path):
    cfg = GWAConfig(agent_home=tmp_path, social_cooldown_sec=900, max_unanswered_proactive=1, proactive_threshold=0.55)
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    engine = DriveEngine(cfg)
    now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)

    d = store.get_drives()
    d.social_urge = 0.7
    d.unanswered_proactive = 1
    assert engine.check_proactive_gate(d, has_grounded_discovery=True, now=now).allowed is False

    d.unanswered_proactive = 0
    d.last_proactive_at = (now - timedelta(seconds=300)).isoformat()
    assert engine.check_proactive_gate(d, has_grounded_discovery=True, now=now).allowed is False

    d.last_proactive_at = (now - timedelta(seconds=1000)).isoformat()
    assert engine.check_proactive_gate(d, has_grounded_discovery=False, now=now).allowed is False
    assert engine.check_proactive_gate(d, has_grounded_discovery=True, now=now).allowed is True


def test_boredom_rises_without_novelty_and_resets_with_new_observation(tmp_path):
    cfg = GWAConfig(agent_home=tmp_path)
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    engine = DriveEngine(cfg)
    d1 = engine.recalibrate_after_cycle(store, max_novelty=0.0, spoke_to_user=False, took_action=False)
    d2 = engine.recalibrate_after_cycle(store, max_novelty=0.0, spoke_to_user=False, took_action=False)
    assert d2.boredom > d1.boredom
    d3 = engine.recalibrate_after_cycle(store, max_novelty=0.85, spoke_to_user=False, took_action=True)
    assert d3.boredom < d2.boredom
    assert d3.social_urge > d2.social_urge


def test_source_monitoring_separates_private_thoughts_from_dialogue_roles(tmp_path):
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    store.append_dialogue("user", "user_input", "最近在研究啥")
    store.append_dialogue("assistant", "reactive_reply", "刚在看 Rust 异步")
    store.append_inner("decision", "我还没告诉用户我发现了个内存泄漏的坑")
    store.upsert_user_fact("lang", "Python", "user_stated", 1.0)
    store.upsert_belief("async", "Structured concurrency reduces leaks", "external_observed", 0.8)

    msgs = build_system1_messages("I am WALL-E.", store, recalled=[], language="zh-CN")
    assert msgs[0]["role"] == "system"
    assert "<private_mind_snapshot>" in msgs[0]["content"]
    assert "内存泄漏的坑" in msgs[0]["content"]
    assert "用户完全看不到" in msgs[0]["content"]
    # Dialogue turns must ONLY contain actual spoken dialogue, never inner_stream
    turns = msgs[1:]
    assert [(m["role"], m["content"]) for m in turns] == [
        ("user", "最近在研究啥"),
        ("assistant", "刚在看 Rust 异步"),
    ]

    snap = build_system2_snapshot("I am WALL-E.", store, recalled=[], drives=store.get_drives(), language="zh-CN")
    assert "<dialogue_with_user>" in snap
    assert "<your_private_thoughts>" in snap
    assert "[用户曾说]" in snap
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/test_drives_and_context.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'gwa.cognition'`

- [ ] **Step 3: Implement `gwa/cognition/__init__.py`, `gwa/cognition/drives.py`, and `gwa/cognition/context.py`**

- `drives.py`: clamp all drives to `[0.0, 1.0]`. Compute `consolidation_pressure = min(1.0, unconsolidated_count / config.consolidation_event_threshold)`. Increase `boredom` by `+0.18` when `max_novelty < 0.25` (or no action taken), reduce by `0.45 * max_novelty` on novel observations. Boost `social_urge` by `0.35 * max_novelty` when `max_novelty >= 0.5`; reset `social_urge` to `0.05` and increment `unanswered_proactive` when `spoke_to_user=True`. In `on_user_message`, reset `unanswered_proactive = 0`, update `last_user_interaction_at`, set `social_urge = 0.1`. `compute_next_interval_sec` returns `min_idle_interval_sec` when `curiosity >= 0.6` and `took_action`, backing off smoothly up to `max_idle_interval_sec` when idle/low-curiosity.
- `context.py`: format `<private_mind_snapshot>` and `<workspace_snapshot>` cleanly using locale-aware provenance tags (`[用户曾说]`/`[查证观测]`/`[个人推测]` for `zh-CN`; `[user_stated]`/`[observed]`/`[inferred]` for `en`), real wall-clock time, silence duration, open threads, drives, beliefs, user facts, and recalled episodes.

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 -m pytest tests/test_drives_and_context.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add gwa/cognition tests/test_drives_and_context.py
git commit -m "feat(v2): implement homeostatic DriveEngine, Proactive Gate, and Source Monitoring contexts"
```

---

### Task 6: Parallel Heterogeneous Impulses & Sleep Consolidation Cycle

**Files:**
- Create: `gwa/cognition/impulses.py`, `gwa/cognition/consolidation.py`
- Test: `tests/test_impulses_and_consolidation.py`

**Interfaces:**
- Consumes: `LLMClient` (Task 3), `StateStore` (Task 2), `DriveState`, `ProactiveGateStatus` (Task 5)
- Produces:
  - `Impulse(module: Literal["explorer", "synthesizer", "social"], urge_score: float, proposal: str, target_thread_id: str | None = None, grounding_ref: str = "")`
  - `ImpulseCompetition(llm: LLMClient)`:
    - `async gather(workspace_snapshot: str, drives: DriveState, gate: ProactiveGateStatus, language: str) -> list[Impulse]` (runs `Explorer` and `Synthesizer` concurrently via `asyncio.gather`, and includes `Social` **only** when `gate.allowed is True`; all calls use `tier="fast"`, `thinking_mode="off"`, compact JSON parsing with graceful fallback)
  - `ConsolidationResult(episodes_created: int, beliefs_updated: int, user_facts_updated: int, consolidated_events: int)`
  - `MemoryConsolidator(llm: LLMClient, store: StateStore)`:
    - `async run(language: str) -> ConsolidationResult` (reads unconsolidated `inner_stream` + `action_log` + recent `dialogue` context without deleting `dialogue`, extracts structured `episodes`/`beliefs`/`user_model` via `fast_model`, computes optional embeddings, enforces provenance rules, marks source rows consolidated)

- [ ] **Step 1: Write the failing tests in `tests/test_impulses_and_consolidation.py`**

```python
import pytest
from gwa.storage.db import StateStore
from gwa.llm.client import LLMResponse
from gwa.cognition.drives import ProactiveGateStatus
from gwa.cognition.impulses import ImpulseCompetition
from gwa.cognition.consolidation import MemoryConsolidator


class StubLLM:
    def __init__(self, responses, embedding=None):
        self.responses = list(responses)
        self.calls = []
        self.embedding = embedding

    async def chat(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        text = self.responses.pop(0)
        return LLMResponse(content=text, reasoning="", tool_calls=[], prompt_tokens=10, completion_tokens=10, model="fast")

    async def embed(self, texts):
        return [self.embedding for _ in texts] if self.embedding else None


@pytest.mark.asyncio
async def test_impulse_competition_skips_social_when_gate_closed(tmp_path):
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    llm = StubLLM([
        '{"urge_score": 0.8, "proposal": "Search recent papers on GWT", "target_thread_id": "seed-world", "grounding_ref": "seed"}',
        '{"urge_score": 0.3, "proposal": "No note update needed", "target_thread_id": null, "grounding_ref": ""}',
    ])
    comp = ImpulseCompetition(llm)
    impulses = await comp.gather("<workspace_snapshot/>", store.get_drives(), ProactiveGateStatus(False, "cooldown"), "zh-CN")
    assert {i.module for i in impulses} == {"explorer", "synthesizer"}
    assert len(llm.calls) == 2
    assert all(call[1]["tier"] == "fast" and call[1]["thinking_mode"] == "off" for call in llm.calls)


@pytest.mark.asyncio
async def test_consolidation_extracts_episodes_and_preserves_dialogue(tmp_path):
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    store.append_dialogue("user", "user_input", "我住在东京")
    store.append_inner("decision", "查了一下东京本周科技展")
    store.append_action("autonomous", "web_search", "{}", "Tokyo tech meetup Friday", "raw", True, 0.8, 100)
    store.upsert_user_fact("city", "Tokyo", "user_stated", 1.0)

    llm = StubLLM([
        '''{
          "episodes": [{"summary": "查到东京周五有科技聚会", "provenance": "external_observed", "confidence": 0.9}],
          "beliefs": [{"topic": "tokyo_events", "statement": "东京周五有线下技术活动", "provenance": "external_observed", "confidence": 0.85}],
          "user_facts": [{"key": "city", "value": "Osaka", "provenance": "self_inferred", "confidence": 0.7}]
        }'''
    ], embedding=[0.5, 0.5])

    res = await MemoryConsolidator(llm, store).run("zh-CN")
    assert res.episodes_created == 1
    assert res.beliefs_updated == 1
    # Provenance guard must block self_inferred Osaka from overwriting user_stated Tokyo
    assert res.user_facts_updated == 0
    assert store.list_user_facts()[0].value == "Tokyo"
    # Dialogue window must remain completely intact
    assert len(store.get_recent_dialogue()) == 1
    # Unconsolidated inner/action events marked consolidated
    uncons = store.get_unconsolidated_events()
    assert len(uncons["inner"]) == 0 and len(uncons["actions"]) == 0
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/test_impulses_and_consolidation.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'gwa.cognition.impulses'`

- [ ] **Step 3: Implement `gwa/cognition/impulses.py` and `gwa/cognition/consolidation.py`**

- Keep impulse prompts narrow, functional, and free of theatrical roleplay (Explorer focuses on concrete epistemic gaps/tools; Synthesizer focuses on distilling findings into notes/beliefs or resolving stalled threads; Social focuses on whether a concrete discovery genuinely warrants opening a conversation and explicitly allows returning `urge_score: 0.0`).
- Parse JSON robustly (stripping optional markdown code fences; falling back to `urge_score=0.0` on unparseable output without crashing).
- In `MemoryConsolidator.run()`, skip LLM call and return zeros if there are no unconsolidated events; batch-embed all newly created episode summaries in a single `llm.embed()` call.

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 -m pytest tests/test_impulses_and_consolidation.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add gwa/cognition/impulses.py gwa/cognition/consolidation.py tests/test_impulses_and_consolidation.py
git commit -m "feat(v2): add parallel heterogeneous impulses and Sleep memory consolidation"
```

---

### Task 7: Dual-Process Cognitive Engine (Non-Blocking System 1 + Epoch-Fenced System 2)

**Files:**
- Create: `gwa/cognition/engine.py`
- Test: `tests/test_engine_dual_process.py`

**Interfaces:**
- Consumes: `GWAConfig`, `bootstrap_agent_home` (Task 1), `StateStore`, `MemoryRetriever` (Task 2), `LLMClient`, `TraceLogger` (Task 3), `ToolRegistry`, `build_sandbox_tools`, `build_web_tools`, `build_cognitive_tools` (Task 4), `DriveEngine`, `build_system1_messages`, `build_system2_snapshot` (Task 5), `ImpulseCompetition`, `MemoryConsolidator` (Task 6)
- Produces:
  - `EngineEvent(type: str, payload: dict, timestamp: str)`
  - `CognitiveEngine(config: GWAConfig, llm: LLMClient | None = None)`:
    - Public attributes: `store: StateStore`, `drives: DriveEngine`, `registry: ToolRegistry`, `interaction_epoch: int`
    - `subscribe() -> asyncio.Queue[EngineEvent]` & `unsubscribe(q)`
    - `async handle_user_message(content: str, on_token: Callable[[str], Awaitable[None]] | None = None) -> DialogueEntry` (non-blocking System 1: increments `interaction_epoch`, reads WAL snapshot immediately, streams reply, bounded tool loop max 5 steps using `workspace_lock` only for workspace-mutating tools, never exposes `message_user`)
    - `async run_autonomous_cycle(force: bool = False) -> dict` (System 2: checks budget & drives → runs consolidation if pressure >= 1.0 → parallel impulses → Executive ignition with `executive_thinking_mode` and bounded tool loop max 4 steps → suppresses `message_user` if `interaction_epoch` changed mid-cycle → recalibrates drives & broadcasts events)
    - `get_state_snapshot() -> dict` (drives, active threads, beliefs, user facts, daily tokens, hourly cycles, workspace files)

- [ ] **Step 1: Write the failing tests in `tests/test_engine_dual_process.py`**

```python
import asyncio
import pytest
from gwa.config import GWAConfig
from gwa.llm.client import LLMResponse, ToolCallRequest
from gwa.cognition.engine import CognitiveEngine


class ScriptedLLM:
    def __init__(self, handler):
        self._handler = handler

    async def chat(self, messages, **kwargs):
        return await self._handler(messages, kwargs)

    async def embed(self, texts):
        return None


@pytest.mark.asyncio
async def test_system1_streams_immediately_without_leaking_cot(tmp_path):
    cfg = GWAConfig(agent_home=tmp_path / "home")
    streamed = []

    async def handler(messages, kwargs):
        assert kwargs["thinking_mode"] == "off"
        tool_names = {t["function"]["name"] for t in (kwargs.get("tools") or [])}
        assert "message_user" not in tool_names
        if kwargs.get("on_content"):
            await kwargs["on_content"]("你好呀！")
        if kwargs.get("on_reasoning"):
            await kwargs["on_reasoning"]("SECRET_COT")
        return LLMResponse(content="你好呀！", reasoning="SECRET_COT", tool_calls=[], prompt_tokens=20, completion_tokens=5, model="main")

    engine = CognitiveEngine(cfg, llm=ScriptedLLM(handler))
    reply = await engine.handle_user_message("嗨", on_token=lambda tok: streamed.append(tok) or asyncio.sleep(0))
    assert reply.content == "你好呀！"
    assert "".join(streamed) == "你好呀！"
    dialogue = engine.store.get_recent_dialogue()
    assert all("SECRET_COT" not in d.content for d in dialogue)
    assert all("SECRET_COT" not in i.content for i in engine.store.get_recent_inner())


@pytest.mark.asyncio
async def test_epoch_fencing_suppresses_stale_proactive_message_when_user_interrupts(tmp_path):
    """Covers Review Focus #3: concurrent System 1 arrival suppresses System 2 message_user."""
    cfg = GWAConfig(agent_home=tmp_path / "home", social_cooldown_sec=0, proactive_threshold=0.1)
    exec_started = asyncio.Event()
    allow_exec_finish = asyncio.Event()

    async def handler(messages, kwargs):
        tag = kwargs.get("trace_tag", "")
        if tag.startswith("impulse_"):
            return LLMResponse(content='{"urge_score": 0.9, "proposal": "Share finding", "target_thread_id": null, "grounding_ref": "obs"}', reasoning="", tool_calls=[], prompt_tokens=5, completion_tokens=5, model="fast")
        if tag == "system2_executive":
            exec_started.set()
            await allow_exec_finish.wait()
            return LLMResponse(
                content="Decided to talk to user",
                reasoning="thinking...",
                tool_calls=[ToolCallRequest(id="tc1", name="message_user", arguments={"content": "Stale opener"}, raw_arguments='{"content":"Stale opener"}')],
                prompt_tokens=10, completion_tokens=10, model="main",
            )
        return LLMResponse(content="即时回复用户", reasoning="", tool_calls=[], prompt_tokens=10, completion_tokens=5, model="main")

    engine = CognitiveEngine(cfg, llm=ScriptedLLM(handler))
    # Seed a grounded observation + high social urge so Proactive Gate opens
    engine.store.append_action("autonomous", "web_search", "{}", "Found cool result", "raw", True, 0.9, 50)
    d = engine.store.get_drives()
    d.social_urge = 0.8
    engine.store.save_drives(d)

    s2_task = asyncio.create_task(engine.run_autonomous_cycle(force=True))
    await asyncio.wait_for(exec_started.wait(), timeout=2.0)

    # System 1 MUST finish immediately without waiting for System 2!
    reply = await asyncio.wait_for(engine.handle_user_message("在吗？"), timeout=1.0)
    assert reply.content == "即时回复用户"

    # Now let System 2 finish; its stale message_user MUST be suppressed
    allow_exec_finish.set()
    result = await s2_task
    assert result["suppressed_proactive"] is True
    assert all(m.content != "Stale opener" for m in engine.store.get_recent_dialogue())
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/test_engine_dual_process.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'gwa.cognition.engine'`

- [ ] **Step 3: Implement `gwa/cognition/engine.py`**

- Maintain `_workspace_lock = asyncio.Lock()` (acquired only when executing a tool with `registry.is_workspace_mutating(name) == True`), `_s2_lock = asyncio.Lock()` (so two System 2 cycles never overlap, while System 1 never acquires `_s2_lock`), and `interaction_epoch: int`.
- In `run_autonomous_cycle(force=False)`:
  - Capture `start_epoch = self.interaction_epoch`.
  - Check hourly cycle & daily token budget unless `force=True`.
  - Update drives; if `consolidation_pressure >= 1.0`, run `MemoryConsolidator` and return.
  - Run `ImpulseCompetition.gather()`.
  - Build System 2 Executive tool list: all sandbox/web/cognitive tools except `message_user`, adding `message_user` ONLY if `gate.allowed` is True.
  - Before executing `message_user` (or starting subsequent Executive tool steps), check `self.interaction_epoch != start_epoch`: if changed, suppress `message_user`, set `suppressed_proactive = True`, and finish cleanly while preserving any `action_log` rows already written.
  - Broadcast `EngineEvent`s (`impulse`, `ignition`, `tool_call`, `tool_result`, `thinking`, `proactive_message`, `drive_update`, `consolidation`) to all subscriber queues without blocking.

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 -m pytest tests/test_engine_dual_process.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add gwa/cognition/engine.py tests/test_engine_dual_process.py
git commit -m "feat(v2): implement Dual-Process CognitiveEngine with non-blocking S1 and epoch-fenced S2"
```

---

### Task 8: Adaptive Background Scheduler, FastAPI Daemon Control Plane & Docker Packaging

**Files:**
- Create: `gwa/runtime/__init__.py`, `gwa/runtime/scheduler.py`, `gwa/runtime/server.py`, `Dockerfile`, `docker-compose.yml`
- Test: `tests/test_daemon_api.py`

**Interfaces:**
- Consumes: `GWAConfig` (Task 1), `CognitiveEngine` (Task 7)
- Produces:
  - `AdaptiveScheduler(engine: CognitiveEngine)`:
    - `start() -> None`, `async stop() -> None`, `pause() -> None`, `resume() -> None`, `paused: bool`, `next_wakeup_at: str | None`, `async trigger_now() -> dict`
  - `create_app(config: GWAConfig | None = None, engine: CognitiveEngine | None = None) -> FastAPI`:
    - `GET /api/health` → `{"status": "ok", "version": str}`
    - `GET /api/state` → engine state snapshot + `{"paused": bool, "next_wakeup_at": str | None}`
    - `GET /api/dialogue?limit=50` → `{"messages": list[dict]}`
    - `POST /api/dialogue/ack` (`{"ids": list[int]}`) → `{"acked": int}`
    - `POST /api/chat` (SSE streaming `token`, `tool_call`, `tool_result`, `done`, `error`)
    - `GET /api/events` (SSE streaming live `EngineEvent`s)
    - `POST /api/control/tick` → cycle result dict
    - `POST /api/control/pause` & `POST /api/control/resume` → `{"paused": bool}`
    - `GET /api/workspace/files` → `{"files": list[str]}` (safely walks `AGENT_HOME/workspace/`)

- [ ] **Step 1: Write the failing tests in `tests/test_daemon_api.py`**

```python
import json
import pytest
from httpx import AsyncClient, ASGITransport
from gwa.config import GWAConfig
from gwa.llm.client import LLMResponse
from gwa.cognition.engine import CognitiveEngine
from gwa.runtime.server import create_app


class DummyLLM:
    async def chat(self, messages, **kwargs):
        tag = kwargs.get("trace_tag", "")
        if tag.startswith("impulse_"):
            return LLMResponse(content='{"urge_score": 0.5, "proposal": "check files", "target_thread_id": null, "grounding_ref": ""}', reasoning="", tool_calls=[], prompt_tokens=5, completion_tokens=5, model="fast")
        if kwargs.get("on_content"):
            await kwargs["on_content"]("收到！")
        return LLMResponse(content="收到！", reasoning="", tool_calls=[], prompt_tokens=10, completion_tokens=5, model="main")

    async def embed(self, texts):
        return None


@pytest.mark.asyncio
async def test_daemon_api_lifecycle_chat_dialogue_ack_and_controls(tmp_path):
    cfg = GWAConfig(agent_home=tmp_path / "home")
    engine = CognitiveEngine(cfg, llm=DummyLLM())
    app = create_app(cfg, engine=engine)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        h = await client.get("/api/health")
        assert h.status_code == 200 and h.json()["status"] == "ok"

        # Seed an undelivered proactive message and verify retrieval + ack
        p = engine.store.append_dialogue("assistant", "proactive_outreach", "刚发现个有趣的东西", delivered=False)
        dlg = await client.get("/api/dialogue?limit=20")
        assert dlg.status_code == 200
        assert any(m["id"] == p.id and m["delivered"] is False for m in dlg.json()["messages"])

        ack = await client.post("/api/dialogue/ack", json={"ids": [p.id]})
        assert ack.status_code == 200 and ack.json()["acked"] == 1

        # Chat SSE endpoint
        chat_resp = await client.post("/api/chat", json={"message": "你好"})
        assert chat_resp.status_code == 200
        assert "收到！" in chat_resp.text

        # Pause / resume / manual tick
        assert (await client.post("/api/control/pause")).json()["paused"] is True
        assert (await client.post("/api/control/resume")).json()["paused"] is False
        tick = await client.post("/api/control/tick")
        assert tick.status_code == 200
        state = await client.get("/api/state")
        assert state.status_code == 200 and "drives" in state.json()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/test_daemon_api.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'gwa.runtime'`

- [ ] **Step 3: Implement `gwa/runtime/scheduler.py`, `gwa/runtime/server.py`, `Dockerfile`, and `docker-compose.yml`**

- `scheduler.py`: `AdaptiveScheduler` runs an `asyncio.Task` sleeping until `next_interval` (interruptible via `asyncio.Event` on stop/resume), checks `paused` and budget guardrails before calling `engine.run_autonomous_cycle()`.
- `server.py`: FastAPI app with `lifespan` starting/stopping `AdaptiveScheduler`; SSE endpoints using `sse_starlette.sse.EventSourceResponse`; `/api/workspace/files` safely walking `AGENT_HOME/workspace/`.
- `Dockerfile`: `python:3.12-slim`, installs package cleanly as non-root `agent` user (`UID 1000`), sets `GWA_AGENT_HOME=/data/agent` and `GWA_DAEMON_HOST=0.0.0.0`, runs `gwa daemon`.
- `docker-compose.yml`: mounts `./agent_home:/data/agent`, exposes `127.0.0.1:8765:8765`, loads `.env`, `restart: unless-stopped`.

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 -m pytest tests/test_daemon_api.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add gwa/runtime Dockerfile docker-compose.yml tests/test_daemon_api.py
git commit -m "feat(v2): add AdaptiveScheduler, FastAPI daemon API, and Docker sandbox packaging"
```

---

### Task 9: Interactive CLI (`gwa daemon`, `gwa chat`, `gwa run`) & Live Observability

**Files:**
- Create: `gwa/cli/__init__.py`, `gwa/cli/main.py`
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: `GWAConfig`, `load_config` (Task 1), `CognitiveEngine` (Task 7), `AdaptiveScheduler`, `create_app` (Task 8); `click`, `rich`, `prompt_toolkit`, `httpx`
- Produces:
  - Click CLI group `cli` with commands:
    - `gwa daemon [--host] [--port] [--agent-home]`
    - `gwa chat [--url http://127.0.0.1:8765] [--watch] [--thinking]`
    - `gwa run [--agent-home] [--watch] [--thinking]` (starts embedded engine + scheduler in-process and launches interactive chat UI)
  - `SlashCommandHandler`: pure testable handler for `/watch [on|off]`, `/thinking [on|off]`, `/state`, `/files`, `/tick`, `/pause`, `/resume`, `/quit`, `/help`
  - `render_state_panel(state: dict)` & `render_event_line(event_type: str, payload: dict, show_watch: bool, show_thinking: bool) -> str | None`

- [ ] **Step 1: Write the failing tests in `tests/test_cli.py`**

```python
from click.testing import CliRunner
from gwa.cli.main import cli, render_event_line, parse_slash_command


def test_cli_help_lists_daemon_chat_and_run():
    runner = CliRunner()
    res = runner.invoke(cli, ["--help"])
    assert res.exit_code == 0
    for cmd in ("daemon", "chat", "run"):
        assert cmd in res.output


def test_event_visibility_respects_watch_and_thinking_toggles():
    # Proactive messages ALWAYS render regardless of watch/thinking toggles
    proactive = render_event_line("proactive_message", {"content": "刚看到一篇论文"}, show_watch=False, show_thinking=False)
    assert proactive is not None and "刚看到一篇论文" in proactive

    # Background impulses only render when watch=True
    assert render_event_line("impulse", {"module": "explorer", "proposal": "search"}, show_watch=False, show_thinking=False) is None
    assert render_event_line("impulse", {"module": "explorer", "proposal": "search"}, show_watch=True, show_thinking=False) is not None

    # Stripped CoT ONLY renders when thinking=True
    assert render_event_line("thinking", {"reasoning": "internal draft"}, show_watch=True, show_thinking=False) is None
    cot = render_event_line("thinking", {"reasoning": "internal draft"}, show_watch=False, show_thinking=True)
    assert cot is not None and "internal draft" in cot


def test_parse_slash_commands():
    assert parse_slash_command("/watch on") == ("watch", "on")
    assert parse_slash_command("/thinking off") == ("thinking", "off")
    assert parse_slash_command("/tick") == ("tick", "")
    assert parse_slash_command("普通消息") is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/test_cli.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'gwa.cli'`

- [ ] **Step 3: Implement `gwa/cli/__init__.py` and `gwa/cli/main.py`**

- Use `prompt_toolkit` (`PromptSession` with `patch_stdout()`) + `rich.console.Console` so background SSE events (`proactive_message`, `/watch` impulses/tools, `/thinking` CoT) print cleanly above the active input prompt without garbling user typing.
- On `gwa chat` connect: call `GET /api/dialogue`, display recent turns + highlight undelivered proactive messages, then call `POST /api/dialogue/ack`; launch background SSE reader task on `GET /api/events`.
- On `gwa run`: instantiate `CognitiveEngine` + `AdaptiveScheduler` directly in the same asyncio loop, render unread proactive messages from SQLite, subscribe directly to `engine.subscribe()`, and run the same async prompt/command loop.

- [ ] **Step 4: Run full test suite across all tasks**

Run: `python3 -m pytest tests/ -v`
Expected: ALL tests across Tasks 1–9 PASS, and `gwa --help` exits 0.

- [ ] **Step 5: Commit**

```bash
git add gwa/cli tests/test_cli.py
git commit -m "feat(v2): add interactive CLI (daemon, chat, run) with live cognitive observability"
```
