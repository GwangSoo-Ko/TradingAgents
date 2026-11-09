"""Live smoke for swing's own Anthropic Claude block (spec §2.7, §10 P2).

Two tiny structured calls with the exact LLM block the swing pipeline runs: one quick call
(role ``swing_trader``, schema ``SwingCatalystPick``) and one deep call (role
``swing_portfolio_manager``, schema ``SwingPMPick``). Each client is resolved by
``SwingTradingGraph._llm_for`` from ``build_swing_config`` -- the same (provider, model, effort,
thinking, max_tokens) a swing run uses -- and each call goes through
``invoke_structured_or_none``, the one structured path of the swing nodes (the schema bound as the
only tool through the swing ``SingleCallTools`` adapter, ``tool_choice`` ``{"type": "auto",
"disable_parallel_tool_use": true}``, at most one re-ask per node, no free-text fallback). A green
run confirms the Anthropic API answers swing's request shape through the tool.

Usage:
    ANTHROPIC_API_KEY=... python scripts/smoke_swing_anthropic.py
    python scripts/smoke_swing_anthropic.py --dry-run     # print the planned calls, build nothing

The key comes from the environment (or the .env that ``tradingagents`` reads) and is never
printed. Tests and CI run only ``--dry-run`` (no key, no network). The run builds its config on
a temporary swing root and writes nothing else; ``TRADINGAGENTS_LLM_MAX_RETRIES`` is not applied
(the SDK's default retries stand). Exit code: 0 both calls answered through the tool, 1 a call
missed, 2 no ``ANTHROPIC_API_KEY``, 3 a missing optional dependency.
"""

from __future__ import annotations

import argparse
import importlib
import os
import sys
import tempfile
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:  # run as a script: import this clone, not an installed copy
    sys.path.insert(0, str(REPO_ROOT))

from tradingagents.swing import contract as C  # noqa: E402

# (role, pick schema): the quick tier through a static schema, the deep role through its own.
CASES = ((C.ROLE_TRADER, "SwingCatalystPick"), (C.ROLE_PM, "SwingPMPick"))
PROMPTS = {
    "SwingCatalystPick": ("Answer through the tool with catalyst_bias neutral, flow_bias "
                          "unavailable and narrative 'smoke'."),
    "SwingPMPick": ("Answer through the tool with decision NO_TRADE, risk_tier standard, "
                    "reduced_for empty, no_trade_reason other, decisive_evidence 'smoke', "
                    "objections empty, would_be_wrong_if 'smoke' and thesis 'smoke'."),
}
SMOKE_SYSTEM = ("This is a connectivity smoke test of a trading desk's model setup. Follow the "
                "user's instruction exactly.")
OPTIONAL_MODULES = ("langchain_anthropic",)
DETAIL_CHARS = 300


def plan_calls(cfg: Mapping[str, Any]) -> list[dict]:
    """One row per case: what its client is built with. A quick role reads the run-level keys
    (``_llm_for_tier``); a deep role reads its ``role_models`` spec over them
    (``_provider_kwargs_for``: a key the spec sets wins)."""
    rows = []
    for role, _schema in CASES:
        if role in C.SWING_DEEP_ROLES:
            spec = cfg["role_models"][role]
            provider, model = spec["provider"], spec["model"]
        else:
            spec = {}
            provider, model = cfg["llm_provider"], cfg["quick_think_llm"]
        rows.append({
            "role": role,
            "provider": provider,
            "model": model,
            "effort": spec.get("anthropic_effort", cfg.get("anthropic_effort")),
            "thinking": spec.get("anthropic_thinking", cfg.get("anthropic_thinking")),
            "max_tokens": spec.get("anthropic_max_tokens", cfg.get("anthropic_max_tokens")),
        })
    return rows


def describe(row: Mapping[str, Any]) -> str:
    return (f"{row['role']} {row['provider']} {row['model']} effort={row['effort']} "
            f"thinking={row['thinking']} max_tokens={row['max_tokens']}")


def _swing_config(root: Path) -> dict:
    from tradingagents.swing.config import build_swing_config

    environ = {C.ENV_RESULTS_DIR: str(root / "results"), C.ENV_CACHE_DIR: str(root / "cache")}
    return build_swing_config(environ, C.RunFlags(C.LIVE_OFF))


def _missing_dependency() -> str | None:
    for name in OPTIONAL_MODULES:
        try:
            importlib.import_module(name)
        except ImportError as exc:
            return f"{name} is not importable ({exc!r})"
    return None


def _short(text: Any) -> str:
    flat = " ".join(str(text).split())
    key = os.environ.get("ANTHROPIC_API_KEY")
    if key:  # an error text never carries the key into the output
        flat = flat.replace(key, "***")
    return flat[:DETAIL_CHARS]


def _error_recorder() -> Any:
    from langchain_core.callbacks import BaseCallbackHandler

    class ErrorRecorder(BaseCallbackHandler):
        """Keeps the last provider error the model callbacks saw, for the ``[FAIL]`` line
        (``invoke_structured_or_none`` reports it as the miss code ``LLM_ERROR``)."""

        raise_error = False

        def __init__(self) -> None:
            self.last: BaseException | None = None

        def on_llm_error(self, error: BaseException, **kwargs: Any) -> None:
            self.last = error

    return ErrorRecorder()


def _live(cfg: dict) -> int:
    from langchain_core.messages import HumanMessage, SystemMessage

    from tradingagents.swing.agents import picks
    from tradingagents.swing.agents.llm import SwingCallCounter, invoke_structured_or_none
    from tradingagents.swing.graph import SwingTradingGraph
    from tradingagents.swing.quant.sessions import KST
    from tradingagents.swing.rules import RULES
    from tradingagents.swing.store import SwingStore, operational_store_path

    store = SwingStore(operational_store_path(Path(cfg["swing_root"])))  # never written here
    graph = SwingTradingGraph(cfg, store=store, clock=lambda: datetime.now(KST))
    counter = SwingCallCounter(cap=RULES.llm_request_cap[C.MODE_ENTRY])
    errors = _error_recorder()
    rc = 0
    for role, schema_name in CASES:
        schema = getattr(picks, schema_name)
        messages = [SystemMessage(content=SMOKE_SYSTEM),
                    HumanMessage(content=PROMPTS[schema_name])]
        errors.last = None
        try:
            llm = graph._llm_for(role)
        except Exception as exc:  # reported; the other case still runs
            rc = 1
            print(f"[FAIL] {role} {schema_name} client: {type(exc).__name__}: {_short(exc)}")
            continue
        tokens_before = (counter.input_tokens, counter.output_tokens)
        result = invoke_structured_or_none(llm, schema, messages, role=role, counter=counter,
                                           config={"callbacks": [counter, errors]})
        ok = result.obj is not None
        if not ok:
            rc = 1
        print(f"{'[ok]  ' if ok else '[FAIL]'} {role} {schema_name} requests={result.requests} "
              f"miss={result.miss_code or '-'} "
              f"input_tokens={counter.input_tokens - tokens_before[0]} "
              f"output_tokens={counter.output_tokens - tokens_before[1]}")
        if ok:
            print(f"       {result.obj.model_dump(mode='json')}")
        elif errors.last is not None:
            print(f"       {type(errors.last).__name__}: {_short(errors.last)}")
        elif result.raw_text:
            print(f"       reply: {_short(result.raw_text)}")
    print("\nRESULT:", "both calls answered through the tool" if rc == 0
          else "at least one call missed -- see above")
    return rc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true",
                        help="print the planned calls and exit; no client is built")
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="swing-smoke-") as tmp:
        cfg = _swing_config(Path(tmp))
        for row in plan_calls(cfg):
            print(f"plan {describe(row)}")
        if args.dry_run:
            return 0
        if not os.environ.get("ANTHROPIC_API_KEY"):
            print("ERROR: set ANTHROPIC_API_KEY (environment or .env)", file=sys.stderr)
            return 2
        missing = _missing_dependency()
        if missing is not None:
            print(f'ERROR: {missing}. Install: pip install -e .', file=sys.stderr)
            return 3
        print()
        return _live(cfg)


if __name__ == "__main__":
    raise SystemExit(main())
