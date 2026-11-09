"""Frozen vocabulary of the swing pipeline (spec 2026-10-06 §5.1, §5.5, §5.7).

This module is the single owner of every stdout/stderr prefix, action, stage,
reason and warning code, id grammar, graph node name, role key, state key,
environment name and return code. Every other swing module references these
names (``C.*``) or unpacks a tuple from here; a module-level string equal to a
value below anywhere else under ``tradingagents/swing`` fails
``tests/swing/test_contract_vocab.py`` (vocabulary rule 1), and every
``Literal[...]`` over this vocabulary is built from a tuple defined here
(rule 2). Standard library only.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

CODE_VERSION = "swing-0.5.7"
SCHEMA_VERSION = 1
PIPELINE = "swing"

# stdout / stderr prefixes (§5.1, §5.7)
DECISION_PREFIX = "SWING_DECISION: "
PLAN_PREFIX = "SWING_PLAN_JSON: "
MANAGE_PREFIX = "SWING_MANAGE_JSON: "
REPORT_PREFIX = "SWING_REPORT_SAVED: "
SETTLE_PREFIX = "SWING_SETTLE_JSON: "
BACKTEST_PREFIX = "SWING_BACKTEST_JSON: "
STDOUT_PREFIXES = (DECISION_PREFIX, PLAN_PREFIX, MANAGE_PREFIX, REPORT_PREFIX, SETTLE_PREFIX,
                   BACKTEST_PREFIX)
INPUT_ERROR_PREFIX = "SWING_INPUT_ERROR: "
STATS_PREFIX = "SWING_STATS: "
REPLAY_PREFIX = "SWING_REPLAY: "
TIMEOUT_MARKER = "SWING_TIMEOUT"
STDERR_PREFIXES = (INPUT_ERROR_PREFIX, STATS_PREFIX, REPLAY_PREFIX, TIMEOUT_MARKER)

# modes, variants, live levels, markets
MODE_ENTRY = "entry"
MODE_MANAGE = "manage"
MODE_SETTLE = "settle"
MODE_BACKTEST = "backtest"  # an operator command (§6.6) and the run directory component
MODES = (MODE_ENTRY, MODE_MANAGE)  # StoreKey.mode
RUN_MODES = (MODE_ENTRY, MODE_MANAGE, MODE_SETTLE, MODE_BACKTEST)  # CLI subcommands
VARIANT_STANDARD = "standard"
VARIANT_QUANT_ONLY = "quant_only"
VARIANTS = (VARIANT_STANDARD, VARIANT_QUANT_ONLY)
LIVE_OFF = "off"
LIVE_ENTRY = "entry"
LIVE_FULL = "full"
LIVE_LEVELS = (LIVE_OFF, LIVE_ENTRY, LIVE_FULL)
MARKET_KR = "KR"
MARKET_US = "US"
MARKETS = (MARKET_KR, MARKET_US)
CURRENCY_KRW = "KRW"
CURRENCY_USD = "USD"
CURRENCIES = (CURRENCY_KRW, CURRENCY_USD)
CURRENCY_BY_MARKET = {MARKET_KR: CURRENCY_KRW, MARKET_US: CURRENCY_USD}

# actions per stage (§5.1)
ACTION_ENTER = "ENTER"
ACTION_NO_TRADE = "NO_TRADE"
ACTION_REVIEW = "REVIEW"
ENTRY_ACTIONS = (ACTION_ENTER, ACTION_NO_TRADE, ACTION_REVIEW)
ACTION_HOLD = "HOLD"
ACTION_TIGHTEN_STOP = "TIGHTEN_STOP"
ACTION_TAKE_PARTIAL = "TAKE_PARTIAL"
ACTION_EXIT = "EXIT"
MANAGE_ACTIONS = (ACTION_HOLD, ACTION_TIGHTEN_STOP, ACTION_TAKE_PARTIAL, ACTION_EXIT, ACTION_REVIEW)
MANAGE_SHADOW_ACTIONS = (ACTION_HOLD, ACTION_TIGHTEN_STOP, ACTION_TAKE_PARTIAL, ACTION_EXIT)
MANAGE_EXECUTABLE_ACTIONS = (ACTION_TIGHTEN_STOP, ACTION_TAKE_PARTIAL, ACTION_EXIT)
TRADER_PROPOSE = "PROPOSE"
TRADER_DECISIONS = (TRADER_PROPOSE, ACTION_NO_TRADE)
PM_DECISIONS = (ACTION_ENTER, ACTION_NO_TRADE)
CRITIC_VERDICTS = ("acceptable", "reduce_risk", "reject")
SETUP_GRADES = ("A", "B", "C", "no_setup")
CATALYST_BIASES = ("supportive", "neutral", "adverse", "binary_risk")
FLOW_BIASES = ("accumulation", "neutral", "distribution", "unavailable")
PASS_REASONS = (
    "weak_setup", "skeptic_stronger", "catalyst_risk", "extended_or_crowded",
    "flow_against", "regime", "data_doubt", "other",
)
MANAGE_REASONS = (
    "thesis_intact", "protect_gain", "event_ahead", "stalling_below_resistance",
    "momentum_fading", "setup_failed", "landmine", "flow_reversal", "other",
)
CONCERN_CODES = (
    "gap_risk", "event_risk", "liquidity", "limit_or_vi", "crowding", "weak_regime",
    "flow_against", "extended_entry", "incoherent_setup", "data_gap", "other",
)
# The Risk Critic writes only the execution-risk subset (spec §4.4.7); stored records keep every
# CONCERN_CODES value.
CRITIC_CONCERN_CODES = ("gap_risk", "event_risk", "limit_or_vi", "data_gap", "other")
TIER_STANDARD = "standard"
TIER_REDUCED = "reduced"
RISK_TIERS = (TIER_STANDARD, TIER_REDUCED)
# The CIO memo (spec §5.2, design §5.6): each remaining risk a reduced ENTER names (no "other":
# an unnamed risk is no reason for reduced), and the role each answered objection comes from.
REDUCED_FOR_CODES = ("gap_risk", "event_proximity", "data_gap", "regime", "flow", "setup_quality")
OBJECTION_SOURCES = ("advocate", "skeptic", "setup", "catalyst", "sentiment", "trader", "critic")

# decided_by stages (§5.1)
STAGE_PRE_GATE = "PRE_GATE"
STAGE_SETUP_ANALYST = "SETUP_ANALYST"
STAGE_TRADER = "TRADER"
STAGE_RISK_GATE = "RISK_GATE"
STAGE_RISK_CRITIC = "RISK_CRITIC"
STAGE_PM = "PM"
STAGE_VALIDATOR = "VALIDATOR"
STAGE_QUANT_ONLY = "QUANT_ONLY"
STAGE_MANAGE_RULES = "MANAGE_RULES"
STAGE_REVIEWER = "REVIEWER"
STAGE_RUNNER = "RUNNER"
STAGES = (
    STAGE_PRE_GATE, STAGE_SETUP_ANALYST, STAGE_TRADER, STAGE_RISK_GATE, STAGE_RISK_CRITIC,
    STAGE_PM, STAGE_VALIDATOR, STAGE_QUANT_ONLY, STAGE_MANAGE_RULES, STAGE_REVIEWER, STAGE_RUNNER,
)
ENTRY_STAGES = (
    STAGE_PRE_GATE, STAGE_SETUP_ANALYST, STAGE_TRADER, STAGE_RISK_GATE, STAGE_RISK_CRITIC,
    STAGE_PM, STAGE_VALIDATOR, STAGE_QUANT_ONLY, STAGE_RUNNER,
)
MANAGE_STAGES = (STAGE_MANAGE_RULES, STAGE_REVIEWER, STAGE_VALIDATOR, STAGE_RUNNER)

# plan vocabulary (§5.3, §5.4)
SETUP_BREAKOUT = "BREAKOUT"
SETUP_PULLBACK = "PULLBACK"
SETUP_KINDS = (SETUP_BREAKOUT, SETUP_PULLBACK)
ENTRY_BUY_STOP_LIMIT = "BUY_STOP_LIMIT"
ENTRY_LIMIT = "LIMIT"
ENTRY_KINDS = (ENTRY_BUY_STOP_LIMIT, ENTRY_LIMIT)
STOP_ATR_1_0 = "ATR_1_0"
STOP_ATR_1_5 = "ATR_1_5"
STOP_STRUCTURE = "STRUCTURE"
STOP_BASES = (STOP_ATR_1_0, STOP_ATR_1_5, STOP_STRUCTURE)
STOP_BASIS_BY_MULTIPLE = {1.0: STOP_ATR_1_0, 1.5: STOP_ATR_1_5}
TARGET_RESISTANCE = "RESISTANCE"
TARGET_HORIZON_CAP = "HORIZON_CAP"
TARGET_BASES = (TARGET_RESISTANCE, TARGET_HORIZON_CAP)
TIME_EXIT_CLOSING_AUCTION = "CLOSING_AUCTION"
TIME_EXIT_NEXT_OPEN = "NEXT_OPEN"
TIME_EXIT_EXECUTIONS = (TIME_EXIT_CLOSING_AUCTION, TIME_EXIT_NEXT_OPEN)
EXIT_BEFORE_EARNINGS = "EARNINGS"
EXIT_BEFORE_EARNINGS_WINDOW_EST = "EARNINGS_WINDOW_EST"
EXIT_BEFORE_REASONS = (EXIT_BEFORE_EARNINGS, EXIT_BEFORE_EARNINGS_WINDOW_EST)
ARM_AFTER_OFFICIAL_OPEN = "AFTER_OFFICIAL_OPEN"
ARM_RULES = (ARM_AFTER_OFFICIAL_OPEN,)
STOP_EXEC_MARKET_ON_TOUCH = "MARKET_ON_TOUCH_REGULAR"
STOP_EXECUTIONS = (STOP_EXEC_MARKET_ON_TOUCH,)
PRICE_BASIS_NOMINAL = "NOMINAL"
PRICE_BASES = (PRICE_BASIS_NOMINAL,)
MANAGE_EXEC_NEXT_OPEN = "NEXT_OPEN"
MANAGE_EXECUTIONS = (MANAGE_EXEC_NEXT_OPEN,)
SELL_PCTS = (50, 100)
VALID_SESSIONS = (1,)  # EntrySpec.valid_sessions Literal values
MIN_HOLD_SESSIONS = (2,)  # ExitRules.min_hold_sessions Literal values
SCHEMA_VERSIONS = (1,)
SOURCE_KEYS = ("bars", "index_bars", "kr_quote", "kr_flow", "kr_notices", "dart", "news", "earnings")
SRC_OK = "OK"
SRC_UNAVAILABLE = "UNAVAILABLE"
SRC_PARTIAL = "PARTIAL"
SRC_OUT_OF_SCOPE = "OUT_OF_SCOPE"
SRC_NOT_PIT = "NOT_PIT"
SRC_DISABLED = "DISABLED"
SRC_NOT_USED = "NOT_USED"
SOURCE_STATUSES = (
    SRC_OK, SRC_UNAVAILABLE, SRC_PARTIAL, SRC_OUT_OF_SCOPE, SRC_NOT_PIT, SRC_DISABLED, SRC_NOT_USED,
)
SOURCE_SEVERITY = {
    SRC_OK: 0, SRC_NOT_USED: 0, SRC_OUT_OF_SCOPE: 0, SRC_DISABLED: 0,
    SRC_NOT_PIT: 1, SRC_PARTIAL: 2, SRC_UNAVAILABLE: 3,
}
EVAL_ENTER = "ENTER"
EVAL_SHADOW = "SHADOW"
EVAL_COUNTERFACTUAL = "COUNTERFACTUAL"
EVAL_SOURCES = (EVAL_ENTER, EVAL_SHADOW, EVAL_COUNTERFACTUAL)
MANAGE_OPTION_IDS = ("HOLD", "TS1", "TS2", "TS3", "TS4", "P50", "EXIT")
SETUP_IDS = ("S1", "S2", "S3")
BRACKET_IDS = ("B1", "B2", "B3", "B4", "B5", "B6")

# quant vocabulary (P1 uses it; frozen here)
TREND_STATES = ("UPTREND", "UPTREND_PULLBACK", "DOWNTREND", "BEAR", "RANGE")
GATE_OPEN = "OPEN"
GATE_RESTRICTED = "RESTRICTED"
GATE_CLOSED = "CLOSED"
REGIME_GATES = (GATE_OPEN, GATE_RESTRICTED, GATE_CLOSED)
RS_STRONG = "STRONG"
RS_NEUTRAL = "NEUTRAL"
RS_WEAK = "WEAK"
RS_STATES = (RS_STRONG, RS_NEUTRAL, RS_WEAK)
FLOW_LABELS = ("FLOW_SUPPORTIVE", "FLOW_ADVERSE", "FLOW_NEUTRAL")
NOTICE_CLASSES = ("BLOCK", "WARN", "REF_PRICE", "RELEASE", "OTHER")
DART_CLASSES = ("LANDMINE", "CORP_ACTION", "EARNINGS", "CATALYST", "OTHER")
EVENT_KINDS = (EXIT_BEFORE_EARNINGS, EXIT_BEFORE_EARNINGS_WINDOW_EST)
EVENT_CONFIDENCES = ("confirmed", "estimated")
EARNINGS_TIMINGS = ("BMO", "AMC", "UNKNOWN")
EXIT_CLASSES = (
    "TARGET", "STOP", "GAP_STOP", "TIME_STOP", "EXIT_BEFORE_EVENT", "INVALIDATION_EXIT",
    "NO_FILL", "CANCEL_GAP_UP", "CANCEL_GAP_DOWN", "VOID_CORP_ACTION",
)
SIM_SETTLED = "SETTLED"
SIM_PENDING = "PENDING"
SIM_VOID = "VOID"
SIM_STATUSES = (SIM_SETTLED, SIM_PENDING, SIM_VOID)
RECORD_PLAN = "plan"
RECORD_OUTCOME = "outcome"
RECORD_REFLECTION = "reflection"
RECORD_TIMEOUT = "timeout"
RECORD_TYPES = (RECORD_PLAN, RECORD_OUTCOME, RECORD_REFLECTION, RECORD_TIMEOUT)

# id grammar (§5.1); callers use .fullmatch() so a trailing newline never passes "$"
SETUP_ID_RE = re.compile(r"^S[1-3]$")
BRACKET_ID_RE = re.compile(r"^B[1-6]$")
OPTION_ID_RE = re.compile(r"^(HOLD|TS[1-4]|P50|EXIT)$")
PLAN_ID_RE = re.compile(r"^sw1-[0-9a-f]{16}$")
POSITION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
RUN_ID_RE = re.compile(r"^[0-9a-f]{32}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
PLAN_ID_PREFIX = "sw1-"
PLAN_ID_EXCLUDED_FIELDS = frozenset({"plan_id", "run_id", "generated_at", "code_version"})
KR_TICKER_RE = re.compile(r"^[0-9]{6}\.(KS|KQ)$")
US_TICKER_RE = re.compile(r"^[A-Z]{1,5}([.-][A-Z])?$")

# graph node names (§2.3, §2.4) — all start with "Swing "
N_QUANT = "Swing Quant"
N_PREGATE = "Swing Pre-Gate"
N_SETUP = "Swing Setup Analyst"
N_CATALYST = "Swing Catalyst Flow Analyst"
N_SENTIMENT = "Swing Sentiment Analyst"
N_ADVOCATE = "Swing Long Advocate"
N_SKEPTIC = "Swing No-Trade Skeptic"
N_TRADER = "Swing Trader"
N_RISK_GATE = "Swing Risk Gate"
N_CRITIC = "Swing Risk Critic"
N_PM = "Swing Portfolio Manager"
N_VALIDATOR = "Swing Plan Validator"
N_EARLY_EXIT = "Swing Early Exit"
N_QUANT_PICK = "Swing Quant Pick"
N_MANAGE_PRECHECK = "Swing Manage Pre-Check"
N_MANAGE_CATALYST = "Swing Manage Catalyst"
N_REVIEWER = "Swing Position Reviewer"
N_MANAGE_VALIDATOR = "Swing Manage Validator"
NODE_NAMES = (
    N_QUANT, N_PREGATE, N_SETUP, N_CATALYST, N_SENTIMENT, N_ADVOCATE, N_SKEPTIC, N_TRADER,
    N_RISK_GATE, N_CRITIC, N_PM, N_VALIDATOR, N_EARLY_EXIT, N_QUANT_PICK, N_MANAGE_PRECHECK,
    N_MANAGE_CATALYST, N_REVIEWER, N_MANAGE_VALIDATOR,
)

# role keys (§2.7)
ROLE_SETUP = "swing_setup_analyst"
ROLE_CATALYST = "swing_catalyst_analyst"
ROLE_SENTIMENT = "swing_sentiment_analyst"
ROLE_ADVOCATE = "swing_long_advocate"
ROLE_SKEPTIC = "swing_no_trade_skeptic"
ROLE_TRADER = "swing_trader"
ROLE_CRITIC = "swing_risk_critic"
ROLE_PM = "swing_portfolio_manager"
ROLE_MANAGE_CATALYST = "swing_manage_catalyst"
ROLE_REVIEWER = "swing_position_reviewer"
ROLE_REFLECTOR = "swing_reflector"
SWING_ROLE_KEYS = frozenset({
    ROLE_SETUP, ROLE_CATALYST, ROLE_SENTIMENT, ROLE_ADVOCATE, ROLE_SKEPTIC, ROLE_TRADER,
    ROLE_CRITIC, ROLE_PM, ROLE_MANAGE_CATALYST, ROLE_REVIEWER, ROLE_REFLECTOR,
})
SWING_DEEP_ROLES = frozenset({ROLE_PM, ROLE_REVIEWER})
SWING_NODE_ROLES = {
    N_SETUP: ROLE_SETUP, N_CATALYST: ROLE_CATALYST, N_SENTIMENT: ROLE_SENTIMENT,
    N_ADVOCATE: ROLE_ADVOCATE, N_SKEPTIC: ROLE_SKEPTIC, N_TRADER: ROLE_TRADER,
    N_CRITIC: ROLE_CRITIC, N_PM: ROLE_PM, N_MANAGE_CATALYST: ROLE_MANAGE_CATALYST,
    N_REVIEWER: ROLE_REVIEWER,
}

# state keys (§2.6) — exactly these 41
SWING_STATE_KEYS = (
    "messages", "company_of_interest", "trade_date", "asset_type", "instrument_context",
    "sentiment_report", "swing_mode", "swing_run_id", "swing_as_of", "swing_flags", "swing_book",
    "swing_position", "swing_manage_since", "swing_track_record", "swing_prior_plans",
    "swing_quant", "swing_brief", "swing_news", "swing_pregate", "swing_setup_report",
    "swing_setup_obj", "swing_catalyst_report",
    "swing_catalyst_obj", "swing_debate", "swing_trader_report", "swing_trader_obj", "swing_gate",
    "swing_critic_report", "swing_critic_obj", "swing_pm_report", "swing_pm_obj", "swing_quant_pick",
    "swing_manage_precheck", "swing_manage_catalyst_report", "swing_review_report", "swing_review_obj",
    "swing_llm_log", "swing_outcome", "swing_plan", "swing_final_md", "swing_eval",
)
BRIEF_SECTIONS = (
    "header", "data_status", "regime", "trend_rs", "setups", "brackets", "events",
    "kr_flow", "kr_status", "disclosures", "manage", "track_record",
)

# environment names (§7.3)
ENV_SWING_BOOK = "TRADINGAGENTS_SWING_BOOK"
ENV_SWING_LIVE = "TRADINGAGENTS_SWING_LIVE"
ENV_SWING_RESULTS_DIR = "TRADINGAGENTS_SWING_RESULTS_DIR"
ENV_SWING_TEST_MODE = "TRADINGAGENTS_SWING_TEST_MODE"
ENV_SWING_TEST_NOW = "TRADINGAGENTS_SWING_TEST_NOW"
ENV_RESULTS_DIR = "TRADINGAGENTS_RESULTS_DIR"
ENV_CACHE_DIR = "TRADINGAGENTS_CACHE_DIR"
ENV_LLM_MAX_RETRIES = "TRADINGAGENTS_LLM_MAX_RETRIES"
SWING_ENV_NAMES = (
    ENV_SWING_BOOK, ENV_SWING_LIVE, ENV_SWING_RESULTS_DIR, ENV_SWING_TEST_MODE,
    ENV_SWING_TEST_NOW, ENV_RESULTS_DIR, ENV_CACHE_DIR, ENV_LLM_MAX_RETRIES,
)

# return codes (§5.7)
RC_OK = 0
RC_FAILURE = 1
RC_USAGE = 2
RC_INPUT = 3
DATE_INVALID = "DATE_INVALID"
DATE_OUT_OF_REALTIME_RANGE = "DATE_OUT_OF_REALTIME_RANGE"
TICKER_INVALID = "TICKER_INVALID"
ASSET_UNSUPPORTED = "ASSET_UNSUPPORTED"
BOOK_MISSING = "BOOK_MISSING"
BOOK_INVALID = "BOOK_INVALID"
BOOK_STALE = "BOOK_STALE"
POSITION_NOT_FOUND = "POSITION_NOT_FOUND"
ENTRY_PLAN_NOT_FOUND = "ENTRY_PLAN_NOT_FOUND"
ENTRY_PLAN_NOT_EXECUTABLE = "ENTRY_PLAN_NOT_EXECUTABLE"
CONFIG_INVALID = "CONFIG_INVALID"
LIVE_LEVEL_INVALID = "LIVE_LEVEL_INVALID"
SWING_ROOT_UNSET = "SWING_ROOT_UNSET"
CACHE_ROOT_UNSET = "CACHE_ROOT_UNSET"
PATH_COLLISION = "PATH_COLLISION"
TEST_CLOCK_FORBIDDEN = "TEST_CLOCK_FORBIDDEN"
IMPORT_FAILED = "IMPORT_FAILED"
PLATFORM_UNSUPPORTED = "PLATFORM_UNSUPPORTED"
RC3_CODES = (
    DATE_INVALID, DATE_OUT_OF_REALTIME_RANGE, TICKER_INVALID, ASSET_UNSUPPORTED,
    BOOK_MISSING, BOOK_INVALID, BOOK_STALE, POSITION_NOT_FOUND, ENTRY_PLAN_NOT_FOUND,
    ENTRY_PLAN_NOT_EXECUTABLE, CONFIG_INVALID, LIVE_LEVEL_INVALID, SWING_ROOT_UNSET,
    CACHE_ROOT_UNSET, PATH_COLLISION, TEST_CLOCK_FORBIDDEN, IMPORT_FAILED, PLATFORM_UNSUPPORTED,
)

# reason codes (§5.5) — Pre-Gate block in the §3.10 table order (the order pregate emits codes in)
DATA_UNAVAILABLE = "DATA_UNAVAILABLE"
DATA_STALE = "DATA_STALE"
BAR_NAN = "BAR_NAN"
DATA_INSUFFICIENT = "DATA_INSUFFICIENT"
PRICE_UNVERIFIED = "PRICE_UNVERIFIED"
KR_STATUS_UNVERIFIED = "KR_STATUS_UNVERIFIED"
NOTICES_UNVERIFIED = "NOTICES_UNVERIFIED"
DISCLOSURES_UNVERIFIED = "DISCLOSURES_UNVERIFIED"
INSTRUMENT_UNVERIFIED = "INSTRUMENT_UNVERIFIED"
QUANT_ERROR = "QUANT_ERROR"
UNSUPPORTED_INSTRUMENT = "UNSUPPORTED_INSTRUMENT"
TRADING_HALTED = "TRADING_HALTED"
ALERT_DESIGNATED = "ALERT_DESIGNATED"
LANDMINE_DISCLOSURE = "LANDMINE_DISCLOSURE"
CORP_ACTION_PENDING = "CORP_ACTION_PENDING"
REF_PRICE_EVENT = "REF_PRICE_EVENT"
LIMIT_LOCKED = "LIMIT_LOCKED"
ILLIQUID = "ILLIQUID"
PRICE_FLOOR = "PRICE_FLOOR"
REGIME_OFF = "REGIME_OFF"
EVENT_TOO_CLOSE = "EVENT_TOO_CLOSE"
NO_SETUP = "NO_SETUP"
NO_VALID_BRACKET = "NO_VALID_BRACKET"
ALREADY_IN_SWING = "ALREADY_IN_SWING"
ENTRY_PENDING = "ENTRY_PENDING"
SLEEVE_FULL = "SLEEVE_FULL"
HEAT_FULL = "HEAT_FULL"
SUB_LEDGER_REQUIRED = "SUB_LEDGER_REQUIRED"
EXECUTION_UNSUPPORTED = "EXECUTION_UNSUPPORTED"
PREGATE_CODES = (
    DATA_UNAVAILABLE, DATA_STALE, BAR_NAN, DATA_INSUFFICIENT, PRICE_UNVERIFIED,
    KR_STATUS_UNVERIFIED, NOTICES_UNVERIFIED, DISCLOSURES_UNVERIFIED, INSTRUMENT_UNVERIFIED,
    QUANT_ERROR, UNSUPPORTED_INSTRUMENT, TRADING_HALTED, ALERT_DESIGNATED, LANDMINE_DISCLOSURE,
    CORP_ACTION_PENDING, REF_PRICE_EVENT, LIMIT_LOCKED, ILLIQUID, PRICE_FLOOR, REGIME_OFF,
    EVENT_TOO_CLOSE, NO_SETUP, NO_VALID_BRACKET, ALREADY_IN_SWING, ENTRY_PENDING, SLEEVE_FULL,
    HEAT_FULL, SUB_LEDGER_REQUIRED, EXECUTION_UNSUPPORTED,
)
# setup analyst
SETUP_NONE = "SETUP_NONE"
SETUP_ANALYST_MISS = "SETUP_ANALYST_MISS"
# trader: one TRADER_<PASS_REASON> per PASS_REASONS entry, then incomplete and miss
TRADER_WEAK_SETUP = "TRADER_WEAK_SETUP"
TRADER_SKEPTIC_STRONGER = "TRADER_SKEPTIC_STRONGER"
TRADER_CATALYST_RISK = "TRADER_CATALYST_RISK"
TRADER_EXTENDED_OR_CROWDED = "TRADER_EXTENDED_OR_CROWDED"
TRADER_FLOW_AGAINST = "TRADER_FLOW_AGAINST"
TRADER_REGIME = "TRADER_REGIME"
TRADER_DATA_DOUBT = "TRADER_DATA_DOUBT"
TRADER_OTHER = "TRADER_OTHER"
TRADER_INCOMPLETE = "TRADER_INCOMPLETE"
TRADER_MISS = "TRADER_MISS"
TRADER_PASS_CODES = tuple(f"TRADER_{r.upper()}" for r in PASS_REASONS)
# risk gate (§3.11)
RG_UNKNOWN_ID = "RG_UNKNOWN_ID"
RG_TICK = "RG_TICK"
RG_ORDER = "RG_ORDER"
RG_STOP_ATR = "RG_STOP_ATR"
RG_STOP_TICKS = "RG_STOP_TICKS"
RG_STOP_PCT = "RG_STOP_PCT"
RG_TRIGGER_FAR = "RG_TRIGGER_FAR"
RG_RR = "RG_RR"
RG_HORIZON = "RG_HORIZON"
RG_LIMIT = "RG_LIMIT"
RG_EVENT = "RG_EVENT"
RG_TIME_STOP = "RG_TIME_STOP"
RG_ENTRY_KIND = "RG_ENTRY_KIND"
RG_CODES = (
    RG_UNKNOWN_ID, RG_TICK, RG_ORDER, RG_STOP_ATR, RG_STOP_TICKS, RG_STOP_PCT, RG_TRIGGER_FAR,
    RG_RR, RG_HORIZON, RG_LIMIT, RG_EVENT, RG_TIME_STOP, RG_ENTRY_KIND,
)
# risk critic
CRITIC_REJECT = "CRITIC_REJECT"
CRITIC_MISS = "CRITIC_MISS"
# portfolio manager: one PM_<PASS_REASON> per PASS_REASONS entry, then miss
PM_WEAK_SETUP = "PM_WEAK_SETUP"
PM_SKEPTIC_STRONGER = "PM_SKEPTIC_STRONGER"
PM_CATALYST_RISK = "PM_CATALYST_RISK"
PM_EXTENDED_OR_CROWDED = "PM_EXTENDED_OR_CROWDED"
PM_FLOW_AGAINST = "PM_FLOW_AGAINST"
PM_REGIME = "PM_REGIME"
PM_DATA_DOUBT = "PM_DATA_DOUBT"
PM_OTHER = "PM_OTHER"
PM_MISS = "PM_MISS"
PM_PASS_CODES = tuple(f"PM_{r.upper()}" for r in PASS_REASONS)
# runner / validator / execution gates
VALIDATION_FAILED = "VALIDATION_FAILED"
QUANT_ONLY = "QUANT_ONLY"
ENTRY_DISABLED = "ENTRY_DISABLED"
MARKET_SHADOW_ONLY = "MARKET_SHADOW_ONLY"
HISTORICAL = "HISTORICAL"
DEV_MODE = "DEV_MODE"
TOO_LATE = "TOO_LATE"
LLM_BUDGET_EXCEEDED = "LLM_BUDGET_EXCEEDED"
PIPELINE_NOT_READY = "PIPELINE_NOT_READY"
ALREADY_DECIDED = "ALREADY_DECIDED"
EXECUTION_GATE_CODES = (QUANT_ONLY, ENTRY_DISABLED, MARKET_SHADOW_ONLY, HISTORICAL, DEV_MODE, TOO_LATE)
# manage
NO_CHANGE = "NO_CHANGE"
STOP_BREACHED = "STOP_BREACHED"
INVALIDATION_CLOSE = "INVALIDATION_CLOSE"
ALERT_OR_HALT = "ALERT_OR_HALT"
LANDMINE = "LANDMINE"
CORP_ACTION = "CORP_ACTION"
TIME_STOP = "TIME_STOP"
SESSIONS_MISMATCH = "SESSIONS_MISMATCH"
FORCED_CODES = (STOP_BREACHED, INVALIDATION_CLOSE, ALERT_OR_HALT, LANDMINE, CORP_ACTION, TIME_STOP)
REVIEW_THESIS_INTACT = "REVIEW_THESIS_INTACT"
REVIEW_PROTECT_GAIN = "REVIEW_PROTECT_GAIN"
REVIEW_EVENT_AHEAD = "REVIEW_EVENT_AHEAD"
REVIEW_STALLING_BELOW_RESISTANCE = "REVIEW_STALLING_BELOW_RESISTANCE"
REVIEW_MOMENTUM_FADING = "REVIEW_MOMENTUM_FADING"
REVIEW_SETUP_FAILED = "REVIEW_SETUP_FAILED"
REVIEW_LANDMINE = "REVIEW_LANDMINE"
REVIEW_FLOW_REVERSAL = "REVIEW_FLOW_REVERSAL"
REVIEW_OTHER = "REVIEW_OTHER"
REVIEW_REASON_CODES = tuple(f"REVIEW_{r.upper()}" for r in MANAGE_REASONS)
REVIEWER_MISS = "REVIEWER_MISS"
DISCRETIONARY_DISABLED = "DISCRETIONARY_DISABLED"

REASON_CODES = (
    *PREGATE_CODES,
    SETUP_NONE, SETUP_ANALYST_MISS,
    TRADER_WEAK_SETUP, TRADER_SKEPTIC_STRONGER, TRADER_CATALYST_RISK, TRADER_EXTENDED_OR_CROWDED,
    TRADER_FLOW_AGAINST, TRADER_REGIME, TRADER_DATA_DOUBT, TRADER_OTHER, TRADER_INCOMPLETE,
    TRADER_MISS,
    *RG_CODES,
    CRITIC_REJECT, CRITIC_MISS,
    PM_WEAK_SETUP, PM_SKEPTIC_STRONGER, PM_CATALYST_RISK, PM_EXTENDED_OR_CROWDED, PM_FLOW_AGAINST,
    PM_REGIME, PM_DATA_DOUBT, PM_OTHER, PM_MISS,
    VALIDATION_FAILED, QUANT_ONLY, ENTRY_DISABLED, MARKET_SHADOW_ONLY, HISTORICAL, DEV_MODE,
    TOO_LATE, LLM_BUDGET_EXCEEDED, PIPELINE_NOT_READY, ALREADY_DECIDED,
    NO_CHANGE, STOP_BREACHED, INVALIDATION_CLOSE, ALERT_OR_HALT, LANDMINE, CORP_ACTION, TIME_STOP,
    SESSIONS_MISMATCH,
    REVIEW_THESIS_INTACT, REVIEW_PROTECT_GAIN, REVIEW_EVENT_AHEAD, REVIEW_STALLING_BELOW_RESISTANCE,
    REVIEW_MOMENTUM_FADING, REVIEW_SETUP_FAILED, REVIEW_LANDMINE, REVIEW_FLOW_REVERSAL,
    REVIEW_OTHER, REVIEWER_MISS, DISCRETIONARY_DISABLED,
)

# warning codes (§5.5) — a separate namespace; the three *_UNVERIFIED strings are the reason constants
EARNINGS_DATE_UNKNOWN = "EARNINGS_DATE_UNKNOWN"
SIGNAL_DAY_FLOW_MISSING = "SIGNAL_DAY_FLOW_MISSING"
FLOW_DATA_MISSING = "FLOW_DATA_MISSING"
HISTORY_ADJUSTED = "HISTORY_ADJUSTED"
KR_STATUS_NOT_PIT = "KR_STATUS_NOT_PIT"
AFTERMARKET_ABOVE_LIMIT = "AFTERMARKET_ABOVE_LIMIT"
AFTERMARKET_BELOW_STOP = "AFTERMARKET_BELOW_STOP"
STATIC_VI_NEAR = "STATIC_VI_NEAR"
WARN_DESIGNATION = "WARN_DESIGNATION"
CAPABILITY_NOT_DECLARED = "CAPABILITY_NOT_DECLARED"
CATALYST_ANALYST_MISS = "CATALYST_ANALYST_MISS"
SENTIMENT_ANALYST_MISS = "SENTIMENT_ANALYST_MISS"
DEBATE_INCOMPLETE = "DEBATE_INCOMPLETE"
TIER_REDUCED_REGIME = "TIER_REDUCED_REGIME"
TIER_REDUCED_LONG_TERM = "TIER_REDUCED_LONG_TERM"
TIER_REDUCED_CRITIC = "TIER_REDUCED_CRITIC"
TIER_REDUCED_SETUP_C = "TIER_REDUCED_SETUP_C"
TIER_REDUCED_CATALYST = "TIER_REDUCED_CATALYST"
TIER_REDUCED_EVIDENCE_MISS = "TIER_REDUCED_EVIDENCE_MISS"
TIER_REDUCED_EARNINGS_UNKNOWN = "TIER_REDUCED_EARNINGS_UNKNOWN"
TIER_REDUCED_WARN_DESIGNATION = "TIER_REDUCED_WARN_DESIGNATION"
TIER_REDUCED_PM = "TIER_REDUCED_PM"
EVENT_UNAVOIDABLE = "EVENT_UNAVOIDABLE"
CALENDAR_TABLE_EXPIRING = "CALENDAR_TABLE_EXPIRING"
CALENDAR_TABLE_EXPIRED = "CALENDAR_TABLE_EXPIRED"
SENTIMENT_NOT_PIT = "SENTIMENT_NOT_PIT"
WARNING_CODES = (
    EARNINGS_DATE_UNKNOWN, SIGNAL_DAY_FLOW_MISSING, FLOW_DATA_MISSING, HISTORY_ADJUSTED,
    KR_STATUS_NOT_PIT, AFTERMARKET_ABOVE_LIMIT, AFTERMARKET_BELOW_STOP, STATIC_VI_NEAR,
    WARN_DESIGNATION, CAPABILITY_NOT_DECLARED, CATALYST_ANALYST_MISS, SENTIMENT_ANALYST_MISS,
    DEBATE_INCOMPLETE, TIER_REDUCED_REGIME, TIER_REDUCED_LONG_TERM, TIER_REDUCED_CRITIC,
    TIER_REDUCED_SETUP_C, TIER_REDUCED_CATALYST, TIER_REDUCED_EVIDENCE_MISS,
    TIER_REDUCED_EARNINGS_UNKNOWN, TIER_REDUCED_WARN_DESIGNATION, TIER_REDUCED_PM,
    EVENT_UNAVOIDABLE, DISCLOSURES_UNVERIFIED, KR_STATUS_UNVERIFIED, NOTICES_UNVERIFIED,
    CALENDAR_TABLE_EXPIRING, CALENDAR_TABLE_EXPIRED, SENTIMENT_NOT_PIT,
)

# backtest (§6.6, P4A): the run id grammar and the cell ledger
# (``<swing_root>/backtest/<backtest_id>/cells.jsonl``); a ledger record is never a store record
BACKTEST_ID_PREFIX = "bt-"
BACKTEST_ID_RE = re.compile(r"^bt-[0-9a-f]{16}$")
RECORD_CELL = "cell"
LEDGER_RECORD_TYPES = (RECORD_CELL,)
CONTAMINATED_PRE_CUTOFF = "CONTAMINATED_PRE_CUTOFF"
CELL_TIMEOUT = "CELL_TIMEOUT"
BACKTEST_CELL_STATUSES = (ALREADY_IN_SWING, CONTAMINATED_PRE_CUTOFF, CELL_TIMEOUT)
CELL_PLANS = "plans"
BACKTEST_CELL_COUNTS = (CELL_PLANS, *BACKTEST_CELL_STATUSES)
# what a backtest summary labels as not point-in-time (§6.6; ruling R-50): informational only, in
# this order; SENTIMENT_STUB needs a standard cell, the five KR labels a KR cell, the US earnings
# label a US cell, the last four apply to every run
PIT_SENTIMENT_STUB = "SENTIMENT_STUB"
PIT_KR_QUOTE_TIME_FIELDS_UNUSED = "KR_QUOTE_TIME_FIELDS_UNUSED"
PIT_DART_DATE_GRANULAR = "DART_DATE_GRANULAR"
PIT_FLOW_D_ROW_UNMODELLED = "FLOW_D_ROW_UNMODELLED"
PIT_KOSCOM_BATCH_STAMPS = "KOSCOM_BATCH_STAMPS"
PIT_KRX_RULES_CURRENT = "KRX_RULES_CURRENT"
PIT_US_EARNINGS_HINDSIGHT = "US_EARNINGS_HINDSIGHT"
PIT_SPLIT_BACK_ADJUSTED = "SPLIT_BACK_ADJUSTED"
PIT_SURVIVORSHIP = "SURVIVORSHIP"
PIT_MANAGE_NOT_SIMULATED = "MANAGE_NOT_SIMULATED"
PIT_SLEEVE_CAPS_NOT_SIMULATED = "SLEEVE_CAPS_NOT_SIMULATED"
BACKTEST_PIT_LABELS = (
    PIT_SENTIMENT_STUB, PIT_KR_QUOTE_TIME_FIELDS_UNUSED, PIT_DART_DATE_GRANULAR,
    PIT_FLOW_D_ROW_UNMODELLED, PIT_KOSCOM_BATCH_STAMPS, PIT_KRX_RULES_CURRENT,
    PIT_US_EARNINGS_HINDSIGHT, PIT_SPLIT_BACK_ADJUSTED, PIT_SURVIVORSHIP,
    PIT_MANAGE_NOT_SIMULATED, PIT_SLEEVE_CAPS_NOT_SIMULATED,
)

# Literal aliases (vocabulary rule 2 source of truth)
ReasonCode = Literal[REASON_CODES]
WarningCode = Literal[WARNING_CODES]
Stage = Literal[STAGES]
EntryStage = Literal[ENTRY_STAGES]
ManageStage = Literal[MANAGE_STAGES]
EntryAction = Literal[ENTRY_ACTIONS]
ManageAction = Literal[MANAGE_ACTIONS]
Market = Literal[MARKETS]
Currency = Literal[CURRENCIES]
SourceKey = Literal[SOURCE_KEYS]
SourceStatus = Literal[SOURCE_STATUSES]


def _build_reason_meta() -> dict[str, tuple[frozenset[str], bool]]:
    """code -> (allowed_stages, degraded), the §5.5 table row by row."""
    meta: dict[str, tuple[frozenset[str], bool]] = {}

    def put(codes: Iterable[str], stages: Iterable[str], degraded: bool) -> None:
        for code in codes:
            if code in meta:
                raise AssertionError(f"reason code listed twice in REASON_META: {code}")
            meta[code] = (frozenset(stages), degraded)

    data_codes = (DATA_UNAVAILABLE, DATA_STALE, BAR_NAN, PRICE_UNVERIFIED, QUANT_ERROR)
    unverified = (KR_STATUS_UNVERIFIED, NOTICES_UNVERIFIED, DISCLOSURES_UNVERIFIED,
                  INSTRUMENT_UNVERIFIED)
    put(data_codes, (STAGE_PRE_GATE, STAGE_MANAGE_RULES), True)
    put(unverified, (STAGE_PRE_GATE,), True)
    put((c for c in PREGATE_CODES if c not in data_codes and c not in unverified),
        (STAGE_PRE_GATE,), False)
    put((SETUP_NONE,), (STAGE_SETUP_ANALYST,), False)
    put((SETUP_ANALYST_MISS,), (STAGE_SETUP_ANALYST,), True)
    put(TRADER_PASS_CODES, (STAGE_TRADER,), False)
    put((TRADER_INCOMPLETE, TRADER_MISS), (STAGE_TRADER,), True)
    put(RG_CODES, (STAGE_RISK_GATE, STAGE_VALIDATOR), True)
    put((CRITIC_REJECT,), (STAGE_RISK_CRITIC,), False)
    put((CRITIC_MISS,), (STAGE_RISK_CRITIC,), True)
    put(PM_PASS_CODES, (STAGE_PM,), False)
    put((PM_MISS,), (STAGE_PM,), True)
    put((VALIDATION_FAILED,), (STAGE_VALIDATOR,), True)
    put((QUANT_ONLY,), (STAGE_QUANT_ONLY,), False)
    put((ENTRY_DISABLED, MARKET_SHADOW_ONLY, HISTORICAL, TOO_LATE, DEV_MODE),
        (STAGE_VALIDATOR, STAGE_QUANT_ONLY), False)
    put((LLM_BUDGET_EXCEEDED, PIPELINE_NOT_READY), (STAGE_RUNNER,), True)
    put((ALREADY_DECIDED,), (STAGE_RUNNER,), False)
    put((NO_CHANGE, *FORCED_CODES), (STAGE_MANAGE_RULES,), False)
    put((SESSIONS_MISMATCH,), (STAGE_MANAGE_RULES,), True)
    put((*REVIEW_REASON_CODES, DISCRETIONARY_DISABLED), (STAGE_REVIEWER,), False)
    put((REVIEWER_MISS,), (STAGE_REVIEWER,), True)
    return meta


REASON_META: dict[str, tuple[frozenset[str], bool]] = _build_reason_meta()
DEGRADING_WARNINGS: dict[str, frozenset[str]] = {
    MODE_ENTRY: frozenset({CATALYST_ANALYST_MISS, SENTIMENT_ANALYST_MISS, DEBATE_INCOMPLETE}),
    MODE_MANAGE: frozenset({KR_STATUS_UNVERIFIED, NOTICES_UNVERIFIED, DISCLOSURES_UNVERIFIED}),
}


@dataclass(frozen=True)
class RunFlags:
    """Invocation flags of one run (§2.8); ``live_level`` is one of LIVE_LEVELS."""

    live_level: str
    quant_only: bool = False
    historical: bool = False
    dev: bool = False
    trace: int = 0

    def __post_init__(self) -> None:
        if self.live_level not in LIVE_LEVELS:
            raise ValueError(f"live_level must be one of {LIVE_LEVELS}, got {self.live_level!r}")
        if type(self.trace) is not int or self.trace not in (0, 1, 2):
            raise ValueError(f"trace must be 0, 1 or 2, got {self.trace!r}")

    def to_state(self) -> dict:
        return {
            "live_level": self.live_level,
            "quant_only": self.quant_only,
            "historical": self.historical,
            "dev": self.dev,
            "trace": self.trace,
        }

    @classmethod
    def from_state(cls, d: Mapping[str, object]) -> RunFlags:
        return cls(
            live_level=str(d["live_level"]),
            quant_only=bool(d["quant_only"]),
            historical=bool(d["historical"]),
            dev=bool(d["dev"]),
            trace=int(d["trace"]),
        )


def variant_of(flags: RunFlags) -> str:
    return VARIANT_QUANT_ONLY if flags.quant_only else VARIANT_STANDARD


def market_of(ticker: str) -> str:
    """KR for ``^[0-9]{6}\\.(KS|KQ)$``, US for ``^[A-Z]{1,5}([.-][A-Z])?$``, else ValueError.

    The case is never changed: ``005930.ks`` and ``brk.b`` are unsupported (§5.7).
    """
    if not isinstance(ticker, str):
        raise ValueError(f"ticker must be a string, got {ticker!r}")
    if KR_TICKER_RE.fullmatch(ticker):
        return MARKET_KR
    if US_TICKER_RE.fullmatch(ticker):
        return MARKET_US
    raise ValueError(ticker)


def currency_of(market: str) -> str:
    return CURRENCY_BY_MARKET[market]


def is_realtime(flags: RunFlags) -> bool:
    return not flags.historical


def is_executable(flags: RunFlags, market: str, live_markets: tuple[str, ...]) -> bool:
    return (
        flags.live_level in (LIVE_ENTRY, LIVE_FULL)
        and not (flags.quant_only or flags.historical or flags.dev)
        and market in live_markets
    )


def canonical_json(o: object) -> str:
    return json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def plan_degraded(mode: str, action: str, reason_codes: Sequence[str], warnings: Sequence[str]) -> bool:
    """The only plan-level ``degraded`` rule (§5.5); an unknown reason code raises KeyError."""
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}, got {mode!r}")
    code_flags = [REASON_META[c][1] for c in reason_codes]
    if any(code_flags):
        return True
    if mode == MODE_ENTRY:
        return bool(set(warnings) & DEGRADING_WARNINGS[MODE_ENTRY])
    return action == ACTION_HOLD and bool(set(warnings) & DEGRADING_WARNINGS[MODE_MANAGE])


def ordered_warnings(warnings: Iterable[str]) -> list[str]:
    """De-duplicated and sorted by WARNING_CODES order; an unknown code raises ValueError."""
    unique = set(warnings)
    unknown = sorted(unique - set(WARNING_CODES))
    if unknown:
        raise ValueError(f"unknown warning codes: {unknown}")
    return sorted(unique, key=WARNING_CODES.index)


def all_vocabulary() -> frozenset[str]:
    """Every contract string: tuple/frozenset members, str dict keys, every prefix and PIPELINE."""
    words: set[str] = {PIPELINE, PLAN_ID_PREFIX, BACKTEST_ID_PREFIX, *STDOUT_PREFIXES,
                       *STDERR_PREFIXES}
    for name, value in globals().items():
        if not name.isupper() or name.startswith("_"):
            continue
        if isinstance(value, (tuple, frozenset)):
            words.update(v for v in value if isinstance(v, str))
        elif isinstance(value, dict):
            words.update(k for k in value if isinstance(k, str))
    return frozenset(words)
