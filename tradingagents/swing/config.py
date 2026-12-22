"""Swing run configuration from the caller-environment snapshot (spec §2.7, §2.8, §6.1, §7.3).

Every value comes from the ``environ`` mapping the runner was handed (the snapshot
``swing_main.py`` took before ``import tradingagents`` loaded ``.env``), never from
``os.environ``. Only the names in ``contract.SWING_ENV_NAMES`` are read; an empty value
is the same as an unset one. Failures raise ``SwingConfigError(code, detail)``, whose code
the runner prints as ``SWING_INPUT_ERROR: <code> <detail>`` with rc 3.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from tradingagents.default_config import DEFAULT_CONFIG
from tradingagents.swing import contract as C
from tradingagents.swing.quant import sessions
from tradingagents.swing.rules import RULES, RulesError, validate_rules

# (model, anthropic_effort) pairs main.build_config runs -- Anthropic API direct.
# 실측 = CHANGELOG 의 5.6 항목, 실측 통과 전 push 금지.
VERIFIED_EFFORT_PAIRS = frozenset({("claude-sonnet-5-6", "high"), ("claude-opus-5-6", "xhigh")})
# The long-term roots main.py would use with the same environment (default_config.py:77-78).
LT_RESULTS_DEFAULT = "~/.tradingagents/logs"
LT_CACHE_DEFAULT = "~/.tradingagents/cache"
DEV_SWING_ROOT_DEFAULT = "~/.tradingagents/swing"
SWING_SUBDIR = C.PIPELINE            # "<root>/swing"
_LT_REPORTS_DIR = "reports"
_LT_CHECKPOINTS_DIR = "checkpoints"
_DIGITS_RE = re.compile(r"[0-9]+")

_DEEP_MODEL = "claude-opus-5-6"
_QUICK_MODEL = "claude-sonnet-5-6"
_PROVIDER = "anthropic"


class SwingConfigError(Exception):
    """A configuration, path or clock problem found before any work starts (rc 3)."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code} {detail}".rstrip())
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class SwingRoots:
    """Absolute roots of one run. ``lt_*`` are only compared against, never written."""

    swing_root: Path
    swing_cache: Path
    lt_results_dir: Path
    lt_cache_dir: Path


def env_value(environ: Mapping[str, str], name: str) -> str | None:
    """The snapshot value of ``name`` (one of ``C.SWING_ENV_NAMES``); "" and missing are None."""
    if name not in C.SWING_ENV_NAMES:
        raise KeyError(f"{name} is not a swing setting (contract.SWING_ENV_NAMES)")
    value = environ.get(name)
    return value if value else None


def _abs(path: str | Path) -> Path:
    return Path(path).expanduser().resolve()


def resolve_live_level(environ: Mapping[str, str]) -> str:
    """``TRADINGAGENTS_SWING_LIVE``: exactly off / entry / full; unset or "" is off."""
    value = env_value(environ, C.ENV_SWING_LIVE)
    if value is None:
        return C.LIVE_OFF
    if value not in C.LIVE_LEVELS:
        raise SwingConfigError(C.LIVE_LEVEL_INVALID,
                               f"{C.ENV_SWING_LIVE}={value!r} is not one of {list(C.LIVE_LEVELS)}")
    return value


def _fixed_clock(t: datetime) -> Callable[[], datetime]:
    return lambda: t


def _system_clock() -> datetime:
    return datetime.now(sessions.KST)


def resolve_clock(environ: Mapping[str, str], live_level: str,
                  clock: Callable[[], datetime] | None = None) -> Callable[[], datetime]:
    """§2.8 clock order: forbidden test clock, then the argument, then the env test clock."""
    mode = env_value(environ, C.ENV_SWING_TEST_MODE)
    now = env_value(environ, C.ENV_SWING_TEST_NOW)
    if (mode is not None or now is not None) and live_level != C.LIVE_OFF:
        raise SwingConfigError(C.TEST_CLOCK_FORBIDDEN,
                               f"test clock variables are set with {C.ENV_SWING_LIVE}={live_level}")
    if clock is not None:
        return clock
    if mode is None and now is None:
        return _system_clock
    if mode != "1":
        raise SwingConfigError(C.CONFIG_INVALID, f"{C.ENV_SWING_TEST_MODE} must be 1 when the "
                                                 f"test clock is used, got {mode!r}")
    if now is None:
        raise SwingConfigError(C.CONFIG_INVALID, f"{C.ENV_SWING_TEST_NOW} is not set")
    try:
        fixed = sessions.parse_aware_iso(now)
    except ValueError:
        raise SwingConfigError(C.CONFIG_INVALID, f"{C.ENV_SWING_TEST_NOW}={now!r} is not an "
                                                 "ISO datetime with an offset") from None
    return _fixed_clock(fixed)


def resolve_roots(environ: Mapping[str, str], flags: C.RunFlags) -> SwingRoots:
    """§6.1 roots; swing_root before swing_cache; HOME defaults only under ``--dev``."""
    results = env_value(environ, C.ENV_RESULTS_DIR)
    cache = env_value(environ, C.ENV_CACHE_DIR)
    swing_results = env_value(environ, C.ENV_SWING_RESULTS_DIR)
    if swing_results is not None:
        swing_root = _abs(swing_results)
    elif results is not None:
        swing_root = _abs(Path(results) / SWING_SUBDIR)
    elif flags.dev:
        swing_root = _abs(DEV_SWING_ROOT_DEFAULT)
    else:
        raise SwingConfigError(C.SWING_ROOT_UNSET, f"set {C.ENV_SWING_RESULTS_DIR} or "
                                                   f"{C.ENV_RESULTS_DIR} (HOME is allowed only "
                                                   "with --dev)")
    if cache is not None:
        swing_cache = _abs(Path(cache) / SWING_SUBDIR)
    elif flags.dev:
        swing_cache = _abs(Path(LT_CACHE_DEFAULT) / SWING_SUBDIR)
    else:
        raise SwingConfigError(C.CACHE_ROOT_UNSET, f"set {C.ENV_CACHE_DIR} (HOME is allowed only "
                                                   "with --dev)")
    return SwingRoots(swing_root=swing_root, swing_cache=swing_cache,
                      lt_results_dir=_abs(results or LT_RESULTS_DEFAULT),
                      lt_cache_dir=_abs(cache or LT_CACHE_DEFAULT))


def _opt_int(value: str | None) -> int | None:
    if value is None:
        return None
    try:  # int() refuses a digit string past sys.get_int_max_str_digits() with ValueError
        if _DIGITS_RE.fullmatch(value):
            return int(value)
    except ValueError:
        pass
    raise SwingConfigError(C.CONFIG_INVALID,
                           f"{C.ENV_LLM_MAX_RETRIES}={value!r} is not an integer >= 0")


def build_swing_config(environ: Mapping[str, str], flags: C.RunFlags) -> dict:
    """DEFAULT_CONFIG (deep copy) with the swing LLM block, neutralized long-term channels
    and swing paths (§2.7). main.py's LLM block is copied, not imported."""
    roots = resolve_roots(environ, flags)
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg.update({
        "llm_provider": _PROVIDER,
        "deep_think_llm": _DEEP_MODEL,
        "quick_think_llm": _QUICK_MODEL,
        "anthropic_thinking": "adaptive",
        "anthropic_max_tokens": 32000,
        "anthropic_effort": "high",
        "backend_url": None,
        "temperature": None,
        "max_tokens": None,
        "llm_max_retries": _opt_int(env_value(environ, C.ENV_LLM_MAX_RETRIES)),
        "vertex_project": None,
        "vertex_location": None,
        "output_language": "Korean",
        "data_vendors": {**DEFAULT_CONFIG["data_vendors"], "news_data": "naver,yfinance",
                         "fundamental_data": "wisereport,yfinance"},
        "enable_kr_discussion_sentiment": True,
        "portfolio_notice_when_absent": False,
        "role_models": {role: {"provider": _PROVIDER, "model": _DEEP_MODEL,
                               "anthropic_effort": "xhigh"}
                        for role in sorted(C.SWING_DEEP_ROLES)},
        "position_context_from_env": False,
        "memory_log_path": None,
        "checkpoint_enabled": False,
        "benchmark_ticker": None,
        "enable_alpha_vantage_price_crosscheck": False,
        "results_dir": str(roots.swing_root),
        "data_cache_dir": str(roots.swing_cache),
        "swing_root": str(roots.swing_root),
    })
    return cfg


def _check_paths(cfg: Mapping[str, Any], lt_results_dir: Path, lt_cache_dir: Path) -> None:
    swing_root = _abs(cfg["swing_root"])
    swing_cache = _abs(cfg["data_cache_dir"])
    lt_results = _abs(lt_results_dir)
    lt_cache = _abs(lt_cache_dir)
    lt_reports = lt_results / _LT_REPORTS_DIR
    lt_checkpoints = lt_cache / _LT_CHECKPOINTS_DIR
    collisions = (
        (swing_root == lt_results, f"swing_root {str(swing_root)!r} is the long-term results dir"),
        (lt_results.is_relative_to(swing_root),
         f"the long-term results dir {str(lt_results)!r} is inside swing_root {str(swing_root)!r}"),
        (swing_root.is_relative_to(lt_reports),
         f"swing_root {str(swing_root)!r} is inside {str(lt_reports)!r}"),
        (swing_root.is_relative_to(lt_checkpoints),
         f"swing_root {str(swing_root)!r} is inside {str(lt_checkpoints)!r}"),
        (swing_cache.is_relative_to(lt_checkpoints),
         f"swing_cache {str(swing_cache)!r} is inside {str(lt_checkpoints)!r}"),
        (swing_cache == lt_cache,
         f"swing_cache {str(swing_cache)!r} is the long-term cache dir"),
    )
    for hit, detail in collisions:
        if hit:
            raise SwingConfigError(C.PATH_COLLISION, detail)


def _effort_pair(spec: Mapping[str, Any], cfg: Mapping[str, Any]) -> tuple[Any, Any]:
    # A role spec without its own effort inherits the run-level one (trading_graph.py:233).
    return spec.get("model"), spec.get("anthropic_effort", cfg.get("anthropic_effort"))


def _check_llm(cfg: Mapping[str, Any]) -> None:
    role_models = cfg.get("role_models") or {}
    if not isinstance(role_models, Mapping):
        raise SwingConfigError(C.CONFIG_INVALID, "role_models must be a mapping")
    if isinstance(cfg.get("anthropic_thinking"), Mapping):
        raise SwingConfigError(C.CONFIG_INVALID, "anthropic_thinking must be a string, not a dict")
    quick = (cfg.get("quick_think_llm"), cfg.get("anthropic_effort"))
    if quick not in VERIFIED_EFFORT_PAIRS:
        raise SwingConfigError(C.CONFIG_INVALID, f"(model, effort) {quick} is not verified")
    for role, spec in role_models.items():
        if role not in C.SWING_ROLE_KEYS:
            raise SwingConfigError(C.CONFIG_INVALID, f"role_models key {role!r} is not a swing role")
        if not isinstance(spec, Mapping) or not spec.get("provider") or not spec.get("model"):
            raise SwingConfigError(C.CONFIG_INVALID, f"role_models[{role!r}] needs provider and model")
        if isinstance(spec.get("anthropic_thinking"), Mapping):
            raise SwingConfigError(C.CONFIG_INVALID,
                                   f"role_models[{role!r}].anthropic_thinking must be a string")
        pair = _effort_pair(spec, cfg)
        if pair not in VERIFIED_EFFORT_PAIRS:
            raise SwingConfigError(C.CONFIG_INVALID,
                                   f"role_models[{role!r}] (model, effort) {pair} is not verified")
    retries = cfg.get("llm_max_retries")
    if retries is not None and (isinstance(retries, bool) or not isinstance(retries, int)
                                or retries < 0):
        raise SwingConfigError(C.CONFIG_INVALID, f"llm_max_retries {retries!r} is not an int >= 0")


def validate_swing_config(cfg: Mapping[str, Any], *, lt_results_dir: Path,
                          lt_cache_dir: Path) -> None:
    """§6.1 PATH_COLLISION against the long-term roots given here (never cfg's own
    results_dir/data_cache_dir, which already hold the swing paths), then §2.7 CONFIG_INVALID."""
    _check_paths(cfg, lt_results_dir, lt_cache_dir)
    _check_llm(cfg)
    try:
        validate_rules(RULES)
    except RulesError as exc:
        raise SwingConfigError(C.CONFIG_INVALID, f"RULES: {exc}") from None
