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


def test_load_config_precedence_and_explicit_agent_home(tmp_path, monkeypatch):
    env_home = tmp_path / "env_home"
    arg_home = tmp_path / "arg_home"
    env_home.mkdir()
    arg_home.mkdir()
    (env_home / "config.toml").write_text('daemon_port = 1111\n', encoding="utf-8")
    (arg_home / "config.toml").write_text(
        'daemon_port = 2222\nsocial_cooldown_sec = 450\nmain_model = "gpt-4.1"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("GWA_AGENT_HOME", str(env_home))
    monkeypatch.setenv("GWA_SOCIAL_COOLDOWN_SEC", "120")
    monkeypatch.setenv("GWA_SHELL_ALLOW_UNSAFE", "true")
    monkeypatch.setenv("GWA_PROACTIVE_THRESHOLD", "0.7")

    cfg = load_config(agent_home=arg_home)
    assert cfg.agent_home == arg_home
    # Explicit agent_home chooses arg_home/config.toml over env_home/config.toml
    assert cfg.daemon_port == 2222
    # Env var overrides config.toml
    assert cfg.social_cooldown_sec == 120
    assert cfg.shell_allow_unsafe is True
    assert cfg.proactive_threshold == 0.7
    assert cfg.main_model == "gpt-4.1"
    assert cfg.resolved_fast_model == "gpt-4.1"

    cfg_with_fast = cfg.model_copy(update={"fast_model": "gpt-4o-mini"})
    assert cfg_with_fast.resolved_fast_model == "gpt-4o-mini"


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
    assert [t["id"] for t in zh_pack.seed_threads] == ["seed-env", "seed-world", "seed-curiosity"]
    assert [t["id"] for t in en_pack.seed_threads] == ["seed-env", "seed-world", "seed-curiosity"]
    assert set(zh_pack.provenance_labels.keys()) == {"user_stated", "external_observed", "self_inferred"}
    assert set(en_pack.provenance_labels.keys()) == {"user_stated", "external_observed", "self_inferred"}
    assert "convenience store" not in en_pack.self_md.lower()
