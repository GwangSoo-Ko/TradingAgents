# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Common commands

Install (Python ≥ 3.10):
```bash
pip install .            # editable: pip install -e .
```

Run the framework:
```bash
tradingagents                                  # interactive CLI (a bare command runs the `analyze` callback)
tradingagents --checkpoint                     # opt-in LangGraph resume from per-ticker SQLite
tradingagents --clear-checkpoints              # wipe ~/.tradingagents/cache/checkpoints/*.db first
tradingagents --portfolio book.json            # size decisions against a caller portfolio (holdings + cash)
tradingagents backtest NVDA,AAPL --start 2026-01-05 --end 2026-03-30   # score past decisions over a date grid
python -m cli.main                             # equivalent to running the CLI from source
python main.py TICKER [DATE]                   # the alpha-pulse runner (직접 Anthropic API 의 계층형 Claude, ANTHROPIC_API_KEY; Korean, KR vendors)
python swing_main.py entry TICKER [DATE] [--quant-only] [--historical] [--dev] [--trace N]   # swing pipeline (see "Swing pipeline")
python swing_main.py entry 005930.KS --quant-only   # P1: deterministic quant-only shadow plan (LLM 0)
python swing_main.py entry 005930.KS   # P2: LLM ENTRY (shadow unless TRADINGAGENTS_SWING_LIVE=entry)
python swing_main.py manage TICKER POSITION_ID [DATE] [--dev] [--trace N]   # P3: deterministic MANAGE over the stored ENTER
python swing_main.py settle [DATE] [--trace N]
python swing_main.py backtest 005930.KS,000660.KS --start 2026-09-01 --end 2026-09-30 [--llm]   # P4A: operator-only backtest (alpha-pulse never runs it)
```

Tests (pytest config in `pyproject.toml`, `testpaths = ["tests"]`):
```bash
pytest                                  # full suite — runs without API keys or network (conftest stubs them)
pytest -m unit                          # markers: unit / integration / smoke
pytest tests/test_memory_log.py -k append   # single test
TZ=Asia/Seoul python3.11 -m pytest -q   # the production runtime (alpha-pulse runs Python 3.11 in KST)
pytest tests/swing tests/swing_contract   # the swing pipeline (offline; also runs on Python 3.10)
```

Claude 스모크(실호출, 각각 작은 호출 2개; 둘 다 `--dry-run` 은 키 없이 오프라인으로 요청 쌍만 출력).
`scripts/smoke_anthropic_thinking.py` 는 main.py 의 것이다: `main.build_config()` 의 실제 블록으로
빠른 계층과 PM 심판을 fork 의 `NormalizedChatAnthropic` 으로 만든다(max_tokens 32000 비스트리밍,
thinking adaptive, `output_config.effort`, 심판은 `tool_choice` auto 구조화 호출).
`scripts/smoke_swing_anthropic.py` 는 같은 직접 API 로 swing 의 정확한 블록을 swing resolver 를 거쳐
빠른 호출 하나와 깊은 구조화 호출 하나로 확인한다; swing P2 그림자 게이트 전에 한 번 돌린다:
```bash
ANTHROPIC_API_KEY=... python scripts/smoke_anthropic_thinking.py [--dry-run]
ANTHROPIC_API_KEY=... python scripts/smoke_swing_anthropic.py [--dry-run]
```
`scripts/smoke_vertex_thinking.py` 는 Vertex 공급자(`VertexAnthropicClient`, ADC 인증; 기본 프로젝트
없음)가 만드는 요청 꼴을 따로 확인하는 스크립트로 남아 있다(main.py·swing 과 무관).

Docker (multi-stage; runtime image is `python:3.12-slim` with non-root `appuser`):
```bash
cp .env.example .env                                    # add API keys first
docker compose run --rm tradingagents                   # default
docker compose --profile ollama run --rm tradingagents-ollama  # local models
```

## Architecture

This is a LangGraph-orchestrated multi-agent pipeline. The single entry point is `TradingAgentsGraph.propagate(company_name, trade_date, asset_type="stock", portfolio=None)` in `tradingagents/graph/trading_graph.py`, which returns `(final_state, signal)` — `signal` is a 5-tier rating or `"REVIEW"` when the decision has no readable rating. A future or non-`YYYY-MM-DD` `trade_date` raises `ValueError` before any model call (`_validate_trade_date`). `propagate()` runs inside `dataflows.config.run_config(self.config)`, a per-run scope over the process-wide `set_config` copy that the CLI stream path still reads. `create_run_state()` builds the initial state and `record_decision()` logs the result; `propagate()` and the CLI (`cli/run.py`) both go through them.

**Embedding this package in another project (vendoring):** see `docs/INTEGRATION.md` — the external-consumer integration guide (public surface, module boundaries + dependency direction, full config-key reference, runtime footprint, dependency footprint, internalization checklist). Keep it in sync when the public API (`propagate` signature, config keys, entry points) changes.

### Pipeline (`tradingagents/graph/setup.py`)

Selectable analysts run sequentially, each looping with its `ToolNode` and a message-clear node before passing to the next:

```
Analysts (market → social → news → fundamentals)
   → Bull / Bear Researcher debate (max_debate_rounds)
   → Research Manager (deep LLM, structured output)
   → Trader (quick LLM, structured output)
   → Aggressive / Conservative / Neutral risk debate (max_risk_discuss_rounds)
   → Portfolio Manager (deep LLM, structured output) → END
```

Each analyst module declares its data tools as `TOOLS` (`agents/tools.py`); `graph/analyst_execution.py` turns them into the analyst's `ToolNode`. The sentiment analyst fetches its sources before calling the model and has no tools.

State threads through `AgentState` (`tradingagents/agents/state.py`), a `MessagesState` extension carrying per-section reports, two debate sub-states, `final_trade_decision`, `portfolio_decision_obj` (the PM's typed decision), `past_context` (memory-log injection), `portfolio_context` (caller portfolio) and `position_context` (alpha-pulse account snapshot). langgraph silently drops keys a node returns that the schema does not declare. Conditional routing (debate continuation, tool calls vs. clear) lives in `graph/conditional_logic.py`.

Two LLM tiers: `quick_thinking_llm` for analysts/researchers/risk debaters/Trader, `deep_thinking_llm` for Research Manager and Portfolio Manager. Every node gets its LLM from `TradingAgentsGraph._llm_for(role)`, which falls back to these tiers when `role_models` leaves the role unset (see below).

### Structured-output decision agents (v0.2.4, #434)

Research Manager, Trader, and Portfolio Manager use `llm.with_structured_output(Schema)` and return typed Pydantic instances from `tradingagents/agents/schemas.py`. **The provider-specific mode matters** and is encoded in the agent factories: `json_schema` (OpenAI/xAI/DeepSeek/Qwen/GLM), `response_schema` (Gemini), tool-use (Anthropic), `function_calling` (OpenAI default to silence noisy `PydanticSerializationUnexpectedValue` warnings from langchain-openai's Responses-API parser).

**Claude never forces the tool call (직접 API 와 Vertex 모두).** Claude Opus / Sonnet 5.5 and 5.6 answer a forced `tool_choice` (`{"type": "tool"}` / `"any"`, what `ChatAnthropicVertex.with_structured_output` — 그리고 thinking 이 없을 때 `ChatAnthropic.with_structured_output` — sends) with a 400, and native structured outputs (`output_config.format`) fail on `PortfolioDecision` with "Grammar compilation timed out". 그래서 `NormalizedChatAnthropic`(공급자 `anthropic`, main.py 의 것)과 `NormalizedChatAnthropicVertex` 둘 다 mixin 하나 `llm_clients/claude_structured.py:ClaudeStructuredOutput` 을 LangChain 기반 클래스 앞에 둔다; 그 `with_structured_output` 이 `auto_tool_structured_output` 이다: the schema bound as the only tool with `tool_choice="auto"`, an answer-through-the-tool instruction appended, one re-ask when a reply carries no call, then `Schema.model_validate` on the call's arguments (a validation error raises at once — the fail-closed coercers still decide). The alpha-pulse contract harness answers a forced tool call on those models with the API's 400, so a path that forces one fails the suite.

**A Claude tool turn keeps its blocks.** `NormalizedChatAnthropic.invoke` flattens content to text only when the reply calls no tool. A reply with `tool_calls` keeps the blocks as received, because the analyst's tool loop sends it back and the API wants every thinking block of the turn in order (dropping some or reordering is a 400). `claude_structured` (and swing `reask_once`) and the debug print read such a reply as text. Don't edit, trim or rebuild messages inside a tool loop, and keep the analysts' system prompt and tool list the same across the loop. The other providers still flatten every reply.

`agents/structured.py:invoke_structured_or_freetext` returns `(markdown, obj)` — `obj` is `None` on the free-text fallback. Render helpers (`render_research_plan`, `render_trader_proposal`, `render_pm_decision`) turn the Pydantic instance back into the legacy markdown shape so the rest of the system (memory log, CLI display, saved reports) keeps working unchanged. **Don't bypass the render helpers** — downstream consumers expect that exact shape. The PM's typed object is `portfolio_decision_obj`, which `main.py` prints as the `TRADE_PLAN_JSON:` line. Its plan numbers are fail-closed (`_coerce_plan_float`: only placeholders become `None`, an unreadable number fails the whole decision); upstream's salvaging `_coerce_optional_float` applies to `TraderProposal` only.

`tradingagents/agents/rating.py:parse_rating` reads the rating from rendered markdown — no extra LLM call. The first line that opens with a `Rating:` label wins (so a rating the prose quotes later does not), else the last label, else a single rating word, else `REVIEW`. `process_signal()` and the memory-log tag use it; `main.py` prints the PM's typed rating when it has one. The 5-tier scale (Buy/Overweight/Hold/Underweight/Sell) is used by Research Manager and Portfolio Manager; Trader keeps 3-tier (Buy/Hold/Sell).

### LLM client factory (`tradingagents/llm_clients/`)

`create_llm_client(provider, model, base_url, **kwargs)` dispatches to a client class. Imports are lazy so test collection doesn't pull heavy SDKs.

- `anthropic` → `AnthropicClient`, `google` → `GoogleClient`, `azure` → `AzureOpenAIClient`, `bedrock` → `BedrockClient`
- `vertex_gemini` / `vertex_anthropic` / `vertex_grok` → `vertex_clients.py` (see below)
- everything else → `OpenAIClient` through the OpenAI-compatible registry (`OPENAI_COMPATIBLE_PROVIDERS` in `openai_client.py`: `openai`, `xai`, `deepseek`, `qwen`, `glm`, `minimax`, `openrouter`, `mistral`, `kimi`, `groq`, `nvidia`, `ollama`, `openai_compatible`, …)

**`backend_url` default is `None`** so each provider falls back to its native endpoint. Setting an OpenAI URL globally previously leaked into Gemini and produced malformed requests — never hardcode a provider URL in `DEFAULT_CONFIG`.

Provider-specific kwargs for the tier LLMs come from `llm_clients/factory.py:build_llm_kwargs(config)`: `google_thinking_level`, `openai_reasoning_effort`, Claude 노브 `anthropic_effort` / `anthropic_max_tokens` / `anthropic_thinking`(`anthropic` 과 `vertex_anthropic` 에 같은 규칙, 아래 참고), `temperature`, `llm_max_retries`, `max_tokens`. `AnthropicClient.get_llm` 은 `effort` 를 ChatAnthropic 의 `effort` 필드로 넘기고(요청에서 `output_config.effort`, langchain-anthropic 1.5.6) `thinking` 약식을 `{"type": …}` 로 감싼다. ChatAnthropic 은 SDK 클라이언트를 `timeout=None` 으로 만들어 SDK 의 비스트리밍 "Streaming is required" 가드(SDK 기본 timeout 에서 ~21.3k 토큰)가 32000 토큰 요청을 막지 않는다(`tests/test_anthropic_direct.py` 가 고정). Model catalog (CLI options + validation source of truth) is `llm_clients/model_catalog.py`.

### Multi-model debate via Vertex Model Garden (v0.2.6)

`role_models` (config; default `None` = current quick/deep tier behavior) maps a
graph role to its own `{"provider","model"[,"location",...]}`. The resolver lives
in `trading_graph.py` (`_llm_for(role)` + client dedup keyed on
`(provider, model, location, kwargs)`); `GraphSetup` calls `llm_for(role)` per node
(node factory signatures unchanged). `DEEP_ROLES = {research_manager,
portfolio_manager}`; all other roles default to the quick tier.

Three Vertex providers (`tradingagents/llm_clients/vertex_clients.py`, lazy SDK
imports): `vertex_gemini` (`ChatVertexAI`), `vertex_anthropic`
(`ChatAnthropicVertex`, uses `model_name=`), `vertex_grok` (`ChatOpenAI` against the
Vertex `endpoints/openapi` URL with a Google OAuth token as `api_key`). Auth is
Google ADC/service-account — **no vendor API key** (`vertex_auth.py`). Install the
optional deps with `pip install -e ".[vertex]"`.

Enable from the CLI by picking **"Vertex Model Garden (multi-model debate)"** as the
provider; it applies `cli/presets.py:VERTEX_DEBATE_PRESET` (judges=Claude, debaters
diversified across Gemini/Claude/Grok, analysts+trader=Gemini) and prompts for the
GCP project + location (기본 프로젝트 없음: `GOOGLE_CLOUD_PROJECT` 가 있으면 미리 채우고,
없으면 빈 칸에서 시작). Required env: `GOOGLE_CLOUD_PROJECT`,
optional `GOOGLE_CLOUD_LOCATION` (default `global`), and ADC via
`gcloud auth application-default login` (or `GOOGLE_APPLICATION_CREDENTIALS`). It also
works non-interactively via `TRADINGAGENTS_LLM_PROVIDER=vertex_model_garden` +
`GOOGLE_CLOUD_PROJECT`. **main.py 는 더는 Vertex 에서 돌지 않는다**: 그 Claude 블록(같은 모델·effort·thinking·max_tokens)은 운영자의
`ANTHROPIC_API_KEY` 로 직접 `anthropic` 공급자에서 돈다 — import 경로에 GCP 프로젝트·ADC·
`[vertex]` extra 가 없다. main.py 는 `backend_url` 을 `None` 으로 고정한다(`_base_url_for` 는
`vertex_*` 에만 None 을 주므로, 그러지 않으면 `TRADINGAGENTS_LLM_BACKEND_URL` 이
`ChatAnthropic` 의 base_url 이 되어 요청과 키가 그리로 간다; 계약 시험이 고정).
Vertex 공급자는 CLI 프리셋과 `role_models` 용으로 계속 지원한다.
**`vertex_anthropic` thinking-config is wired** (직접 `anthropic` 공급자도 같은 노브를 같은
규칙으로 받는다): config knobs
`anthropic_effort`, `anthropic_max_tokens`, `anthropic_thinking` (env
`TRADINGAGENTS_ANTHROPIC_{EFFORT,MAX_TOKENS,THINKING}`; also per-role in `role_models`)
are computed in `build_llm_kwargs` (tier path) / `_provider_kwargs_for` (role path) and
translated by `VertexAnthropicClient.get_llm` — `max_tokens` direct, `effort`→`output_config.effort`,
`thinking` (`"adaptive"`/`"disabled"` shorthand or a dict)→`model_kwargs.thinking`.
`anthropic_max_tokens` wins over the generic `max_tokens`. All
opt-in (unset ⇒ ChatAnthropicVertex defaults, incl. `max_tokens` 4096). `vertex_gemini`/
`vertex_grok` thinking-config stays deferred (they forward only sampling kwargs).
Don't remove the vendor-direct providers — they stay for single-model runs.

For users without an Anthropic/xAI API key, two CLI options run the **whole
pipeline on a single Vertex-hosted model** (no vendor key, ADC auth): **"Vertex
Model Garden — Claude (claude-opus-5-5)"** and **"Vertex Model Garden — Grok
(xai/grok-4.3)"**. Their provider key IS the real `vertex_anthropic` /
`vertex_grok` client key; `cli/presets.py:VERTEX_SINGLE_MODELS` maps it to the
fixed model and `apply_vertex_single_model_config` sets `llm_provider` +
quick/deep think models + project/location with `role_models` unset (the normal
single-model path). They also work non-interactively via
`TRADINGAGENTS_LLM_PROVIDER=vertex_anthropic|vertex_grok` + `GOOGLE_CLOUD_PROJECT`.
The multi-model preset's Grok role also uses `xai/grok-4.3`. The CLI flow lives in
`cli/selections.py` (prompts) and `cli/run.py` (applies the presets before the graph is built).

### Account context (alpha-pulse)

Two separate channels. `position_context` is the alpha-pulse account snapshot
(env `TRADINGAGENTS_POSITION_CONTEXT` JSON, read in `create_run_state` when
`position_context_from_env` is on — `main.py` pins it on, the interactive CLI and
`backtest` switch it off); **only the
Portfolio Manager reads it** (`agents/context.py:build_position_block`, Founding
Thesis included), and `record_decision()` scrubs its figures from the archived
memory-log copy (`scrub_account_numbers`). `portfolio_context` is upstream's caller
portfolio (`--portfolio` / `propagate(portfolio=)`), which the Trader and risk
debaters read too. With no caller portfolio, upstream tells those agents
"Portfolio context: not provided"; `portfolio_notice_when_absent: False` (set by
`main.py`) removes that notice.

### Data vendor abstraction (`tradingagents/dataflows/`)

Tools route to vendors through `dataflows/router.py:route_to_vendor` and two-level config:
- `data_vendors` — category default (`core_stock_apis`, `technical_indicators`, `fundamental_data`, `news_data`, `macro_data`, `prediction_markets`)
- `tool_vendors` — per-tool override

Vendors live in `dataflows/vendors/` (`yahoo/`, `alpha_vantage/`, `sec_edgar`, `fred`, `polymarket`, `reddit`, `stocktwits`); the fork's KR vendors (`naver_news`, `opendart_fundamentals`, `wisereport`) sit at `dataflows/` top level, are opt-in chain members (`main.py` uses `naver,yfinance` news and `wisereport,yfinance` fundamentals) and raise `VendorOutOfScopeError` (a `NoMarketDataError`) for non-KR tickers, which the router passes over so the covering vendor's verdict (e.g. Yahoo's `DATA_UNAVAILABLE`) stands. `safe_get(..., secret=)` masks OpenDART's query-string key in logs and errors. `naver_discussion` (종목토론방) feeds the sentiment analyst when `enable_kr_discussion_sentiment` is on. The analyst tools are in `agents/tools.py`.

**Latest-close cross-check (verified snapshot).** `dataflows/vendors/yahoo/snapshot.py:build_verified_market_snapshot` (the `get_verified_market_snapshot` tool) cross-checks the primary feed's latest close against Alpha Vantage (`dataflows/vendors/alpha_vantage/stock.py:get_latest_close_on_or_before`, `TIME_SERIES_DAILY` compact, filtered `<= curr_date` so it stays look-ahead-safe). When Alpha Vantage has a more recent close than yfinance — the common case where yfinance lags the latest session (returns a NaN/missing last close) — the snapshot flags the primary feed as STALE and surfaces the newer close. Best-effort: gated by `enable_alpha_vantage_price_crosscheck` (default True; env `TRADINGAGENTS_AV_PRICE_CROSSCHECK`), needs `ALPHA_VANTAGE_API_KEY`, and returns nothing (no behavior change) without a key or on any error. yfinance stays the primary vendor — this only adds a one-call verification, not a vendor switch.

### Persistence

Two independent mechanisms, both rooted at `~/.tradingagents/` (override base dir with `TRADINGAGENTS_CACHE_DIR`):

**Decision log (always on)** — `tradingagents/decision_log.py:TradingMemoryLog`. Append-only markdown at `memory/trading_memory.md` (override with `TRADINGAGENTS_MEMORY_LOG_PATH`). `record_decision()` appends a `pending` entry at the end of each run (one entry per ticker+date). The next same-ticker run settles pending entries in `create_run_state()` via `graph/settlement.py:settle_pending`: realised return + alpha over `holding_period_days` trading days against `benchmark_map` (SPY for US, `^KS11`/`^KQ11` for `.KS`/`.KQ`), `Reflector.reflect_on_final_decision()`, then `batch_update_with_outcomes()`; a reflection error leaves the entry pending. Resolved context is injected into the Portfolio Manager prompt via `get_past_context()`. **Pending entries are never pruned**; only resolved entries respect `memory_log_max_entries`. Hard delimiter is the HTML comment `<!-- ENTRY_END -->` (cannot appear in LLM prose).

**Checkpoint resume (opt-in via `--checkpoint`)** — `graph/checkpointer.py`. Per-ticker SQLite at `cache/checkpoints/<TICKER>.db`. `thread_id(ticker, date, signature)` is a sha256 prefix over the ticker, date and run signature (analysts, debate depths, asset type, portfolio, output language, providers), so the same run resumes and anything else starts fresh. The workflow is compiled with the `SqliteSaver` only when checkpointing is enabled, and the checkpoint is cleared on successful completion.

**Reports** — `tradingagents/reporting.py:write_report_tree(final_state, ticker, save_path, *, header=None)` writes `complete_report.md` plus the per-section files. `main.py` and the CLI pass `header=cli/report_meta.py:build_report_header(...)` (company label + per-role model table).

**Token usage (`main.py` only)** — `tradingagents/llm_usage.py:LlmUsageRecorder` is a LangChain callback given to the graph as `TradingAgentsGraph(run_callbacks=[...])`, which reaches the run config only (never a client constructor), so it sees this run's chat-model requests with their LangGraph node (`metadata["langgraph_node"]`; no node = `"(unattributed)"`). After `write_report_tree`, `main.py` writes `llm_usage.json` into the report folder beside `complete_report.md` (schema `llm_usage/1`: per node `model`, `requests`, `input_tokens`, `output_tokens`, `cache_read_input_tokens`, `cache_creation_input_tokens`; `total`; `ticker`, `trade_date`; `input_tokens` is the sum `langchain-anthropic` reports, cache read and write tokens included). A reply without usage counts the request and zero tokens. The write is best effort: a failure leaves the exit code and the three stdout lines unchanged and prints one stderr line `llm_usage: <ExceptionType>`. The swing pipeline and the CLI do not write it.

The old per-agent BM25 memory (`FinancialSituationMemory`) and `reflect_and_remember()` are removed — don't re-introduce per-agent memory; everything goes through `TradingMemoryLog`.

### Swing pipeline (`swing_main.py`, `tradingagents/swing/`)

A separate short-term (2–10 session) swing pipeline, designed in
`docs/superpowers/specs/2026-10-06-swing-pipeline-design.md`; alpha-pulse runs
`python swing_main.py entry|manage|settle ...` by path and reads its stdout (contract:
`docs/INTEGRATION.md` §1c); `swing_main.py backtest` is an operator tool alpha-pulse never runs.
It shares the package and `main.py`'s LLM block, nothing else.

- **Entry point.** `swing_main.py` snapshots `os.environ` **before** `import tradingagents`
  loads `.env`, blanks every `TRADINGAGENTS_*` (env and `.env`/`.env.enterprise`), then calls
  `tradingagents/swing/runner.py:main(argv, environ=snapshot)`. Swing settings
  (`contract.SWING_ENV_NAMES`) are read only from that snapshot (`swing/config.py`); no swing
  module reads `os.environ`.
- **Runner order** (`runner.py`): platform → argv → ticker/market → env, config, clock → date →
  book → stdout firewall (fd 1 → stderr) + `SIGALRM` timeout → execute → re-validate → output
  guard → contract lines. rc 0 prints exactly 3 lines (settle and backtest: 1); rc 1/2/3 print
  nothing on stdout; rc 3 is `SWING_INPUT_ERROR: <CODE>` on stderr. `backtest` has its own path
  (`prepare_backtest`, `_run_backtest`, `_BacktestAlarm`); the entry/manage/settle path is
  untouched by it.
- **Where the contract lives.** Vocabulary, prefixes, codes, env names and rc table:
  `swing/contract.py` only (AST rules forbid redefining them elsewhere); numbers: `swing/rules.py`
  (`RULES`, `rules_hash`, no env override); tick table and price limits: `swing/quant/ticks.py`;
  emitted models: `swing/schemas.py`; book input: `swing/book.py`; golden payloads:
  `tests/swing_contract/fixtures` (generated by `python -m tests.swing_contract.golden --write`,
  never regenerated to make a test pass).
- **Isolation rules.** Nothing outside `tradingagents/swing/**`, `tradingagents/dataflows/swing_*.py`,
  `swing_main.py`, `tests/swing*` and `scripts/smoke_swing_anthropic.py` imports a swing module;
  swing never calls `set_config` (all config reads run inside `run_config`); swing writes only
  under its own roots (`<TRADINGAGENTS_RESULTS_DIR>/swing`, `<TRADINGAGENTS_CACHE_DIR>/swing`) and
  never into long-term caches, logs or the memory log; no file that existed before swing
  (baseline `1621a91`) is modified except `CLAUDE.md`, `docs/INTEGRATION.md`, `CHANGELOG.md`.
  Swing source stays Python 3.10-compatible; `tests/swing*` never skip below 3.11.
- **Status (provider switch, `CODE_VERSION = "swing-0.5.7"`).** Standard `entry TICKER [DATE]` runs the LLM
  ENTRY workflow (`swing/setup.py:build_entry_workflow`) `Swing Quant -> Swing Pre-Gate -> Swing
  Setup Analyst -> Swing Catalyst Flow Analyst -> Swing Sentiment Analyst -> Swing Long Advocate
  -> Swing No-Trade Skeptic -> Swing Trader -> Swing Risk Gate -> Swing Risk Critic -> Swing
  Portfolio Manager -> Swing Plan Validator`; only a Pre-Gate or Risk Gate refusal or a Setup,
  Trader or Risk Critic miss (a request-cap stop included) ends in the deterministic `Swing Early
  Exit`; a PM miss ends in the Swing Plan Validator.
  Setup `no_setup`, Trader `NO_TRADE` and Risk Critic `reject` are advisory and reach the Swing
  Portfolio Manager, the CIO. The agents live in `tradingagents/swing/agents/` (`llm.py` call
  helpers and the request counter, `picks.py` number-free pick schemas whose bracket ids are a
  per-run `Literal` of this run's menu, `prompts.py` the spec §4.3 blocks, one module per role
  with its §4.4 template); the
  long-term `create_sentiment_analyst` runs unmodified inside the swing wrapper
  `agents/sentiment.py`. The LLM block is `main.py`'s: provider `anthropic` (the Anthropic API direct, credential
  `ANTHROPIC_API_KEY` in the process environment), Sonnet 5.6 at `high`
  for the quick roles, Opus 5.6 at `xhigh` for `swing_portfolio_manager`, adaptive thinking,
  `max_tokens` 32000, Korean (`SwingTradingGraph._llm_for` over four borrowed
  `TradingAgentsGraph` resolver methods; a role outside `contract.SWING_ROLE_KEYS` is a
  `KeyError`). The judgement nodes (Setup, Catalyst, Trader, Risk Critic, CIO) make structured calls
  only through the shared `auto_tool_structured_output` on the swing `SingleCallTools` adapter (the
  one re-ask binds the same adapter directly) (`tool_choice` `{"type": "auto",
  "disable_parallel_tool_use": true}`): never a forced `tool_choice`, never a free-text retry of a
  judgement node. The reused sentiment node still uses
  `OneAnswerModel.with_structured_output(schema, include_raw=True)` with plain `"auto"`.
  `SwingCallCounter` counts every chat-model request against `RULES.llm_request_cap["entry"]` =
  16 (a gating node that finds the cap reached ends the run `REVIEW(LLM_BUDGET_EXCEEDED)`); the
  reused sentiment node is counted but never blocked. A gating miss (Setup, Trader, Critic, PM)
  is `REVIEW(<ROLE>_MISS)`; a Catalyst, Sentiment or debate miss only warns and drops the plan to
  the reduced tier (`TIER_REDUCED_EVIDENCE_MISS`, degraded). A reply that calls its schema tool
  more than once is a `SCHEMA_INVALID` miss, never its first call; the reused sentiment node's
  model is wrapped in `agents/sentiment.py:OneAnswerModel`, which refuses a reply with two
  schema answers (the node then takes its own free-text fallback, whose missing header is
  `HEADER_UNPARSED` -> `SENTIMENT_ANALYST_MISS`). A node that turns an exception into a miss
  (the LLM nodes, the sentiment wrapper, the debaters, the Risk Gate) or a validator that turns
  one into `VALIDATION_FAILED` (Swing Plan Validator, Swing Early Exit, Swing Manage Validator)
  names it on stderr as `[swing error] <role or node>: <code> <ExceptionType>`
  (`agents/llm.py:report_error`; the escaped message, at most 200 characters, only from
  `--trace 1`); a structured node's model miss without an exception (`NO_TOOL_CALL`,
  `SCHEMA_INVALID`, `CUT_SHORT`) writes the code-built line `[swing error] <role>: <miss_code>
  <summary>` at every trace level (`agents/llm.py:report_miss`). Since `swing-0.5.2` (spec §12.7; design
  `docs/superpowers/specs/2026-10-16-swing-cio-information-design.md`) the Swing Portfolio
  Manager is the CIO and decides every candidate the code gates passed, so on the LLM path every
  `NO_TRADE` a model decides is `decided_by: PM` (`PM_<reason>`; `SETUP_NONE`, `TRADER_*` and
  `CRITIC_REJECT` stay in the vocabulary for stored plans, no longer produced on this path).
  The Trader always names a bracket (`SwingTraderPick.bracket_id` is required for PROPOSE and
  NO_TRADE alike) and the Risk Gate checks it; a Risk Gate refusal still ends `NO_TRADE`
  (`RISK_GATE`) with no CIO call. A Critic `reject` forces the reduced tier like `reduce_risk`
  (`TIER_REDUCED_CRITIC`), and `no_setup` counts as grade C (`TIER_REDUCED_SETUP_C`)
  (`validator.forced_tier_reasons`). The CIO answers in a memo (`picks.SwingPMPick`, no numeric
  field): decision, tier, `reduced_for` (a reduced ENTER names the remaining risk from
  `contract.REDUCED_FOR_CODES`), `no_trade_reason`, `decisive_evidence`, `objections` (each with
  a source from `contract.OBJECTION_SOURCES`), `would_be_wrong_if` and `thesis`. The memo check
  runs after the parse (`portfolio_manager.memo_coverage_gaps`): a memo that skips a required
  objection (ENTER: the skeptic when its debate side spoke, each Critic concern code and each
  refusal; NO_TRADE: the advocate when its side spoke, a Trader PROPOSE and a Critic `acceptable`),
  a NO_TRADE without a reason or an ENTER whose `risk_tier` and `reduced_for` disagree is asked once
  more (since `swing-0.5.4`, the structured re-ask below) and is a `SCHEMA_INVALID` `PM_MISS` only
  when that re-ask also fails or cannot be made; a NO_TRADE's tier and `reduced_for` are moot and
  normalized. The plan record stores
  the whole memo as `pm_memo` beside `pm_thesis` and each role's advice as `recommendations`
  (standard variant only; never on stdout), and `5_decision/portfolio_manager.md` renders the
  memo. Each role reads the brief sections its instructions ask it to judge (the section tuples
  are `ROLE_INPUTS` in `agents/decision_facts.py`, which also holds `PM_SECTIONS` and
  `render_decision_facts`, the code-built facts block the CIO receives: forced tier reasons,
  resulting tier, sizing of the named bracket, execution status, node misses, each role's
  recommendation and what each role saw); the Risk Critic's concern codes are the subset
  `contract.CRITIC_CONCERN_CODES` and it no longer reads the debate. The brief also carries new
  evidence (pre-signal volume against ADV20 shares, up/down-session volume, the 250-session
  high in ATR, the signal close's ATR distance to the invalidation level) and, in
  `track_record`, the same-level retries of `swing_prior_plans` (claimed plans with a scored
  bracket -- ENTER, shadow or a NO_TRADE scored as a counterfactual; results only for taken
  plans -- of the same variant, ticker and setup kind whose entry level (the trigger, or a LIMIT
  entry's limit) lies within `rules.SAME_LEVEL_TRIGGER_ATR` ATR of tonight's over the last
  `rules.SAME_LEVEL_LOOKBACK_SESSIONS` weekdays; both are `rules.py` module constants outside
  `SwingRules`, part of `rules.backtest_constants()`). With the default
  `TRADINGAGENTS_SWING_LIVE=off` every would-be ENTER prints `NO_TRADE(ENTRY_DISABLED, …)` plus a
  non-executable `shadow` with `pm_decision: "ENTER"` (`decided_by: VALIDATOR`); KR with
  `LIVE=entry` prints the executable ENTER (in P3 `LIVE=full` is the same), and switching it on
  is an operator act after the P2 shadow gate (`tests/swing_contract/README.md`, "P3 operator
  gate"); a KR Naver quote whose `localTradedAt` is older than the signal session is
  `KR_STATUS_UNVERIFIED` at the Pre-Gate (`gates._quote_predates_signal`); US is always
  `MARKET_SHADOW_ONLY`. `entry
  --quant-only` stays the LLM-free baseline `Swing Quant -> Swing Pre-Gate -> Swing Quant Pick ->
  Swing Plan Validator`: always `NO_TRADE`, a Pre-Gate result or the quant pick as a
  non-executable `shadow` (`pm_decision: null`, `decided_by: QUANT_ONLY`) with the execution-gate
  codes `QUANT_ONLY[, ENTRY_DISABLED, MARKET_SHADOW_ONLY, HISTORICAL, DEV_MODE, TOO_LATE]`.
  Plans are claimed per `(ticker, signal_date, mode, variant)` in
  `<swing_root>/store/swing_store.jsonl` (`--dev`/`--historical` -> `store/nonrealtime.jsonl`),
  and each store file is parsed once per run (`store.StoreView`); a re-run replays the stored
  lines with no model call (`SWING_REPLAY` on stderr), and another trade date for the same
  signal session answers `NO_TRADE(ALREADY_DECIDED)`. `python swing_main.py settle [DATE]`
  bar-walks every pending claimed plan of the operational store (`swing/evaluate.py`,
  `swing/settle.py`; DATE -> cut-off DATE 21:30 KST) and appends one outcome per plan; a plan
  that still cannot be scored `rules.SETTLE_EXPIRY_GRACE_WEEKDAYS` (10) weekdays after its
  holding window is voided, never on a run that cannot fetch the market's benchmark. Every
  report section passes `reporting.neutralize_report_text`, so model prose and fetched titles
  cannot put a rating label or the long-term plan token into a report file as the long-term
  rating reader reads it (every `str.splitlines` boundary, NFKC spellings), and a lone
  surrogate is written as U+FFFD (the store keeps it as its JSON escape). `manage TICKER
  POSITION_ID [DATE]` runs the deterministic MANAGE workflow
  (`swing/setup.py:build_manage_workflow`; no `llm_for`, no model, no client: `SWING_STATS.llm`
  `requests` 0 of `RULES.llm_request_cap["manage"]` = 6) `Swing Quant ->
  Swing Manage Pre-Check -> Swing Manage Validator`. Before the firewall the runner looks the
  position's `entry_plan_id` up in the operational store (`store.StoreView.entry_plan`; the view
  is reused by `SwingTradingGraph.run_manage`): no entry plan of that id for the ticker is rc 3
  `ENTRY_PLAN_NOT_FOUND`, one that is not a standard-variant ENTER or does not validate is rc 3
  `ENTRY_PLAN_NOT_EXECUTABLE`, and a `fill_date` not after the plan's `signal_date` or after the
  date of its `stale_after` is rc 3 `BOOK_INVALID`. `tradingagents/swing/quant/manage.py` holds
  the manage arithmetic (the recovered `c_ceil`, held index sessions, R multiples, the
  `exit_before` update) and `quant/gates.py:manage_precheck` the rules: verify first
  (`DATA_UNAVAILABLE`, `DATA_STALE`, `BAR_NAN`, `PRICE_UNVERIFIED`, `QUANT_ERROR`,
  `SESSIONS_MISMATCH` -> `REVIEW` by `MANAGE_RULES`), then the forced rules in
  `contract.FORCED_CODES` order (-> `EXIT`, `NEXT_OPEN`, 100), else `HOLD [NO_CHANGE]` whose
  `exit_before` only moves earlier (`EVENT_UNAVOIDABLE` when the new reaction date is on or
  before the next weekday). The Naver basic forces `ALERT_OR_HALT` only on a recorded halt value
  (`gates.KR_BASIC_HALT_STOP_NAMES` / `KR_BASIC_HALT_TRADABLE_STATUSES`, empty in P3); a missing
  field, a quote older than the signal session or any other value is a degraded HOLD with
  `KR_STATUS_UNVERIFIED`. `validator.py:materialize_manage` raises `ForcedExitError` (rc 1,
  nothing written) for a forced EXIT it cannot build and turns any other failure into
  `REVIEW(VALIDATION_FAILED)`; under `--dev` a computed HOLD or EXIT becomes `REVIEW(DEV_MODE)`
  with `shadow_action` (a computed REVIEW stays as computed), written to `nonrealtime.jsonl`. A
  same-night re-run replays; another trade date for the same signal session answers
  `REVIEW(ALREADY_DECIDED)`. The report holds `4_manage/precheck.md` and `5_decision/manage.md`.
  Every swing report file (each section file and `complete_report.md`, entry and manage, and the
  minimal report of an `ALREADY_DECIDED` answer) ends with `reporting.TIER_WORDS_LINE`, a fixed
  line naming all five long-term tier words with no label, so the long-term single-tier-word
  fallback of `agents/rating.py:extract_rating` never reads a rating from it (a manage EXIT's
  "sell 100%" read as Sell before); since P4A `neutralize_report_text` also wraps a tier word
  written after a rating label anywhere in a line in backticks (`reporting.LABEL_ANYWHERE_RE`, a
  copy of the long-term regex pinned by a drift test), so all three long-term reader passes read
  `REVIEW` from every swing report file, and the autouse fixture
  `tests/swing/conftest.py:_no_swing_report_reads_as_a_rating` checks every test's report tree.
  P4A's F1 rule: a KR signal-day bar outside the KRX daily band of its base price (since
  `swing-0.5.3` Naver's `basePrice(D)` on the verified path, the previous stock close on the
  fallback path; `ticks.in_daily_band`: one tick of margin above, at least the tick size at the
  base below, which also holds the draft limit formula's limit-down close; the formula is pinned
  to the published KRX pairs by `tests/swing/test_limits_published.py`) is `PRICE_UNVERIFIED`
  (ENTRY checks the open, high,
  low and close at the Pre-Gate, MANAGE the close); a MANAGE night whose only failure is that
  band (`gates._band_only`) skips `STOP_BREACHED`/`INVALIDATION_CLOSE` and still runs the
  non-price forced rules (`EXIT` with `forced_by`, `[PRICE_UNVERIFIED, …]` in contract order,
  degraded, claimed), else `REVIEW [PRICE_UNVERIFIED]`. Every KR list-source status but OK is
  unverified (`gates.source_unverified`). `python swing_main.py backtest TICKERS --start DATE
  --end DATE [--llm]` (`tradingagents/swing/backtest.py:run_swing_backtest`) runs a date-major
  grid of historical ENTRY cells (quant-only; with `--llm` also the standard cell, refused as
  `CONTAMINATED_PRE_CUTOFF` before 2026-07-01, an `LLM_ERROR` breaker after 3 cells) at live
  level off and with no book into `<swing_root>/backtest/<backtest_id>/` (`backtest_id` hashes the
  request, `rules_hash`, `CODE_VERSION` and `rules.backtest_constants()`): a run store whose
  dates are settled before their cells, a `cells.jsonl` ledger (`ALREADY_IN_SWING`,
  `CONTAMINATED_PRE_CUTOFF`, `CELL_TIMEOUT`; only the run's own lines count,
  `backtest.run_ledger`), forward-only resume under a run lock (a grid that gained a date before
  what the directory holds, or a `manifest.json` that is not the request's identity, stops the
  run),
  `summarize_swing` into `summary.json`/`summary.md`, a seed-fixed random-entry baseline, and one
  `SWING_BACKTEST_JSON:` stdout line (`schemas.SwingBacktestSummary`). Its sources are
  `quant/builder.py:BacktestSources` (an exact-response memo of the Naver basic, notice and news
  pages, a DART range memo, US earnings and identity once per ticker); non-realtime ENTRY builds
  page the KOSCOM notices up to `rules.HISTORICAL_NOTICE_MAX_PAGES` (10), mark an incomplete KR
  news fetch `PARTIAL`, expect a historical US session from the index frame and end the US news
  window on the ET date before `as_of`'s (the US entry session follows `as_of`). No `SwingRules`
  field changed (`rules_hash` `0dca08ac3a8a`); the P4A numbers are `rules.py` module constants
  outside it. Since `swing-0.5.1` (spec §12.6, after the first real-model run refused every ENTER
  as `PM_DATA_DOUBT`) the Swing PM's brief also holds the trend, setup, event, flow, status and
  disclosure sections, and since `swing-0.5.2` every section but `manage`. A setup now has the line
  `invalidation: after the fill, a close below X exits at the next open (signal close C, d ATR
  above/below it)` (or `none for this setup`) and the line `score terms: ... = N[, capped at 100|,
  floored at 0]`; the scanner-conditions line `every {KIND} candidate passed (scanner
  conditions: ...): ...` and, since `swing-0.5.6`, the limits line precede the values line
  (`evidence:` before `swing-0.5.6`); the bracket table has 12 columns with
  `invalidation (close below, from the fill)` right after the stop; a historical run's data
  status carries one `STRUCTURAL (historical run)` line naming the sources that are missing on
  every historical run (not a signal, no reason to lower confidence or the tier), which the Trader
  (since `swing-0.5.5`), the Risk Critic and the CIO prompts repeat through
  `prompts.structural_gaps_note`.
  Since `swing-0.5.3` (P4B-2, spec §12.8; design
  `docs/superpowers/specs/2026-10-20-kr-bar-verification-design.md`) every KR stock bar is
  verified against Naver and wrong bars are corrected (`quant/kr_bars.py`: `verify`, never
  raising; `verify_with` for settle and backtest). Naver is the daily list (raw KRX rows with
  `basePrice`, page cap `rules.KR_DAILY_LIST_MAX_PAGES` 8), the KRX minute bars (the signal
  session's regular bar, cut at 15:40, ~7 sessions kept) and the adjusted chart (corporate-action
  dates and factors only); the three loaders and the bar store are in
  `dataflows/swing_naver.py` (`get_kr_daily_list`, `get_kr_minute_bars`, `get_kr_adjusted_chart`,
  `load_kr_bar_store`, `save_kr_bar_store`), reached through `QuantFetchers.kr_daily` /
  `kr_daily_store` (`None` = not configured: today's Yahoo-only rules, which every existing fake
  keeps). Genuine KRX mid-price highs and lows since 2025-03-04 (`ticks.is_kr_midpoint`,
  `ticks.kr_price_shape_ok`) pass when Naver confirms them. Two frames: `raw` (corrected KRX
  prices; cross-check, tick history, band, `locked`, day-1 limits) and `adj` (earlier rows scaled
  by Naver base-price factors of events on or before the signal session; indicators, brackets,
  brief, MANAGE, settle walk), with `adj(D) = raw(D)`. A failed or empty list, an incomplete list
  (`list_incomplete`; `UNCOVERED` is recorded only for rows older than the listing start and for
  in-span sessions the list lacks), an unconfirmable corporate action or an unusable chart is the
  fallback path (`bars_path` `NAVER_FALLBACK`, `bars_detail` names the cause, also in
  `SWING_STATS` `source_detail.kr_daily`): the Yahoo frame under the stricter Yahoo-only tick
  rule; a missing minute answer blocks only D (`SIGNAL_BAR_UNVERIFIED`; `BARS_UNVERIFIED` for the
  strict window; `source_detail.kr_daily` `minute_unavailable`), and so does a realtime D minute
  bar whose high or low lies outside D's list row. Verification reads the last 800 days before
  `as_of` (`kr_bars.FRAME_LOOKBACK_DAYS`, `lookback_frame`), whatever start the same-day bar
  cache has. Settle runs the same `verify_with` (the `live_bars` refetch of an expired plan
  included) and anchors `adj` at its own `as_of`; a fallback is `KrBarsUnavailableError`: the
  plan stays pending as an error and is never expiry-voided (P-11; stderr `swing settle: <ticker>
  <plan_id>: KrBarsUnavailableError: <detail>`, which on the live-refetch path names the first
  fetch's exception). Every runner `settle` (`hold_unconfirmed_signal_bar`, any DATE) also keeps
  a KR plan pending when Naver could not confirm the signal-session bar (`<detail>`
  `SIGNAL_BAR_UNVERIFIED`: a failed minute request, no D list row, a failed check, no later list
  session); the backtest engine does not. Settle asks `kr_daily` once per distinct pending KR
  ticker and stops after `rules.SETTLE_KR_DAILY_BREAKER` (2) consecutive transport failures
  (`naver_down`). A plan claimed on a fallback night can later void as `VOID_CORP_ACTION` if a
  verified settle sees a corrected signal bar. The operational KR bar store
  `<swing_cache>/kr_bars/<SAFE_TICKER>.json` is written only by `entry`/`manage` without
  `--dev`/`--historical` and by `settle` with no DATE or today's DATE (`persist_kr_bars`); a
  `--dev` realtime ENTRY or MANAGE reads it but never writes it, and `--historical`, `backtest`
  and `settle <earlier DATE>` neither read nor write it. A failed store write never fails the
  run: `entry`/`manage` record it in `source_detail.kr_bars_store`, `settle` writes one stderr
  line `swing settle: kr_bars_store <ExceptionType>`. Backtest: `BacktestSources` wraps
  `kr_daily` only when the base has one (kept per ticker only for a complete list with its chart;
  `kr_daily_store` is `None`), `SWING_STATS` `requests` has a `naver_daily` counter, and
  `random_baseline` verifies once at its own `as_of` (its last 800 days) and draws on `adj`; the
  list pages from today, so only KR cells more than about a year before the run date take the
  fallback path (`list_incomplete`). The plan
  record has a `kr_bars` key (the audit summary, `None` on `ALREADY_DECIDED` records), the report
  `1_quant/kr_bars.md` (ENTRY) or `4_manage/kr_bars.md` (MANAGE) exists only when `bars_path` is
  set, and the LLM brief gets one `data_status` line. No `SwingRules` field changed (`rules_hash`
  `0dca08ac3a8a`, the four new numbers, `SETTLE_KR_DAILY_BREAKER` included, are `rules.py`
  module constants in `_BACKTEST_CONSTANT_NAMES`), no stdout field, code, prefix or rc moved,
  and the golden fixtures stayed byte-identical. After a correction the delayed cross-check is
  Naver against Naver (design §5.14 #14).
  Since `swing-0.5.4` (P4B-3, spec §12.9; design
  `docs/superpowers/specs/2026-10-22-swing-structured-miss-design.md`) every structured miss of a
  judgement node leaves a cause and the first-reply failures that used to end a night are
  prevented (diagnostics and prevention only: no stdout field, code, prefix or rc, `rules_hash`
  `0dca08ac3a8a` and the golden fixtures unchanged). (1) One schema call per reply: the node's
  model is wrapped in `SingleCallTools`, which limits the model to one tool use per reply
  (`disable_parallel_tool_use` refuses nothing; the two-call guard remains). (2) One
  structured re-ask: a single call that fails pydantic validation, in a first reply the helper
  did not already re-ask, and a CIO memo that fails `memo_coverage_gaps`, are asked once more
  with a code-built English correction (`agents/miss_detail.py`: the field path and its
  requirement, or only the missing objection sources; never a model value or message and never a
  decision), when the node's budget allows, at most 2 requests per node on every path (the
  helper's own prose re-ask and this re-ask are never both used), and the re-asked answer is the
  node's answer whatever its CIO decision (`first_decision` records a changed one). A cut-short
  reply, a reply with two calls, an exception and a spent budget are not re-asked. (3) Enum folding:
  the six enum fields (`overall_grade`, `decision`, `verdict`, `risk_tier`, `catalyst_bias`,
  `flow_bias`) accept a value that, after trim, space or hyphen to `_` and `casefold`, equals the
  field's own `Literal` value (`picks.fold_token`; no translation, synonym or partial match);
  `no_trade_reason` and `concern_codes` stay lenient (an unknown value is `other`), `reduced_for`
  keeps `enum_token` and bracket ids keep `normalize_id`. (4) The cause: a miss or a re-ask adds an
  optional `detail` (none on a first-call `LLM_ERROR` or `LLM_BUDGET_EXCEEDED`) to the node's
  `swing_llm_log` entry (`schema_calls`, `stop_reason`, `output_tokens`, `errors` as `loc:type`,
  `memo_gaps`, `reask`, `reask_skipped`; code-built, no model text), which reaches the store
  record's `llm.misses` (`{role, miss_code[, detail]}`), a new `llm.reasks` (`{role, detail}`,
  present only for a node answered after a re-ask), `SWING_STATS.llm` and the `--trace 1` node
  line (`reask=<kind>`: `validation`, `memo` or `no_call`); a clean node keeps today's exact shape.
  `--trace 2` also prints each schema call's arguments as sorted JSON under the `[swing raw]
  <role>` header, the only place model text reaches stderr.
  Since `swing-0.5.5` (P4B-4, spec §12.10) the Swing Trader also reads the brief's `data_status`
  and `kr_status` (`trader.TRADER_SECTIONS`, in the CIO's order), so it checks the after-market
  price, price limits, designations and notices the No-Trade Skeptic argues from and the source
  status its `data_doubt` reason judges; on a historical run its rationale line ends with
  `STRUCTURAL_GAPS_NOTE` and the Trader's own `trader.TRADER_STRUCTURAL_RULE` (the absence rule
  does not apply to those sources or to what they leave blank: no confidence cut, not a
  weakness, left out of the rationale; `TRADER_KR_QUOTE_CLAUSE` names the after-market price
  only when the brief's `kr_quote` source is `NOT_PIT`, so a US build gets the rule without it).
  With the shared note alone, on the `no_trade_reason` line, the live Trader still cut its
  confidence for them on 41 of 46 P4B-1 nights; moved to the rationale line with the rule, 3 of
  46. Prompt only: no stdout field, code, prefix or rc, `rules_hash` `0dca08ac3a8a` and the
  golden fixtures unchanged; the CIO's "What each role saw" Trader line follows the tuple.
  Since `swing-0.5.6` (P4B-5, spec §12.11) the brief states in code what the roles had misread
  (on 45 P4B-1 CIO memos, 29 wrong claims in 19 memos, which decided 5 of them): the
  pre-signal volume line prints D−5..D−1 oldest to newest with the order named, and a new line
  `pre-signal volume trend (code): D−3→D−1 rising|falling|mixed (...); k of n sessions above
  ADV20` (`brief.volume_trend_text`, at the shown precision); each setup's score terms are split
  into `score terms every {KIND} candidate earns (not evidence)`, `score terms beyond the
  scanner, this stock's own (evidence for this one)` and `score term from tonight's {INDEX}
  regime (the same for every candidate on {INDEX} tonight; ...)` (`brief.scanner_guarantees_term`: the base always, the range10 term for a BREAKOUT,
  relative strength STRONG under a RESTRICTED gate; the gate term is the night's regime of the
  ticker's benchmark index, named in the line), the scanner line says passing is not evidence but
  the margin can be, a
  new `how far inside the scanner limits (evidence): ...` line gives that margin against the
  `RULES` limits (`brief.scanner_headroom`), and the setup's `evidence:` line is now `values the
  scanner and the score read:`. The Setup, Advocate and CIO prompts read these lines (the CIO:
  guaranteed items are not evidence, the regime term is about tonight, the volume trend is stated
  as the code words it, and a role's numbers, session order or trend word that differ from the
  brief are corrected, while a level reading the numbers support is no difference). Prompt
  and brief text only: no stdout field, code, prefix or rc, `rules_hash` `0dca08ac3a8a`, the
  `brief_digest` and the golden fixtures unchanged.
  Since `swing-0.5.7` swing's Claude calls go to the Anthropic API direct, with the same block as
  `main.py` (provider `anthropic`, `swing/config.py` `_PROVIDER`; the two judge roles
  `swing_portfolio_manager` and `swing_position_reviewer` carry it in `role_models`). The process
  environment must hold `ANTHROPIC_API_KEY`; no GCP project, ADC or `[vertex]` extra is
  involved, and `vertex_project` / `vertex_location` stay `None` config keys. Models, efforts,
  adaptive thinking, `max_tokens` 32000, Korean and the structured-call path are unchanged. The
  operator smoke is `scripts/smoke_swing_anthropic.py`. No stdout field, code, prefix or rc,
  `rules_hash` `0dca08ac3a8a` and golden fixtures changed.
  On the signal night (seen at 22:3x KST) Naver's trend payload has the newest row's flows but
  `"-"` in both `closePrice` and `compareToPreviousClosePrice`: `swing_naver.parse_trend` reads
  that pair as `None` on the newest row only (`FlowRow` close fields are `int | None`; anywhere
  else, or in one field alone, it is still a `ValueError`), and `kr_crosscheck` gives that row
  no pair, like a missing D row, while `d_row_present` stays true (before, the whole source was
  `UNAVAILABLE` and every realtime KR ENTRY was `PRICE_UNVERIFIED`; `CODE_VERSION` unchanged).
  The runner moves yfinance's sqlite caches to
  `<swing_cache>/yfinance` (`configure_yfinance_cache`, §2.8 step 5) before any yfinance use;
  `tests/swing/conftest.py` restores the location after each swing test. Tests never call a
  model: in-process tests script it with `tests/swing/_fake_llm.py` (it patches
  `tradingagents.graph.trading_graph.create_llm_client`), and subprocess scenarios pass
  `swing_llm` in `swing_spec.json`, which runs `swing_main`'s steps in library mode with the
  alpha-pulse fake LLM (`tests/swing_contract/_bootstrap_swing.py`). Their data comes from a
  library-level fake data layer (`tests/swing_contract/_fake_swing_data.py`; fixtures
  regenerated by `python -m tests.swing_contract.fixtures.gen_swing_fixtures --write`).

## Conventions to preserve

- **All `open()` calls pass `encoding="utf-8"` explicitly.** This is the Windows cp1252 fix from v0.2.4 (#543, #550, #576). The earlier process-level approach in v0.2.2 didn't actually take effect.
- **Tickers used as path components must go through `safe_ticker_component()`** (`dataflows/symbols.py`) — see `_log_state` and `checkpointer._db_path`. This is the patch from #618.
- **Exchange-qualified tickers** (`7203.T`, `BRK.B`, `.HK`, `.L`, `.TO`) must round-trip unchanged through prompts and tool calls. `build_instrument_context()` in `agents/context.py` enforces this in prompts.
- **Only `tradingagents/dataflows/` imports vendor libraries (`yfinance`)** — enforced by `tests/test_layering.py`. Agents reach data through the router or `agents/context.py`.
- **`output_language`** applies to every agent whose output reaches the saved report (analysts, researchers, debaters, Research Manager, Trader, Portfolio Manager) via `get_language_instruction()`.
- **`risk_manager` was renamed to `portfolio_manager`** in v0.2.2 — match the file/role naming when adding code.
- Cache and log dirs live under `~/.tradingagents/` (not the project dir) — this is the Docker permissions fix (#519).
- Test fixtures in `tests/conftest.py` stub all provider API keys with `placeholder`, blank every `TRADINGAGENTS_*` setting, keep CLI prefs in `tmp_path`, and refuse network access (`_no_network` for sockets, `_no_curl_network` for curl_cffi/yfinance) unless a test is marked `integration`. Tests should not require real keys; stub the model by monkeypatching `create_llm_client` where it is used (e.g. `tradingagents.graph.trading_graph.create_llm_client`).
