# Embedding / Internalizing TradingAgents

A guide for pulling TradingAgents **source in-tree (vendoring)** into another
project — e.g. `alpha-pulse` — rather than `pip install tradingagents`. It maps
the public surface, the module boundaries you must copy, the configuration
surface, the runtime side-effects that trip embedders, and the dependency
footprint.

> Scope: this is the integration/architecture reference. For end-user CLI usage
> see the top-level `README.md`; for contributor conventions see `CLAUDE.md`.

---

## TL;DR

- **One public entry point.** Construct `TradingAgentsGraph(config=...)` and call
  `propagate(ticker, date)` → returns `(final_state, signal)`, where `signal` is a
  5-tier rating or `"REVIEW"`.
- **Copy `tradingagents/`** (the library). `cli/` is optional — only needed for
  the interactive Typer CLI and for `main.py`'s report header; a host app drives
  the graph directly instead.
- **Config is one dict** (`DEFAULT_CONFIG`) overlaid by `TRADINGAGENTS_*` env
  vars at import time. Pass your own dict to the constructor to fully control it.
- **Runtime side-effects to plan for:** reads provider **API-key env vars**,
  writes under **`~/.tradingagents/`** (decision log, checkpoints, caches,
  reports), and makes **outbound calls** (yfinance + any configured data vendor +
  the chosen LLM provider). All are relocatable/opt-out — see §4.

---

## 1. The public entry point

```python
from tradingagents.default_config import DEFAULT_CONFIG
from tradingagents.graph.trading_graph import TradingAgentsGraph

config = DEFAULT_CONFIG.copy()          # or build your own dict (see §3)
ta = TradingAgentsGraph(config=config)  # debug=False, callbacks=None, run_callbacks=None,
                                        # selected_analysts=("market","social","news","fundamentals")
final_state, decision = ta.propagate("NVDA", "2024-05-10")   # (company_name, trade_date, asset_type="stock", portfolio=None)
print(decision)                         # "Buy" / "Overweight" / "Hold" / "Underweight" / "Sell", or "REVIEW"
```

| Symbol | Signature | Notes |
|--------|-----------|-------|
| `TradingAgentsGraph` | `(selected_analysts=("market","social","news","fundamentals"), debug=False, config: dict\|None=None, callbacks: list\|None=None, run_callbacks: list\|None=None)` | `run_callbacks` handlers are given to the graph's run config only, never to a client constructor, so they see one run's chat-model calls with their LangGraph node metadata (`main.py` hands it the usage recorder, §1b). Ctor **has side-effects**: `set_config(config)`, `makedirs(data_cache_dir, results_dir)`, builds every node's LLM (tier defaults + `role_models`), opens `TradingMemoryLog`. |
| `.propagate` | `(company_name, trade_date, asset_type="stock", portfolio=None) -> (final_state: dict, signal: str)` | The one call you need. `trade_date` must be `YYYY-MM-DD` and not in the future, else `ValueError` before any model call. Runs inside `run_config(self.config)` (§3). `final_state` is the full `AgentState` dict (all reports + `final_trade_decision` + `portfolio_decision_obj`); `signal` is the 5-tier rating or `"REVIEW"` when none is readable (guard with `tradingagents.agents.rating.is_review`). |
| `.create_run_state` | `(company_name, trade_date, asset_type="stock", portfolio=None) -> dict` | Settles the ticker's pending decisions, then builds the initial state (past context, instrument identity, `portfolio_context`, `position_context` — the latter from `TRADINGAGENTS_POSITION_CONTEXT` when `position_context_from_env` is on, §4). `propagate()` and the CLI start here. |
| `.record_decision` | `(company_name, trade_date, final_state)` | Appends the run's `pending` decision-log entry, account figures scrubbed (§4). |
| `.settle_pending` | `(company_name)` | Settles pending entries whose holding window has traded (Reflector LLM call per entry). |
| `.save_reports` | `(final_state, ticker, save_path=None) -> Path` | Writes the per-section + consolidated markdown tree under `results_dir` (default header). Optional. |
| `.process_signal` | `(full_signal) -> str` | Rating from rendered markdown via `tradingagents.agents.rating.parse_rating` (no extra LLM call; `"REVIEW"` when none). |
| `begin_checkpoint` / `checkpoint_input` / `end_checkpoint` / `clear_checkpoint_on_success` | — | For a host that streams the compiled graph itself, as the CLI does. |

`portfolio` is an optional `tradingagents.portfolio.PortfolioContext`
(`load_portfolio(path)` reads one from JSON): the caller's holdings and cash,
rendered for the Trader, the risk debaters and the Portfolio Manager.
`propagate()` also settles and appends decision-log entries and (if
`--checkpoint`-style resume is enabled) manages per-ticker SQLite checkpoints —
see §4.

---

## 1b. Running `main.py` and consuming its output

> §1b describes the long-term pipeline only; the swing pipeline is §1c.

`main.py` is a **runnable, arg-driven entry**: `python main.py TICKER [DATE]` —
`TICKER` is required (argparse errors if missing), `DATE` is optional
(`YYYY-MM-DD` or `YYYYMMDD`, validated and normalized to `YYYY-MM-DD` on every
supported Python) and **defaults to today** (process-local date, so set `TZ`). A future date fails the run (rc 1)
before any model call. It runs a full analysis, prints the decision, then writes
the report tree and prints its path:

```
$ python main.py MU 2026-01-15
...                                  # debug trace
Buy
TRADE_PLAN_JSON: {"rating":"Buy","price_target":...,"revision":null}
Report saved: /Users/you/.tradingagents/logs/reports/MU_20260115_140233/complete_report.md
```

The decision line is the Portfolio Manager's typed rating (the same value as
`TRADE_PLAN_JSON.rating`); when its structured call fell back to free text it is
the parsed signal, `REVIEW` when no rating is readable.

> ⚠️ `main.py` carries a **hard-coded run config** (`build_config()` — currently a
> tiered Claude setup on the **직접 Anthropic API** (공급자 `anthropic`; `ANTHROPIC_API_KEY`
> 하나만 필요하고 GCP 는 필요 없다 — §4 참고): Opus 5.6 (`claude-opus-5-6`) at effort xhigh for the Research
> and Portfolio Managers via `role_models`, Sonnet 5.6 (`claude-sonnet-5-6`) at effort high
> for every other role, `max_tokens` 32000 (thinking counts toward it), adaptive thinking,
> Korean output, KR vendor chains, all four analysts, `portfolio_notice_when_absent:
> False`). Their structured calls (Research Manager, Trader, Portfolio Manager, sentiment)
> go through `llm_clients/claude_structured.py` (`NormalizedChatAnthropic` 과 Vertex Claude
> 클래스가 함께 쓰는 `ClaudeStructuredOutput` mixin): the 5.5 and 5.6 models reject a forced
> `tool_choice`, so the schema tool is offered with `tool_choice="auto"`, and a reply that
> stopped at `max_tokens`/`refusal` is a miss (free-text fallback, no `TRADE_PLAN_JSON`).
> 분석가의 도구 루프에서 도구 호출이 든 응답은 content 블록(thinking 포함)을 그대로 둔
> `AIMessage` 로 상태의 `messages` 에 남고 다음 요청에 그대로 실린다(입력 토큰이 그만큼
> 는다). 그 `messages` 를 직접 읽는 호스트는 content 가 목록일 수 있다. 보고서 필드는 글이다.
> Shelling out to `main.py` uses
> *that* config; to vary provider/models/language per run, either edit
> `build_config()` or use the import path (mode B) below. After the run `main.py`
> imports `cli.report_meta.build_report_header` and
> `tradingagents.reporting.write_report_tree` (it does not import `cli.main`), so it
> needs the `cli/` package present.

### The report tree (what to parse)

Written under **`{results_dir}/reports/{safe_ticker}_{YYYYMMDD_HHMMSS}/`**
(`results_dir` defaults to `~/.tradingagents/logs`; override with
`TRADINGAGENTS_RESULTS_DIR`, or relocate the whole home with
`TRADINGAGENTS_CACHE_DIR`):

```
complete_report.md          # consolidated report; header has company label + a
                            # per-role provider/model table (the run's provenance)
1_analysts/{market,sentiment,news,fundamentals}.md
2_research/{bull,bear,manager}.md
3_trading/trader.md
4_risk/{aggressive,conservative,neutral}.md
5_portfolio/decision.md     # the Portfolio Manager's final decision (rendered)
llm_usage.json              # main.py only: per-role request and token counts (below)
```

The **final decision** is available three ways: stdout (the decision line before
`Report saved:` — a `TRADE_PLAN_JSON:` line may follow it),
`5_portfolio/decision.md`, and `final_state["final_trade_decision"]`.
The 5-tier (or `REVIEW`) **signal** is the second return of `propagate()` /
`process_signal()`.

The **machine-readable trade plan** is available two ways:

- `final_state["portfolio_decision_obj"]` — the typed `PortfolioDecision`
  (rating, `price_target`, `time_horizon`, `total_weight_pct`, `stop_loss`,
  `tranches[]`, `exit_target`, `kill_switch`, `revision`), or `None` when the
  Portfolio Manager's structured call fell back to free text.
- `main.py` prints one line `TRADE_PLAN_JSON: {...}` right after the decision
  when that object exists (`executive_summary` / `investment_thesis` excluded —
  they are already in the report). **The line is absent when there is no
  structured plan**; "no plan" is a valid outcome and a consumer must not
  synthesise one by parsing the prose.

#### `llm_usage.json` (token and cache usage of the run; `main.py` only)

`main.py` writes `llm_usage.json` into the report folder, beside `complete_report.md` (so
`dirname` of the `Report saved:` path holds it). It is not part of the stdout contract: the
return code and the three stdout lines are the same whether or not it is written.

```json
{"schema": "llm_usage/1", "ticker": "MU", "trade_date": "2026-01-15",
 "roles": {"Portfolio Manager": {"model": "claude-opus-5-6", "requests": 1,
           "input_tokens": 9120, "output_tokens": 3410,
           "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}},
 "total": {"requests": 1, "input_tokens": 9120, "output_tokens": 3410,
           "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}
```

- `roles` is keyed by the LangGraph node that made the request (`metadata["langgraph_node"]`);
  a call outside any node is `"(unattributed)"`. `model` is the first model name seen on that
  node. `total` sums the five counters over `roles`.
- `input_tokens` is the sum `langchain-anthropic` reports: cache-read and cache-creation
  tokens are included in it (and also listed in their own two fields).
- A reply without usage (a structured re-ask, a free-text fallback, a response with no
  `usage_metadata`) adds the request and zero tokens; the recorder never raises and never
  changes a request.
- The write is atomic and best effort: if the report folder cannot be written, `main.py` keeps
  rc 0 and its stdout and prints one stderr line `llm_usage: <ExceptionType>`.
- A run that fails before the report is written leaves no file. The CLI and `swing_main.py`
  never write it.

#### The plan contract

The tranches are a phased *execution* plan whose direction follows `rating`: on
a Buy/Overweight they scale in, on an Underweight/Sell they scale out. **Read
`rating` before turning an `immediate` tranche into an order.**

**`tranches[]`** — `pct` partitions the move from the *current* position to the
target and sums to **100** across the list (on a Buy the move is the whole
target; on a reduction it is only the amount being reduced). `trigger` is
`immediate` or `conditional`. **Only `immediate` tranches are executable** —
`conditional` ones are for display, and nothing in this framework watches them.

> ⚠️ **Breaking, 2026-08:** `trigger` was `immediate` / `price` / `event`. The
> *kind* of condition now lives in `triggers[].kind`; `price` and `event` are
> rejected by validation. A consumer comparing `trigger == "immediate"` is
> unaffected.

`price_low` / `price_high` are the tranche's execution band. On a `conditional`
tranche the band is frequently just the span between the extreme triggers (a
real run produced `10321~11600`, i.e. stop-to-take-profit), so **do not read it
as an order band unless `trigger == "immediate"`.**

**`tranches[].triggers[]`** — the conditions that fire a `conditional` tranche;
empty on `immediate`. More than one means **whichever comes first wins (OCO)**.
OCO legs are never split across tranches — splitting would double-count the same
quantity while still summing to 100.

| field | meaning |
|---|---|
| `kind` | `take_profit` / `stop` / `trailing` / `event` |
| `price` | **the only tradeable number in this object** — where an order would be placed |
| `trail_pct` | `trailing` only: percent drop from the running high (`8.0` = −8%) |
| `reference_price` | the indicator level the condition watches. **Never place an order at this value.** |
| `reference_label` | what `reference_price` is (`10EMA`, `200SMA`, `range low`, …) |
| `condition` | human-readable text, including technical criteria |

**`exit_target`** — `{kind, remaining_weight_pct}` or null. What a *reduction*
plan converges to: the sell-side counterpart of `total_weight_pct`. `kind` is
`weight` (keep `remaining_weight_pct` % of NAV), `cost_recovery` (sell enough to
take the original capital back out, hold the rest), or `full` (exit entirely).
`Sell` ⇒ `full`; `weight` / `cost_recovery` belong to `Underweight`.

> ⚠️ **`total_weight_pct` is buy-side only** as of 2026-08. It used to double as
> "the remaining exposure to converge down to" on an Underweight; it is now null
> on reductions. A consumer that still reads it for the reduction target gets
> **no target**, which typically degrades to "produce no orders" with a
> plausible-looking reason rather than an error. Read `exit_target` instead.

**`kill_switch`** — `{price, condition}` or null. A full-exit condition watched
independently of the tranche schedule; it is not part of the `pct` partition.
`price` may be null, because the condition can be an event rather than a level
(e.g. a delayed disclosure).

**`revision`** — `{kind, note}` or null: why the decision departs from the plan
the position was opened on (see the Founding Thesis in §4).

Every numeric field above is optional and may be null; a model that cannot
justify a number omits it. Numbers are **all-or-nothing**: only placeholders
(`N/A`, `none`, `-`, `TBD`, empty) become null; any other value that is not a
plain number (`12,050원`, `3%`, `150-160`, `1,5`) fails the whole structured
decision, so there is no plan line rather than a plan with a silently nulled or
reinterpreted number (`PortfolioDecision`'s `_coerce_plan_float`). Treat each one
as something that could become an order — see `TRADINGAGENTS_POSITION_CONTEXT` in
§4 for the account snapshot that lets the Portfolio Manager size a reduction
against what is actually held.

### Two consumption modes for a host app (e.g. alpha-pulse)

- **(A) Shell out + read reports** — matches "run `main.py`, use the reports".
  `subprocess.run([sys.executable, "main.py", ticker], capture_output=True)`, then
  read the path from the `Report saved:` line of stdout (don't glob by timestamp —
  parse the printed path) and consume `complete_report.md` / the per-section files.
  Simplest, but locked to `main.py`'s baked config and pays subprocess + a fresh
  graph build per run.
- **(B) Import + drive directly** — tighter and configurable. Build your own
  `config`, call `final_state, signal = ta.propagate(ticker, date)`, consume the
  structured `final_state` dict (all `*_report` keys + `final_trade_decision`)
  and/or call `ta.save_reports(final_state, ticker)` for the file tree. Preferred
  when alpha-pulse needs per-run config, structured access, or to avoid a
  subprocess. See §1.

---

## 1c. Running `swing_main.py` and consuming its output

`swing_main.py` is the entry point of the **swing pipeline**: short-term (2–10 session)
swing decisions for KR and US equities, separate from the long-term pipeline of §1b. It
shares the package and the LLM block with `main.py` and nothing else: its own entry point,
output grammar, store, reports and caches (design spec:
`docs/superpowers/specs/2026-10-06-swing-pipeline-design.md`; code: `tradingagents/swing/`).

> **Status — provider switch (`code_version` `swing-0.5.7`).**
> Standard `entry TICKER [DATE]` runs the LLM ENTRY workflow of P2 on Claude through the Anthropic API direct: the
> deterministic quant layer and Pre-Gate, the Setup, Catalyst/Flow and Sentiment analysts, a
> one-round Long Advocate / No-Trade Skeptic debate, the Trader, the deterministic Risk Gate,
> the Risk Critic and the Portfolio Manager. With the default `TRADINGAGENTS_SWING_LIVE=off`
> every would-be ENTER is printed as `NO_TRADE` `[ENTRY_DISABLED, …]` with a non-executable
> `shadow` whose `pm_decision` is `"ENTER"`; a KR run with `LIVE=entry` (or `full`, the same in
> P3) prints the executable `ENTER`, and switching it on is an operator act after the P2 shadow
> gate (the sequence in `tests/swing_contract/README.md`, "P3 operator gate"); US is always
> shadow (`MARKET_SHADOW_ONLY`). `entry --quant-only` is the deterministic baseline (no model
> call) and `settle` scores the pending plans of the operational store. Every `manage` runs the
> deterministic MANAGE workflow (no model call) over the stored ENTER of its position. P4A adds
> the operator-only `backtest` command (alpha-pulse never runs it), refuses a KR signal-day bar
> outside the KRX daily band of its base price (`PRICE_UNVERIFIED`; the base is Naver's
> `basePrice` of that session on the verified path and the previous stock close otherwise; a
> band-only MANAGE night still runs the non-price forced rules) and treats every KR list-source
> status but `OK` as unverified. Details: "Quant-only shadow runs and settle (P1)", "LLM ENTRY
> shadow runs (P2)", "KR executable ENTRY and deterministic MANAGE (P3)", "Verification and
> report changes (P4A)" and "Backtest (operator only; P4A)" at the end of this section;
> everything else below is the frozen contract that later phases fill in. `swing-0.5.1`
> (2026-10-16) changes only what the models read: the Swing PM's brief also holds the trend,
> setup, event, flow, status and disclosure sections, and a setup's brief line says its
> invalidation applies after the fill (the first real-model run refused every ENTER as
> `PM_DATA_DOUBT`; spec §12.6).
> `swing-0.5.2` (P4B-1, spec §12.7) turns the Swing Portfolio Manager into the CIO: a Setup
> `no_setup`, a Trader `NO_TRADE` and a Risk Critic `reject` are advice, not stops, so every
> candidate the code gates passed reaches the CIO, which answers in a code-checked memo; each
> role reads the brief sections its instructions ask it to judge and the prompts state the
> executed rules, the invalidation exit included. No payload field, code, prefix or rc changed;
> what moves is the distribution of `decided_by` (below).
> `swing-0.5.3` (P4B-2, spec §12.8) checks every KR stock bar against Naver (the raw daily list,
> the KRX minute bars and the adjusted chart), corrects the wrong ones, accepts the genuine KRX
> mid-price highs and lows since 2025-03-04, and builds the indicator frame from Naver base-price
> factors as of the signal session; ENTRY, MANAGE, `settle` and `backtest` read the same
> corrected frames. No payload field, code, prefix or rc changed; what moves is how many KR nights
> end `PRICE_UNVERIFIED` and a few numbers (below, "Verification and report changes (P4B-2)").
> `swing-0.5.4` (P4B-3, spec §12.9) changes how the five structured judgement nodes (Setup,
> Catalyst, Trader, Risk Critic, CIO) answer and what a miss leaves behind: one schema call per
> reply, one code-corrected re-ask of an invalid answer or CIO memo, enum spellings folded, and a
> code-built cause in `SWING_STATS`, the store record and one stderr line. No payload field,
> code, prefix or rc changed (below, "Structured answers: one call, one re-ask (P4B-3)").
> `swing-0.5.5` (P4B-4, spec §12.10) changes the Trader's prompt, and with it the Trader line of
> the CIO's "What each role saw" facts: the Trader also reads the brief's data status and KR
> status sections and, on a historical run, that the run's structural gaps are no reason to lower
> confidence. On the 46 re-measured states 2 Trader recommendations changed. No payload field,
> code, prefix or rc changed.
> `swing-0.5.6` (P4B-5, spec §12.11) changes the brief's wording and the Setup, Advocate and CIO
> prompts that read it: the pre-signal volume is printed oldest to newest with a code-stated
> trend, and each setup's score terms are split into those every candidate earns, the stock's own
> and the night's market regime, with the margin inside the scanner limits. No payload field,
> code, prefix or rc changed; CIO decisions on re-run states can differ.
> `swing-0.5.7` moves swing's Claude calls to the Anthropic API direct, the block `main.py` runs
> (provider `anthropic`, the same models, efforts, adaptive thinking and `max_tokens` 32000). The
> process environment must hold `ANTHROPIC_API_KEY`; no GCP project, ADC or `[vertex]` extra is
> needed. No payload field, code, prefix or rc changed; `rules_hash` `0dca08ac3a8a` and the golden
> fixtures are unchanged.

### Invocation and environment (A1)

```
python <clone>/swing_main.py entry  TICKER [DATE] [--quant-only] [--historical] [--dev] [--trace N]
python <clone>/swing_main.py manage TICKER POSITION_ID [DATE] [--dev] [--trace N]
python <clone>/swing_main.py settle [DATE] [--trace N]
```

`DATE` is `YYYYMMDD` or `YYYY-MM-DD` (before or after the flags); it defaults to today in
Asia/Seoul and the JSON always carries it as ISO `YYYY-MM-DD`. A realtime run (no
`--historical`) takes today or yesterday (Asia/Seoul); `--historical` and `settle DATE` run
"as of `DATE` 21:30 KST" and are refused until that moment has passed.

`swing_main.py` snapshots the caller environment **before** `import tradingagents` loads
`.env`, then blanks every `TRADINGAGENTS_*` in the process environment and in
`.env`/`.env.enterprise` (no exceptions), so no long-term setting — valid or type-invalid —
reaches swing. Swing reads only these names, only from the snapshot; an empty value is the
same as an unset one:

| Variable | Meaning |
|---|---|
| `TRADINGAGENTS_SWING_BOOK` | the book JSON (below); required for a realtime `entry` (not with `--dev`) and for every `manage` |
| `TRADINGAGENTS_SWING_LIVE` | `off` (default, also when empty) / `entry` / `full`; anything else is rc 3 `LIVE_LEVEL_INVALID` |
| `TRADINGAGENTS_SWING_RESULTS_DIR` | optional; the swing root (otherwise `<TRADINGAGENTS_RESULTS_DIR>/swing`) |
| `TRADINGAGENTS_RESULTS_DIR` | base of the swing root; required outside `--dev` (rc 3 `SWING_ROOT_UNSET`) |
| `TRADINGAGENTS_CACHE_DIR` | the swing cache is `<this>/swing`; required outside `--dev` (rc 3 `CACHE_ROOT_UNSET`) |
| `TRADINGAGENTS_LLM_MAX_RETRIES` | integer ≥ 0 for every swing LLM, else rc 3 `CONFIG_INVALID` |
| `TRADINGAGENTS_SWING_TEST_MODE`, `TRADINGAGENTS_SWING_TEST_NOW` | tests only: `MODE=1` + an ISO time with offset fix the clock when the live level is `off`; with any other live level they are rc 3 `TEST_CLOCK_FORBIDDEN` |

Credentials come from the same infrastructure variables as `main.py`
(`ANTHROPIC_API_KEY`, `DART_API_KEY`). Run with `cwd` = the clone and
`TZ=Asia/Seoul`.

### stdout, stderr and the return code (A2)

stdout is written once, after the report and the store record are written:

```
SWING_DECISION: <ENTER|NO_TRADE|REVIEW>                 (manage: HOLD|TIGHTEN_STOP|TAKE_PARTIAL|EXIT|REVIEW)
SWING_PLAN_JSON: {...}                                  (manage: SWING_MANAGE_JSON: {...})
SWING_REPORT_SAVED: <swing_root>/reports/<SAFE_TICKER>_<YYYYmmdd_HHMMSS>_<entry|manage>/complete_report.md
```

- rc 0 for `entry`/`manage` means **exactly these three lines**; the JSON line is printed for
  REVIEW too (with reason codes and no executable fields).
- `settle` prints **exactly one line**: `SWING_SETTLE_JSON: {"schema_version":1,"pipeline":"swing","mode":"settle","as_of":...,"settled":n,"still_pending":m,"voided":v,"errors":k,"run_id":...,"code_version":...}`.
- Backtest (operator only): `python swing_main.py backtest TICKERS --start DATE --end DATE [--llm]` prints one `SWING_BACKTEST_JSON: {…}` line on rc 0; alpha-pulse never runs it; see spec §6.6.
- Line regexes:

  ```
  ^SWING_DECISION: (ENTER|NO_TRADE|REVIEW|HOLD|TIGHTEN_STOP|TAKE_PARTIAL|EXIT)$
  ^SWING_PLAN_JSON: \{.*\}$
  ^SWING_MANAGE_JSON: \{.*\}$
  ^SWING_SETTLE_JSON: \{.*\}$
  ^SWING_REPORT_SAVED: (?P<path>/.+/reports/(?P<t>[A-Za-z0-9._^=+-]+)_(?P<stamp>\d{8}_\d{6})_(?P<mode>entry|manage)/complete_report\.md)$
  ```

- The JSON part is one strict JSON object (no `NaN`/`Infinity`), ASCII only, in the canonical
  form below. The report path is absolute.
- No swing line can be read by the long-term grammar of §1b (no bare decision word, no
  `Report saved:` line, no `TRADE_PLAN_JSON:` line): a guard refuses to print otherwise.
- stderr is diagnostics only: `SWING_INPUT_ERROR: <CODE> <detail>` (rc 3), `SWING_STATS: {...}`
  (requests, misses, wall time, sources), `SWING_REPLAY: ...` (a replayed decision, from P1),
  `SWING_TIMEOUT` (rc 1), `[swing error] ...` (a caught exception, from P2; see "LLM ENTRY
  shadow runs (P2)"); any other stderr line is a diagnostic: ignore it.

| rc | Meaning |
|---|---|
| 0 | the contract lines were printed — every outcome, NO_TRADE, REVIEW and HOLD included |
| 1 | unexpected exception, timeout (`SWING_TIMEOUT`), output-guard refusal, report or store write failure; **stdout is empty** |
| 2 | usage error (`-h` also prints its help to stderr and exits 2); stdout is empty |
| 3 | refused before any model call, one `SWING_INPUT_ERROR: <CODE> <detail>` line on stderr; stdout is empty |

rc 3 codes:

| Code | When |
|---|---|
| `DATE_INVALID` | not `YYYYMMDD`/`YYYY-MM-DD`, before 1990-01-01, after today (Asia/Seoul), or a `--historical` / `settle DATE` run whose `DATE 21:30 KST` is later than the clock |
| `DATE_OUT_OF_REALTIME_RANGE` | a realtime run whose `DATE` is neither today nor yesterday (Asia/Seoul) |
| `TICKER_INVALID` | `safe_ticker_component` rejects the ticker |
| `ASSET_UNSUPPORTED` | the ticker is outside the market rule below |
| `BOOK_MISSING` | the book is unset or empty where it is required |
| `BOOK_INVALID` | the book fails its schema: balance fields, `NaN`, wrong types, duplicates, an unsafe ticker, a manage `current_stop` that is not an on-tick price of its market; a manage position whose `fill_date` is not after its entry plan's signal session, or is after the date of that plan's `stale_after` |
| `BOOK_STALE` | a realtime run whose book `as_of` is more than 30 minutes away from the clock (either side) |
| `POSITION_NOT_FOUND` | `manage`: no position with that `POSITION_ID` and ticker in the book |
| `ENTRY_PLAN_NOT_FOUND` | `manage`: the operational store has no entry plan `entry_plan_id` for this ticker |
| `ENTRY_PLAN_NOT_EXECUTABLE` | `manage`: that entry plan is not a standard-variant ENTER, or it does not validate |
| `CONFIG_INVALID` | invalid swing config or rules bound, `TRADINGAGENTS_LLM_MAX_RETRIES` not an integer ≥ 0, a malformed test clock |
| `LIVE_LEVEL_INVALID` | `TRADINGAGENTS_SWING_LIVE` is not `off`, `entry`, `full` or empty |
| `SWING_ROOT_UNSET` | no swing root outside `--dev` |
| `CACHE_ROOT_UNSET` | no `TRADINGAGENTS_CACHE_DIR` outside `--dev` |
| `PATH_COLLISION` | the swing root or cache overlaps a long-term path (the results dir itself or a parent of it, `<results>/reports`, `<cache>/checkpoints`, the cache dir itself) |
| `TEST_CLOCK_FORBIDDEN` | test-clock variables set with a live level other than `off` |
| `IMPORT_FAILED` | the package failed to import (`swing_main.py` prints this code itself) |
| `PLATFORM_UNSUPPORTED` | not POSIX, or no `signal.SIGALRM` (checked before anything else) |

**Market rule** (`contract.market_of`; the case of the ticker is never changed):

| Ticker | Market |
|---|---|
| `^[0-9]{6}\.(KS\|KQ)$` | KR (KRW) |
| `^[A-Z]{1,5}([.-][A-Z])?$` (no suffix, or a one-letter class such as `BRK.B` / `BRK-B`) | US (USD) |
| anything else (a bare 6-digit code, `.T`, `.PA`, an alphanumeric KR code, lower case) | rc 3 `ASSET_UNSUPPORTED` |

**Consumer rule.** Act only when all hold: rc == 0; the JSON line of the expected prefix is
present; `pipeline == "swing"` and `schema_version == 1`; `mode`, `ticker` and `trade_date`
(and `position_id` for manage) match the request, `trade_date` compared after normalizing both
sides to ISO. `code_version` is informational, never a condition.

### The JSON payloads

Golden payloads (generated by code and frozen): `tests/swing_contract/fixtures/*.json`.
Prices are market-typed: KRW prices are JSON integers, USD prices are numbers with at most two
decimals. Dates are ISO dates, times are ISO times with an offset.

**`SwingEntryPlan`** (`SWING_PLAN_JSON`): `schema_version` (1), `pipeline` ("swing"), `mode`
("entry"), `plan_id` (`sw1-` + 16 hex), `run_id` (32 hex), `code_version`, `ticker`, `market`,
`currency`, `trade_date`, `signal_date`, `generated_at`, `stale_after` (`signal_date` + 4 days,
23:59:59 exchange time), `action` (ENTER / NO_TRADE / REVIEW), `decided_by`, `degraded`,
`reason_codes[]`, `warnings[]`, `setup`, `setup_score`, `bracket_id`, `rr_net`, `entry`
(`kind` BUY_STOP_LIMIT/LIMIT, `trigger_price`, `limit_price`, `cancel_if_open_above`,
`cancel_if_open_at_or_below`, `valid_sessions` 1, `arm_rule` AFTER_OFFICIAL_OPEN), `stop`
(`price`, `basis`, `atr_multiple`, `execution` MARKET_ON_TOUCH_REGULAR), `target` (`price`,
`basis`), `exit_rules` (`time_stop_sessions`, `time_exit_execution`, `exit_before`,
`exit_before_reason`, `invalidation_close_below`, `min_hold_sessions` 2), `sizing` (`tier`,
`risk_bps_of_sleeve`, `max_position_bps_of_sleeve`, `max_adv_participation_bps`,
`risk_per_share`, `cost_bps_roundtrip`), `market_ref` (`last_close`, `atr14`, `adv20_shares`,
`adv20_value`, `tick_size`, `day1_upper`, `day1_lower`, `after_market_price`, `price_basis`
NOMINAL), `long_term_holding`, `rules_version`, `rules_hash`, `sources` (exactly the keys
`bars`, `index_bars`, `kr_quote`, `kr_flow`, `kr_notices`, `dart`, `news`, `earnings`), `shadow`.
Only an ENTER carries `entry`/`stop`/`target`/`exit_rules`/`sizing`; a NO_TRADE may carry a
non-executable `shadow` bracket (and copies its `bracket_id`/`setup`/`rr_net` to the top level
for information).

**`SwingManagePlan`** (`SWING_MANAGE_JSON`): the same envelope (`schema_version` … `stale_after`,
`degraded`, `reason_codes`, `warnings`, `rules_version`, `rules_hash`, `sources`) with
`mode` "manage", `stale_after` = the next session's official open (KR 09:00 KST, US 09:30 ET),
plus `position_id`, `entry_plan_id`, `position_snapshot_sha` (64 hex), `action` (HOLD /
TIGHTEN_STOP / TAKE_PARTIAL / EXIT / REVIEW), `decided_by`, `forced_by`, `execution`
(NEXT_OPEN or null), `sell_pct_of_remaining` (50, 100 or null), `previous_stop_price`,
`new_stop_price`, `exit_before`, `shadow_action`.

**`SwingSettleSummary`** (`SWING_SETTLE_JSON`): `schema_version`, `pipeline`, `mode`
("settle"), `as_of`, `settled`, `still_pending`, `voided`, `errors`, `run_id`, `code_version`.

**`canonical_json`** — the one serialization every hash uses (`plan_id` =
`"sw1-" + sha256(canonical_json(payload without plan_id, run_id, generated_at,
code_version))[:16]`, `rules_hash`, `position_snapshot_sha`):

```python
def canonical_json(o) -> str:
    return json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
```

### The book: `TRADINGAGENTS_SWING_BOOK`

One JSON object, strict (`extra` keys are refused), built by the caller right before every call:

| Object | Fields |
|---|---|
| top level | `schema_version` (1), `as_of` (ISO time with offset), `sleeve`, `capabilities`, `long_term_tickers` (list of tickers), `positions` (list), `working_entries` (list) |
| `sleeve` | `max_positions` (1..20), `open_risk_bps` (0..10000), `max_heat_bps` (1..10000), `sub_ledger_enforced` (bool, declares A8) |
| `capabilities` | `entry_kinds` (non-empty, from `BUY_STOP_LIMIT`, `LIMIT`), `intraday_stop` (bool), `exit_at_close` (bool) |
| `positions[]` | `position_id`, `ticker`, `entry_plan_id`, `fill_date` (ISO `YYYY-MM-DD` string), `avg_fill_price` (> 0), `current_stop` (> 0), `remaining_pct_of_initial` (1..100), `partial_taken` (bool), `sessions_held` (1..30), `exit_before` (ISO `YYYY-MM-DD` string or null), `status` ("OPEN") |
| `working_entries[]` | `entry_plan_id`, `ticker`, `expires_at` (ISO time with offset) |

Example (the night of Thursday 2026-09-17, just before the KR batch):

```json
{"schema_version":1,"as_of":"2026-09-17T22:58:00+09:00",
 "sleeve":{"max_positions":5,"open_risk_bps":120,"max_heat_bps":300,"sub_ledger_enforced":true},
 "capabilities":{"entry_kinds":["BUY_STOP_LIMIT","LIMIT"],"intraday_stop":true,"exit_at_close":true},
 "long_term_tickers":["000660.KS"],
 "positions":[{"position_id":"swp-0001","ticker":"247540.KQ","entry_plan_id":"sw1-3f2a0c9d11e4b7a2",
   "fill_date":"2026-09-14","avg_fill_price":118800,"current_stop":112100,"remaining_pct_of_initial":100,
   "partial_taken":false,"sessions_held":4,"exit_before":null,"status":"OPEN"}],
 "working_entries":[]}
```

Its `swp-0001` position hashes to `position_snapshot_sha`
`1e45d64f10a582249a15f78a1cef18ddd32d934f0f1ea6856e1709d56f2a5d90` (the frozen pair in
`tests/swing_contract/fixtures/book_example.json` and `book_position_sha.json`).

- **No balance information**: cash, NAV, quantities and any other extra field are refused
  (rc 3 `BOOK_INVALID`).
- Every ticker must pass `safe_ticker_component`; tickers and position ids in `positions` must
  be unique.
- In a realtime run `as_of` must be within 30 minutes (`RULES.book_max_age_min`) of the clock,
  else rc 3 `BOOK_STALE`; it is checked once, when the run starts.
- A realtime `entry` requires a valid book (only `--dev` may omit it, and its result is a
  shadow); a historical run may omit it.
- The execution capabilities (`sub_ledger_enforced`, `capabilities`) block only executable
  runs; a shadow run may declare them false and gets the warning `CAPABILITY_NOT_DECLARED`.
- `manage`: the position `POSITION_ID` must be in `positions` with the same ticker, and its
  `current_stop` must be an on-tick price of its market (KRW whole and on the KRX grid, USD
  with at most two decimals). The operational store must hold the position's `entry_plan_id`
  as a standard-variant ENTER of the same ticker that validates (else rc 3
  `ENTRY_PLAN_NOT_FOUND` / `ENTRY_PLAN_NOT_EXECUTABLE`); a degraded ENTER grounds it too. Its
  `fill_date` must be after that plan's `signal_date` and on or before the date of its
  `stale_after` (else rc 3 `BOOK_INVALID`).
- `position_snapshot_sha` is the sha256 of `canonical_json` of that position **exactly as
  `json.loads` returned it** (before any validation), so `118800` hashes as `118800`, not
  `118800.0`.

### alpha-pulse requirements (A1–A18)

### A1. Invocation

- Call ENTRY once per ticker as `python <clone>/swing_main.py entry TICKER YYYYMMDD` and MANAGE
  once per position as `manage TICKER POSITION_ID YYYYMMDD`. DATE may also be `YYYY-MM-DD`;
  omitted, it is today in KST.
- Run `settle` once before each batch.
- v1 runs **sequentially** (concurrency 1).
- **Build `TRADINGAGENTS_SWING_BOOK` afresh right before every call.** Do not reuse one book for
  a whole batch: one ENTRY can take up to 20 minutes and runs are sequential, so a book built at
  the start of the batch exceeds `RULES.book_max_age_min` (30 minutes) for the later tickers and
  becomes BOOK_STALE.
- Start the KR swing batch **after the long-term batch has finished**.
- The US batch runs at about 07:00 KST (P4). Until then US is shadow only: TA enforces this with
  `RULES.live_markets` (`MARKET_SHADOW_ONLY`), so no US ENTER is emitted at any LIVE level.
- `cwd` is the clone directory and `TZ=Asia/Seoul`.
- env: `TRADINGAGENTS_RESULTS_DIR`, `TRADINGAGENTS_CACHE_DIR`, `TRADINGAGENTS_SWING_BOOK`,
  `TRADINGAGENTS_SWING_LIVE`, `ANTHROPIC_API_KEY`. A key of its own for the swing process
  separates its usage from the long-term runs'. Never set the test-only `TRADINGAGENTS_SWING_TEST_*` in production (with
  LIVE ≠ off they are rc 3 `TEST_CLOCK_FORBIDDEN`).

### A2. Parsing

- Require rc 0 and 3 lines for entry/manage, 1 line for settle. Read the JSON of the matching
  prefix as strict JSON.
- Apply the consumer rule above (normalize `trade_date` to ISO before comparing).
- Ignore unknown optional fields. `code_version` is informational.
- Treat unknown reason and warning codes as information and send an alert. **Never read one as
  permission to act.**
- Never execute `shadow` or `shadow_action`. The top-level `bracket_id`, `setup` and `rr_net` of a
  NO_TRADE that carries `shadow` are informational too.

### A3. Execution conditions

- ENTRY: `action == ENTER` with every sub-object present, before `stale_after`, and **received
  before the first session's open**. Discard anything received after the open. A
  `degraded=true` ENTER has the same execution conditions (degraded is an A14 alert reason).
  Such an ENTER also claims the TA store key, so a re-run replays the same `plan_id` (A11).
- MANAGE: an executable action, received before `stale_after` (the next session's official open),
  and `position_snapshot_sha` and `previous_stop_price` must match your own ledger
  (compare-and-set). On a mismatch or a late receipt, discard it and send an alert.
- Recomputing `position_snapshot_sha`: `json.loads` the book string you sent, take that position
  dict, apply the function below and take the sha256 (64 hex characters) of the result. It must
  match TA's `contract.canonical_json` character for character.

  ```python
  def canonical_json(o) -> str:
      return json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
  ```

### A4. Re-validation

- Check tick alignment with your own tick table, on the price fields of the plan only:
  `entry.trigger_price`, `entry.limit_price`, `entry.cancel_if_open_above`,
  `entry.cancel_if_open_at_or_below`, `stop.price`, `target.price`,
  `exit_rules.invalidation_close_below`, `market_ref.last_close`, `market_ref.day1_upper`,
  `market_ref.day1_lower`. `risk_per_share` is an amount, not a price: it is not tick-checked.
- Check the price order.
- Recompute `risk_per_share` with TA's formula and reject the plan unless it matches **exactly**:
  `c_ceil = ceil_to_unit(limit × cost_bps_roundtrip/1e4, 1 KRW or 0.01 USD)`,
  `risk_per_share = limit − stop + c_ceil` (Decimal arithmetic). Examples: KR 73,000 / 70,800 /
  30 bps → 219, 2,419. US 123.45 / 119.80 / 10 bps → 0.13, 3.78.
- Check the bounds of the bps fields.
- Apply your own hard caps (maximum amount per ticker, daily new risk, …) whatever TA's values.

### A5. Quantity is computed by alpha-pulse only

- `q = min(q_risk, q_pos, q_adv, q_cash)`
  - `q_risk = floor(E_sleeve × risk_bps/1e4 / risk_per_share)`
  - `q_pos = floor(E_sleeve × max_position_bps/1e4 / limit_price)`
  - `q_adv = floor(adv20_shares × adv_bps/1e4)`
  - `q_cash = floor(swing_cash / (limit_price × (1 + fee)))`
- Skip the entry when `q` is below 1.
- Fix one definition of the sleeve equity.

### A6. Entry execution

(`arm_rule = AFTER_OFFICIAL_OPEN`, the same model as the evaluator)

- Decide after the official open price is set.
- BUY_STOP_LIMIT:
  - Do not arm when open > limit or open ≤ stop.
  - When open ≥ trigger, place a limit buy at the limit price at once.
  - Otherwise watch **regular-session trades** (KR 09:00–15:20 continuous trading) and place a
    limit buy at the limit price when a trade at or above the trigger prints. Ignore NXT,
    pre-market and after-hours prints.
- LIMIT: do not arm when open ≤ stop; otherwise place a limit buy at the limit price.
- Cancel the unfilled remainder at the first session's regular close. Partial fills are allowed.

### A7. After the fill

- Stop: when a regular-session trade prints at or below the stop, sell at market or with a limit
  inside the lower price limit (market-on-touch).
- Target: keep a limit sell working. Clip it to that day's price range every session; when it is
  outside the range, place it once it comes inside.
- Stop and target are OCO.
- Time stop: on the N-th session (the fill session is 1) sell the remainder in the closing
  auction (KR 15:20–15:30, US MOC). When `exit_at_close` is false, sell at the next open.
- `exit_before`: be fully out before that date's open, using the previous session's closing
  auction.
- Whichever of stop, target, time stop and `exit_before` comes **first** wins.
- Auction times on special days (the college entrance exam day, the delayed opening at the start
  of the year) come from alpha-pulse's calendar.

### A8. Sleeve and ledger separation

A blocking requirement: TA never emits an executable ENTER without `sub_ledger_enforced=true`; in
shadow runs it only warns.

- (a) Keep a separate ledger per sleeve for quantity and cost. Tag orders and positions with
  `sleeve=swing`, `entry_plan_id` and `position_id`.
- (b) **Build the long-term `TRADINGAGENTS_POSITION_CONTEXT` from the long-term sleeve ledger
  only.** Take the swing lots out of `held_qty` and `avg_price`, and the swing budget out of
  `cash`. That account information goes into the long-term PM prompt (`context.py:241-256`).
  - Record as an operating decision that carving out the sleeve (decision 5) itself changes the
    NAV of the long-term input.
- (c) Compute a swing sell quantity from the swing ledger quantity of that `position_id` and never
  exceed it. Never compute it from the broker balance.
- (d) Reject a swing sell after which the broker balance would fall below the long-term ledger
  quantity.
- (e) Never hold opposite-direction orders across sleeves on the same ticker at the same time
  (self-trade prevention). Skip that session's swing ENTER for a ticker whose long-term result
  that night is Sell or Underweight.

### A9. Slots and heat

- alpha-pulse has the final say. An ENTER emitted earlier the same night is not a working entry
  yet and may be missing from the next run's book; TA's SLEEVE_FULL and HEAT_FULL see only what is
  in the book.
- Rank several ENTERs deterministically by `setup_score`, then `rr_net`, then `generated_at`.

### A10. MANAGE execution

| Action | Execution |
|---|---|
| TIGHTEN_STOP | raise the stop before the next open; only ever raise it |
| TAKE_PARTIAL | sell 50% of the remainder at the next open; the rest keeps its stop and target |
| EXIT | sell everything at the given `execution` (NEXT_OPEN) |
| `exit_before` | apply it only when it is earlier |
| HOLD | no other change |
| REVIEW | no change; send an alert |

### A11. Idempotency

- For each key `(ticker, signal_date, entry)` or `(position_id, signal_date, manage)` the **first
  locking decision received** locks the key. The locking decisions follow the TA store's claim
  rule:
  - ENTRY: the first ENTER received, or the first NO_TRADE that carries `shadow` (both whatever
    their `degraded` value), or the first non-degraded NO_TRADE.
  - MANAGE: the first executable action received (TIGHTEN_STOP, TAKE_PARTIAL, EXIT; whatever
    `degraded`), or the first non-degraded HOLD.
  - REVIEW, a degraded NO_TRADE without `shadow` and a degraded HOLD do not lock; a later decision
    may lock the key.
  - Take `degraded` from the JSON field as it is (one TA rule computes it).
- When the same `plan_id` arrives again, do nothing.
- When a different `plan_id` arrives for a key that is already locked, reject it and send an
  alert.
- A result whose `reason_codes` contains `ALREADY_DECIDED` is informational: do not compare it
  with the key lock; ignore it.
- Lock only with results of standard runs called without flags. Results of `--quant-only`,
  `--dev` and `--historical` calls are for the record and never lock. **alpha-pulse tells them
  apart by the flags it passed itself, not by `reason_codes`**: a result that ended in the
  Pre-Gate or the Early Exit carries no `QUANT_ONLY`, `DEV_MODE` or `HISTORICAL` code (those
  codes are added at validator step 7 only). Reason codes are information only. The TA store also
  keeps those results in a key space separate from the operational one (variant `standard`), so
  a quant-only baseline and a standard run on the same night never block each other.
- The shadow results of a standard run (`ENTRY_DISABLED`, `MARKET_SHADOW_ONLY`, `TOO_LATE`) lock
  the key like an ENTER, whatever their `degraded` value. The TA store claims the key with the
  same results, so a re-run replays the same `plan_id`. They are never executed, so execution is
  unaffected.
- Never key on `run_id`.

### A12. Halts and designations

- For a short-term-overheated or halted ticker, the stop can fill only in a single-price auction.
- Keep TA's MANAGE forced-EXIT order working until trading resumes.

### A13. alpha-pulse owns the calendar

- alpha-pulse interprets these with its own broker calendar: the first session, session counts,
  the session before `exit_before`.
- If, by its own calendar, the sessions from the first session (inclusive) to `exit_before`
  (exclusive) are fewer than `min_hold_sessions`, do not arm.
- Discard the plan when the first session's date is later than `stale_after`.

### A14. Monitoring

Send an alert for:

- REVIEW, `degraded=true`, rc ≠ 0
- `SWING_SETTLE_JSON.errors > 0`
- abnormal source health (for example, half or more of that night's KR tickers `*_UNVERIFIED`)
- `CALENDAR_TABLE_*` warnings
- a long-term run that lost its `TRADE_PLAN_JSON` during the swing run window

### A15. Enablement

- Besides TA's `TRADINGAGENTS_SWING_LIVE`, keep an enable flag in alpha-pulse itself.

### A16. Fill information

- The MANAGE book's `positions` carry the fill facts (`fill_date`, `avg_fill_price`,
  `current_stop`, `remaining_pct_of_initial`, `partial_taken`, `sessions_held`, `exit_before`).

### A17. Deploy pull guard

- alpha-pulse's TA source-update job must not swap the checkout while TA runs: widen its
  running-process check from `main.py` to `main.py` or `swing_main.py`. Today `git checkout -f`
  can swap the source in the middle of a swing run.
- At the same time, the guard should also see the one-off job containers that run TA, not only
  the long-running web container (a known risk).

### A18. Risk defaults

User decision 15. TA's RULES values and alpha-pulse's settings must agree.

| Item | Value | Owner |
|---|---|---|
| Sleeve size | start at 5% of NAV | alpha-pulse |
| Risk per trade | 0.5% of the sleeve (reduced 0.25%) = `risk_bps` 50/25 | TA RULES |
| Per-ticker cap | 20% of the sleeve (with the p99 gap cap) = `max_position_bps` 2000 | TA RULES |
| Concurrent positions | 5 = book `sleeve.max_positions` | alpha-pulse |
| Total open risk (heat) | 3% of the sleeve = book `sleeve.max_heat_bps` 300 | alpha-pulse |
| ADV participation | 1% = `max_adv_participation_bps` 100 | TA RULES |
| Liquidity floor | ADV20 KRW 3 billion / $20M | TA RULES |

---

### Quant-only shadow runs and settle (P1, `code_version` `swing-0.2.0`)

Two invocations do real work since P1. Since P2, standard `entry` runs the LLM workflow
("LLM ENTRY shadow runs (P2)"); `manage` runs the deterministic workflow since P3 ("KR
executable ENTRY and deterministic MANAGE (P3)").

**`python swing_main.py entry TICKER [DATE] --quant-only`** — the deterministic baseline (no
LLM). The decision line is always `SWING_DECISION: NO_TRADE`:

- a Pre-Gate result: `decided_by: "PRE_GATE"`, Pre-Gate reason codes, `shadow: null`; or
- the quant pick as a **non-executable** `shadow` bracket: `decided_by: "QUANT_ONLY"`,
  `shadow.pm_decision: null`, `degraded: false`, `warnings` without evidence-miss codes, and
  `reason_codes` = the execution-gate codes in this fixed order: `QUANT_ONLY`, `ENTRY_DISABLED`,
  `MARKET_SHADOW_ONLY`, `HISTORICAL`, `DEV_MODE`, `TOO_LATE` (a KR night run with `LIVE=off`:
  `["QUANT_ONLY", "ENTRY_DISABLED"]`; a US night run adds `MARKET_SHADOW_ONLY` and, past the
  first session's open minus 15 minutes, `TOO_LATE`). The top-level `bracket_id`, `setup`,
  `setup_score` and `rr_net` copy the shadow and are informational; `entry`, `stop`, `target`,
  `exit_rules` and `sizing` are null. **Never execute a shadow** (A2).

A11 for quant-only runs: the result never locks the key `(ticker, signal_date, entry)`.
Exclude it by the flag you passed (`--quant-only`, likewise `--dev` and `--historical`), never by
reason codes — a Pre-Gate `NO_TRADE` of a quant-only run carries no `QUANT_ONLY` code. TA keeps
quant-only plans in their own key space (store variant `quant_only`), so a quant-only baseline
and a standard run on the same night never replay each other.

Replay: the same quant-only request again prints the stored three lines byte for byte (same
`plan_id`, `run_id` and report path; stderr carries `SWING_REPLAY: …`). The same signal session
requested under another `trade_date` (e.g. after midnight KST) answers `NO_TRADE`
`[ALREADY_DECIDED]` (`decided_by: "RUNNER"`, `degraded: false`) — informational, ignore it for
locking (A11).

**`python swing_main.py settle [DATE]`** — run once before each batch (A1). It scores every
pending plan of the operational store `<swing_root>/store/swing_store.jsonl` that carries an
evaluation bracket (shadow plans, quant-only included) with a deterministic daily-bar walk and
appends one outcome per plan; a plan is settled once. `--dev` and `--historical` runs are
written to `<swing_root>/store/nonrealtime.jsonl` and are **never settled**. With DATE the
cut-off is DATE 21:30 KST and the run is refused with rc 3 `DATE_INVALID` before that time;
without DATE it is the current time. Output is exactly one line:

```text
SWING_SETTLE_JSON: {"as_of":"2026-09-25T21:30:00+09:00","code_version":"swing-0.2.0","errors":0,"mode":"settle","pipeline":"swing","run_id":"<32 hex>","schema_version":1,"settled":1,"still_pending":0,"voided":0}
```

- `settled` — new outcomes written by this run;
- `still_pending` — plans whose holding window has not fully traded (or whose last-bar
  `exit_before` decision needs the next session);
- `voided` — plans that are never scored: the stored signal bar moved by more than one tick on
  refetch (corporate action), **or** the plan expired — it was still pending, or still could not
  be scored, `SETTLE_EXPIRY_GRACE_WEEKDAYS` (10) weekdays after its holding window ended (its
  stored outcome's `detail` starts with `expired: `);
- `errors` — plans not scored this run (bars unavailable, bad record); they stay pending and are
  retried by the next settle until they expire into `voided` — never on a run that cannot fetch
  the market's benchmark, whose plans all stay `errors`. A14: alert when `errors > 0`.

### LLM ENTRY shadow runs (P2, `code_version` `swing-0.3.0`)

**`python swing_main.py entry TICKER [DATE]`** (no flag) runs the LLM ENTRY workflow. The
quant layer and the Pre-Gate are P1's; past the Pre-Gate the models read the code-built quant
brief and its bracket menu (B1–B6): the Setup Analyst grades the setups, the Catalyst/Flow and
Sentiment analysts read events, flows and retail mood, a Long Advocate and a No-Trade Skeptic
argue one round, the Trader recommends PROPOSE or NO_TRADE and names one bracket id from the
menu in both cases, the deterministic Risk Gate checks that bracket, the Risk Critic advises on
its execution risk, and the Portfolio Manager, the CIO, decides every candidate the code gates
passed: it approves or rejects that one bracket in a memo and sets the tier. Setup, Trader and
Critic advice never ends a run; only the Pre-Gate, the Risk Gate, a gating miss or the request
cap does. The models never write a number: the Plan Validator
copies every price and size from code. All roles run on Claude through the Anthropic API direct
with `ANTHROPIC_API_KEY` (Sonnet 5.6 at effort `high`, the Portfolio Manager on Opus 5.6 at
`xhigh`). A run makes at most 16 model requests (the longest path needs 15) within the 1200 s
run alarm. More candidates reach the CIO than before `swing-0.5.2` (a Trader `NO_TRADE` or a
Critic `reject` no longer ends the run), so a night makes more model requests and takes
longer; the cap of 16 is unchanged.

`decided_by` names the stage that ended the run.
On the LLM path every `NO_TRADE` a model decides is `decided_by` `PM`:

| `decided_by` | Outcomes |
|---|---|
| `PRE_GATE` | `NO_TRADE` with the Pre-Gate codes (no model was called) |
| `SETUP_ANALYST` | `REVIEW` `[SETUP_ANALYST_MISS]` only |
| `TRADER` | `REVIEW` `[TRADER_MISS]` only |
| `RISK_GATE` | `NO_TRADE` with the `RG_*` codes of the bracket the Trader named |
| `RISK_CRITIC` | `REVIEW` `[CRITIC_MISS]` only |
| `PM` | the executable `ENTER` (`reason_codes` `[]`); `NO_TRADE` `[PM_<REASON>]`; `REVIEW` `[PM_MISS]` |
| `VALIDATOR` | the shadow of an approved ENTER (below); `NO_TRADE` `[VALIDATION_FAILED, …]` |
| `RUNNER` | `REVIEW` `[LLM_BUDGET_EXCEEDED]` (the request cap was reached before a gating stage answered); `NO_TRADE` `[ALREADY_DECIDED]` (A11) |

The `SETUP_ANALYST`, `TRADER` and `RISK_CRITIC` rows are `REVIEW`-only since `swing-0.5.2`; their
former `NO_TRADE` codes (`SETUP_NONE`, `TRADER_<REASON>`, `TRADER_INCOMPLETE`, `CRITIC_REJECT`)
stay in the vocabulary because plans stored by earlier versions carry them, and the LLM path no
longer emits them. A consumer that keyed on `decided_by` `TRADER` or `RISK_CRITIC` for a
`NO_TRADE` now sees `PM` with a `PM_<REASON>` code; stdout grammar and payload fields are
unchanged.

- **REVIEW** — a gating stage (Setup, Trader, Risk Critic, Portfolio Manager) produced no valid
  answer: no tool call after one re-ask, a bracket id outside this run's menu (or no bracket id from
  the Trader) after the one structured re-ask, a reply cut at `max_tokens`, a provider error — or
  the request cap stopped it (`LLM_BUDGET_EXCEEDED`, which takes precedence over the stage's own
  miss code). The CIO's memo is checked in code: a memo that skips a required objection (an ENTER
  that does not answer the skeptic when the skeptic's debate side spoke, a Critic concern code or a
  refusal; a NO_TRADE that does not answer the advocate when that side spoke, a Trader PROPOSE or a
  Critic `acceptable`), a NO_TRADE without a reason, an ENTER whose tier and `reduced_for` disagree
  (reduced with none named, standard with one named), a blank memo text, or an objection `source` or
  `reduced_for` value outside its list is asked once more (see "Structured answers: one call, one
  re-ask" below) and, when that re-ask also fails or cannot be made, is a `SCHEMA_INVALID` miss, so
  `REVIEW` `[PM_MISS]`. A NO_TRADE's tier and `reduced_for` are moot and normalized, never a miss.
  REVIEW is `degraded: true`, has no executable field, claims no key (the next run recomputes) and
  is an A14 alert.
- **Evidence misses degrade, they do not stop the run.** An unreadable Catalyst/Flow or
  Sentiment answer or an empty debate side adds `CATALYST_ANALYST_MISS`,
  `SENTIMENT_ANALYST_MISS` or `DEBATE_INCOMPLETE` to `warnings` (`degraded: true`); a plan that
  still reaches a bracket also gets `TIER_REDUCED_EVIDENCE_MISS` and the reduced tier
  (`risk_bps_of_sleeve` 25). The other forced reductions are `TIER_REDUCED_CRITIC` (the critic
  said `reduce_risk` or `reject`), `TIER_REDUCED_SETUP_C` (Setup grade C or `no_setup`),
  `TIER_REDUCED_CATALYST`, `TIER_REDUCED_PM` and P1's `TIER_REDUCED_REGIME`,
  `TIER_REDUCED_LONG_TERM`, `TIER_REDUCED_EARNINGS_UNKNOWN` and
  `TIER_REDUCED_WARN_DESIGNATION`. A `--historical` run gets `SENTIMENT_NOT_PIT` instead of a
  sentiment call (its sources are not point-in-time), without degrading. A judgement node whose
  reply calls its answer tool more than once (two contradictory answers in one turn) is a miss
  (`SCHEMA_INVALID`), never its first answer: `REVIEW` for a gating stage, an evidence warning
  for the Catalyst/Flow node.
- **Shadow.** An approved ENTER is executable only when every execution gate is open:
  `TRADINGAGENTS_SWING_LIVE` is `entry` or `full`, the market is in `RULES.live_markets` (KR),
  no `--quant-only` / `--historical` / `--dev`, and the run is not `TOO_LATE`. Otherwise the
  decision line is `SWING_DECISION: NO_TRADE`, `decided_by` is `"VALIDATOR"`, `reason_codes`
  are the closed gates' codes in the fixed order, and the approved bracket is a non-executable
  `shadow` with `pm_decision: "ENTER"`. A KR night run with the default `LIVE=off` prints
  `["ENTRY_DISABLED"]`. **Never execute a shadow** (A2); switching `LIVE` on is the P3 operator
  gate ("KR executable ENTRY and deterministic MANAGE (P3)" below).
- **US runs and `TOO_LATE`.** A US run carries `TOO_LATE` next to `MARKET_SHADOW_ONLY`
  whenever `as_of` is past the first US session's open minus 15 minutes, by design and not as a
  bug. At 23:00 KST that holds only while New York is on daylight time (open 22:30 KST):
  `[ENTRY_DISABLED, MARKET_SHADOW_ONLY, TOO_LATE]` with `LIVE=off`, `[MARKET_SHADOW_ONLY,
  TOO_LATE]` with `LIVE=entry`. In winter (from the first Sunday of November to the second
  Sunday of March) the open is 23:30 KST and the cut-off 23:15 KST, so a 23:00 KST run prints
  `[ENTRY_DISABLED, MARKET_SHADOW_ONLY]` (`[MARKET_SHADOW_ONLY]` with `LIVE=entry`); a 07:00 KST
  run (A1's US batch time from P4) never carries `TOO_LATE`. Either way it is a shadow.
- **A11.** A standard shadow locks the key `(ticker, signal_date, entry)` like an ENTER,
  whatever its `degraded` value: the TA store claims the key with it, and a re-run replays the
  same three lines (same `plan_id`, `SWING_REPLAY` on stderr) without calling a model. A
  non-degraded NO_TRADE locks too; a REVIEW never does. A replay re-prints the stored plan
  exactly as it was first printed, an executable ENTER included, whatever the current
  `TRADINGAGENTS_SWING_LIVE` or the time of the re-run: setting `LIVE=off` stops new ENTERs,
  not the replay of a key already claimed, so dedupe by `plan_id` (A11) and discard a receipt
  after the open (A3).
- **Settle** scores standard plans as well: an ENTER and a shadow by their bracket, a
  non-degraded CIO NO_TRADE by the bracket the Trader named (a counterfactual). ENTER and
  shadow results feed the track record the Portfolio Manager reads; counterfactual results are
  recorded for analysis only and
  never enter it. No result changes an emitted plan.
- **Reports** gain the analysts', debate, trader, risk-gate, risk-critic and Portfolio Manager
  sections; the Portfolio Manager section renders the CIO memo item by item, and the plan
  record stores it as `pm_memo` and each role's advice as `recommendations` (internal, never on
  stdout). They are display files: every section is neutralized so model prose and fetched
  titles cannot form a long-term rating line or plan line as the long-term rating reader reads
  text (every `str.splitlines` boundary is a line break, NFKC spellings count: a line that
  would open with a rating label is quoted), and text UTF-8 cannot encode is written as U+FFFD.
  Parse stdout only.

`SWING_STATS` (stderr) carries, for a standard `entry` run or a `manage` run, an `llm` object:

- `requests` — chat-model requests this run made (`0` for `--quant-only` and for a replay; a
  run that lost the append race to a concurrent run for the same key replays the winner's
  lines with `replayed: true` but reports the requests, misses and tokens it spent itself);
- `misses` — one `{"role", "miss_code"[, "detail"]}` per role whose answer could not be used;
  `detail` (structured judgement nodes only, from `swing-0.5.4`) is the code-built cause, see
  "Structured answers: one call, one re-ask (P4B-3)";
- `reasks` — one `{"role", "detail"}` per node that answered after a re-ask; present only when
  non-empty (a run with no re-ask has no `reasks` key, like the store record's `llm`);
- `cap` — the per-run request cap (16 for `entry`, 6 for `manage`; a `manage` run makes no
  request: `requests` 0, `by_role` `{}`);
- `by_role` — requests per role key (`swing_setup_analyst` … `swing_portfolio_manager`);
- `input_tokens`, `output_tokens` — the provider's token counts, summed over the run.

The `misses[].miss_code` values — `LLM_ERROR`, `NO_TOOL_CALL`, `SCHEMA_INVALID`, `CUT_SHORT`,
`EMPTY_TEXT`, `HEADER_UNPARSED`, and `LLM_BUDGET_EXCEEDED` for a call the cap stopped — are
stderr diagnostics, not contract vocabulary: they may change without a `schema_version` bump,
the first six never appear in `reason_codes` or `warnings`, and a plan carries only its
`<ROLE>_MISS` reason code (or `LLM_BUDGET_EXCEEDED`) and the evidence-miss warnings. Alert on
the plan; never key an action on a `miss_code`.

A swing LLM node (an analyst, a debater, the Trader, the Risk Critic, the Portfolio Manager),
the Risk Gate, the Swing Plan Validator, the Swing Early Exit or the Swing Manage Validator
that catches an exception still fails closed as above (`LLM_ERROR` → that stage's miss, a Risk
Gate or validator error → `NO_TRADE` or `REVIEW` `[VALIDATION_FAILED]`; a `VALIDATION_FAILED`
decided without an exception writes no line) and names it in one stderr
line `[swing error] <role or node>: <code> <ExceptionType>`, e.g. `[swing error]
swing_portfolio_manager: LLM_ERROR RuntimeError` or `[swing error] Swing Risk Gate:
VALIDATION_FAILED ZeroDivisionError`, so a quota 429, a request-shape 400, a missing key and a
code bug can be told apart. From `--trace 1` the line adds `: <message>`, the exception
message with every control character and line boundary escaped and cut to 200 characters (a
provider message can carry a request URL or a project id, so it is not shown at trace 0). It
is a diagnostic, never a contract line: it cannot open with `SWING_`.

A structured node's model miss that has no exception (`NO_TOOL_CALL`, `SCHEMA_INVALID`, `CUT_SHORT`)
writes one code-built line at every trace level, `[swing error] <role>: <miss_code> <summary>`, e.g.
`[swing error] swing_risk_critic: SCHEMA_INVALID verdict:literal_error calls=1 stop=tool_use
reask=validation`; a miss with an exception keeps the line above, so a node writes at most one
`[swing error]` line per miss. The summary tokens are the `loc:type` errors, `calls=`, `stop=`,
`reask=<kind>` and `reask_skipped=`, each only when present (a memo the check refuses, on the first
or the re-asked reply, prints the exception line instead, its gaps only in the `--trace 1` message;
a re-asked memo whose second reply fails the schema prints this line with `reask=memo`); none
carries model text. A budget stop writes no line.

A run that loses the append race (another process claimed the same key between this run's
peek and its store write) prints the winner's three lines; the report directory it already
wrote is an orphan that no store record points to.

`CUT_SHORT` relies on Anthropic's `response_metadata["stop_reason"]` (`max_tokens`, `refusal`).
A role moved to a non-Claude provider (Gemini `finish_reason`, OpenAI `length`) would show a
truncated structured reply as `NO_TOOL_CALL`, and a truncated debater reply would be accepted
as text; swing's LLM block is Anthropic Claude only.

### KR executable ENTRY and deterministic MANAGE (P3, `code_version` `swing-0.4.0`)

P3 makes the KR ENTER executable behind `TRADINGAGENTS_SWING_LIVE` and replaces the P0
`manage` answer with a deterministic workflow. The ENTRY workflow is P2's; `LIVE` still
defaults to `off` and `RULES.live_markets` stays `("KR",)`, so a US run is a shadow at every
live level.

**Switching ENTRY on.** Setting `LIVE=entry` is an operator act after the P2 shadow gate, in the
order of `tests/swing_contract/README.md` ("P3 operator gate"). With it a KR ENTRY run that
passes every gate prints `SWING_DECISION: ENTER` with every sub-object (A3–A7 apply).

- **Set `LIVE=entry` before the night's batch.** A key already claimed that night by a
  `LIVE=off` shadow replays the shadow under `LIVE=entry` (A11); the next signal session is the
  first executable one.
- **The kill switch stops new ENTERs only.** After `LIVE=off` an ENTER already claimed that
  night replays byte for byte (same `plan_id`, `SWING_REPLAY` on stderr); to roll back, also
  cancel that night's claimed ENTERs by `plan_id` (A11 dedupe; A3 discards a receipt after the
  open).
- **`LIVE=full` equals `LIVE=entry` in P3** (the same `plan_id` for one input); no MANAGE rule
  reads the live level.
- **The book's declarations gate the run.** With `LIVE=entry`, `sub_ledger_enforced: false` is a
  Pre-Gate `NO_TRADE` `[SUB_LEDGER_REQUIRED]` and `capabilities.intraday_stop: false`
  `[EXECUTION_UNSUPPORTED]` (both together carry both), before any model call; such a
  non-degraded NO_TRADE claims the key (A11), so a mis-declared capability holds for that signal
  session: fix the book before the batch. The bracket menu holds only the declared
  `entry_kinds`: a `LIMIT`-only book on a breakout night ends `NO_TRADE` `[NO_VALID_BRACKET]`.
  `capabilities.exit_at_close: false` gives `exit_rules.time_exit_execution` `NEXT_OPEN`. An
  executable run needs the book (rc 3 `BOOK_MISSING`).
- **The Naver status must be the signal session's.** ENTRY's Pre-Gate adds
  `KR_STATUS_UNVERIFIED` (a blocking code: `NO_TRADE`, degraded, no model call, no claim) when
  the realtime Naver quote has no `localTradedAt`, or the Naver quote is older than the signal
  session (its `localTradedAt` KST date is before `signal_date`); a newer quote means the bars
  lag (`DATA_STALE`), and a `--historical` run does not read the quote date.
- **Long-term overlap.** A ticker in the book's `long_term_tickers` gets a reduced ENTER:
  `long_term_holding: true`, `warnings` `["TIER_REDUCED_LONG_TERM"]`, `sizing.tier` `reduced`,
  `risk_bps_of_sleeve` 25 (pinned as `KR_LONG_TERM_ENTER_PLAN_ID` in
  `tests/swing/_llm_states.py`). Skipping that ENTER when the night's long-term result is Sell or
  Underweight is alpha-pulse's (A8(e)).
- **`TOO_LATE` on KR.** A KR ENTRY run whose `as_of` is past the first session's open minus 15
  minutes is a shadow `NO_TRADE` `[TOO_LATE]` (`decided_by: "VALIDATOR"`).

**MANAGE.** `manage TICKER POSITION_ID [DATE]` runs `Swing Quant` (manage mode) →
`Swing Manage Pre-Check` → `Swing Manage Validator` and never calls a model: no client is built,
`SWING_STATS.llm` of a fresh run (also one that lost the append race) reports `requests` 0,
`misses` `[]` and `cap` 6 (a replay or an `ALREADY_DECIDED` answer reports
`{"requests": 0, "misses": []}`), and the run alarm is 600 s.

- **The entry plan.** Before the run fetches data or writes a report, a store line or a state
  log (an rc 3 here may leave the empty `<swing_cache>/yfinance` directory, as a date or book
  error does), TA looks the position's `entry_plan_id` up in the operational store
  `<swing_root>/store/swing_store.jsonl` (under
  `--dev` too): rc 3 `ENTRY_PLAN_NOT_FOUND` when it holds no entry plan of that id for this
  ticker, rc 3 `ENTRY_PLAN_NOT_EXECUTABLE` when that plan is not a standard-variant ENTER or
  does not validate (a `LIVE=off` shadow, a quant-only plan or an edited record cannot ground a
  manage run; a degraded ENTER can), rc 3 `BOOK_INVALID` when the position's `fill_date` is not
  after the plan's `signal_date` or is after the date of its `stale_after`. The book codes
  (`BOOK_MISSING`, `BOOK_INVALID`, `BOOK_STALE`, `POSITION_NOT_FOUND`) come first. The target,
  the invalidation close and the time stop are the stored ENTER's; the book gives the fill facts
  and the current stop (A16).
- **Verification first.** `DATA_UNAVAILABLE`, `DATA_STALE`, `BAR_NAN`, `PRICE_UNVERIFIED`,
  `QUANT_ERROR` and `SESSIONS_MISMATCH` (the book's `sessions_held` against the index sessions
  TA counts from the fill session) end the run `REVIEW` by `MANAGE_RULES`, degraded, with every
  failing code; no forced rule runs that night. Since P4A `PRICE_UNVERIFIED` also covers a KR
  signal-session close outside the KRX daily band of its base price (the band
  `ticks.krx_daily_limits` gives for Naver's `basePrice` of the signal session on the verified
  path, or for the previous stock bar's close on the fallback path, widened by one tick above
  and, below, by the wider of one tick and the tick size at the base; no previous bar on the
  fallback path: the check passes). A night whose **only** failure is that band check
  runs the non-price forced rules `ALERT_OR_HALT`, `LANDMINE`, `CORP_ACTION` and `TIME_STOP`
  with that night's inputs, never `STOP_BREACHED` or `INVALIDATION_CLOSE` (they read the close
  the check refused): the first true one gives `EXIT` by `MANAGE_RULES` with `forced_by` that
  rule, `reason_codes` every true non-price rule plus `PRICE_UNVERIFIED` in contract order
  (`PRICE_UNVERIFIED` first: `[PRICE_UNVERIFIED, TIME_STOP]`, `[PRICE_UNVERIFIED, ALERT_OR_HALT,
  TIME_STOP]`), `NEXT_OPEN`, 100, `degraded: true` (consumers must not assume
  `reason_codes == [forced_by]`); it claims the key and replays on a
  same-night re-run like any EXIT (`--dev` wraps it as `REVIEW` `[DEV_MODE]` with `forced_by`
  kept). With no true rule the night is `REVIEW` `[PRICE_UNVERIFIED]`, degraded. The band check
  together with any other data failure (`DATA_STALE`, a cross-check mismatch, …) is the REVIEW
  above with every failing code and no forced rule. `4_manage/precheck.md` names the refused
  price on such a night. A band-only night runs no `exit_before` update either: its `REVIEW`
  or `EXIT` carries the existing `exit_before`, as every unverified night does.
- **Forced rules**, in this order: `STOP_BREACHED` (the close, put on the tick grid, at or below
  the book's `current_stop`), `INVALIDATION_CLOSE` (the close below the ENTER's
  `invalidation_close_below`), `ALERT_OR_HALT`, `LANDMINE` (a LANDMINE-class DART filing in the
  last 30 days), `CORP_ACTION` (a corporate-action filing in the last 60 days), `TIME_STOP` (the
  ENTER's `time_stop_sessions` reached). The first true rule gives `EXIT`: `forced_by` and
  `reason_codes` name it, `execution` `NEXT_OPEN`, `sell_pct_of_remaining` 100; the others are
  listed in `4_manage/precheck.md`.
- **Otherwise `HOLD` `[NO_CHANGE]`.** `exit_before` starts from the earlier of the book's and
  the entry plan's and only moves earlier: a new blocking event (earnings) whose reaction date is
  inside the remaining holding window and earlier than that value moves `exit_before` to the
  reaction date; one whose reaction date is on or before the next weekday cannot be exited
  before, so `exit_before` stays and the HOLD carries the warning `EVENT_UNAVOIDABLE`. Only a
  computed HOLD carries an updated value, also inside the `--dev` wrapper (`REVIEW`
  `[DEV_MODE]` with `shadow_action` `HOLD`); an EXIT, every other REVIEW and `ALREADY_DECIDED`
  carry the previous one. The reason of a new date is written in `4_manage/precheck.md` only
  (no JSON field).
- **Warnings.** A manage plan carries only `KR_STATUS_UNVERIFIED`, `NOTICES_UNVERIFIED`,
  `DISCLOSURES_UNVERIFIED`, `EARNINGS_DATE_UNKNOWN`, `CALENDAR_TABLE_EXPIRING` and
  `CALENDAR_TABLE_EXPIRED` (on every outcome the Pre-Check decides: a data REVIEW, an EXIT, a
  HOLD and the `--dev` REVIEW that wraps an EXIT or a HOLD), and `EVENT_UNAVOIDABLE` (on a
  verified, unforced HOLD only, also inside the `--dev` wrapper). `ALREADY_DECIDED` carries no
  warning, and a `VALIDATION_FAILED` REVIEW carries the Pre-Check's warnings only when its
  first, full envelope builds; a missing `KR_STATUS_UNVERIFIED` on either proves nothing about
  the sources.
- **`--dev`.** The lookup reads the operational store (never written, never locked); a computed
  HOLD or EXIT becomes `REVIEW` `[DEV_MODE]` by `VALIDATOR` with `shadow_action` (the computed
  action) and `forced_by` kept, while a computed REVIEW is emitted as computed — a documented
  deviation from the spec's "always `REVIEW(DEV_MODE)`" (`shadow_action` cannot hold REVIEW).
  The result goes to `<swing_root>/store/nonrealtime.jsonl` and never claims.
- **Manage decides once per night.** A claimed manage result (an EXIT, a non-degraded HOLD)
  replays on a same-night re-run, even when a filing arrived after the claim; the next night's
  run decides on it. Another trade date for the same signal session (a call after midnight
  without `DATE`) answers `REVIEW` `[ALREADY_DECIDED]` (`decided_by: "RUNNER"`, not degraded,
  every source `NOT_USED`, the previous `exit_before`) and is informational (A11). The signal
  session is the stock's last confirmed bar, so a night whose stock bar is missing (a halted
  name, or Yahoo lagging the stock) after a night that claimed that bar answers the same `REVIEW`
  `[ALREADY_DECIDED]`, with a `signal_date` before the last session that closed before the call
  (alpha-pulse's calendar, A13): that answer is not informational — the stock bars did not
  advance and no rule ran, so alert and treat the night as having no TA backstop (A12, A14);
  alpha-pulse's own mechanical stop stays. A degraded HOLD claims
  nothing, also when it advanced `exit_before`: the next run recomputes, and alpha-pulse still
  applies an earlier `exit_before` received within `stale_after` (A10).
- **Sources.** `sources.news` is `NOT_USED` in manage: a manage run never fetches news, the US
  identity or the sentiment sources.
- **rc 1.** A forced EXIT that cannot be built (`ForcedExitError`) is rc 1 with empty stdout and
  nothing written, never a HOLD or a REVIEW; any other failure to build the plan is `REVIEW`
  `[VALIDATION_FAILED]` with a `[swing error] Swing Manage Validator: …` line, and when not even
  the fallback `VALIDATION_FAILED` REVIEW builds (`RuntimeError`) the run is rc 1 with empty
  stdout and nothing written.
- **US.** A US manage needs a US ENTER, and none exists before P4 (`MARKET_SHADOW_ONLY`), so a
  US `manage` is rc 3 until then.
- **Settle** never reflects manage actions: it scores the ENTER's bracket as before.
- **Reports.** Every file of a swing report (each section file and `complete_report.md`, entry
  and manage, and the minimal report of an `ALREADY_DECIDED` answer) ends with the fixed line
  `_Long-term decision tiers (Buy, Overweight, Hold, Underweight, Sell) do not apply to a swing
  report._` (`reporting.TIER_WORDS_LINE`). It names all five long-term tier words and carries no
  label, so the long-term rating reader's single-tier-word fallback never reads a rating from a
  swing report file (a manage EXIT's "sell 100% of the remaining position", a data REVIEW's
  "sell none", or model prose naming one tier word). The reports stay display files: parse
  stdout only.

**P3 notes on the alpha-pulse requirements** (A1–A18 above stay the spec's text; each note names
the item it qualifies):

- **A12 — verify before force.** A halted name whose bars are missing or whose last bar has zero
  volume is a manage `REVIEW` (`DATA_STALE`, `SESSIONS_MISMATCH`, `PRICE_UNVERIFIED`), not a
  forced EXIT; when an earlier night already claimed a result for the stock's last bar, a
  missing stock bar answers `REVIEW` `[ALREADY_DECIDED]` (not degraded) with that bar's
  `signal_date` instead ("Manage decides once per night" above), every night until the bars
  advance: alert on it as on the data REVIEW. A limit-down lock that traded is a
  `STOP_BREACHED` EXIT (since P4A a close at the lower limit is inside the band check's lower
  margin, at least the tick size at the base price, so a real lock stays a verified
  stop; the margin also holds the draft formula's lower limit, 2–4 finer ticks lower for bases
  2,010–2,845, 20,100–28,450 and 201,000–284,500, and the P4A operator gate still requires the
  published pairs of the P1 probe row 5 with a base in each of those ranges). A close outside
  the band is not verified: that
  night is `REVIEW` `[PRICE_UNVERIFIED]`, or, when a non-price forced rule holds, an `EXIT` with
  `forced_by` that rule, degraded, with `PRICE_UNVERIFIED` among its `reason_codes` (execute it
  as any forced EXIT; the degraded flag is an A14 alert). `ALERT_OR_HALT` comes from a KOSCOM
  halt notice, a designation (also on a partial notice list), or a Naver basic of the signal
  session that shows a recorded halt value — P3 has no recorded value yet
  (`gates.KR_BASIC_HALT_STOP_NAMES` / `KR_BASIC_HALT_TRADABLE_STATUSES` are empty), so in P3 the
  basic never forces. A basic without its status fields, older than the signal session, or with
  any other value (a rename, a case change, a new value) is a degraded HOLD with
  `KR_STATUS_UNVERIFIED` (alert), never a forced EXIT.
- **A14 — a REVIEW night has no TA backstop.** A manage `REVIEW` night (for example
  `PRICE_UNVERIFIED` on a Naver trend outage) runs no forced rule (a band-only `REVIEW`
  `[PRICE_UNVERIFIED]` found no non-price rule true and ran no price rule); alpha-pulse's
  mechanical stop remains, and the REVIEW is an alert. So is a `REVIEW` `[ALREADY_DECIDED]`
  whose `signal_date` is before the last closed session: the stock bars did not advance (a halt
  or a Yahoo lag) and no rule ran that night.
- **A7 — a passed `exit_before`.** A HOLD whose `exit_before` is on or before the next session
  means alpha-pulse missed its own exit: TA does not force it and adds no warning; alert and
  exit per A7.
- **A7/A13 — TA's next session is the next weekday.** TA has no KRX holiday table: after a
  weekday holiday TA may name a holiday, or the session after one, as the new `exit_before`.
  When the session before `exit_before` has already closed at receipt, treat it as
  `EVENT_UNAVOIDABLE` (keep the stop and the target, no opening sale) and alert.
- **A3 — a manage plan's `stale_after`** is the next weekday's official open; a manage EXIT
  received before `stale_after` executes at the next real session's open, even when
  `stale_after` falls on a KR holiday.
- **A3/A11 — retries.** Always retry a failed manage call with the same `DATE`: a
  same-trade-date re-run replays the stored plan (its `position_snapshot_sha` is the stored one,
  so A3's compare-and-set refuses it if the book changed since); a retry without `DATE` after
  midnight answers `ALREADY_DECIDED` and never repeats a claimed EXIT.
- **A16 — the fill links the plan.** A position's `entry_plan_id` must be the ENTER it filled:
  TA checks the ticker, the standard variant, the action, the plan's validity and
  `signal_date < fill_date <= date(stale_after)`; a mislinked older ENTER would drive that
  plan's levels and holding window.
- **Internal names.** In P3 the manage path map names the validator only (the P4 Catalyst and
  Reviewer nodes do not exist yet, narrower than the spec's table), and the internal
  `swing_manage_precheck` state also carries `forced_hits` and `warnings` (beyond the spec's key
  list).

### Verification and report changes (P4A, `code_version` `swing-0.5.0`)

P4A changes no field, code or line of the entry, manage and settle payloads (`schema_version` 1,
`rules_hash` `0dca08ac3a8a`); these rules decide some nights differently:

- **The KRX daily band (F1).** A KR signal-session bar is price-verified only inside the KRX
  daily band of its base price (`ticks.krx_daily_limits`, widened by one tick above and, below,
  by the wider of one tick and the tick size at the base). Since P4B-2 the base is Naver's
  `basePrice` of the signal session on the verified path and the previous stock bar's close on
  the fallback path (a first listed session has no previous bar there and passes). ENTRY checks
  the bar's open, high, low and close: one outside adds `PRICE_UNVERIFIED` at the Pre-Gate next to
  whatever else fires (for example `[PRICE_UNVERIFIED, LIMIT_LOCKED, NO_SETUP]`): a degraded
  `NO_TRADE` with no model call that claims nothing, so the next run recomputes. MANAGE checks
  the close; a band-only night still runs the non-price forced rules ("Verification first" and
  A12 above). The brief and `4_manage/precheck.md` name the refused prices. A D-bar price of 0
  is still a `QUANT_ERROR` (a price of 0 or less raises in `ticks.krx_daily_limits` or
  `kr_signals.tick_history_check`, and no forced rule runs that night); a NaN open, high or low
  gives `BAR_NAN` with `PRICE_UNVERIFIED`; a NaN close gives `BAR_NAN` only in ENTRY and
  `BAR_NAN` with `PRICE_UNVERIFIED` in MANAGE, as before P4A.
- **Any KR list-source status but `OK` is unverified (P3-06).** ENTRY's Pre-Gate refuses with
  `NOTICES_UNVERIFIED` / `DISCLOSURES_UNVERIFIED`, and MANAGE adds them as warnings (a degraded
  HOLD), whenever the KOSCOM notice or the DART source status is anything but `OK` —
  `OUT_OF_SCOPE`, `NOT_PIT`, `DISABLED` and `NOT_USED` as well as `UNAVAILABLE` and `PARTIAL` —
  except a source left `NOT_USED` by a build that already failed, whose `QUANT_ERROR` decides.
  A Naver basic that raises in MANAGE is a degraded HOLD with `KR_STATUS_UNVERIFIED`. The
  statuses a realtime KR run produces today decide as before.
- **Historical runs read deeper sources.** A non-realtime ENTRY (`entry --historical` and every
  backtest cell) pages the KOSCOM notices up to `rules.HISTORICAL_NOTICE_MAX_PAGES` (10) pages
  (realtime and MANAGE keep 3); a KR news fetch that used all its pages without reaching the
  window start is `sources.news` `PARTIAL` in a non-realtime build; a historical US ENTRY
  expects the last session of the confirmed index frame (the NYSE holiday table covers only
  2026–2027) and ends its date-granular news window on the ET date before `as_of`'s ET date,
  with the same width: `as_of` (d 21:30 KST = d 07:30/08:30 ET) comes before the US d session,
  the plan's entry session, whose articles the Catalyst analyst would otherwise read
  (`sources.news` stays `NOT_PIT`: yfinance serves today's latest articles). Realtime runs are
  unchanged.
- **Report labels.** Every swing report file also wraps a tier word written after a "rating"
  label anywhere in a line (mid-line, after a dash, in a quote, in fullwidth, and again in the
  reader's NFKC form when a combining mark after a wrapped word reveals another label) in
  backticks, so all three passes of the long-term rating reader (`agents/rating.py`: the first
  labelled line, the label anywhere, the single tier word) read `REVIEW` from every swing report
  file and from a backtest's `summary.md`; each still ends with `reporting.TIER_WORDS_LINE`. The
  reports stay display files: parse stdout only.

### Verification and report changes (P4B-2, `code_version` `swing-0.5.3`)

P4B-2 changes no field, code or line of the entry, manage and settle payloads (`schema_version`
1, `rules_hash` `0dca08ac3a8a`, 94 reason and 29 warning codes, the 19 golden payloads); these
rules decide some nights differently (spec §12.8, design
`docs/superpowers/specs/2026-10-20-kr-bar-verification-design.md`):

- **Every KR stock bar is checked against Naver; wrong ones are corrected.** Yahoo stays the
  primary source. The raw daily list (KRX rows with `basePrice`), the KRX minute bars (the
  signal session's regular-session bar) and the adjusted chart (corporate-action dates and
  factors) verify every row of the Yahoo frame: wrong closes, off-tick values, missing sessions
  and volumes are replaced, and each change is audited. After 2026-09-14 the list's high and
  low include KRX after-hours prints, so they are only bounds: a Yahoo high or low outside them
  is clipped to the bound and left unconfirmed (it blocks inside the 20-session window), a
  missing one is filled from them, and the close comes from the next session's `basePrice`.
- **Genuine KRX mid-price highs and lows pass.** Since 2025-03-04 a high or low halfway between
  two adjacent ticks is a real print; it passes when Naver confirms it (the exact value, or
  inside Naver's range when only a range is known). Opens and closes must still sit on the tick
  grid. `PRICE_UNVERIFIED` therefore fires less often; it still fires for an unconfirmed recent
  value, an unconfirmed session, or a signal-session bar Naver did not confirm (no KRX minute
  bar or signal-day list row, or a failed check: a late-close day's 15:40-16:00 bars, a minute
  open other than the list open, or a minute high or low outside the list's) (new causes in
  the report's `crosscheck_detail`: `BARS_UNVERIFIED`, `SIGNAL_BAR_UNVERIFIED`; the stdout
  vocabulary is unchanged).
- **Two frames.** `raw` (the corrected prices KRX printed) feeds the KR checks; `adj` (earlier
  rows scaled by Naver base-price factors of corporate actions on or before the signal session)
  feeds the indicators, setups, brackets, brief, MANAGE and the settle walk. `adj` equals `raw`
  on the signal session, so the day-1 limits and the levels share one unit. Rows before a
  confirmed corporate action differ between the frames, so `HISTORY_ADJUSTED` now means "the
  history holds a corporate-action-adjusted section" (on the fallback path it keeps the old
  meaning, an off-tick bar older than 20 sessions). `market_ref` (`last_close`, `atr14`,
  `adv20_*`) and bracket numbers can change for such tickers, and because the warning is part of
  the payload the `plan_id` of those tickers changes.
- **The band and `LIMIT_LOCKED` base is Naver's `basePrice(D)`** on the verified path (the base
  KRX actually used, also on split, merger and re-listing days), and the previous Yahoo stock
  close on the fallback path. A night whose only failure is the band is still `_band_only`.
- **Without Naver the old rules apply (the blocking side).** A failed or empty daily list, a list
  that does not reach the frame's first session (`list_incomplete`, for example the
  `KR_DAILY_LIST_MAX_PAGES` page cap of 8), an unconfirmable corporate action or an unusable chart
  keeps the Yahoo frame under the stricter Yahoo-only tick rule (all 20 recent rows on the grid).
  A missing minute answer only blocks the signal-session bar. The cause is in `kr_bars.md` and the
  stored `kr_bars` summary (`bars_path` `NAVER_VERIFIED` or `NAVER_FALLBACK`, `bars_detail`), not in
  `crosscheck_detail`; it also appears in `SWING_STATS` `source_detail.kr_daily` (stderr), as
  `minute_unavailable` when only the minute request failed on a realtime run. Fakes and tickers
  without a configured Naver check (US, tests) run the Yahoo rules unchanged.
- **The cross-check is Naver against Naver after correction.** The delayed cross-check compares
  the Naver trend base price with the Naver-corrected closes, so after a correction it is not an
  independent source check; `kr_bars.md` says so (design §5.14 #14). A third source is a follow-up.
- **`settle` verifies the same way and an outage decides nothing.** A KR plan's frame, including
  the live refetch of an expired plan, goes through `kr_bars.verify_with`; the walk runs on the
  `adj` frame anchored at the settle's `as_of`. On the fallback path the plan stays pending
  (`errors` + 1, one stderr line `swing settle: <ticker> <plan_id>: KrBarsUnavailableError:
  <detail>`; on the live-refetch path of an expired plan the line names the first fetch's
  exception) and is never expiry-voided, even when the Yahoo index probe works (P-11, a deviation
  from design §5.8: a Naver outage that never ends stalls KR settlement visibly instead of
  voiding). Flagged at hand-off. Every runner `settle` (no DATE, today's DATE or an earlier one)
  also keeps a KR plan pending when Naver could not confirm the signal-session bar
  (`KrBarsUnavailableError: SIGNAL_BAR_UNVERIFIED`): a failed KRX minute request, no list row for
  that session, a failed check (a late-close day included), or no later list session (an earlier
  DATE before the next session's open); a later night confirms the bar and scores the plan.
  `kr_daily` is asked once per distinct pending KR ticker per run (one `safe_get` exhaustion per
  ticker on an outage); after 2 consecutive transport failures (`rules.SETTLE_KR_DAILY_BREAKER`:
  a connection error, a timeout or an HTTP 5xx; a 4xx answer for one ticker's code resets the
  count) the run stops asking Naver and the remaining KR plans stay pending as
  `KrBarsUnavailableError: naver_down`. A plan claimed on a fallback night stores a Yahoo
  `brief_digest`; if a later verified settle sees a signal bar that differs by more than one tick,
  that plan is voided as `VOID_CORP_ACTION` (a no-score, never a wrong P&L), and a pending
  `swing-0.5.2` plan whose Yahoo signal bar was wrong can void the same way (P-19; no migration,
  no operational store exists yet). Known limitation.
- **Store, reports and the brief.** The plan record has a new `kr_bars` key (the audit summary:
  path, detail, corrections by kind, the last 20 sessions' audit rows, unconfirmed sessions,
  corporate-action factors, `base_price`; `null` when the check is not configured and on
  `ALREADY_DECIDED` records; `RECORD_VERSION` stays 1). The report holds `1_quant/kr_bars.md`
  (ENTRY) or `4_manage/kr_bars.md` (MANAGE), written only when the Naver check ran, ending with
  `reporting.TIER_WORDS_LINE`. The LLM brief gets one `data_status` line (before `data warnings`):
  "KR bars: checked against Naver (N cells corrected, M sessions unconfirmed) -- data
  normalization, not a signal, and no reason by itself to lower confidence or the tier." or, on
  the fallback path, "KR bars: the Naver check was unavailable (<detail>); the stricter
  Yahoo-only tick rule applied -- a data-source note, not a signal, and no reason by itself to
  lower confidence or the tier."; the full audit never reaches a model.
- **KR bar store `<swing_cache>/kr_bars/<SAFE_TICKER>.json`.** It keeps list rows, verified
  regular-session bars (the minute feed holds only about 7 sessions) and confirmed corporate
  actions. Only operational realtime runs write it: `entry` and `manage` without `--dev` or
  `--historical`, and `settle` without DATE or with today's DATE. `--dev` realtime ENTRY and
  MANAGE read it but never write it; `--historical`, `backtest` and `settle <earlier DATE>`
  neither read nor write it. A corrupt file reads as absent; a write failure never fails the run:
  `entry`/`manage` record it in `SWING_STATS` `source_detail.kr_bars_store`; `settle` writes one
  stderr line `swing settle: kr_bars_store <ExceptionType>` (no ticker or plan id; not a plan
  error). Sessions with no stored bar fall
  back to Naver's range cells (for about 13 nights after the first deploy and for tickers not run
  for 7+ sessions), which pass when Yahoo's value lies inside the range.
- **Backtest.** Cells verify like live runs, but without minute bars or the store: the Naver
  daily list and chart are fetched once per ticker (`BacktestSources`, only when the fetchers have
  `kr_daily`), a bundle is kept only when its list is complete and its chart present, and an
  incomplete bundle or an exception serves that call alone. `SWING_STATS` `requests` gains a
  `naver_daily` counter (one count can be several Naver requests); `random_baseline` verifies once
  per ticker at its own `as_of` and draws on `adj`, excluding zero-volume sessions. Verification
  reads the last 800 days before `as_of` (`kr_bars.FRAME_LOOKBACK_DAYS`), whatever the same-day
  bar cache holds; `random_baseline` verifies on the last 800 days before its own `as_of`. The
  daily list pages from today under `KR_DAILY_LIST_MAX_PAGES`, so only a KR cell more than about
  a year before the run date takes the fallback path (`list_incomplete`), asks Naver again on
  every cell, and its in-run settle stays pending until the final settle: pick a grid within
  about a year of the run date. The engine's settles do not hold an unconfirmed signal-session
  bar (its final settle has no list session after the run's last session), so a backtest settle
  walks such a bar with its clipped or Yahoo values. `backtest_id` changes for the same request
  (four new module constants and `CODE_VERSION`).
- **Operator measurements** (the P1 deploy gate's "KR cross-check pass rate" is defined in
  `tests/swing_contract/README.md`): the offline tick-rule simulation, a re-run of the P4A smoke
  request on `swing-0.5.3` and a realtime 21:30 KST `entry --quant-only` check are P4B-2's
  measurements; the last one is the only check that live Naver accepts the request shapes
  `default_fetchers()` sends.

### Structured answers: one call, one re-ask (P4B-3, `code_version` `swing-0.5.4`)

P4B-3 changes no field, code, prefix or rc of the entry, manage and settle payloads
(`schema_version` 1, `rules_hash` `0dca08ac3a8a`, 94 reason and 29 warning codes, the 19 golden
payloads) and no containment rule: a Setup, Trader, Risk Critic or CIO miss still ends `REVIEW`
`[<ROLE>_MISS]` with no order, and a Catalyst miss still drops the plan to the reduced tier. It
affects the five structured judgement nodes (Setup, Catalyst, Trader, Risk Critic, CIO); the
reused sentiment node (`OneAnswerModel`, plain `"auto"`), the debaters and MANAGE are unchanged
(spec §12.9, design `docs/superpowers/specs/2026-10-22-swing-structured-miss-design.md`):

- **One schema call per reply.** The node's model is bound with `tool_choice` `{"type": "auto",
  "disable_parallel_tool_use": true}` (the swing `SingleCallTools` adapter around the shared
  `auto_tool_structured_output`; never a forced `tool_choice`). A reply that still carries two
  calls is a `SCHEMA_INVALID` miss, never its first call, and is not re-asked.
- **One structured re-ask.** A single call that fails validation, or a CIO memo that fails the
  coverage check, is asked once more with a code-built English correction that names only the
  field path and what it requires (the allowed values, "required", the expected type) or only the
  missing objection sources; it never quotes a model value or message and never names a
  decision. The re-asked answer must pass the same checks and is the node's answer, whatever its
  CIO decision. A node makes at most 2 requests on every path: the helper's own re-ask of a
  reply with no call and this re-ask are never both used, and a cut-short reply, a reply with two
  calls, an exception and a spent request budget are not re-asked.
- **Enum spellings.** A pick's enum value is accepted after trimming, mapping spaces and hyphens
  to `_` and case folding when it then equals a value of that field's own `Literal`
  (`Reduce_Risk`, `no-trade`); a translation, a synonym or a partial match is still a miss. The
  folded fields are `overall_grade`, `decision`, `verdict`, `risk_tier`, `catalyst_bias` and
  `flow_bias` (`picks.fold_token`); `no_trade_reason` and `concern_codes` stay lenient (an unknown
  value becomes `other`), `reduced_for` keeps its `enum_token`, and a bracket id's `b1` -> `B1`
  is the id normalizer (strip, upper), not the fold.
- **The cause of a miss.** A structured node's `swing_llm_log` entry, the store record's
  `llm.misses` and `SWING_STATS.llm.misses` carry an optional `detail` for a miss or a re-ask:
  `schema_calls`, `stop_reason`, `output_tokens`, `errors` (`loc:type` strings, at most 8),
  `memo_gaps` (the missing objection sources), `reask` (`kind` `validation`, `memo` or `no_call`,
  the first failure's summary under `first` (a `no_call` has no `first`; after a successful re-ask
  it carries the last reply's `stop_reason` and `output_tokens`, while on a miss after it those two
  stay at the top level of `detail`), `first_decision` when a memo re-ask changed the decision) and
  `reask_skipped` (`budget`). A node answered after a re-ask has no miss and is listed in
  `llm.reasks` (`{"role", "detail"}`) in the record and in `SWING_STATS`; its `--trace 1` node line
  ends with `reask=<kind>`. An exception (`LLM_ERROR`) and a budget stop carry no `detail`, except
  an exception on a re-ask, which keeps its `{"reask": ...}`. A clean node, a replay, an
  `ALREADY_DECIDED` answer and MANAGE keep their exact shapes: no `detail`, no `reasks` key.
  Everything is built by code from error locations, types and reply metadata: model text appears
  only in the `--trace 2` `[swing raw] <role>` block, which now also prints each schema call's
  arguments as sorted JSON.

### Backtest (operator only; P4A, `code_version` `swing-0.5.0`)

```
python swing_main.py backtest TICKER[,TICKER...] --start DATE --end DATE [--llm] [--trace {0,1,2}]
```

An operator tool over past dates (spec §6.6); **alpha-pulse never runs it** and reads nothing it
writes. `TICKERS` is one argument split on `,` (each item a market ticker, no empty item, no
repeat), `DATE` is `YYYYMMDD` or `YYYY-MM-DD`; there is no positional DATE, `--quant-only`,
`--historical` or `--dev` (rc 2).

- **Return code.** rc 0 when the grid completed, whatever the cells answered (refusals, skips
  and timed-out cells are counted). rc 1: an exception escaping a cell, a prefetch, a settle or
  the summary (the traceback after a `[swing error] backtest: <ticker or -> <date or ->
  <ExceptionType>` line), a run lock another process holds (`[swing error] backtest: run
  <backtest_id> is in progress (lock held)`), the `--llm` breaker, a grid that gained a date
  before what the run directory already holds (`[swing error] backtest: run <backtest_id>
  already holds results after <date> (the grid changed); delete it to start afresh`), a
  `manifest.json` that is not the run's identity (`[swing error] backtest: run <backtest_id>
  has a manifest.json that is not its identity (edited or unreadable); delete it to start
  afresh`), a timeout (`SWING_TIMEOUT backtest exceeded <n>s`), an output-guard refusal;
  stdout is empty.
  rc 2: usage. rc 3: the existing codes, in this order: `TICKER_INVALID` / `ASSET_UNSUPPORTED`
  (each item in argv order), `LIVE_LEVEL_INVALID`, `TEST_CLOCK_FORBIDDEN` (a malformed test
  clock is `CONFIG_INVALID` here), `SWING_ROOT_UNSET`, `CACHE_ROOT_UNSET`, `CONFIG_INVALID` for
  an unreadable `TRADINGAGENTS_LLM_MAX_RETRIES`, `PATH_COLLISION`, the other `CONFIG_INVALID`
  checks (the LLM block, the rules), then `DATE_INVALID` (a bad date, before 1990-01-01,
  `--start` after `--end`, `--end` after today in Asia/Seoul, or `--end` 21:30 KST later than the
  clock).
- **stdout** is exactly one line on rc 0, guarded like every swing line:
  `SWING_BACKTEST_JSON: {"as_of":...,"backtest_id":"bt-<16 hex>","cells":{"quant_only":{"ALREADY_IN_SWING":n,"CELL_TIMEOUT":n,"CONTAMINATED_PRE_CUTOFF":n,"plans":n}},"code_version":...,"end":"YYYY-MM-DD","llm":false,"mode":"backtest","pipeline":"swing","rules_hash":...,"run_id":"<32 hex>","schema_version":1,"start":"YYYY-MM-DD","summary_path":"/abs/.../summary.json","tickers":[...]}`
  (`schemas.SwingBacktestSummary`). `cells` holds one entry per variant that ran (`quant_only`,
  and `standard` with `--llm`): the distinct cells with a plan and those answered by a ledger
  status, totals over the run directory (every invocation; a cell with a plan is never also
  counted under a ledger status); `as_of` is the final settle's. stderr
  carries one `SWING_STATS` line (`mode` `backtest`, `cells_run`, `cells_skipped`,
  `cells_complete_before`, `llm` requests and misses, and the real source `requests`) and, from
  `--trace 1`, one `[swing HH:MM:SS] backtest <date> <ticker> <variant> …` line per cell.
- **Cells.** A cell is (KST date, ticker, variant). The grid keeps a weekday of
  `[--start, --end]` when the ticker's benchmark (`^KS11` / `^KQ11` / `SPY`) has a new session
  confirmed by that date's 21:30 KST; dates run in order, tickers sorted within a date. Every cell
  runs `historical` at live level `off` whatever `TRADINGAGENTS_SWING_LIVE` says (the value is
  only validated) and without a book (the env book is never read); a US cell on KST date `d`
  analyses US `d − 1`. Before each date's cells the run store is settled at that date's 21:30
  KST; a (ticker, variant) with an open or untraded ENTER or SHADOW plan is skipped
  (`ALREADY_IN_SWING`, one ledger line); after the last date one final settle at the clock.
  Each cell reads its own run store's track record.
- **Files.** Everything goes under `<swing_root>/backtest/<backtest_id>/`: `store.jsonl` (+
  `store.jsonl.lock`, the run store's flock sidecar), `cells.jsonl` (the ledger of cells
  answered without a plan: `ALREADY_IN_SWING`, `CONTAMINATED_PRE_CUTOFF`, `CELL_TIMEOUT`),
  `manifest.json` (the identity below, written once and checked on every later invocation),
  `reports/<SAFE_TICKER>_<trade_date>_<variant>[-n]/`, `state_logs/`,
  `random_baseline.jsonl`, `summary.json`, `summary.md` and `.lock` (the run lock). A backtest
  never writes the operational store, `nonrealtime.jsonl` or `<swing_root>/reports`; its caches
  are the swing cache's (§4).
- **`backtest_id`** = `"bt-"` + the first 16 hex digits of the sha256 of the canonical JSON of
  the identity `{tickers (sorted), start, end, llm, rules_hash, code_version, constants}`
  (`constants` = `rules.backtest_constants()`). The same request with the same code and rules
  resumes the same directory; a new `code_version` or constant starts a new one. `run_id` is
  the per-process id inside every record and the stdout line.
- **Forward-only resume.** A cell is complete once the run store holds its entry plan record or
  the ledger holds its line; a complete cell never runs again (a `REVIEW` cell is not retried).
  A ledger line counts only when it is this run's: its `backtest_id`, a ticker of the request, a
  date in `[--start, --end]`, a variant the request runs and a ledger status. Any other
  well-formed line (a copied or hand-edited ledger) completes no cell and counts nowhere; each
  invocation names those lines once (`[swing error] backtest: cells.jsonl: <n> lines not of run
  <backtest_id> ignored (lines <the first 10 line numbers>[, ...])`) and goes on. Under the run
  lock an existing `manifest.json` must parse as the request's identity plus its `backtest_id`,
  else the run stops at rc 1 before any work (above); the summary takes its identity from the
  request.
  Re-running a completed backtest appends no plan record: it only settles (the final settle at
  the new clock) and rewrites the summary files, with no DART prefetch for a ticker that has no
  cell left and no LLM client when no standard cell is left. The grid is rebuilt from the
  cached bars on every invocation; when it gained a date (an index session the first run
  lacked) before what the directory already holds, the run stops at rc 1 before any work,
  because that cell's open positions are no longer point in time. Deleting the directory
  starts afresh.
- **`--llm`.** Each (date, ticker) runs its `quant_only` cell, then its `standard` cell. A
  standard cell dated before `RULES.llm_backtest_min_date` (2026-07-01, the model's training
  cut-off) is refused before any fetch: one `CONTAMINATED_PRE_CUTOFF` ledger line (`before
  2026-07-01`) and one stderr count, its quant cell still runs. The role clients are built
  before the first date when a standard cell on or after the cut-off is still to run (a client
  that cannot be built is rc 1 before any cell; a missing API key shows at the first model
  request); a completed `--llm` re-run builds none.
  Three consecutive fresh standard cells that end `REVIEW` on an `LLM_ERROR` miss stop the run
  (rc 1, `[swing error] backtest: LLM_ERROR circuit open after 3 cells`, no summary); a resume
  continues at the next cell.
- **Timeouts.** The runner re-arms its alarm before every cell, the grid and each KR ticker's
  DART prefetch (`RULES.run_timeout_s["entry"]`, 1200 s) and before every date's settle and
  each finish phase — the final settle, the random baseline, the summary (`["settle"]`,
  900 s). A timeout writes `SWING_TIMEOUT
  backtest exceeded <n>s` (with ` (DART retry)` appended when it interrupted the retry of
  failed DART lists) and, inside a cell, one `CELL_TIMEOUT` ledger line (`exceeded <n>s`),
  then exits rc 1; the resume counts that cell as complete. There is no whole-run cap. Before
  each date's settle the DART lists whose prefetch failed (an exception or `UNAVAILABLE`) are
  fetched again, once, until one fails again by transport (OpenDART unreachable, kind `HTTP`):
  that date retries no more, its cells read the failed lists as stored (fail closed,
  `DISCLOSURES_UNVERIFIED`), the next date retries them, and stderr names the stop
  (`[swing error] backtest: <ticker> <date> DART HTTP: retries stopped for this date (<n>
  failed lists kept until the next date)`); the run goes on.
- **Cost: keep a run to a few thousand cells.** Every cell (its replay check and track record)
  and every date (the settle and the open-plan check) parses the whole run store again, so the
  store parsing grows with the square of the cells: one to two times cells² record parses at
  about 20 µs each (measured on the development machine), roughly 20–40 s at 1,000 cells,
  8–17 min at 5,000, 35–70 min at 10,000 and 14–28 h at 50,000 (100 tickers × 2 years
  quant-only), and each late parse holds every record in memory. The results stay correct; an
  incremental store view is P4 backlog. A cell is one (date, ticker, variant), so `--llm`
  doubles them. Split a larger backtest into runs by ticker or by period; each run has its own
  run store, so a cell then sees neither another run's plans in its track record (§6.4) nor
  its open plans (`ALREADY_IN_SWING`).
- **The summary** (`summary.json`, `summary.md`, pure over the run files; `summary_version` 2):
  decisions and the stage funnel (the code gates and the CIO: `PRE_GATE`, `RISK_GATE`, `PM`; a
  `REVIEW` a role node ended counts at the gate it stopped after), fills, R, MAE/MFE, alpha,
  sleeve PnL, the counterfactual EV of the CIO's NO_TRADE, a `recommendations` block that
  compares each role's recommendation (Setup grade, Trader decision, Critic verdict) with the
  CIO's decision (how many the CIO entered or declined and how both fared; plans stored without
  a recommendations record are only counted), the quant-only vs LLM pairing (cells on or after
  the cut-off where both variants have a plan and the standard path decided: a standard
  `REVIEW` — `LLM_ERROR`, a `*_MISS`, `LLM_BUDGET_EXCEEDED` — an `ALREADY_DECIDED` answer, a
  Pre-Gate refusal by book codes only
  (`ALREADY_IN_SWING`, `ENTRY_PENDING`, `SLEEVE_FULL`, `HEAT_FULL`; only an operational store
  holds one, a backtest skips such a cell) or an unstaged plan leaves the cell out of `paired`,
  so `llm_declined` holds only the quant accepts beside a NO_TRADE a stage of the standard
  funnel decided; the standard block still counts those cells), the seed-fixed
  random-entry baseline (a signal session is a candidate only if its holding
  window ends on or before `--end`, so on a short grid the drawn count falls far short of the
  requested one, for example requested 39, drawn 5, shortfall 34 on KR 09-01..09-18: expected,
  not an error; a session whose High or Close is not > 0, or whose holding window holds a stock
  or benchmark price that is present but not a finite number > 0, counts as `no_bracket`, so
  one halted-day or inf bar never fails the run), `small_sample` under 30 filled plans, and
  `pit_labels`: `SENTIMENT_STUB`, `KR_QUOTE_TIME_FIELDS_UNUSED`, `DART_DATE_GRANULAR`,
  `FLOW_D_ROW_UNMODELLED`, `KOSCOM_BATCH_STAMPS`, `KRX_RULES_CURRENT`, `US_EARNINGS_HINDSIGHT`,
  `SPLIT_BACK_ADJUSTED`, `SURVIVORSHIP`, `MANAGE_NOT_SIMULATED`, `SLEEVE_CAPS_NOT_SIMULATED`
  (informational: what the run could not replay point in time; `DART_DATE_GRANULAR` also
  covers a filing withdrawn later, which today's DART list hides from the earlier cells too;
  since P4B-2 `SPLIT_BACK_ADJUSTED` also covers the KR bars, which are Naver-corrected with
  later-published data and adjusted to each cell's signal session, not the bars Yahoo gave on
  that night).
  R is planned R (`planned_r`); `realized_r` stays in the outcome records. There is no
  per-market block: a KR + US run pools both markets in `evaluated`, `by_setup` and `by_tier`,
  so run one market per backtest for market numbers. Sleeve caps are not simulated and MANAGE
  never runs: a backtest scores entry brackets only.
- **Operator rules** (spec §7.4). Never run a backtest on the production host during the
  nightly window (the Naver rate bucket is per process); use a separate OpenDART key
  (`DART_API_KEY`) for backtests — the quota is per key, and a backtest on the production key
  can leave that night's KR `dart` source not `OK`: ENTRY then refuses
  (`DISCLOSURES_UNVERIFIED`), but MANAGE only warns (a degraded HOLD), so a fresh 유상증자결정
  or 주식분할결정 filing cannot force its `LANDMINE` / `CORP_ACTION` EXIT that night (the
  degraded flag is the A14 alert). In a production checkout `import tradingagents` loads
  `.env`, whose production `DART_API_KEY` is then used silently: set the other key in the
  environment. Run `--llm` off-hours. These rules are documentation
  only: nothing enforces them (spec §12.5). The P4A operator gate
  (`tests/swing_contract/README.md`) is one quant-only smoke backtest and the published KRX
  limit pairs F1 relies on.

## 2. Package layout & what to copy

Copy the **`tradingagents/`** package. Copy **`cli/`** only if you want the
interactive terminal UI (Typer/questionary/rich) or run `main.py`; a host app
normally replaces it.

```
tradingagents/
├── graph/          # orchestration — the entry point, settlement, checkpoints
├── agents/         # LLM agent nodes + schemas + tools + context/rating + render helpers
├── dataflows/      # market-data vendor abstraction (router + vendors/)
├── llm_clients/    # provider-agnostic chat-model factory (dependency-free leaf)
├── decision_log.py # TradingMemoryLog (the decision log)
├── reporting.py    # write_report_tree (the report files)
├── portfolio.py    # caller portfolio (PortfolioContext, load_portfolio)
├── backtest.py     # date-grid backtest (CLI `tradingagents backtest`)
├── swing/          # the swing pipeline (§1c); imported by nothing outside it
└── default_config.py   # the single canonical config dict + env overlay
cli/                # OPTIONAL interactive driver (Typer app); main.py uses cli/report_meta.py
main.py             # OPTIONAL runner (the alpha-pulse entry, §1b)
swing_main.py       # OPTIONAL swing runner (the alpha-pulse swing entry, §1c)
```

**Dependency direction** (what imports what) — copy in this order, or stub the
arrows you don't want:

```
cli ─────────────┐
                 ▼
graph ──▶ agents ──▶ dataflows ──▶ default_config
   │        │            ▲              ▲
   └────────┴──▶ llm_clients (leaf, imports nothing from tradingagents)
graph ──▶ decision_log ──▶ agents.rating;   graph ──▶ reporting (stdlib only)
swing ──▶ graph.trading_graph (4 LLM resolvers) ──▶ llm_clients;   swing ──▶ graph.settlement
swing ──▶ agents.context / agents.tools.get_news / agents.analysts.sentiment_analyst
swing ──▶ dataflows (run_config, safe_ticker_component, dataflows.swing_*) ──▶ default_config
```

- `llm_clients/` — **leaf**, imports nothing from `tradingagents`. Vendors alone.
- `dataflows/` — **near-leaf**; only hard coupling is `default_config` (via
  `dataflows/config.py`). One soft/lazy import of
  `agents.context.resolve_instrument_identity` (the CLI's ticker resolver).
- `agents/` — depends on `dataflows` (the tools in `agents/tools.py` funnel through
  `dataflows.router.route_to_vendor`; identity comes from
  `dataflows.vendors.yahoo.fundamentals.get_company_profile`) + LangChain chat
  models. Only `dataflows/` imports `yfinance` (`tests/test_layering.py`).
- `graph/` — the orchestrator; depends on `agents`, `dataflows`, `llm_clients`,
  `decision_log`, `reporting`, `default_config`.
- `swing/` — depends on `dataflows` (`run_config`, `safe_ticker_component`, and its own
  `dataflows.swing_*` modules `swing_bars`, `swing_yahoo`, `swing_naver`, `swing_dart`) and
  `default_config`, and reuses long-term code by import only, never by modifying it:
  `agents.context` (`build_instrument_context`, `resolve_instrument_identity`, and the pure
  prompt formatters `get_language_instruction`, `report_or_absent`,
  `opponent_argument_or_opening`), `agents.structured.NO_EXTERNAL_TOOLS`,
  `agents.schemas.SentimentBand`, `agents.tools.get_news`, `agents.analysts.sentiment_analyst`
  (the sentiment node, run unmodified inside a swing wrapper),
  `graph.settlement.resolve_benchmark`, and `graph.trading_graph` (four `TradingAgentsGraph` LLM
  resolver methods borrowed as class attributes; swing never constructs a
  `TradingAgentsGraph`). No module outside `swing/` (and `swing_main.py`,
  `scripts/smoke_swing_anthropic.py`) imports it, so dropping it leaves `main.py` and the graph
  unchanged.

---

## 3. Configuration surface

Two layers, one source of truth:

1. **`tradingagents/default_config.py:DEFAULT_CONFIG`** — the canonical dict,
   built at import time and overlaid with `TRADINGAGENTS_*` env vars (type-coerced
   by `_coerce`; a bad int/bool raises at import). This is the **programmatic
   path** (`main.py` starts from `DEFAULT_CONFIG.copy()`).
2. **`tradingagents/dataflows/config.py`** — what every agent/dataflow reads via
   `get_config()`. `propagate()` wraps its run in `run_config(...)` — the graph's
   config plus the run's `news_region` (the ticker's macro-news region, e.g. `KR`
   for `.KS`/`.KQ`) — a `ContextVar` scope that LangGraph carries into tool calls,
   so the data tools read that graph's config even when several graphs share a
   process. It never writes into the config dict you passed (nor `DEFAULT_CONFIG`)
   or the process-global copy. Outside such a scope `get_config()` returns a
   **mutable process-global copy**, which `TradingAgentsGraph.__init__` updates via
   `set_config(config)` and the CLI's stream path reads (the CLI puts the ticker's
   `news_region` into its config before building the graph); there the last
   `set_config` wins.

> **`.env` ordering:** `tradingagents/__init__.py` loads `.env` (python-dotenv)
> so that `default_config`'s env overlay sees it. If you drop that `__init__`,
> load your `.env` **before** importing `default_config`.

Config-key groups an embedder cares about (full list in `default_config.py`):

| Group | Keys |
|-------|------|
| **LLM** | `llm_provider`, `deep_think_llm`, `quick_think_llm`, `backend_url`, `temperature`, `llm_max_retries`, `max_tokens`, `role_models`, `google_thinking_level`, `openai_reasoning_effort`, `anthropic_effort`, `anthropic_max_tokens`, `anthropic_thinking`, `vertex_project`, `vertex_location` |
| **Debate depth** | `max_debate_rounds`, `max_risk_discuss_rounds` |
| **Data routing** | `data_vendors` (category default), `tool_vendors` (per-tool override), `enable_alpha_vantage_price_crosscheck`, news/global-news knobs |
| **Persistence** | `data_cache_dir`, `results_dir`, `memory_log_path`, `memory_log_max_entries`, `checkpoint_enabled` |
| **Settlement** | `holding_period_days`, `benchmark_ticker`, `benchmark_map` (suffix → index, e.g. `.KS` → `^KS11`, `.KQ` → `^KQ11`, default `SPY`) |
| **Behavior** | `output_language`, `enable_kr_discussion_sentiment`, `portfolio_notice_when_absent`, `position_context_from_env` |

Every key has a `TRADINGAGENTS_*` env override (see `_ENV_OVERRIDES`), e.g.
`TRADINGAGENTS_LLM_PROVIDER`, `TRADINGAGENTS_DEEP_THINK_LLM`,
`TRADINGAGENTS_ANTHROPIC_EFFORT`, `TRADINGAGENTS_CACHE_DIR`. The tier LLMs' kwargs
come from `tradingagents.llm_clients.build_llm_kwargs(config)`; a `role_models`
entry's from `TradingAgentsGraph._provider_kwargs_for(spec)`. 두 경로 모두
`anthropic_effort` / `anthropic_max_tokens`(일반 `max_tokens` 보다 우선) /
`anthropic_thinking`(`"adaptive"`/`"disabled"` 약식 또는 dict)을 직접 `anthropic` 공급자와
`vertex_anthropic` 에 같은 규칙으로 적용한다.

**Swing pipeline (§1c).** `swing_main.py` does not use the overlay: it builds its run config
with `tradingagents/swing/config.py:build_swing_config(environ, flags)` from the caller's
environment snapshot — a deep copy of `DEFAULT_CONFIG`, `main.py`'s LLM block (Opus 5.6 /
xhigh for `swing_portfolio_manager` and `swing_position_reviewer`, Sonnet 5.6 / high
otherwise), the long-term channels neutralized (`position_context_from_env`,
`memory_log_path`, `checkpoint_enabled`, `benchmark_ticker`, the Alpha Vantage cross-check)
and `results_dir` / `data_cache_dir` pointed at the swing root and cache. The one
swing-specific key is `swing_root`. Its numeric rules are code constants
(`tradingagents/swing/rules.py:RULES`, no env override), identified in every payload by
`rules_version` and `rules_hash`. Swing never calls `set_config`; it runs inside
`run_config`. Role tiers (`contract.SWING_ROLE_KEYS`): the deep roles `swing_portfolio_manager`
and `swing_position_reviewer` are the only `role_models` entries and take the role path (plus
`max_retries` when `TRADINGAGENTS_LLM_MAX_RETRIES` is set); every other swing role resolves to
the quick tier through the borrowed `_llm_for_tier("quick")`, all sharing one client; a role
outside `SWING_ROLE_KEYS` is a `KeyError`, never a silent tier fallback. A standard entry makes
at most `RULES.llm_request_cap["entry"]` = 16 model requests, and every run has a wall-clock
alarm, `RULES.run_timeout_s` (entry 1200 s, manage 600 s, settle 900 s): past it the run ends
with rc 1 and `SWING_TIMEOUT` on stderr.

---

## 4. Runtime footprint — the vendoring gotcha list

The single most important section for embedding. TradingAgents is **not a pure
function**: it reads env, writes to disk, and calls the network.

### Environment variables
- **Provider API keys** (read lazily when a client is built, via
  `llm_clients/api_key_env.py:PROVIDER_API_KEY_ENV`): `OPENAI_API_KEY`,
  `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`, `XAI_API_KEY`, `DEEPSEEK_API_KEY`,
  `OPENROUTER_API_KEY`, `AZURE_OPENAI_*`, … `OLLAMA_BASE_URL` for local.
- **Data-vendor keys** (only if that vendor is routed): `ALPHA_VANTAGE_API_KEY`,
  `FRED_API_KEY`, `DART_API_KEY` (KR), etc. — vendors quiet-skip when unconfigured.
- **`main.py`(alpha-pulse 러너)에 필요한 LLM 자격 증명은 `ANTHROPIC_API_KEY` 하나다**
  (환경 변수 또는 `.env`). Claude 블록은 직접 `anthropic` 공급자에서 돈다:
  `langchain-anthropic` 의 `ChatAnthropic`(기본 의존성, `anthropic` SDK 를 함께 가져옴)이
  `api.anthropic.com` 을 부른다. `GOOGLE_CLOUD_PROJECT`·ADC·`[vertex]` extra 는 필요 없다:
  main.py 의 import·그래프 생성 경로(`main` → `tradingagents.graph.trading_graph` →
  `llm_clients/factory.py`, 이것은 `anthropic_client.py` 만 지연 import)에서 Vertex 나
  google-auth 모듈은 import 되지 않는다 — `langchain_google_vertexai`, `vertexai`,
  `google.auth`, `google.cloud`, `google.oauth2` 를 막은 하위 프로세스에서 main.py 의
  그래프를 만들어 확인했다: 모든 역할이 `NormalizedChatAnthropic` 으로 만들어졌고 막힌
  모듈은 한 번도 찾지 않았다. 아직 `'.[vertex]'` 로 설치하는 소비자도 그대로 동작한다
  (extra 는 계속 선언돼 있다); main.py 가 쓰지 않을 뿐이다.
- **main.py 의 Claude 엔드포인트.** main.py 는 `backend_url` 을 `None` 으로 고정하므로
  `TRADINGAGENTS_LLM_BACKEND_URL`(환경 변수나 `.env`)은 main.py 의 Claude 호출에 쓰이지
  않는다(Vertex 시절에는 resolver 가 `vertex_*` 에 그 값을 주지 않아 효과가 없었고, 직접
  `anthropic` 공급자는 그 값을 `ChatAnthropic(base_url=…)` 로 써서 요청과 키를 그리로
  보냈을 것이다). 엔드포인트를 바꾸는 것은 SDK 표준 노브뿐이다: langchain-anthropic 은
  명시 `base_url` 이 없으면 `ANTHROPIC_API_URL`, `ANTHROPIC_BASE_URL`, 그다음
  `LANGSMITH_GATEWAY` 순으로 읽는다(langchain-anthropic 1.5.6 에서 확인). 운영 환경에는
  이 셋을 두지 않는다.
- **Vertex (optional `[vertex]`, `vertex_*` 공급자만):** `GOOGLE_CLOUD_PROJECT`
  (내장 기본값 없음), `GOOGLE_CLOUD_LOCATION` (default `global`), ADC via
  `GOOGLE_APPLICATION_CREDENTIALS` — **no vendor key**.
- **Config overlay:** all `TRADINGAGENTS_*` (see §3).
- **Swing (`swing_main.py`, §1c):** `TRADINGAGENTS_SWING_BOOK`, `TRADINGAGENTS_SWING_LIVE`,
  `TRADINGAGENTS_SWING_RESULTS_DIR`, the test-only `TRADINGAGENTS_SWING_TEST_MODE` /
  `TRADINGAGENTS_SWING_TEST_NOW`, and the shared `TRADINGAGENTS_RESULTS_DIR`,
  `TRADINGAGENTS_CACHE_DIR`, `TRADINGAGENTS_LLM_MAX_RETRIES` — read from the snapshot
  `swing_main.py` takes before `.env` loads; every other `TRADINGAGENTS_*` is blanked for the
  swing process and has no effect on it. Standard swing `entry` (P2) also needs
  `ANTHROPIC_API_KEY` for its Claude calls (the same direct Anthropic provider as `main.py`, read
  by the Anthropic client from the process environment; no GCP project or ADC); the KR
  disclosure sources need `DART_API_KEY`; the optional
  `TYPESAFE_API_KEY` turns on the Jev post screen of the reused sentiment node
  (`agents/post_screen.py`). These are infrastructure variables, read from the process
  environment where the long-term code reads them.
- **`TRADINGAGENTS_POSITION_CONTEXT`** — a one-line JSON account/position
  snapshot, read once per run by `create_run_state()`
  (`graph/trading_graph.py:_read_position_context`) and carried on the
  `position_context` state channel declared in `agents/state.py`. ⚠️ That
  declaration is **load-bearing** — langgraph silently drops any key a node
  returns that the state schema doesn't list, so removing it makes the injection
  vanish with no exception and no warning; plan quality just quietly degrades.
  Invalid JSON is a warning to stderr, not a crash — the run degrades to "no
  position information available", same as unset. The read is gated by the
  config key `position_context_from_env` (default `True`; `main.py` pins it
  `True`): the interactive CLI and `backtest` build their state through
  `create_run_state()` as well but switch it off, so a variable left in the
  environment or a `.env` never sizes an interactive run, or a past backtest cell,
  against today's account. Those entry points take a caller book through
  `--portfolio` instead.

  **Only the Portfolio Manager reads it**, via
  `agents/context.py:build_position_block` — it is the last node, so
  nothing it writes can reach another agent's prompt; the isolation is
  structural, not just a prompt instruction. The Trader deliberately does
  **not** read it even though it also sizes a transaction: its `TraderProposal`
  renders into `trader_investment_plan`, which the aggressive/conservative/
  neutral risk debators all embed verbatim, so injecting there would leak the
  account into the three modules whose debate is supposed to run on unbiased
  ground. Analysts and researchers never see it either — knowing a position is
  held biases toward the disposition effect.

  Expected shape (all keys optional; a missing key just narrows what the PM can
  reason about):
  ```json
  {"held_qty":2697,"avg_price":10900,"current_price":10950,
   "unrealized_pnl_pct":0.46,"current_weight_pct":5.90,
   "cash":456535870,"total_nav":500769000,"currency":"KRW"}
  ```
  Without it the PM writes reduction plans blind: it does not know whether
  anything is held, so `exit_target` and the tranche `pct` split are reasoned
  from the prose alone. `record_decision()` applies
  `graph/trading_graph.py:scrub_account_numbers` before the Portfolio Manager's
  rendered output is archived to the decision log, stripping the raw
  `cash`/`total_nav`/`held_qty`/`avg_price` figures back out on every path
  (`propagate()` and the CLI) — the prompt already asks the model not to quote
  them, but the PM's own executive-summary instructions pull toward citing
  position sizing, so the instruction alone isn't reliable enough for an archive
  that `get_past_context` replays into later runs.

  This is a separate channel from upstream's caller portfolio
  (`propagate(portfolio=)` / `tradingagents --portfolio`, state key
  `portfolio_context`), which the Trader and the risk debaters read as well. When
  no caller portfolio is given, those agents (and the PM, when no position is
  injected) are told "Portfolio context: not provided" unless the config sets
  `portfolio_notice_when_absent: False`, as `main.py` does. When a position is
  injected, the PM shows only the position block.

### Filesystem — the `~/.tradingagents/` home tree
Rooted at `~/.tradingagents/`; override the base with **`TRADINGAGENTS_CACHE_DIR`**
(and individual paths via `TRADINGAGENTS_RESULTS_DIR` / `_MEMORY_LOG_PATH`).

| Path | Written by | Purpose |
|------|-----------|---------|
| `memory/trading_memory.md` | `tradingagents/decision_log.py:TradingMemoryLog` | Append-only decision log; the next same-ticker run settles outcomes (`graph/settlement.py`). Always on — the interactive CLI records here too, so give each consumer its own `TRADINGAGENTS_MEMORY_LOG_PATH`. |
| `cache/checkpoints/<TICKER>.db` | `graph/checkpointer.py` | Per-ticker SQLite LangGraph resume. Opt-in (`checkpoint_enabled`). |
| `cache/` | dataflows vendors | yfinance / DART data caches. |
| `results_dir` (logs) | `graph/_log_state`, `reporting.py:write_report_tree` | JSON state logs + markdown reports. |
| `<report folder>/llm_usage.json` | `main.py`, `llm_usage.py:write_usage` | Per-role token and cache usage of one `main.py` run (§1b); written atomically beside `complete_report.md`, best effort. |
| `<swing_root>/store/swing_store.jsonl` (+ `.lock`), `<swing_root>/store/nonrealtime.jsonl` | `swing/store.py` | Swing decisions, append-only JSONL under a flock; `--dev` / `--historical` runs go to `nonrealtime.jsonl`. `<swing_root>` = `TRADINGAGENTS_SWING_RESULTS_DIR`, else `<TRADINGAGENTS_RESULTS_DIR>/swing` (§1c). |
| `<swing_root>/reports/<T>_<YYYYmmdd_HHMMSS>_<entry\|manage>/` | `swing/reporting.py` | Swing reports; an existing directory is never reused; an entry report holds `1_quant/{brief,pregate}.md`, a manage report `4_manage/precheck.md` and `5_decision/manage.md`; since P4B-2 a KR run whose Naver check ran also holds `1_quant/kr_bars.md` (entry) or `4_manage/kr_bars.md` (manage); every report file ends with `reporting.TIER_WORDS_LINE`, the fixed line naming the five long-term tier words (no label). |
| `<swing_root>/state_logs/<T>/` | swing (P1) | Swing state logs; never overwritten. |
| `<swing_root>/backtest/<backtest_id>/` | `swing/backtest.py` (P4A) | One operator backtest's run directory (§1c "Backtest"); nothing outside it is written by a backtest. |
| `<swing_cache>/bars/`, `<swing_cache>/dart_corpcode.zip`, `<swing_cache>/yfinance/`, `<swing_cache>/kr_bars/` | swing dataflows (P1, P4B-2) | Swing-only caches; `<swing_cache>` = `<TRADINGAGENTS_CACHE_DIR>/swing`. Swing never writes the long-term caches. |

⚠️ **Tickers become path components** and must go through
`dataflows/symbols.py:safe_ticker_component` (already enforced in `_log_state` and
`checkpointer._db_path`). Preserve that if you touch those paths.

**Swing cache tree (P1).** `<swing_cache>` = `<TRADINGAGENTS_CACHE_DIR>/swing`. Every write is
a temp file in the same directory plus `os.replace`; the long-term cache files
(`<lt_cache>/{sym}-YFin-data.csv`, `<lt_cache>/opendart_corpcode.zip`, `<lt_cache>/checkpoints`)
are never opened.

| Path | Content |
|---|---|
| `<swing_cache>/bars/<SAFE_TICKER>-raw.csv` + `-raw.meta.json` | Yahoo daily bars (`auto_adjust=False`, ~800 days) and their fetch metadata; refetched when the expected session was not yet confirmed at fetch time |
| `<swing_cache>/dart_corpcode.zip` | OpenDART corpCode map, refreshed after 7 days |
| `<swing_cache>/yfinance/` | yfinance's own sqlite caches (tz, cookie, ISIN), moved here before any yfinance use |
| `<swing_cache>/kr_bars/<SAFE_TICKER>.json` | P4B-2 KR bar store: Naver daily-list rows, verified regular-session bars (the minute feed keeps about 7 sessions) and confirmed corporate actions, `"v": 1`; written (temp file + `os.replace`) only by operational realtime runs (`entry`/`manage` without `--dev`/`--historical`, `settle` without DATE or with today's DATE); read by `--dev` realtime runs; never touched by `--historical`, `backtest` or `settle <earlier DATE>` |

**Swing backtest tree (P4A).** `swing_main.py backtest` writes only under
`<swing_root>/backtest/<backtest_id>/`; its caches are the swing cache tree above, unchanged
(the bars cache serves every cell of a run; nothing new is cached, and the P4B-2 KR bar store
is neither read nor written).

| Path | Content |
|---|---|
| `store.jsonl` (+ `store.jsonl.lock`) | the run store: the cells' plan records and their outcomes (the operational store is never written) |
| `cells.jsonl` | the cell ledger: one line per cell answered without a plan (`ALREADY_IN_SWING`, `CONTAMINATED_PRE_CUTOFF`, `CELL_TIMEOUT`) |
| `manifest.json` | the run's identity (tickers, dates, `llm`, `rules_hash`, `code_version`, `rules.backtest_constants()`) and `backtest_id`, written once; a later invocation stops (rc 1) when it is not that object |
| `reports/<SAFE_TICKER>_<trade_date>_<variant>[-n]/`, `state_logs/` | the cells' reports and state logs |
| `random_baseline.jsonl`, `summary.json`, `summary.md` | the random-entry baseline and the summary, rewritten (atomically) on every invocation |
| `.lock` | the run lock (`flock`): a second process on the same `backtest_id` is rc 1 |

### Outbound network
- **yfinance** (default vendor: prices/indicators/fundamentals/news/Search) — always.
- **Reddit (RSS) + StockTwits** — keyless; fetched by the sentiment analyst every run.
- **Keyed vendors** when routed: Alpha Vantage, FRED, Polymarket, SEC EDGAR, KR (Naver/DART/wisereport).
- **LLM provider APIs** per `llm_provider` (or Vertex via ADC). `main.py`:
  `https://api.anthropic.com/v1/messages` 만 (`max_tokens` 32000 비스트리밍 요청;
  ChatAnthropic 의 SDK 클라이언트에는 timeout 이 없어 SDK 의 "Streaming is required"
  가드가 막지 않는다). `TRADINGAGENTS_LLM_BACKEND_URL` 이 있어도 그렇다(위 Environment
  variables 의 "main.py 의 Claude 엔드포인트"); 바꾸는 것은 SDK 노브 `ANTHROPIC_API_URL`·`ANTHROPIC_BASE_URL`·
  `LANGSMITH_GATEWAY` 뿐이다.
- **Swing (`swing_main.py`, §1c)** — Naver `m.stock.naver.com/api/stock/{code}/{basic,trend,disclosure}`
  and `m.stock.naver.com/api/news/stock/{code}`; for the KR bar check (P4B-2, undocumented
  private APIs, KR tickers only) the daily list
  `m.stock.naver.com/front-api/stock/domestic/price/list`, the KRX minute bars
  `m.stock.naver.com/front-api/chart/domesticPriceByTime/marketInfo` and the adjusted chart
  `api.stock.naver.com/chart/domestic/item/{code}/day` (a Naver outage falls back to the Yahoo-only
  rules, see §1c; store `<swing_cache>/kr_bars/`); OpenDART
  `opendart.fss.or.kr/api/{list.json,corpCode.xml}`; Yahoo (bars, earnings, identity, news);
  the Anthropic API `api.anthropic.com` (standard `entry` only); and, through the reused sentiment node of a standard
  `entry`, the Naver discussion board (종목토론방) `m.stock.naver.com/front-api/discussion/list`
  (KR tickers), Reddit RSS, StockTwits and TypeSafe Jev `api.typesafe.ai` (only when
  `TYPESAFE_API_KEY` is set; `agents/post_screen.py:26`). `--quant-only`, `settle` and `manage`
  call no model; `manage` fetches Yahoo bars (the signal-date peek, the stock and the index),
  Naver `basic`, `trend` and `disclosure`, OpenDART lists B and I, Yahoo earnings for a US
  ticker and, for a KR ticker, the three P4B-2 Naver endpoints (daily list, KRX minute bars,
  adjusted chart) — never news, the US identity or the sentiment sources. `settle` fetches Yahoo
  bars and, for each distinct pending KR ticker, the daily list (one page when the KR bar store
  is warm, up to `KR_DAILY_LIST_MAX_PAGES` pages cold; only an operational settle reads the
  store), the KRX minute bars (operational settle only) and the adjusted chart: about 3 or more
  requests per ticker; it stops asking Naver after 2 consecutive transport failures
  (`rules.SETTLE_KR_DAILY_BREAKER`).

### Global state to isolate
`propagate()` scopes its config per run (§3); the process-global copy still backs
the constructor and the CLI path. The decision log and checkpoints are keyed by
ticker on disk. For concurrent/multi-tenant embedding, give each run its own
`TRADINGAGENTS_CACHE_DIR` (and memory-log path), or run in separate processes.

---

## 5. Dependency footprint

**Python ≥ 3.10.** Base runtime deps the code imports:

`langchain-core`, `langchain-openai`, `langchain-anthropic`,
`langchain-google-genai`, `langgraph`, `langgraph-checkpoint-sqlite`, `pandas`,
`yfinance`, `stockstats`, `requests`, `python-dotenv`, `pytz`, `typing-extensions`
— plus CLI-only `typer`, `questionary`, `rich`.

**Optional extras (lazy-imported — file can exist without the package):**
- `[vertex]` → `langchain-google-vertexai`, `anthropic[vertex]` (pulls google-auth)
- `[bedrock]` → `langchain-aws` (pulls boto3)

**Declared but unused:** the fork's `pyproject.toml` still lists `backtrader`,
`redis`, `parsel`, `tqdm`, `langchain-experimental` and `setuptools` — no code
imports them (upstream dropped them in v0.5.1; the fork keeps its pyproject
unchanged until a separate dependency sync, so the production venv is not
rebuilt by a code merge). The
`beautifulsoup4` used by KR `wisereport.py` arrives transitively — declare it if
you keep KR vendors. **`certifi`** (transitive via `requests`) is required by the
stdlib-`urllib` vendors — `dataflows/net.py:default_ssl_context` builds their TLS
context from certifi's CA bundle so reddit/stocktwits work on macOS installs
whose OS CA bundle isn't linked; keep certifi if you vendor those vendors.

**Per-provider LangChain packages** are only needed for the provider you actually
build: keep `langchain-openai` (imported at module top of `openai_client.py`);
`langchain-anthropic` / `langchain-google-genai` are needed only if you keep those
client files (`main.py` 는 `langchain-anthropic` 이 필요하다: Claude 호출이
`anthropic_client.py` 를 쓴다). `llm_clients/` couples to **nothing** in `tradingagents`, so you can
vendor just the providers you use.

---

## 6. Subsystem reference

### orchestration — `tradingagents/graph/`
- **Purpose:** the LangGraph pipeline + the single public entry point. Pipeline
  (`setup.py`): Analysts (market→social→news→fundamentals, each with a `ToolNode`
  loop + message-clear node) → Bull/Bear debate → Research Manager → Trader →
  Aggressive/Conservative/Neutral risk debate → Portfolio Manager → END.
- **Key files:** `trading_graph.py` (`TradingAgentsGraph`, `propagate`,
  `create_run_state`, `record_decision`, `settle_pending`, `save_reports`, the
  checkpoint helpers, `_llm_for(role)` + `_llm_for_tier` resolver + client-dedup
  cache, `DEEP_ROLES`, `scrub_account_numbers`), `setup.py` (node wiring),
  `analyst_execution.py` (each analyst's `ToolNode` from its `TOOLS`),
  `conditional_logic.py` (debate/tool routing), `settlement.py` (benchmark,
  returns, `settle_pending`), `reflection.py` (`Reflector`), `checkpointer.py`
  (opt-in SQLite resume). State: `agents/state.py:AgentState`.
- **Public API:** `TradingAgentsGraph`, `DEEP_ROLES`, `ROLE_KEYS`.
- **Deps:** `langgraph`, `langgraph-checkpoint-sqlite`. **Couples to:** `agents`,
  `dataflows` (`run_config`/`set_config`, `safe_ticker_component`,
  `normalize_symbol`, `get_closes`), `llm_clients`, `decision_log`, `reporting`.

### agents — `tradingagents/agents/`
- **Purpose:** the LLM agent "nodes" + Pydantic decision schemas + `@tool`
  wrappers + render helpers. Factory pattern: `create_X(llm) -> node(state) -> dict`.
- **Public API:** `create_{market,sentiment,news,fundamentals}_analyst`,
  `create_{bull,bear}_researcher`, `create_{aggressive,conservative,neutral}_debator`,
  `create_{research_manager,trader,portfolio_manager}`, `create_msg_delete`,
  `AgentState`/`InvestDebateState`/`RiskDebateState`, schemas
  (`ResearchPlan`/`TraderProposal`/`PortfolioDecision`/`SentimentReport`),
  `render_*` helpers, `bind_structured`/`invoke_structured_or_freetext`, the data
  `@tool`s, `build_instrument_context`, `build_position_block`,
  `RATINGS_5_TIER`/`parse_rating`/`is_review`.
- **Key files:** `__init__.py` (re-export surface), `schemas.py`, `structured.py`,
  `context.py` (identity, language, position and portfolio blocks), `state.py`,
  `rating.py`, `tools.py`, the `analysts/` + `managers/` + `researchers/` +
  `risk_mgmt/` + `trader/` node modules.
- **Deps:** `langchain-core`, `langgraph`, `pydantic>=2`. **Couples to:**
  `dataflows.router.route_to_vendor` (all tool data access), `dataflows.config`,
  `dataflows.vendors` (identity lookup, fails open; the sentiment analyst's
  Reddit/StockTwits fetch), `graph` (owns the tool loop).
- **Embed note:** structured agents render typed instances back to a **fixed
  markdown shape** — don't bypass the `render_*` helpers; downstream (rating
  parser, memory log, reports) parse that shape.

### dataflows — `tradingagents/dataflows/`
- **Purpose:** market-data access layer. Two-level vendor router
  (`router.route_to_vendor`) maps six categories → configured vendors, returning
  LLM-ready markdown/CSV. Vendor modules live in `vendors/` (`yahoo/`,
  `alpha_vantage/`, `sec_edgar`, `fred`, `polymarket`, `reddit`, `stocktwits`); the
  fork's KR vendors (`naver_news`, `opendart_*`, `wisereport`, `naver_discussion`)
  sit at the package top level. A leaf subsystem.
- **Public API:** `router.route_to_vendor`/`get_vendor`/`get_category_for_method`,
  `vendors.yahoo.snapshot.build_verified_market_snapshot`,
  `config.set_config`/`get_config`/`run_config`/`initialize_config`,
  error types in `errors.py` (`VendorError`/`NoMarketDataError`/`VendorRateLimitError`…;
  the KR vendors raise the `NoMarketDataError` subclass `VendorOutOfScopeError` for a
  non-KR ticker, which the router passes over so the covering vendor's verdict —
  e.g. Yahoo's `DATA_UNAVAILABLE` outage — reaches the agent),
  `symbols.normalize_symbol`/`crypto_base`/`safe_ticker_component`,
  `kr_utils.is_kr_ticker`/`to_krx_code`, `vendors.yahoo.ohlcv.load_ohlcv`/`yf_retry`,
  `vendors.reddit.fetch_reddit_posts`/`vendors.stocktwits.fetch_stocktwits_messages`,
  `ticker_resolver.resolve_query`/`looks_like_ticker`, `net.get_scrubbed`/`default_ssl_context`.
- **Deps:** `pandas`, `yfinance`, `stockstats`, `requests`, `python-dateutil`;
  `beautifulsoup4` (KR wisereport only, transitive). Reddit/StockTwits/OpenDART are
  **stdlib-only**.
- **Couples to:** `default_config` (HARD, one import in `config.py`) —
  vendor or replace. Soft/lazy: `agents.context.resolve_instrument_identity`.

### llm_clients — `tradingagents/llm_clients/`
- **Purpose:** `create_llm_client(provider, model, base_url=None, **kwargs)` →
  `BaseLLMClient`; `.get_llm()` reads the API key from env and returns a configured
  LangChain chat model. Providers: `anthropic`; `google`; `azure`; `bedrock`;
  `vertex_gemini`/`vertex_anthropic`/`vertex_grok`; every other key goes to
  `OpenAIClient` through the OpenAI-compatible registry
  (`openai_client.py:OPENAI_COMPATIBLE_PROVIDERS` — `openai`, `xai`, `deepseek`,
  `qwen`, `glm`, `minimax`, `openrouter`, `mistral`, `kimi`, `groq`, `nvidia`,
  `ollama`, `openai_compatible`, …). `build_llm_kwargs(config)` turns a config into
  the client kwargs. The `role_models` multi-model resolver lives in
  `graph/trading_graph.py`, not here.
- **Public API:** `create_llm_client`, `build_llm_kwargs`, `BaseLLMClient.get_llm`,
  `normalize_content`, the provider-string keys, `get_api_key_env`/`PROVIDER_API_KEY_ENV`,
  `get_model_options`/model catalog, `vertex_auth` helpers.
- **Deps:** `langchain-core` (always); `langchain-openai` (module-top in
  `openai_client.py`); others per kept file; `[vertex]`/`[bedrock]` lazy.
- **Couples to:** **NOTHING** in `tradingagents` — pure leaf. Vendors cleanest.

### config_cli — `tradingagents/default_config.py` + `cli/`
- **Purpose:** the config surface + entry scripts. `default_config.py` =
  programmatic path; `cli/` = interactive Typer path: `main.py` (the app: bare
  `tradingagents` = `analyze`, plus `backtest`), `prompts.py` (questions),
  `selections.py` (the selection flow, Vertex/KR choices), `run.py` (builds the
  config, applies presets, streams the graph, writes reports), `display.py`,
  `prefs.py` (last-run answers), `presets.py`, `report_meta.py` (report header).
- **Public API:** `DEFAULT_CONFIG`, `get_config`/`set_config`,
  `apply_vertex_multimodel_config`/`apply_vertex_single_model_config` (presets),
  `write_report_tree`, `build_report_header`, `run_analysis`/`app` (CLI).
  `news_region_for_ticker`.
- **Deps:** `typer`, `questionary`, `rich`, `python-dotenv`, `requests`,
  `langchain-core` (all effectively CLI-side). **Embed note:** a host app skips
  `cli/` and builds `DEFAULT_CONFIG.copy()` + overrides itself.

### runtime_footprint (cross-cutting)
See §4 — the consolidated env / filesystem / network / global-state surface.

---

## 7. Internalization checklist

1. **Copy** `tradingagents/` (the four subpackages plus the top-level
   `default_config.py`, `decision_log.py`, `reporting.py`, `portfolio.py`;
   `backtest.py` only for grid backtests). Add `cli/` only for the interactive UI
   or `main.py`.
2. **Pin deps** from §5; drop the declared-but-unused packages only after
   confirming your routed features don't need them. Add `[vertex]`/`[bedrock]`
   only if used.
3. **Handle `.env` ordering** — load env before importing `default_config`
   (keep `tradingagents/__init__.py` or replicate its dotenv load).
4. **Redirect the home tree** — set `TRADINGAGENTS_CACHE_DIR` to a path your app
   owns; decide whether the decision log / checkpoints belong in your data model.
5. **Provide credentials** — set the provider API-key env var for your
   `llm_provider` (or ADC for Vertex) + any routed data-vendor keys.
6. **Isolate per tenant** — `propagate()` already scopes its config per run; give
   concurrent tenants distinct cache dirs and memory-log paths (or separate
   processes).
7. **Drive it:** `TradingAgentsGraph(config).propagate(ticker, date)`. Consume
   `final_state` (structured reports, `portfolio_decision_obj`) and/or the
   `signal` string (`REVIEW` is not a tradeable rating).
8. **Keep the render seam** — if you extend decision agents, render typed schemas
   to the existing markdown shape (don't bypass `render_*`).

> When the public surface changes (the `propagate` signature, a config key, an
> entry point), update this file — external consumers rely on it.
