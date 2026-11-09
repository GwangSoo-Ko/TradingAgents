"""Swing config: LLM block, neutralized long-term channels, roots, collisions, clock (§2.7, §2.8, §6.1, §7.3)."""

from __future__ import annotations

import copy
import dataclasses
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tradingagents.swing import config as config_module, contract as C
from tradingagents.swing.config import (
    SwingConfigError,
    build_swing_config,
    resolve_clock,
    resolve_live_level,
    resolve_roots,
    validate_swing_config,
)
from tradingagents.swing.rules import RULES

GOLDEN_NOW = datetime(2026, 9, 17, 23, 0, tzinfo=ZoneInfo("Asia/Seoul"))
STANDARD = C.RunFlags(C.LIVE_OFF)
DEV = C.RunFlags(C.LIVE_OFF, dev=True)


def _env(tmp_path: Path, **kw: str) -> dict[str, str]:
    return {C.ENV_RESULTS_DIR: str(tmp_path / "r"), C.ENV_CACHE_DIR: str(tmp_path / "c"), **kw}


def _code(excinfo: pytest.ExceptionInfo) -> str:
    return excinfo.value.code


def _validated(env: dict[str, str], flags: C.RunFlags = STANDARD) -> dict:
    roots = resolve_roots(env, flags)
    cfg = build_swing_config(env, flags)
    validate_swing_config(cfg, lt_results_dir=roots.lt_results_dir, lt_cache_dir=roots.lt_cache_dir)
    return cfg


def test_llm_block_literals(tmp_path):
    cfg = build_swing_config(_env(tmp_path), STANDARD)
    assert cfg["llm_provider"] == "anthropic"
    assert cfg["deep_think_llm"] == "claude-opus-5-5"
    assert cfg["quick_think_llm"] == "claude-sonnet-5-5"
    assert cfg["anthropic_thinking"] == "adaptive"
    assert cfg["anthropic_max_tokens"] == 32000
    assert cfg["anthropic_effort"] == "high"
    assert cfg["backend_url"] is None and cfg["temperature"] is None and cfg["max_tokens"] is None
    assert cfg["llm_max_retries"] is None
    assert cfg["vertex_project"] is None and cfg["vertex_location"] is None
    assert cfg["output_language"] == "Korean"
    assert set(cfg["role_models"]) == set(C.SWING_DEEP_ROLES)
    for spec in cfg["role_models"].values():
        assert spec == {"provider": "anthropic", "model": "claude-opus-5-5",
                        "anthropic_effort": "xhigh"}


def test_long_term_channels_are_neutralized(tmp_path):
    cfg = build_swing_config(_env(tmp_path), STANDARD)
    assert cfg["position_context_from_env"] is False
    assert cfg["memory_log_path"] is None
    assert cfg["checkpoint_enabled"] is False
    assert cfg["benchmark_ticker"] is None
    assert cfg["enable_alpha_vantage_price_crosscheck"] is False
    assert cfg["portfolio_notice_when_absent"] is False
    assert cfg["data_vendors"]["news_data"] == "naver,yfinance"
    assert cfg["data_vendors"]["fundamental_data"] == "wisereport,yfinance"
    assert cfg["data_vendors"]["core_stock_apis"] == "yfinance"
    assert cfg["enable_kr_discussion_sentiment"] is True


def test_paths_are_absolute_and_derived(tmp_path, monkeypatch):
    env = _env(tmp_path)
    roots = resolve_roots(env, STANDARD)
    assert roots.swing_root == (tmp_path / "r" / "swing").resolve()
    assert roots.swing_cache == (tmp_path / "c" / "swing").resolve()
    assert roots.lt_results_dir == (tmp_path / "r").resolve()
    assert roots.lt_cache_dir == (tmp_path / "c").resolve()
    cfg = build_swing_config(env, STANDARD)
    assert cfg["results_dir"] == str(roots.swing_root)
    assert cfg["data_cache_dir"] == str(roots.swing_cache)
    assert cfg["swing_root"] == str(roots.swing_root)
    monkeypatch.chdir(tmp_path)
    rel = resolve_roots({C.ENV_RESULTS_DIR: "rel/r", C.ENV_CACHE_DIR: "rel/c"}, STANDARD)
    assert rel.swing_root == (tmp_path / "rel" / "r" / "swing").resolve()
    assert rel.swing_root.is_absolute() and rel.swing_cache.is_absolute()


def test_swing_results_dir_override(tmp_path):
    env = _env(tmp_path, TRADINGAGENTS_SWING_RESULTS_DIR=str(tmp_path / "own"))
    assert resolve_roots(env, STANDARD).swing_root == (tmp_path / "own").resolve()
    assert _validated(env)["swing_root"] == str((tmp_path / "own").resolve())


def test_dev_defaults_under_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    roots = resolve_roots({}, DEV)
    assert roots.swing_root == (tmp_path / ".tradingagents" / "swing").resolve()
    assert roots.swing_cache == (tmp_path / ".tradingagents" / "cache" / "swing").resolve()
    assert roots.lt_results_dir == (tmp_path / ".tradingagents" / "logs").resolve()


def test_root_unset_codes(tmp_path):
    with pytest.raises(SwingConfigError) as e1:
        resolve_roots({C.ENV_CACHE_DIR: str(tmp_path / "c")}, STANDARD)
    assert _code(e1) == C.SWING_ROOT_UNSET
    with pytest.raises(SwingConfigError) as e2:
        resolve_roots({C.ENV_RESULTS_DIR: str(tmp_path / "r")}, STANDARD)
    assert _code(e2) == C.CACHE_ROOT_UNSET
    with pytest.raises(SwingConfigError) as e3:
        resolve_roots({C.ENV_RESULTS_DIR: "", C.ENV_CACHE_DIR: "", C.ENV_SWING_RESULTS_DIR: ""},
                      STANDARD)
    assert _code(e3) == C.SWING_ROOT_UNSET          # swing_root is checked first
    with pytest.raises(SwingConfigError) as e4:
        build_swing_config({C.ENV_RESULTS_DIR: str(tmp_path / "r"), C.ENV_CACHE_DIR: ""},
                           STANDARD)
    assert _code(e4) == C.CACHE_ROOT_UNSET


@pytest.mark.parametrize("swing_results", [
    "{r}",                      # == the long-term results dir
    "{tmp}",                    # a parent of it
    "{r}/reports/x",            # inside <lt_results>/reports
    "{c}/checkpoints/x",        # inside <lt_cache>/checkpoints
])
def test_path_collision_cases(tmp_path, swing_results):
    value = swing_results.format(r=tmp_path / "r", c=tmp_path / "c", tmp=tmp_path)
    env = _env(tmp_path, TRADINGAGENTS_SWING_RESULTS_DIR=value)
    with pytest.raises(SwingConfigError) as excinfo:
        _validated(env)
    assert _code(excinfo) == C.PATH_COLLISION


def test_path_collision_on_swing_cache_and_default_layout(tmp_path):
    env = _env(tmp_path)
    roots = resolve_roots(env, STANDARD)
    _validated(env)                                  # the default layout passes
    for bad in (roots.lt_cache_dir, roots.lt_cache_dir / "checkpoints" / "swing"):
        cfg = build_swing_config(env, STANDARD)
        cfg["data_cache_dir"] = str(bad)
        with pytest.raises(SwingConfigError) as excinfo:
            validate_swing_config(cfg, lt_results_dir=roots.lt_results_dir,
                                  lt_cache_dir=roots.lt_cache_dir)
        assert _code(excinfo) == C.PATH_COLLISION


def test_llm_max_retries_parsing(tmp_path):
    assert build_swing_config(_env(tmp_path, TRADINGAGENTS_LLM_MAX_RETRIES=""),
                              STANDARD)["llm_max_retries"] is None
    assert build_swing_config(_env(tmp_path, TRADINGAGENTS_LLM_MAX_RETRIES="3"),
                              STANDARD)["llm_max_retries"] == 3
    assert build_swing_config(_env(tmp_path, TRADINGAGENTS_LLM_MAX_RETRIES="0"),
                              STANDARD)["llm_max_retries"] == 0
    for bad in ("-1", "abc", "3.0", " 3", "3\n", "３"):
        with pytest.raises(SwingConfigError) as excinfo:
            build_swing_config(_env(tmp_path, TRADINGAGENTS_LLM_MAX_RETRIES=bad), STANDARD)
        assert _code(excinfo) == C.CONFIG_INVALID, bad


def test_llm_max_retries_has_no_upper_bound_but_refuses_unrepresentable(tmp_path):
    # spec §2.7/§7.3: any integer >= 0 is valid, so 100 passes (no 0..20 bound, Ruling P1-C2);
    # a value past int()'s 4300-digit string limit is not an integer here: CONFIG_INVALID.
    cfg = _validated(_env(tmp_path, TRADINGAGENTS_LLM_MAX_RETRIES="100"))
    assert cfg["llm_max_retries"] == 100
    huge = "9" * 4301
    with pytest.raises(SwingConfigError) as excinfo:
        build_swing_config(_env(tmp_path, TRADINGAGENTS_LLM_MAX_RETRIES=huge), STANDARD)
    assert _code(excinfo) == C.CONFIG_INVALID
    assert excinfo.value.detail == f"{C.ENV_LLM_MAX_RETRIES}={huge!r} is not an integer >= 0"


def _mutations():
    def wrong_key(cfg):
        cfg["role_models"]["portfolio_manager"] = dict(cfg["role_models"][C.ROLE_PM])

    def no_model(cfg):
        del cfg["role_models"][C.ROLE_PM]["model"]

    def dict_thinking(cfg):
        cfg["anthropic_thinking"] = {"type": "adaptive"}

    def dict_thinking_in_spec(cfg):
        cfg["role_models"][C.ROLE_REVIEWER]["anthropic_thinking"] = {"type": "adaptive"}

    def deep_max(cfg):
        cfg["role_models"][C.ROLE_PM]["anthropic_effort"] = "max"

    def quick_xhigh(cfg):
        cfg["anthropic_effort"] = "xhigh"

    def retries_negative(cfg):
        cfg["llm_max_retries"] = -1

    return [wrong_key, no_model, dict_thinking, dict_thinking_in_spec, deep_max, quick_xhigh,
            retries_negative]


@pytest.mark.parametrize("mutate", _mutations(), ids=lambda f: f.__name__)
def test_validate_rejects_bad_role_models(tmp_path, mutate):
    env = _env(tmp_path)
    roots = resolve_roots(env, STANDARD)
    cfg = copy.deepcopy(build_swing_config(env, STANDARD))
    mutate(cfg)
    with pytest.raises(SwingConfigError) as excinfo:
        validate_swing_config(cfg, lt_results_dir=roots.lt_results_dir,
                              lt_cache_dir=roots.lt_cache_dir)
    assert _code(excinfo) == C.CONFIG_INVALID


def test_validate_wraps_rule_violations(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "RULES", dataclasses.replace(RULES, rr_min_net=1.5))
    with pytest.raises(SwingConfigError) as excinfo:
        _validated(_env(tmp_path))
    assert _code(excinfo) == C.CONFIG_INVALID


def test_live_level_values():
    assert resolve_live_level({}) == C.LIVE_OFF
    assert resolve_live_level({C.ENV_SWING_LIVE: ""}) == C.LIVE_OFF
    for ok in ("off", "entry", "full"):
        assert resolve_live_level({C.ENV_SWING_LIVE: ok}) == ok
    for bad in ("OFF", " entry", "on", "1"):
        with pytest.raises(SwingConfigError) as excinfo:
            resolve_live_level({C.ENV_SWING_LIVE: bad})
        assert _code(excinfo) == C.LIVE_LEVEL_INVALID, bad


def _clock_code(environ, live, clock=None) -> str:
    with pytest.raises(SwingConfigError) as excinfo:
        resolve_clock(environ, live, clock)
    return _code(excinfo)


def test_clock_resolution():
    def arg_clock():
        return GOLDEN_NOW

    assert resolve_clock({}, C.LIVE_OFF, arg_clock) is arg_clock
    fixed = resolve_clock({C.ENV_SWING_TEST_MODE: "1",
                           C.ENV_SWING_TEST_NOW: "2026-09-17T23:00:00+09:00"}, C.LIVE_OFF)
    assert fixed() == GOLDEN_NOW and fixed().utcoffset() == GOLDEN_NOW.utcoffset()
    mode1 = {C.ENV_SWING_TEST_MODE: "1"}
    assert _clock_code({**mode1, C.ENV_SWING_TEST_NOW: "2026-09-17T23:00:00"},
                       C.LIVE_OFF) == C.CONFIG_INVALID            # naive
    assert _clock_code(mode1, C.LIVE_OFF) == C.CONFIG_INVALID     # NOW missing
    assert _clock_code({C.ENV_SWING_TEST_NOW: "2026-09-17T23:00:00+09:00"},
                       C.LIVE_OFF) == C.CONFIG_INVALID            # NOW without MODE
    assert _clock_code({C.ENV_SWING_TEST_MODE: "true",
                        C.ENV_SWING_TEST_NOW: "2026-09-17T23:00:00+09:00"},
                       C.LIVE_OFF) == C.CONFIG_INVALID
    for live in (C.LIVE_ENTRY, C.LIVE_FULL):
        assert _clock_code(mode1, live) == C.TEST_CLOCK_FORBIDDEN
        assert _clock_code({C.ENV_SWING_TEST_NOW: "x"}, live) == C.TEST_CLOCK_FORBIDDEN
        assert _clock_code(mode1, live, arg_clock) == C.TEST_CLOCK_FORBIDDEN
    system = resolve_clock({C.ENV_SWING_TEST_MODE: "", C.ENV_SWING_TEST_NOW: ""}, C.LIVE_FULL)
    assert system().tzinfo == ZoneInfo("Asia/Seoul")


def test_adversarial_long_term_env_is_ignored(tmp_path):
    baseline = build_swing_config(_env(tmp_path), STANDARD)
    hostile = _env(
        tmp_path,
        TRADINGAGENTS_LLM_PROVIDER="openai",
        TRADINGAGENTS_DEEP_THINK_LLM="x",
        TRADINGAGENTS_ANTHROPIC_EFFORT="max",
        TRADINGAGENTS_OUTPUT_LANGUAGE="English",
        TRADINGAGENTS_TEMPERATURE="x",
        TRADINGAGENTS_MAX_DEBATE_ROUNDS="abc",
        TRADINGAGENTS_POSITION_CONTEXT='{"cash":1}',
    )
    assert build_swing_config(hostile, STANDARD) == baseline
    assert _validated(hostile) == baseline


def test_env_value_reads_only_swing_names():
    assert config_module.env_value({C.ENV_SWING_LIVE: ""}, C.ENV_SWING_LIVE) is None
    with pytest.raises(KeyError):
        config_module.env_value({"TRADINGAGENTS_POSITION_CONTEXT": "{}"},
                                "TRADINGAGENTS_POSITION_CONTEXT")
