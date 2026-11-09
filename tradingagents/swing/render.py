"""Decision markdown (spec §5.6 step 8): fixed English headings and never a ``Rating:`` label.

The long-term ``parse_rating`` reads the first line opening with a ``Rating:`` label; swing reports
must never be readable as a five-tier rating, so no heading here carries that word.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from tradingagents.swing.quant.brief import fmt_price
from tradingagents.swing.reason_text import reason_table_markdown

SHADOW_MARK = " [shadow — not executable]"
NO_THESIS = "(quant-only baseline — no thesis)"


def _bracket_line(b: Mapping[str, Any], market: str) -> str:
    entry, stop, target, rules = b["entry"], b["stop"], b["target"], b["exit_rules"]
    limit = fmt_price(entry["limit_price"], market)
    if entry["trigger_price"] is not None:
        trigger = fmt_price(entry["trigger_price"], market)
        entry_txt = f"{entry['kind']} trigger {trigger} / limit {limit}"
    else:
        entry_txt = f"{entry['kind']} limit {limit}"
    exit_before = rules["exit_before"]
    exit_txt = f"{exit_before} ({rules['exit_before_reason']})" if exit_before else "none"
    return (
        f"{b['bracket_id']} {b['setup']} — {entry_txt}; stop {fmt_price(stop['price'], market)} "
        f"({stop['basis']}, {float(stop['atr_multiple']):.2f}×ATR); "
        f"target {fmt_price(target['price'], market)} ({target['basis']}); "
        f"R:R net {float(b['rr_net']):.2f}; time stop {rules['time_stop_sessions']}; "
        f"exit before {exit_txt}"
    )


def _sizing_line(sizing: Mapping[str, Any], market: str) -> str:
    return (
        f"tier {sizing['tier']}; risk {sizing['risk_bps_of_sleeve']} bps of sleeve; "
        f"max position {sizing['max_position_bps_of_sleeve']} bps; "
        f"ADV {sizing['max_adv_participation_bps']} bps; "
        f"risk/share {fmt_price(sizing['risk_per_share'], market)}; "
        f"cost {sizing['cost_bps_roundtrip']} bps"
    )


def render_entry_markdown(payload: Mapping[str, Any], *, thesis: str | None = None) -> str:
    """The plan markdown for an emitted ``SwingEntryPlan`` payload (JSON mode)."""
    market = payload["market"]
    shadow = payload.get("shadow")
    if payload.get("entry") is not None:
        bracket: Mapping[str, Any] | None = payload
        mark = ""
    elif shadow is not None:
        bracket, mark = shadow, SHADOW_MARK
    else:
        bracket, mark = None, ""
    lines = [
        f"**Swing Decision**: {payload['action']} (decided by {payload['decided_by']}; degraded: "
        f"{'yes' if payload['degraded'] else 'no'})",
        "",
        "**Bracket**: "
        + (_bracket_line(bracket, market) + mark if bracket is not None else "(none)"),
        "",
        "**Sizing**: "
        + (_sizing_line(bracket["sizing"], market) if bracket is not None else "(none)"),
        "",
        "**Reason Codes**",
        "",
        reason_table_markdown(payload["reason_codes"]),
        "",
        "**Warnings**",
        "",
        reason_table_markdown(payload["warnings"]),
        "",
        "**Thesis**",
        "",
        thesis or NO_THESIS,
        "",
    ]
    return "\n".join(lines)


def render_manage_markdown(payload: Mapping[str, Any], *, position: Mapping[str, Any] | None = None,
                           facts: Mapping[str, Any] | None = None) -> str:
    """The decision markdown of an emitted ``SwingManagePlan`` payload (ruling R-39)."""
    market = payload["market"]
    if position is not None and facts is not None:
        plan = position["entry_plan"]
        held = facts["sessions_held"]
        r = facts
        pos_line = (
            f"{payload['position_id']} (entry plan {payload['entry_plan_id']}) — filled "
            f"{position['fill_date']} at {fmt_price(position['avg_fill_price'], market)}; "
            f"sessions held {held if held is not None else '—'} of "
            f"{plan['exit_rules']['time_stop_sessions']}; stop "
            f"{fmt_price(payload['previous_stop_price'], market)}; target "
            f"{fmt_price(plan['target']['price'], market)}; open {_r(r['open_r'])} "
            f"(MFE {_r(r['mfe_r'])}, MAE {_r(r['mae_r'])})"
        )
    else:
        pos_line = "(not evaluated)"
    sell = payload["sell_pct_of_remaining"]
    new_stop = payload["new_stop_price"]
    action_line = (
        f"execution {payload['execution'] or 'none'}; "
        f"sell {f'{sell}% of the remaining position' if sell is not None else 'none'}; "
        f"new stop {fmt_price(new_stop, market) if new_stop is not None else 'none'}; "
        f"forced by {payload['forced_by'] or 'none'}; "
        f"shadow action {payload['shadow_action'] or 'none'}"
    )
    lines = [
        f"**Swing Decision**: {payload['action']} (decided by {payload['decided_by']}; degraded: "
        f"{'yes' if payload['degraded'] else 'no'})",
        "",
        f"**Position**: {pos_line}",
        "",
        f"**Action**: {action_line}",
        "",
        f"**Exit Before**: {payload['exit_before'] or 'none'}",
        "",
        "**Reason Codes**",
        "",
        reason_table_markdown(payload["reason_codes"]),
        "",
        "**Warnings**",
        "",
        reason_table_markdown(payload["warnings"]),
        "",
    ]
    return "\n".join(lines)


def _r(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.2f}R"
