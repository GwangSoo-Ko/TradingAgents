"""KRX/US tick grid, KRX daily price limits, money units and market-typed output (spec §3.8, §3.9).

All arithmetic is ``decimal.Decimal``. ``to_dec`` (alias ``D``) is the only
float -> Decimal path for prices in swing: a float is read through ``repr`` and
quantized to 1e-8 so binary noise (``2.2000000000000455``) never reaches a tick
comparison. This module is the sole owner of the KRX tick table and the ±30%
daily limit (§2.1).
"""

from __future__ import annotations

import numbers
from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN, Decimal, InvalidOperation

from tradingagents.swing import contract as C

# (exclusive upper bound, tick) — KOSPI/KOSDAQ unified table since 2023-01
KRX_TICK_TABLE: tuple[tuple[Decimal | None, Decimal], ...] = (
    (Decimal(2000), Decimal(1)),
    (Decimal(5000), Decimal(5)),
    (Decimal(20000), Decimal(10)),
    (Decimal(50000), Decimal(50)),
    (Decimal(200000), Decimal(100)),
    (Decimal(500000), Decimal(500)),
    (None, Decimal(1000)),
)
US_TICK = Decimal("0.01")
US_SUBDOLLAR_TICK = Decimal("0.0001")
KRX_LIMIT_PCT = Decimal("0.30")
MONEY_UNIT = {C.MARKET_KR: Decimal(1), C.MARKET_US: Decimal("0.01")}
FLOAT_QUANTUM = Decimal("1E-8")
_CENT = Decimal("0.01")
# First session on which KRX trades at mid-price ticks between two grid prices, so a daily high or
# low can legitimately sit half a tick off the grid (design §5.5; market structure, outside
# SwingRules).
KRX_MIDPOINT_START = date(2025, 3, 4)


def to_dec(x: float | int | str | Decimal) -> Decimal:
    """float -> Decimal(repr(x)) quantized to 1e-8 (half-even); int/str/Decimal -> exact Decimal.

    bool is refused (TypeError); NaN, infinities and unparsable text are ValueError.
    """
    if isinstance(x, bool):
        raise TypeError(f"a bool is not a number here: {x!r}")
    try:
        if isinstance(x, (str, Decimal)):
            d = Decimal(str(x))
        elif isinstance(x, numbers.Integral):  # int, numpy integers
            d = Decimal(int(x))
        elif isinstance(x, numbers.Real):  # float, numpy floats: the shortest round-trip repr
            d = Decimal(float.__repr__(float(x)))
            if d.is_finite():
                d = d.quantize(FLOAT_QUANTUM, rounding=ROUND_HALF_EVEN)
        else:
            raise TypeError(f"cannot convert {type(x).__name__} to Decimal: {x!r}")
    except InvalidOperation as exc:
        raise ValueError(f"not a decimal number: {x!r}") from exc
    if not d.is_finite():
        raise ValueError(f"not a finite number: {x!r}")
    return d


D = to_dec


def _check_market(market: str) -> None:
    if market not in C.MARKETS:
        raise ValueError(f"market must be one of {C.MARKETS}, got {market!r}")


def _positive(p: float | int | str | Decimal) -> Decimal:
    d = D(p)
    if d <= 0:
        raise ValueError(f"price must be > 0, got {p!r}")
    return d


def tick_size(p: float | int | str | Decimal, market: str) -> Decimal:
    """The tick of the band holding p (KR: p < bound; US: 0.01 at or above $1, else 0.0001)."""
    _check_market(market)
    d = _positive(p)
    if market == C.MARKET_US:
        return US_TICK if d >= 1 else US_SUBDOLLAR_TICK
    for bound, tick in KRX_TICK_TABLE:
        if bound is None or d < bound:
            return tick
    raise AssertionError("unreachable: the last KRX band is unbounded")


def _tick_just_below(d: Decimal, market: str) -> Decimal:
    """The tick of the band holding prices just below d (bands taken as (lower, upper])."""
    if market == C.MARKET_US:
        return US_TICK if d > 1 else US_SUBDOLLAR_TICK
    for bound, tick in KRX_TICK_TABLE:
        if bound is None or d <= bound:
            return tick
    raise AssertionError("unreachable: the last KRX band is unbounded")


def floor_tick(p: float | int | str | Decimal, market: str) -> Decimal:
    """The largest on-tick price <= p."""
    d = _positive(p)
    t = tick_size(d, market)
    return (d / t).to_integral_value(rounding=ROUND_FLOOR) * t


def ceil_tick(p: float | int | str | Decimal, market: str) -> Decimal:
    """The smallest on-tick price >= p (band edges are multiples of the next band's tick)."""
    d = _positive(p)
    t = tick_size(d, market)
    return (d / t).to_integral_value(rounding=ROUND_CEILING) * t


def is_on_tick(p: float | int | str | Decimal, market: str) -> bool:
    d = _positive(p)
    return d % tick_size(d, market) == 0


def tick_up(p: float | int | str | Decimal, market: str) -> Decimal:
    """The smallest on-tick price strictly > p."""
    d = _positive(p)
    if is_on_tick(d, market):
        return d + tick_size(d, market)
    return ceil_tick(d, market)


def tick_down(p: float | int | str | Decimal, market: str) -> Decimal:
    """The largest on-tick price strictly < p; at a band edge it uses the tick just below.

    ``tick_down(2000, "KR") == 1999``. ValueError when no positive on-tick price is below p.
    """
    _check_market(market)
    d = _positive(p)
    t = _tick_just_below(d, market)
    below = (d / t).to_integral_value(rounding=ROUND_CEILING) * t - t
    if below <= 0:
        raise ValueError(f"no positive on-tick price below {p!r} ({market})")
    return below


def n_ticks_up(p: float | int | str | Decimal, n: int, market: str) -> Decimal:
    """``tick_up`` applied n times (n >= 0; n == 0 returns D(p))."""
    if n < 0:
        raise ValueError(f"n must be >= 0, got {n}")
    d = D(p)
    for _ in range(n):
        d = tick_up(d, market)
    return d


def krx_daily_limits(base: float | int | str | Decimal) -> tuple[Decimal, Decimal]:
    """(lower, upper) KRX price limits around ``base`` (§3.8 corrected formula).

    width = floor(base × 0.30 / tick(base)) × tick(base); upper = floor_tick(base + width);
    lower = ceil_tick(base − width).
    """
    b = _positive(base)
    t = tick_size(b, C.MARKET_KR)
    width = (b * KRX_LIMIT_PCT / t).to_integral_value(rounding=ROUND_FLOOR) * t
    return ceil_tick(b - width, C.MARKET_KR), floor_tick(b + width, C.MARKET_KR)


def money_unit(market: str) -> Decimal:
    _check_market(market)
    return MONEY_UNIT[market]


def ceil_to_unit(x: float | int | str | Decimal, unit: float | int | str | Decimal) -> Decimal:
    u = D(unit)
    return (D(x) / u).to_integral_value(rounding=ROUND_CEILING) * u


def c_ceil(limit: float | int | str | Decimal, cost_bps: int, market: str) -> Decimal:
    """The single round-trip cost value (§3.9): ceil_to_unit(limit × cost_bps / 1e4, money unit)."""
    return ceil_to_unit(D(limit) * cost_bps / 10000, money_unit(market))


def _market_number(x: float | int | str | Decimal, market: str, what: str) -> int | float:
    _check_market(market)
    d = D(x)
    if market == C.MARKET_KR:
        if d != d.to_integral_value():
            raise ValueError(f"KR {what} must be a whole number of KRW, got {x!r}")
        return int(d)
    cents = d.quantize(_CENT)
    if cents != d:
        raise ValueError(f"US {what} must have at most 2 decimals, got {x!r}")
    return float(cents)


def price_out(p: float | int | str | Decimal, market: str) -> int | float:
    """KR: int (p must be integral); US: float with at most 2 decimals; else ValueError."""
    return _market_number(p, market, "price")


def money_out(x: float | int | str | Decimal, market: str) -> int | float:
    """Same rule as ``price_out``, for money amounts (RiskAmount and c_ceil)."""
    return _market_number(x, market, "amount")


def in_daily_band(price: float | int | str | Decimal, base: float | int | str | Decimal,
                  tol_ticks: int) -> bool:
    """``price`` lies inside ``krx_daily_limits(base)`` widened by ``tol_ticks`` ticks each way
    and, below, by at least one tick of the base (spec §3.2 F1, controller C-12):
    ``min(tick_down^tol(lower), lower - tick_size(base)) <= price <= n_ticks_up(upper, tol)``,
    the lower edge never below the lowest positive tick. The base tick keeps a limit-down close
    of the draft formula ``ceil_tick(0.7 x base)`` (2-4 lower ticks under ``lower`` where the
    lower limit sits in a finer tick band than the base) inside the band. A non-finite,
    non-positive or unreadable price is out of band (False), never an exception; ``base`` must
    be a positive finite price."""
    lower, upper = krx_daily_limits(base)
    lo = lower
    for _ in range(tol_ticks):
        try:
            lo = tick_down(lo, C.MARKET_KR)
        except ValueError:  # nothing on the grid below the lowest tick
            break
    base_tick_below = lower - tick_size(base, C.MARKET_KR)
    if base_tick_below > 0:  # C-12: at least one base tick below the lower limit
        lo = min(lo, base_tick_below)
    hi = n_ticks_up(upper, tol_ticks, C.MARKET_KR)
    try:
        p = D(price)
    except (TypeError, ValueError):
        return False
    return lo <= p <= hi


def is_kr_midpoint(p: float | int | str | Decimal) -> bool:
    """``p`` is the exact midpoint of two adjacent KR grid prices and is itself off the grid
    (design §5.5; market structure, outside SwingRules). ``a = floor_tick(p)``, ``b = tick_up(a)``
    and ``p == (a + b) // 2``; the band edge 49,975 (between 49,950 and 50,000) counts, 50,025
    does not. A non-finite, non-positive or unreadable value is False, never an exception."""
    try:
        d = D(p)
        if d <= 0 or is_on_tick(d, C.MARKET_KR):
            return False
        a = floor_tick(d, C.MARKET_KR)
        b = tick_up(a, C.MARKET_KR)
    except (TypeError, ValueError):
        return False
    return d == (a + b) // 2


def kr_price_shape_ok(p: float | int | str | Decimal, *, session: date, column: str) -> bool:
    """``p`` is a price shape KRX can print for ``column`` on ``session`` (design §5.5; market
    structure, outside SwingRules): Open and Close sit on the tick grid; High and Low sit on it or,
    from ``KRX_MIDPOINT_START``, on a mid-price. A non-finite or non-positive value is False.
    Any other column name is a ValueError."""
    if column not in ("Open", "High", "Low", "Close"):
        raise ValueError(f"column must be Open, High, Low or Close, got {column!r}")
    try:
        d = D(p)
        if d <= 0:
            return False
        if is_on_tick(d, C.MARKET_KR):
            return True
    except (TypeError, ValueError):
        return False
    return column in ("High", "Low") and session >= KRX_MIDPOINT_START and is_kr_midpoint(d)


def chart_factor_noise(price: Decimal) -> Decimal:
    """The width of the noise in a chart-derived adjustment factor at ``price``: two truncation
    units of one KRW, ``2 / price`` (design §5.3; market structure, outside SwingRules)."""
    return Decimal(2) / price
