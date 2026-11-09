"""Swing pipeline entry point (alpha-pulse runs it by path; docs/INTEGRATION.md §1c).

    python swing_main.py entry  TICKER [DATE] [--quant-only] [--historical] [--dev] [--trace N]
    python swing_main.py manage TICKER POSITION_ID [DATE] [--dev] [--trace N]
    python swing_main.py settle [DATE] [--trace N]
    python swing_main.py backtest TICKER[,TICKER...] --start DATE --end DATE [--llm] [--trace N]

DATE is YYYYMMDD or YYYY-MM-DD; it defaults to today in Asia/Seoul (backtest: both bounds are
required). backtest is an operator tool (spec §6.6); alpha-pulse never runs it.
"""
import os
import sys


def _neutralize_long_term_settings() -> None:
    """Blank EVERY TRADINGAGENTS_* in the env and in .env/.env.enterprise.

    Same technique as tests/conftest.py:_blank_settings_overlay: load_dotenv never
    overrides a present (even empty) variable, and DEFAULT_CONFIG's overlay reads ""
    as unset. Nothing is kept: swing reads its own settings only from the snapshot
    taken before this runs. Without this, a type-invalid long-term value (e.g.
    TRADINGAGENTS_MAX_DEBATE_ROUNDS=abc) raises inside default_config at import time.
    """
    from dotenv import dotenv_values, find_dotenv

    names = set(os.environ)
    for filename in (".env", ".env.enterprise"):
        names |= set(dotenv_values(find_dotenv(filename, usecwd=True)))
    for name in names:
        if name.startswith("TRADINGAGENTS_"):
            os.environ[name] = ""


def _main() -> int:
    caller_env = dict(os.environ)          # snapshot BEFORE `import tradingagents` loads .env
    _neutralize_long_term_settings()
    try:
        from tradingagents.swing.runner import main  # eagerly imports every swing module
    except Exception as exc:               # an import-time failure is an input error, not a crash
        print(f"SWING_INPUT_ERROR: IMPORT_FAILED {type(exc).__name__}: {exc}", file=sys.stderr)
        return 3
    return main(sys.argv[1:], environ=caller_env)


if __name__ == "__main__":
    sys.exit(_main())
