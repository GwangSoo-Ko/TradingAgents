"""Exchange-published KRX daily price limits (§3.8, §9 test_limits): the P1 promotion blocker.

``tests/swing/test_limits.py`` pins formula-derived cases. §3.8 forbids drawing the frozen
fixture from the formula, so the operator collects at least ``REQUIRED_PAIRS`` limit pairs
that KRX/KIND published (README "P1 probe checklist" row 5), at least
``REQUIRED_BAND_CROSSINGS`` of them with a limit in another tick band than the base, and
writes them here as literals. Until then the test skips with the reason below, and the P1
deploy gate requires it to pass, not skip.

F1 (spec §3.2, P4A; C-12) widens its band's lower edge to at least one base tick below this
lower limit, which also holds the draft limit-down close ``ceil_tick(0.7 x base)``, 2-4 finer
ticks below ours in each ``F1_LOWER_CROSSING_RANGES`` range; the pairs must still hold a base
in each range, where the formulas disagree (the P4A operator gate requires this to pass).
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from tradingagents.swing.quant.ticks import krx_daily_limits, tick_size

REQUIRED_PAIRS = 5
REQUIRED_BAND_CROSSINGS = 2
# F1: base ranges whose lower limit lies in a finer tick band than the base (base tick 5 / 50
# / 500, lower tick 1 / 10 / 100); test_band_check pins them against the formula
F1_LOWER_CROSSING_RANGES = ((2010, 2845), (20100, 28450), (201000, 284500))

# (base price, published lower limit, published upper limit, "YYYY-MM-DD <ticker> <source>")
# Collected 2026-10-15 after the close: the KRX limits as two relays publish them, Naver's polling
# API (sv, ll, ul) and Daum's quotes API (basePrice, lowerLimitPrice, upperLimitPrice), equal for
# every pair. Two per F1_LOWER_CROSSING_RANGES range, where the draft formula's lower limit is 2-4
# finer ticks below the published one (1407, 1988, 14110, 19780, 141800, 198100), plus one whose
# upper limit crosses a band. The same day every regular KOSPI/KOSDAQ stock (2,739, new-listing
# days excluded) matched krx_daily_limits; the only other misses were two ETF-like X-class funds
# on 5-won ticks, whose alphanumeric codes KR_TICKER_RE refuses.
PUBLISHED_KRX_LIMITS: tuple[tuple[int, int, int, str], ...] = (
    (2010, 1410, 2610, "2026-10-15 173940.KQ naver polling + daum quotes"),
    (2840, 1990, 3690, "2026-10-15 225530.KQ naver polling + daum quotes"),
    (20150, 14150, 26150, "2026-10-15 042420.KQ naver polling + daum quotes"),
    (28250, 19800, 36700, "2026-10-15 004020.KS naver polling + daum quotes"),
    (202500, 142000, 263000, "2026-10-15 018260.KS naver polling + daum quotes"),
    (283000, 198500, 367500, "2026-10-15 192820.KS naver polling + daum quotes"),
    (4425, 3100, 5750, "2026-10-15 035810.KQ naver polling + daum quotes"),
)


def test_published_krx_limit_pairs():
    if len(PUBLISHED_KRX_LIMITS) < REQUIRED_PAIRS:
        pytest.skip(
            f"P1 promotion blocker: {len(PUBLISHED_KRX_LIMITS)} of {REQUIRED_PAIRS} "
            "exchange-published KRX limit pairs pinned (README P1 probe checklist row 5)"
        )
    crossings = 0
    for base, lower, upper, source in PUBLISHED_KRX_LIMITS:
        assert krx_daily_limits(base) == (Decimal(lower), Decimal(upper)), source
        base_tick = tick_size(base, "KR")
        if tick_size(lower, "KR") != base_tick or tick_size(upper, "KR") != base_tick:
            crossings += 1
    assert crossings >= REQUIRED_BAND_CROSSINGS
    for low, high in F1_LOWER_CROSSING_RANGES:
        assert any(low <= base <= high for base, *_ in PUBLISHED_KRX_LIMITS), (low, high)
