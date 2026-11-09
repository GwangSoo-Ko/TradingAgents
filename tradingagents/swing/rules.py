"""Every numeric rule of the swing pipeline (spec §3.15). There is no env override.

``RULES`` is the one frozen instance; its mapping fields are read-only
``MappingProxyType`` views. ``rules_hash()`` (sha256 of ``canonical_json`` of
``rules_as_dict()``, first 12 hex) travels in every emitted plan, so the
consumer can tell which rule set, live markets and features produced it.
The KRX tick table and the ±30% price limit are market structure and live in
``quant/ticks.py`` instead.
"""

from __future__ import annotations

import dataclasses
import hashlib
import math
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from tradingagents.swing import contract as C

RULES_VERSION = "swing-rules/1"


class RulesError(ValueError):
    """A RULES value violates a §3.15 bound (rc 3 CONFIG_INVALID at run time)."""


@dataclass(frozen=True)
class SwingRules:
    # markets
    live_markets: tuple[str, ...]
    # time
    kr_settle_buffer_min: int
    us_settle_buffer_min: int
    historical_run_time_kst: str
    arm_margin_min: int
    stale_after_days: int
    book_max_age_min: int
    calendar_expiring_warn_days: int
    # data
    min_history_sessions: int
    kr_crosscheck_sessions: int
    kr_crosscheck_min_pairs: int
    kr_crosscheck_tol_ticks: int
    kr_recent_on_tick_sessions: int
    notice_window_days: int
    notice_max_pages: int
    landmine_window_days: int
    corp_action_window_days: int
    designation_window_days: int
    dart_page_count: int
    dart_max_pages: int
    news_window_days: int
    news_max_pages: int
    quant_budget_s: int
    source_timeout_s: float
    source_max_retries: int
    # liquidity
    adv_floor: Mapping[str, int]
    price_floor: Mapping[str, float]
    illiquid_zero_volume_sessions: int
    limit_locked_ticks: int
    # regime and relative strength
    vol_window: int
    vol_rank_window: int
    vol_restricted_pct: int
    vol_closed_pct: int
    bear_drawdown: float
    rs_strong_rel60: float
    rs_weak_rel60: float
    rs_sma_window: int
    alert_proxy_ret5: float
    alert_proxy_ret15: float
    # setup score
    setup_score_base: int
    setup_score_rs: int
    setup_score_open: int
    setup_score_compression: int
    setup_score_extension: int
    setup_score_ext_atr: float
    setup_score_near_high: int
    setup_score_near_high_frac: float
    # setups
    bo_near_high_atr: float
    bo_range10_atr_max: float
    bo_ext_ema10_atr_max: float
    bo_min_frac_52w_high: float
    bo_rejection_clv_max: float
    bo_structure_pivot_lookback: int
    bo_invalidation_atr: float
    pivot_fractal_bars: int
    pb_recent_high_lookback: int
    pb_high_window: int
    pb_depth_atr: tuple[float, float]
    pb_rsi14: tuple[int, int]
    pb_ma_touch_atr: float
    max_setups: int
    # events
    kr_earnings_min_history: int
    kr_earnings_window_pad_days: int
    kr_earnings_recent_report_days: int
    kr_earnings_fallback_days: int
    kr_earnings_fallback_tol_days: int
    event_window_holiday_slack_weekdays: int
    manage_refresh_event_weekdays: int
    # brackets
    entry_cap_atr: float
    trigger_max_atr: float
    limit_entry_min_below_close_atr: float
    atr_stop_multiples: tuple[float, ...]
    structure_stop_buffer_atr: float
    structure_stop_buffer_ticks: int
    stop_atr_window: tuple[float, float]
    stop_min_ticks: int
    stop_pct_max: float
    target_resistance_buffer_atr: float
    target_horizon_k: float
    pivot_lookback: int
    rr_min_net: float
    cost_bps_roundtrip: Mapping[str, int]
    time_stop_sessions: Mapping[str, int]
    min_hold_sessions: int
    valid_sessions: int
    max_brackets_shown: int
    static_vi_warn_pct: float
    # sizing
    risk_bps: Mapping[str, int]
    max_position_bps: int
    max_adv_participation_bps: int
    gap_loss_multiple: float
    gap_window: int
    # manage
    tighten_min_gap_atr: float
    tighten_min_ticks: int
    chandelier_atr: float
    ema10_trail_atr: float
    ema10_trail_min_open_r: float
    breakeven_min_mfe_r: float
    partial_min_open_r: float
    partial_pct: int
    manage_reviewer_enabled: bool
    # LLM and execution
    llm_request_cap: Mapping[str, int]
    run_timeout_s: Mapping[str, int]
    llm_backtest_min_date: str

    def __post_init__(self) -> None:
        # mapping fields become read-only views, also for dataclasses.replace(...) copies
        for f in dataclasses.fields(self):
            value = getattr(self, f.name)
            if isinstance(value, Mapping) and not isinstance(value, MappingProxyType):
                object.__setattr__(self, f.name, MappingProxyType(dict(value)))


RULES = SwingRules(
    live_markets=(C.MARKET_KR,),
    kr_settle_buffer_min=60,
    us_settle_buffer_min=30,
    historical_run_time_kst="21:30",
    arm_margin_min=15,
    stale_after_days=4,
    book_max_age_min=30,
    calendar_expiring_warn_days=60,
    min_history_sessions=260,
    kr_crosscheck_sessions=5,
    kr_crosscheck_min_pairs=4,
    kr_crosscheck_tol_ticks=1,
    kr_recent_on_tick_sessions=20,
    notice_window_days=30,
    notice_max_pages=3,
    landmine_window_days=30,
    corp_action_window_days=60,
    designation_window_days=730,
    dart_page_count=100,
    dart_max_pages=5,
    news_window_days=7,
    news_max_pages=5,
    quant_budget_s=60,
    source_timeout_s=6.0,
    source_max_retries=2,
    adv_floor={C.MARKET_KR: 3_000_000_000, C.MARKET_US: 20_000_000},
    price_floor={C.MARKET_KR: 1000, C.MARKET_US: 5.0},
    illiquid_zero_volume_sessions=20,
    limit_locked_ticks=1,
    vol_window=20,
    vol_rank_window=252,
    vol_restricted_pct=80,
    vol_closed_pct=95,
    bear_drawdown=0.20,
    rs_strong_rel60=0.05,
    rs_weak_rel60=-0.05,
    rs_sma_window=50,
    alert_proxy_ret5=0.60,
    alert_proxy_ret15=1.00,
    setup_score_base=50,
    setup_score_rs=20,
    setup_score_open=10,
    setup_score_compression=10,
    setup_score_extension=-10,
    setup_score_ext_atr=1.5,
    setup_score_near_high=10,
    setup_score_near_high_frac=0.10,
    bo_near_high_atr=1.0,
    bo_range10_atr_max=4.0,
    bo_ext_ema10_atr_max=2.0,
    bo_min_frac_52w_high=0.75,
    bo_rejection_clv_max=0.4,
    bo_structure_pivot_lookback=15,
    bo_invalidation_atr=0.25,
    pivot_fractal_bars=2,
    pb_recent_high_lookback=15,
    pb_high_window=60,
    pb_depth_atr=(1.0, 4.0),
    pb_rsi14=(35, 60),
    pb_ma_touch_atr=0.25,
    max_setups=3,
    kr_earnings_min_history=2,
    kr_earnings_window_pad_days=2,
    kr_earnings_recent_report_days=120,
    kr_earnings_fallback_days=91,
    kr_earnings_fallback_tol_days=10,
    event_window_holiday_slack_weekdays=3,
    manage_refresh_event_weekdays=3,
    entry_cap_atr=0.30,
    trigger_max_atr=1.5,
    limit_entry_min_below_close_atr=0.2,
    atr_stop_multiples=(1.0, 1.5),
    structure_stop_buffer_atr=0.20,
    structure_stop_buffer_ticks=2,
    stop_atr_window=(1.0, 3.0),
    stop_min_ticks=3,
    stop_pct_max=0.15,
    target_resistance_buffer_atr=0.10,
    target_horizon_k=1.5,
    pivot_lookback=120,
    rr_min_net=2.0,
    cost_bps_roundtrip={C.MARKET_KR: 30, C.MARKET_US: 10},
    time_stop_sessions={C.SETUP_BREAKOUT: 5, C.SETUP_PULLBACK: 7},
    min_hold_sessions=2,
    valid_sessions=1,
    max_brackets_shown=6,
    static_vi_warn_pct=0.08,
    risk_bps={C.TIER_STANDARD: 50, C.TIER_REDUCED: 25},
    max_position_bps=2000,
    max_adv_participation_bps=100,
    gap_loss_multiple=3.0,
    gap_window=250,
    tighten_min_gap_atr=0.5,
    tighten_min_ticks=2,
    chandelier_atr=2.5,
    ema10_trail_atr=0.25,
    ema10_trail_min_open_r=1.5,
    breakeven_min_mfe_r=1.0,
    partial_min_open_r=1.0,
    partial_pct=50,
    manage_reviewer_enabled=False,
    llm_request_cap={C.MODE_ENTRY: 16, C.MODE_MANAGE: 6},
    run_timeout_s={C.MODE_ENTRY: 1200, C.MODE_MANAGE: 600, C.MODE_SETTLE: 900},
    llm_backtest_min_date="2026-07-01",
)

# Settle bookkeeping only: how long after its holding window a plan that still cannot be scored
# stays pending. It never changes an emitted plan, so it is outside SwingRules and rules_hash.
SETTLE_EXPIRY_GRACE_WEEKDAYS = 10
# KOSCOM notice pages of a non-realtime ENTRY build (spec §3.5, §6.6): never changes a realtime
# plan, so it is outside SwingRules and rules_hash.
HISTORICAL_NOTICE_MAX_PAGES = 10
# OpenDART list pages of one backtest range prefetch (spec §6.6): never changes a realtime plan,
# so it is outside SwingRules and rules_hash.
BACKTEST_DART_MEMO_MAX_PAGES = 20
# The seed of the backtest random-entry baseline (spec §6.6): never changes a realtime plan, so it
# is outside SwingRules and rules_hash.
BACKTEST_RANDOM_SEED = 20261006
# Random-entry draws per settled quant-only plan (spec §6.6): never changes a realtime plan, so it
# is outside SwingRules and rules_hash.
BACKTEST_RANDOM_DRAWS_PER_PLAN = 3
# Fills below which a backtest summary block is a small sample (spec §6.6): never changes a
# realtime plan, so it is outside SwingRules and rules_hash.
BACKTEST_SMALL_SAMPLE_FILLS = 30
# Consecutive LLM_ERROR standard cells that stop a backtest (spec §6.6): never changes a realtime
# plan, so it is outside SwingRules and rules_hash.
BACKTEST_LLM_ERROR_BREAKER = 3
# The entry-level distance, in ATR14, within which an earlier plan of the same setup kind is a
# same-level retry in the brief's track record (design §5.5): never changes an emitted plan, so it
# is outside SwingRules and rules_hash.
SAME_LEVEL_TRIGGER_ATR = 0.25
# The weekdays before the signal session the same-level retry history looks back (design §5.5):
# never changes an emitted plan, so it is outside SwingRules and rules_hash.
SAME_LEVEL_LOOKBACK_SESSIONS = 20
# Usable chart rows on each side of a tentative corporate-action session whose chart-to-list
# open ratio must stay within the truncation noise to confirm it without an independent eve
# close (P4B-2 design §5.6, rule 2): never changes a realtime plan, so it is outside SwingRules
# and rules_hash.
KR_BARS_CHART_STABLE_ROWS = 5
# The tolerance between the open and close ratios Yahoo / Naver of a row Yahoo multiplied by one
# back-adjustment factor k (a scaled row, P4B-2 design §5.4): its range cells are divided by k
# before the range checks. A policy number outside SwingRules and rules_hash (P4B-2 ruling P-1)
# that a backtest result depends on.
KR_BARS_SCALED_RATIO_TOL = 0.0005
# One Naver run's list-page cap (P4B-2 design §5.8, §5.13): the first page and the cursor pages
# of one ``kr_daily`` call, ceil(DEFAULT_LOOKBACK_DAYS x 5 / 7 / DAILY_LIST_PAGE_SIZE) + 2; a
# list that does not reach ``since`` within it is incomplete. A policy number outside SwingRules
# and rules_hash (P4B-2 ruling P-1) that a backtest result depends on.
KR_DAILY_LIST_MAX_PAGES = 8
# Consecutive ``kr_daily`` transport failures (an ``OSError`` with no HTTP answer below 500; a
# 4xx for one code is Naver answering) after which one settle run stops asking Naver (P4B-2 final
# review F4): a Naver outage costs one ``safe_get`` exhaustion per distinct pending KR ticker, so
# a long one would pass the settle alarm. The remaining KR plans stay pending (``naver_down``,
# ruling P-11). A policy number outside SwingRules and rules_hash that a backtest result depends
# on (its in-run settles).
SETTLE_KR_DAILY_BREAKER = 2
# Every module constant a backtest result depends on beside SwingRules (sorted): recorded in the
# backtest id, the manifest and the summary (spec §6.6).
_BACKTEST_CONSTANT_NAMES = (
    "BACKTEST_DART_MEMO_MAX_PAGES", "BACKTEST_LLM_ERROR_BREAKER", "BACKTEST_RANDOM_DRAWS_PER_PLAN",
    "BACKTEST_RANDOM_SEED", "BACKTEST_SMALL_SAMPLE_FILLS", "HISTORICAL_NOTICE_MAX_PAGES",
    "KR_BARS_CHART_STABLE_ROWS", "KR_BARS_SCALED_RATIO_TOL", "KR_DAILY_LIST_MAX_PAGES",
    "SAME_LEVEL_LOOKBACK_SESSIONS", "SAME_LEVEL_TRIGGER_ATR", "SETTLE_EXPIRY_GRACE_WEEKDAYS",
    "SETTLE_KR_DAILY_BREAKER",
)


def backtest_constants() -> dict[str, int | float]:
    """``{name: value}`` of every non-``SwingRules`` constant a backtest depends on, in name
    order, read at call time (a patched module attribute is seen)."""
    return {name: globals()[name] for name in _BACKTEST_CONSTANT_NAMES}


def _json_native(value: object) -> object:
    if isinstance(value, Mapping):
        return {k: _json_native(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_native(v) for v in value]
    return value


def rules_as_dict(rules: SwingRules = RULES) -> dict:
    """JSON-native copy (Mapping -> dict, tuple -> list, recursively), one key per field."""
    return {f.name: _json_native(getattr(rules, f.name)) for f in dataclasses.fields(rules)}


def rules_hash(rules: SwingRules = RULES) -> str:
    return hashlib.sha256(C.canonical_json(rules_as_dict(rules)).encode("ascii")).hexdigest()[:12]


def effective_stop_cap(setup: str, rules: SwingRules = RULES) -> float:
    """The κ = 0 analytic stop cap in ATR, k·√time_stop/2 (§3.9): BO 1.677, PB 1.984."""
    return rules.target_horizon_k * math.sqrt(rules.time_stop_sessions[setup]) / 2


def validate_rules(rules: SwingRules = RULES) -> None:
    """Raise RulesError on the first violated §3.15 bound."""

    def need(ok: bool, detail: str) -> None:
        if not ok:
            raise RulesError(detail)

    need(rules.rr_min_net >= 2.0, f"rr_min_net {rules.rr_min_net} < 2.0")
    lo, hi = rules.stop_atr_window
    need(1.0 <= lo < hi <= 3.0, f"stop_atr_window {rules.stop_atr_window} outside 1.0 <= lo < hi <= 3.0")
    for m in rules.atr_stop_multiples:
        need(lo <= m <= hi, f"atr_stop_multiples {m} outside stop_atr_window {rules.stop_atr_window}")
        for setup in C.SETUP_KINDS:
            cap = effective_stop_cap(setup, rules)
            need(m <= cap, f"atr_stop_multiples {m} > effective stop cap {cap:.3f} for {setup}")
    standard = rules.risk_bps[C.TIER_STANDARD]
    reduced = rules.risk_bps[C.TIER_REDUCED]
    need(1 <= reduced < standard <= 100, f"risk_bps {dict(rules.risk_bps)} violates 1 <= reduced < standard <= 100")
    need(rules.max_position_bps <= 2500, f"max_position_bps {rules.max_position_bps} > 2500")
    need(rules.max_adv_participation_bps <= 200,
         f"max_adv_participation_bps {rules.max_adv_participation_bps} > 200")
    need(rules.valid_sessions == 1, f"valid_sessions {rules.valid_sessions} != 1")
    for setup in C.SETUP_KINDS:
        ts = rules.time_stop_sessions[setup]
        need(2 <= ts <= 10, f"time_stop_sessions[{setup}] {ts} outside [2, 10]")
    need(rules.min_hold_sessions == 2, f"min_hold_sessions {rules.min_hold_sessions} != 2")
    need(rules.entry_cap_atr <= 0.5, f"entry_cap_atr {rules.entry_cap_atr} > 0.5")
    need(rules.cost_bps_roundtrip[C.MARKET_KR] >= 20,
         f"cost_bps_roundtrip[KR] {rules.cost_bps_roundtrip[C.MARKET_KR]} < 20")
    need(rules.cost_bps_roundtrip[C.MARKET_US] >= 5,
         f"cost_bps_roundtrip[US] {rules.cost_bps_roundtrip[C.MARKET_US]} < 5")
    need(len(rules.live_markets) > 0 and set(rules.live_markets) <= set(C.MARKETS),
         f"live_markets {rules.live_markets} must be a non-empty subset of {C.MARKETS}")
    need(type(rules.manage_reviewer_enabled) is bool,
         f"manage_reviewer_enabled must be a bool, got {rules.manage_reviewer_enabled!r}")
    need(rules.book_max_age_min <= 120, f"book_max_age_min {rules.book_max_age_min} > 120")
    need(rules.dart_max_pages >= 1, f"dart_max_pages {rules.dart_max_pages} < 1")
