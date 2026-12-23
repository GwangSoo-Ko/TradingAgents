# Changelog

All notable changes to TradingAgents are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
Changes that need action when upgrading are listed first in their release.

## [Unreleased]

Fork additions (not yet in an upstream release).

### Changed — 업그레이드 때 조치 필요

- **`main.py` 와 swing 의 Claude 가 Opus 5.6 / Sonnet 5.6 이 되었다.** 심판(`main.py` 의
  Research / Portfolio Manager, swing 의 `swing_portfolio_manager`·`swing_position_reviewer`)은
  `claude-opus-5-6` effort `xhigh`, 나머지는 `claude-sonnet-5-6` `high` 다. effort·adaptive
  thinking·`max_tokens` 32000 은 그대로이고, `CODE_VERSION`·`rules_hash`·표준 출력 필드·코드·
  접두·rc 도 바뀌지 않았다. **Claude Opus 5.6 은 30일 데이터 보관이 필요하다**(무보관(ZDR)은
  자격이 있는 조직만; 맞지 않으면 API 가 요청을 거절한다). swing 의
  `VERIFIED_EFFORT_PAIRS` 는 5.6 짝 둘로 바뀌고 5.5 짝은 빠졌다. CLI 카탈로그의 `anthropic`
  은 5.6 을 맨 위에 두고, 5.5 이름은 메뉴에서 빠지지만 설정에 적으면 경고 없이 돈다. Vertex
  프리셋(`vertex_anthropic`)과 `scripts/smoke_vertex_thinking.py` 는 5.5 그대로다.
  - **분석가의 도구 루프가 생각 블록을 돌려보낸다**(직접 `anthropic` 공급자만). 도구 호출이
    든 응답은 받은 블록을 그대로 두어 같은 루프의 다음 요청에 순서대로 싣는다. 앞서는 전부
    빼서 모델이 그 추론을 잃었다(5.5 도 같았다). **입력 토큰이 그만큼 는다.** 다른 역할의
    요청에는 실리지 않는다. 체크포인트 서명에 출력 언어와 공급자가 들어가, 둘 중 하나를
    바꾼 재실행과 이 변경 전에 남은 체크포인트는 처음부터 다시 돈다. 서명에 모델 이름과 코드·
    파이썬 버전은 없다: `--checkpoint` 로 돌다 도구 루프 중간에 멈춘 실행을 모델이나 라이브러리
    버전을 바꾼 뒤 이으면 400 이 되풀이될 수 있다. 그때는 `--clear-checkpoints` 로 지우고(모든
    종목의 체크포인트가 지워진다) 처음부터 돈다. `main.py` 는 `TRADINGAGENTS_CHECKPOINT_ENABLED`
    를 주지 않으면 켜지 않는다(alpha-pulse 는 `false` 로 고정한다).
  - 실측(2026-12-23, 서버 판 anthropic 1.2.0 · langchain-anthropic 1.7.0): 스모크 둘과 005930.KS
    장기 분석 한 판, 요청 22번 모두 200(`end_turn` 9 · `tool_use` 13). Opus 출력 최대 6,958 /
    32,000 토큰. 도구 턴 응답 6개의 블록 순서 4가지(`tool_use` 만 · 생각 → `tool_use` · 생각 → 글
    → `tool_use` · 생각 둘 → `tool_use`)에서 다음 요청이 받아들여졌다. 구조화 네 역할은 모두
    `tool_use` 로 답했다. 공백뿐인 글 블록이 생각 블록 앞에 오는 응답은 22번 중 0번이었다 — 나오면
    그 분석 한 건이 400 으로 실패한다(조용히 틀리지 않는다). `redacted_thinking` 과 도구 호출
    중간에 잘린 응답은 나오지 않아 확인하지 못했다. swing 은 스모크의 작은 호출 둘만 쟀고 전체
    실행은 재지 않았다.
- **`main.py` 의 Claude 호출이 Vertex 에서 직접 Anthropic API 로 옮겨졌다.** `main.build_config()` 의 계층 공급자와 role_models 두 심판(Research /
  Portfolio Manager)이 `anthropic` 이 되었다. **운영자는 `ANTHROPIC_API_KEY` 를 줘야 한다**
  (환경 변수 또는 `.env`). `GOOGLE_CLOUD_PROJECT`·ADC·`[vertex]` extra 는 main.py 에 더는
  필요 없다(import 경로에 없음을 확인). 모델(심판 `claude-opus-5-5` effort `xhigh`, 나머지
  `claude-sonnet-5-5` `high`)·adaptive thinking·`anthropic_max_tokens` 32000·한국어·KR
  벤더는 그대로다. `pyproject.toml` 은 바뀌지 않았다(`langchain-anthropic` 은 원래 기본
  의존성). 보고서 머리의 모델 표 공급자는 `anthropic`, 분석 모드 태그는 `multimodel` 로
  보인다. alpha-pulse 계약 시험은 같은 강도로 직접 경로(진짜 `ChatAnthropic` + 가짜
  전송층 재생)를 고정한다. main.py 는 `backend_url` 을 `None` 으로 고정한다: Vertex
  공급자에는 쓰이지 않던 `TRADINGAGENTS_LLM_BACKEND_URL`(환경 변수나 cwd 와 그 위의
  `.env`)이 직접 공급자에서는 모든 Claude 요청과 API 키를 그 엔드포인트로 보냈을 것이다.
  엔드포인트를 바꾸는 것은 SDK 노브 `ANTHROPIC_API_URL`·`ANTHROPIC_BASE_URL`·
  `LANGSMITH_GATEWAY` 뿐이다.
- **직접 `anthropic` 공급자도 `anthropic_max_tokens`·`anthropic_thinking` 을 받는다**
  (전에는 `anthropic_effort` 만). `vertex_anthropic` 과 같은 규칙: 전용 상한이 일반
  `max_tokens` 보다 우선, thinking 의 `"adaptive"`/`"disabled"` 약식은 `{"type": …}`.
  `TRADINGAGENTS_ANTHROPIC_{MAX_TOKENS,THINKING}` 을 이미 설정해 두고 직접 API 를 쓰던
  설정이라면 이제 그 값이 적용된다. effort 는 ChatAnthropic 의 `effort` 필드로 넘어가
  요청의 `output_config.effort` 가 된다(langchain-anthropic 1.5.6 에서 요청 본문으로 확인).
  ChatAnthropic 은 SDK 클라이언트를 `timeout=None` 으로 만들어, SDK 의 비스트리밍
  "Streaming is required" 가드가 32000 토큰 요청을 막지 않는다(시험으로 고정).
- **직접 API 의 구조화 출력도 tool 호출을 강제하지 않는다.** `NormalizedChatAnthropic` 이
  Vertex Claude 와 같은 `claude_structured.ClaudeStructuredOutput` mixin 을 쓴다(전에는
  `ChatAnthropic.with_structured_output` 이 thinking 없이 tool 을 강제해 5.5 모델에서 400).
- **CLI 의 Vertex GCP 프로젝트 질문에 기본값이 없다.** `GOOGLE_CLOUD_PROJECT` 가 없으면
  하드코딩된 프로젝트 ID 를 미리 채우던 것을 없앴다: 빈 칸에서 시작해 입력을 요구한다.
- **Swing Anthropic API direct (`swing-0.5.7`).** swing 의 Claude 호출이 `main.py` 와 같이 직접
  Anthropic API 로 간다: `swing/config.py` 의 `_PROVIDER` 가 `vertex_anthropic` 에서
  `anthropic` 이 되어 `llm_provider` 와 두 심판 역할(`swing_portfolio_manager`,
  `swing_position_reviewer`)의 `role_models` 공급자가 `anthropic` 이다. **운영자는 swing 하위
  프로세스에 `ANTHROPIC_API_KEY` 를 줘야 한다**(프로세스 환경 변수; `GOOGLE_CLOUD_PROJECT`·ADC 는
  필요 없다). 모델(Sonnet 5.5 `high`, 심판 Opus 5.5 `xhigh`)·adaptive thinking·`max_tokens`
  32000·한국어는 그대로이고, 구조화 호출은 같은 `auto_tool_structured_output` 으로
  `tool_choice` 를 강제하지 않는다. `vertex_project`·`vertex_location` 은 계속 `None` 인 설정
  키다. 운영자 스모크는 `scripts/smoke_swing_vertex.py` 에서 `scripts/smoke_swing_anthropic.py`
  (`ANTHROPIC_API_KEY=... python scripts/smoke_swing_anthropic.py [--dry-run]`)로 바뀌었다. 표준
  출력 필드·코드·접두·rc, `rules_hash` `0dca08ac3a8a`, 골든 픽스처는 그대로이고
  `CODE_VERSION` 만 `swing-0.5.7` 로 올랐다.

### Changed

- **`main.py` 가 보고서 폴더에 `llm_usage.json` 을 남긴다.** `Report saved:` 가 가리키는
  `complete_report.md` 와 같은 폴더에 역할(그래프 노드)별 `requests`·`input_tokens`·
  `output_tokens`·`cache_read_input_tokens`·`cache_creation_input_tokens`·`model` 과 `total`,
  `ticker`·`trade_date` 를 담은 JSON(스키마 `llm_usage/1`)이다. `input_tokens` 는
  `langchain-anthropic` 이 캐시 읽기·쓰기 토큰을 포함해 낸 합이다. 기록기
  `tradingagents/llm_usage.py:LlmUsageRecorder` 는 새 생성자 인자
  `TradingAgentsGraph(run_callbacks=[...])` 로 그래프 실행 설정에만 붙는다(클라이언트
  생성자에는 넘어가지 않는다). 쓰기 실패는 종료 코드와 stdout 세 줄을 바꾸지 않고 stderr 에
  `llm_usage: <예외 타입>` 한 줄만 남긴다. swing 과 CLI 는 쓰지 않는다.
- **Swing brief wording (`swing-0.5.6`, P4B-5).** On 45 P4B-1 real-model CIO memos the CIO
  made 29 wrong claims about the brief in 19 memos, and the errors decided 5 memos: it read the newest-first
  pre-signal volume list as time order (a falling D−3..D−1 written as "rising", mostly copied
  from the setup report), and it called the regime gate, relative strength STRONG and the
  closeness to the 250-session high "scanner conditions every candidate passes". The brief now
  prints the volume sessions oldest to newest with a code-stated trend and count above ADV20,
  splits each setup's score terms into those every candidate earns, the stock's own and the
  night's market regime, and gives the margin inside the scanner limits; the Setup, Advocate and
  CIO prompts read these lines. Pre-registered live re-run of the whole ENTRY workflow on 28
  stored states (before → after, side-blind judges), round 2: wrong CIO volume-trend claims
  11 → 0, wrong scanner/score claims 10 → 2, load-bearing wrong claims 18 → 1 (target 0, missed:
  the CIO once used the new "the brief is right" rule against a correct level reading), wrong
  setup-report volume-trend claims 7 → 0; no miss. A post-review fix made the `mixed` gloss true
  and narrowed the CIO sentence; the shipped code's check run gave 11 → 2, 10 → 0, 18 → 2 and
  7 → 0 with no miss, both misses on one recurring candidate ("volume did not pick up" on a
  rising trend), and was kept by the user. Prompt and brief text only: no payload field, code, prefix
  or rc changed; `rules_hash` and the goldens unchanged; `CODE_VERSION` → `swing-0.5.6` (spec
  §12.11).
- **Swing Trader inputs (`swing-0.5.5`, P4B-4).** The Swing Trader must answer the No-Trade
  Skeptic's strongest objection with evidence, but it did not get the brief's KR status section
  the Skeptic argues from (after-market price, price limits, designations, exchange notices), nor
  the data status its `data_doubt` reason judges. On the 46 P4B-1 real-model nights that gap
  changed no decision, but the Trader cut its confidence on all 46 for the gaps every historical
  run has (no after-market price, the sentiment stub, news `PARTIAL`), because only the Risk
  Critic and the CIO were told those are structural. The Trader now reads `data_status` and
  `kr_status` and, on a historical run, the structural-gaps note plus a Trader sentence that
  takes those sources out of the absence rule (live re-measure on the 46 states: confidence cuts
  for them 41/46 with the note alone, 3/46 with the note moved to the rationale line and the
  sentence; no miss; no wrong KR-status fact; 2 of 46 Trader recommendations changed). Prompt only: no payload
  field, code, prefix or rc changed; `rules_hash` and the goldens unchanged; `CODE_VERSION` →
  `swing-0.5.5` (spec §12.10).
- **Swing structured-answer misses (`swing-0.5.4`, P4B-3).** A real-model run ended a night
  `REVIEW [CRITIC_MISS]` and left only `{"role", "requests": 1, "miss_code": "SCHEMA_INVALID"}`,
  so the cause could not be told. The five structured judgement nodes (Setup, Catalyst, Trader,
  Risk Critic, CIO) now bind one schema call per reply (`tool_choice` `{"type": "auto",
  "disable_parallel_tool_use": true}` through a swing adapter around the shared helper), ask once
  more with a code-built correction when a single call fails validation or the CIO memo skips a
  required objection (at most 2 requests per node), and fold enum case, space and hyphen
  spellings onto the field's own values. A judgement-node miss (other than a provider error or a
  budget stop) or re-ask leaves a code-built `detail` (`loc:type` errors, schema-call count, stop
  reason, tokens, missing memo sources) in the store record's `llm.misses` and a new
  `llm.reasks` and in `SWING_STATS`; a model miss without an exception also writes one
  `[swing error] <role>: <miss_code> <summary>` line at every trace level, and a re-asked node's
  `--trace 1` line ends `reask=<kind>`; `--trace 2` also prints the schema-call arguments. No model text reaches a record, a report or stdout; a
  gating miss still ends `REVIEW(<ROLE>_MISS)` with no order. No payload field, code, prefix or
  rc changed; `rules_hash` and the goldens unchanged; `CODE_VERSION` → `swing-0.5.4` (spec §12.9).
- **Swing KR bar verification (`swing-0.5.3`, P4B-2).** `PRICE_UNVERIFIED` blocked up to
  27% of KR nights, mostly on genuine KRX mid-price highs and lows (real prints since
  2025-03-04) and on Yahoo errors the recent-20-bar check never saw (date-clustered wrong
  closes, a missing session, collapsed volumes, wrong back-adjustment factors). Every KR stock
  bar is now checked against Naver (the raw daily list, the KRX minute bars, the adjusted
  chart) and wrong bars are corrected; confirmed mid-price highs and lows pass. The corrected
  `raw` frame feeds the KR checks and an as-of-adjusted `adj` frame (Naver base-price factors of
  corporate actions on or before the signal session) feeds the indicators, brackets, MANAGE and
  the settle walk, so ENTRY, MANAGE, `settle` and `backtest` read the same bars. On realtime runs
  the signal session is taken from the KRX minute bars (non-realtime runs: the list open, the
  `basePrice(D+1)` close, the list high and low as bounds), and the daily band and
  `LIMIT_LOCKED` base is Naver's `basePrice(D)`. A Naver outage falls back to the Yahoo-only
  rules (the blocking side); a `settle` night on the fallback path leaves the plan pending and
  never expiry-voids it, and settle stops asking Naver after 2 consecutive transport failures. A
  failed minute request only blocks the signal session: ENTRY/MANAGE refuse it as
  `PRICE_UNVERIFIED` and an operational `settle` keeps the plan pending. KR backtest cells more
  than about a year before the run date take the fallback path; pick a grid within a year.
  Verified regular bars are kept in `<swing_cache>/kr_bars/` by operational realtime runs only;
  plan records gain `kr_bars`, KR reports `kr_bars.md`, and the brief one `data_status` line.
  Three Naver URLs are new. No payload field, code, prefix or rc changed; `rules_hash` and the
  goldens unchanged; `CODE_VERSION` → `swing-0.5.3` (spec §12.8).
- **Swing CIO (`swing-0.5.2`, P4B-1).** The first real-model runs showed a Swing Portfolio
  Manager that saw only half of the candidates (a Trader `NO_TRADE` or a Risk Critic `reject`
  ended the run), refused or approved all of them, and judged with a brief that did not hold
  what the roles' instructions asked them to weigh. The PM is now the CIO. Setup `no_setup`,
  Trader `NO_TRADE` and Risk Critic `reject` are advice: only the Pre-Gate, the Risk Gate, a
  gating miss or the request cap ends a run, and every other candidate reaches the CIO, so
  every LLM-path `NO_TRADE` a model decides is `decided_by` `PM`. The Trader always names a
  bracket, the CIO answers in a code-checked memo (decision, tier, `reduced_for`, objections
  answering each concern and refusal, `would_be_wrong_if`; a skipped objection is
  `REVIEW [PM_MISS]`) stored as `pm_memo` with each role's `recommendations`, and the CIO sees
  the whole brief, the analysts' texts and a code-built facts block. Each role now reads the
  brief sections its instructions ask it to judge, the prompts state the executed rules
  (the invalidation exit included), and the brief gains pre-signal volume, distance to the
  250-session high, the invalidation distance and same-level retries. The backtest summary
  compares each role's recommendation with the CIO decision. `rules_hash`, payload fields,
  codes and goldens unchanged; `CODE_VERSION` → `swing-0.5.2` (spec §12.7).
- **Swing PM brief (`swing-0.5.1`, after the first real-model run).** The first runs of the
  swing ENTRY on Claude and real data (three September KR breakouts) ended `NO_TRADE`
  `[PM_DATA_DOUBT]` every time: the Swing Portfolio Manager was told to weigh the setup, the
  stop structure and the catalysts and flows but saw only the header, regime and track record,
  so it could not check any figure the analysts cited. Its brief now also holds the `trend_rs`,
  `setups`, `events`, `kr_flow`, `kr_status` and `disclosures` sections, and a setup's brief
  line reads `invalidation after the fill (close below)` (a BREAKOUT's invalidation can sit
  above the signal close, and the debaters and the PM read that as an inconsistency).
  `CODE_VERSION` → `swing-0.5.1`; `rules_hash`, payload fields and goldens unchanged (spec
  §12.6).
- **`main.py` runs Claude Opus 5.5 / Sonnet 5.5 on Vertex** (`claude-opus-5-5` for the
  Research and Portfolio Managers at effort `xhigh`, `claude-sonnet-5-5` at `high` for
  every other role), with `anthropic_max_tokens` 32000. Measured live on Vertex: Opus 5.5
  at effort `max` spent the whole 20000-token cap on thinking in every judge call (no
  tool call, so no `TRADE_PLAN_JSON`); at `xhigh` the judges used 11-13k tokens and the
  Sonnet 5.5 bear researcher at `high` reached 19.4k. The CLI's Vertex presets follow.
- **Vertex Claude structured output never forces the tool call.** Opus 5.5 / Sonnet 5.5
  answer a forced `tool_choice` with a 400, which is what
  `ChatAnthropicVertex.with_structured_output` sends; native `output_config.format`
  fails on `PortfolioDecision` ("Grammar compilation timed out").
  `llm_clients/claude_structured.py` binds the schema as the only tool with
  `tool_choice="auto"`, tells the model to answer through it, re-asks once on a prose
  reply, and treats a reply that stopped at `max_tokens` or `refusal` as a miss (no
  re-ask; a possibly truncated plan is never validated). The alpha-pulse contract
  harness answers a forced tool call on those models with the API's 400.

### Added

- **Swing pipeline P4A (backtest, P3 backlog).** `python swing_main.py backtest
  TICKER[,TICKER...] --start DATE --end DATE [--llm]` is the operator backtest of the swing spec
  (§6.6; alpha-pulse never runs it): a date-major grid of historical ENTRY cells (quant-only;
  with `--llm` also the standard cell, refused as `CONTAMINATED_PRE_CUTOFF` before 2026-07-01,
  and stopped after 3 consecutive `LLM_ERROR` cells) at live level off and with no book, into a
  run-private directory `<swing_root>/backtest/<backtest_id>/` (`backtest_id` hashes the
  request, `rules_hash`, `CODE_VERSION` and `rules.backtest_constants()`). Every date is settled
  before its cells, a ticker with an open plan is skipped (`ALREADY_IN_SWING`), complete cells
  never run again (forward-only resume under a run lock; a timed-out cell is `CELL_TIMEOUT`; a
  grid that gained a date before what the directory holds, or a `manifest.json` that is not the
  request's identity, stops the run; only the run's own ledger lines count), and
  `summarize_swing` scores the run into `summary.json` / `summary.md` (decisions, the stage
  funnel, fills, R, MAE/MFE, alpha, sleeve PnL, the counterfactual EV per rejecting stage, the
  quant-only vs LLM pairing over the cells the standard path decided (a standard `REVIEW` is no
  decline), a seed-fixed random-entry baseline that counts a halted-day or inf bar as
  `no_bracket`, eleven not-point-in-time labels); stdout is one `SWING_BACKTEST_JSON:` line.
  The sources are memoized per run (`quant/builder.py:BacktestSources`: the Naver basic,
  notice and news pages by exact request and US earnings and identity once per ticker, where a
  failed call, an empty Naver page and an unexpected Naver answer are never memoized, so the
  next cell asks again; and a DART range memo with the live caps emulated, where a failed
  prefetch (an exception or an `UNAVAILABLE` list) is stored, fetched again once before each
  date's settle until that date's first transport failure, and served as stored to each date's
  cells while it stays failed, fail closed as `DISCLOSURES_UNVERIFIED`). New module
  `tradingagents/swing/backtest.py`; non-realtime ENTRY builds page the KOSCOM notices up to 10
  pages, mark an incomplete KR news fetch `PARTIAL`, expect a historical US session from the
  confirmed index frame and end the US news window on the ET date before `as_of`'s (its 21:30
  KST `as_of` precedes the US entry session, whose articles the Catalyst analyst would otherwise
  read). P3 backlog: a KR signal-day bar
  outside the KRX daily band of the previous close is `PRICE_UNVERIFIED` (ENTRY checks the open,
  high, low and close; MANAGE the close), and a MANAGE night whose only failure is that band
  still runs the non-price forced rules (`EXIT` with `forced_by`, `[PRICE_UNVERIFIED, …]`,
  degraded) instead of a `REVIEW` that would drop a 정리매매 night's exit (P3 backlog F1); every
  KR list-source status but `OK` is unverified, also when two sides merge (P3 backlog P3-06);
  the slow `.env` sweep runs its per-name runs on a thread pool, 76 s → 22 s (P3 backlog M15); a
  tier word after a rating label anywhere in a swing report line is backticked, so every
  long-term reader pass reads `REVIEW` from every swing report file, and a suite-wide fixture
  checks every test's tree (P3 backlog label-anywhere); the precheck report prints `(existing:
  unknown)` for an unreadable `exit_before` (K20), a manage replay without its book refuses
  loudly (K23), and the harness copies its LLM roles (K26). No `SwingRules` field, golden or
  payload field changed; `CODE_VERSION` → `swing-0.5.0` (`rules_hash` `0dca08ac3a8a` and the
  golden fixtures unchanged).
- **Swing pipeline P3 (KR executable ENTRY, deterministic MANAGE).** `python swing_main.py
  manage TICKER POSITION_ID [DATE]` runs the deterministic MANAGE workflow of the swing spec
  (§2.3, §3.14) with no model call: `Swing Quant` (manage mode) → `Swing Manage Pre-Check` →
  `Swing Manage Validator`. Before the firewall the runner looks the position's `entry_plan_id`
  up in the operational store (rc 3 `ENTRY_PLAN_NOT_FOUND` / `ENTRY_PLAN_NOT_EXECUTABLE`, and
  `BOOK_INVALID` for a `fill_date` not after the plan's signal session or after its
  `stale_after`); the Pre-Check verifies the data first (a data `REVIEW` by `MANAGE_RULES`),
  then applies the forced rules in order (`STOP_BREACHED`, `INVALIDATION_CLOSE`,
  `ALERT_OR_HALT`, `LANDMINE`, `CORP_ACTION`, `TIME_STOP` → `EXIT` `NEXT_OPEN` 100), otherwise
  `HOLD` with an `exit_before` that only moves earlier (`EVENT_UNAVOIDABLE` when a new event
  cannot be exited before). New module `tradingagents/swing/quant/manage.py`; the quant builder
  gains a manage mode (no news, no US identity); the Naver basic forces a halt only on a
  recorded halt value (none recorded yet), anything else is a degraded HOLD with
  `KR_STATUS_UNVERIFIED`; a forced EXIT that cannot be built raises `ForcedExitError` (rc 1,
  empty stdout, nothing written); `--dev` wraps a computed HOLD or EXIT as `REVIEW(DEV_MODE)`
  with `shadow_action`; the report holds `4_manage/precheck.md` and `5_decision/manage.md`; a
  same-night re-run replays and another trade date answers `REVIEW(ALREADY_DECIDED)`. The KR
  executable ENTER behind `TRADINGAGENTS_SWING_LIVE=entry` is proven end to end (capability
  gates, declared entry kinds, the `NEXT_OPEN` time exit, `TOO_LATE`, the replay across the kill
  switch, the long-term overlap, `LIVE=full`); the default stays `off`, and switching it on is
  the operator gate in `tests/swing_contract/README.md`. ENTRY's Pre-Gate now refuses a Naver
  quote older than the signal session as `KR_STATUS_UNVERIFIED` (P3 review R-70); in MANAGE the
  expected session is the later of the Naver quote's date and the last confirmed index session,
  so an older quote cannot hide a stock bar the index has (`DATA_STALE`), and a `current_stop`
  the tick arithmetic cannot read (1e21) is rc 3 `BOOK_INVALID`. Every swing report file ends
  with `reporting.TIER_WORDS_LINE`, a fixed line naming the five long-term tier words with no
  label, so the long-term rating reader's single-tier-word fallback reads no rating from a swing
  report file. P2 backlog:
  no `[swing raw]` header after a caught exception (P2 backlog N-2); the Swing Plan Validator
  and the Swing Early Exit name a caught exception on a `[swing error]` line (P2 backlog N-3);
  a `--trace 1` message is cut on whole escapes (P2 backlog N-4); the reused sentiment node's
  model, wrapped in `agents/sentiment.py:OneAnswerModel`, refuses a reply with two schema
  answers, which ends as a `SENTIMENT_ANALYST_MISS` (P2 backlog C-2). `CODE_VERSION` →
  `swing-0.4.0` (`rules_hash` and the golden fixtures unchanged).
- **Swing pipeline P2 (LLM ENTRY, shadow).** Standard `python swing_main.py entry TICKER [DATE]`
  runs the LLM ENTRY workflow of the swing spec (§2.3): the P1 quant layer and Pre-Gate, then
  the Setup, Catalyst/Flow and Sentiment analysts, a one-round Long Advocate / No-Trade Skeptic
  debate, the Trader (one bracket id from the code-built menu), the deterministic Risk Gate, the
  Risk Critic and the Portfolio Manager, with every refusal through the deterministic Early
  Exit. New package `tradingagents/swing/agents/`: a structured-call helper with no free-text
  fallback, number-free pick schemas with a per-run `Literal` of the run's bracket ids, the
  spec's prompt texts and one module per role; the long-term sentiment analyst runs unmodified
  inside a swing wrapper. The LLM block is `main.py`'s (Vertex Claude Sonnet 5.5 / high, Opus
  5.5 / xhigh for the swing Portfolio Manager, adaptive thinking, `max_tokens` 32000, Korean),
  resolved through four borrowed `TradingAgentsGraph` methods; never a forced `tool_choice`; at
  most 16 model requests per run (`REVIEW(LLM_BUDGET_EXCEEDED)`), with per-role requests and
  misses in `SWING_STATS.llm`. With the default `TRADINGAGENTS_SWING_LIVE=off` every would-be
  ENTER prints `NO_TRADE(ENTRY_DISABLED, …)` with a non-executable `shadow`
  (`pm_decision: "ENTER"`); KR `LIVE=entry` prints the executable ENTER; US stays
  `MARKET_SHADOW_ONLY`. Evidence misses degrade to the reduced tier instead of stopping the run;
  standard shadows and counterfactual NO_TRADEs claim their key and are settled. Report sections
  are neutralized (`reporting.neutralize_report_text`). `manage` is still the P0 skeleton. New
  operator script `scripts/smoke_swing_vertex.py` (one quick and one deep structured call with
  swing's exact block; `--dry-run` is offline). `CODE_VERSION` → `swing-0.3.0` (`rules_hash`
  and the golden fixtures unchanged). Final-review hardening: a reply that calls its schema
  tool more than once is a `SCHEMA_INVALID` miss, never its first call; a swing LLM node, the
  sentiment wrapper, a debater or the Risk Gate that catches an exception names its type on
  stderr (`[swing error] <role or node>: <code> <ExceptionType>`, the escaped message only from
  `--trace 1`); a `VALIDATION_FAILED` past the evidence nodes keeps their miss warnings; the
  sentiment header is read only in its rendered form (score 0.0–10.0); report text is
  neutralized at every `str.splitlines` boundary and in NFKC form, a lone surrogate is U+FFFD in
  reports and its JSON escape in the store (no more rc 1); fetched notice and filing titles
  render on one line in the quant brief; an infinite close is a data code like NaN, not
  `QUANT_ERROR`; the loser of an append race reports its own LLM requests.
- **Swing pipeline P1 (deterministic quant, shadow).** `python swing_main.py entry TICKER [DATE]
  --quant-only` computes a fully deterministic quant snapshot — confirmed bars, Wilder
  indicators, index regime, relative strength, KR status/flow/notice/DART signals, earnings
  events, breakout and pullback setups, a ranked B1–B6 bracket menu and the Pre-Gate — and
  prints `NO_TRADE(QUANT_ONLY, …)` with a non-executable `shadow` bracket (or a Pre-Gate
  `NO_TRADE`), with no LLM call. New data modules `tradingagents/dataflows/swing_{bars,yahoo,
  naver,dart}.py` (own OpenDART reader with paging, own corpCode and bar caches under
  `<swing_cache>`, yfinance sqlite caches moved to `<swing_cache>/yfinance`). The store claims,
  replays and keeps quant-only and standard plans apart; `python swing_main.py settle [DATE]`
  scores pending plans by bar walk and appends outcomes. Standard entry still answers
  `REVIEW(PIPELINE_NOT_READY)`; `manage` is unchanged. `CODE_VERSION` → `swing-0.2.0`
  (`rules_hash` unchanged). Hardening: a `DATE` before 1990-01-01 is rc 3 `DATE_INVALID`;
  a too-deeply nested book, an absurd `current_stop` magnitude or a
  `TRADINGAGENTS_LLM_MAX_RETRIES` past Python's integer-string limit is rc 3
  (`BOOK_INVALID` / `CONFIG_INVALID`) instead of a crash; caller text in a
  `SWING_INPUT_ERROR` detail is escaped (`!r`) so it cannot start another line; and a
  `SystemExit` or other `BaseException` (except `KeyboardInterrupt`) inside the run is rc 1.
- **Swing pipeline P0 (contract freeze).** A separate short-term swing pipeline
  (`docs/superpowers/specs/2026-10-06-swing-pipeline-design.md`) with its own entry point
  `python swing_main.py entry|manage|settle`, package `tradingagents/swing/` and contract
  (`docs/INTEGRATION.md` §1c): the stdout lines `SWING_DECISION:` / `SWING_PLAN_JSON:` /
  `SWING_MANAGE_JSON:` / `SWING_REPORT_SAVED:` / `SWING_SETTLE_JSON:`, rc 0/1/2/3 with
  `SWING_INPUT_ERROR: <CODE>` on stderr, the `SwingEntryPlan` / `SwingManagePlan` /
  `SwingSettleSummary` models, the `TRADINGAGENTS_SWING_BOOK` input, numeric `RULES`
  (`rules_hash` `0dca08ac3a8a`) and golden fixtures frozen under
  `tests/swing_contract/fixtures`. P0 is a skeleton: every valid entry/manage request answers
  `REVIEW(PIPELINE_NOT_READY)` and settle reports zero counts, with no LLM call and no
  network. No pre-existing file changed except `CLAUDE.md`, `docs/INTEGRATION.md` and this
  changelog; `main.py`, its output and `tests/alphapulse_contract` are untouched.
- **`scripts/smoke_anthropic_thinking.py`**: main.py 블록의 직접 API 실호출 스모크
  (`ANTHROPIC_API_KEY`, 빠른 계층 일반 호출 1 + PM 심판 구조화 호출 1). `--dry-run` 은 키
  없이 요청 쌍과 본문을 출력한다.
- 모델 카탈로그의 `anthropic` 빠른 계층에 `claude-sonnet-5-5` (없으면 main.py 가 실행마다
  unknown-model 경고를 냈다).
- **`portfolio_notice_when_absent`** (default `True`). Upstream v0.5.1 tells the
  Trader, the risk debaters and the Portfolio Manager "Portfolio context: not
  provided" whenever the caller passes no portfolio. `main.py` sets it `False`:
  its account context reaches the Portfolio Manager only, through
  `TRADINGAGENTS_POSITION_CONTEXT`, so no prompt gains the notice.
- **`position_context_from_env`** (default `True`; `main.py` pins it `True`) gates
  reading `TRADINGAGENTS_POSITION_CONTEXT` into a run. The interactive CLI and
  `backtest` switch it off (see Fixed).
- CI runs its Python 3.11 lane with `TZ=Asia/Seoul`, the production runtime of
  `main.py`; in-repo tests now pin what that runner's consumer reads (date forms,
  the result lines after a debug trace, the `TRADE_PLAN_JSON` shape, every role's
  model and effort, the account reaching the Portfolio Manager only through the
  real graph).
- **Vertex Claude thinking/effort/max_tokens are now wired.** `vertex_anthropic`
  previously ran at `ChatAnthropicVertex` defaults (max_tokens 4096, no thinking).
  New opt-in config knobs `anthropic_effort`, `anthropic_max_tokens`,
  `anthropic_thinking` (env `TRADINGAGENTS_ANTHROPIC_{EFFORT,MAX_TOKENS,THINKING}`;
  also per-role in `role_models`) are computed in
  `llm_clients.factory.build_llm_kwargs` (tier LLMs) /
  `TradingAgentsGraph._provider_kwargs_for` (`role_models`) and translated by
  `VertexAnthropicClient.get_llm` — `max_tokens` direct, `effort` →
  `output_config.effort`, `thinking` (`"adaptive"`/`"disabled"` shorthand or a
  dict) → `model_kwargs.thinking`. Unset ⇒ unchanged defaults. The interactive
  CLI (Step 8) prompts for all three on the Vertex Claude single-model option.
  Live-verified on Vertex Model Garden (opus-4-8/max, sonnet-5/high). Keep
  `max_tokens` ≤ ~21000 so the non-streaming node calls stay under the Anthropic
  SDK's "streaming required" guard. `docs/smoke`: `scripts/smoke_vertex_thinking.py`.
- **Embedding guide** (`docs/INTEGRATION.md`) for projects internalizing/vendoring
  the package: public surface, module boundaries, config-key reference, runtime
  footprint, and dependency footprint.

### Fixed

- **Swing: 신호일 밤 네이버 trend 의 아직 비어 있는 D 행 종가가 KR 가격 검증을 막지 않는다.**
  네이버는 한 세션의 수급을 종가보다 먼저 올린다: 신호일 밤(22:3x KST) 응답의 가장 새로운
  행은 수급 값이 있고 `closePrice`·`compareToPreviousClosePrice` 가 `"-"` 다. 전에는
  `parse_trend` 가 그 `"-"` 에서 `ValueError` 를 내 응답 전체를 버렸고(`kr_flow`
  `UNAVAILABLE`·`FLOW_DATA_MISSING`), 지연 교차검증이 0쌍(`TOO_FEW_PAIRS`)이 되어 실시간 KR
  ENTRY 가 모두 `PRICE_UNVERIFIED` 로 Pre-Gate 에서 멈췄다. 이제 가장 새로운 행의 두 칸이 모두
  `"-"` 일 때만 그 행의 종가 쌍을 `None` 으로 읽고(`FlowRow.close_price`·
  `compare_to_prev_close` 는 `int | None`) 수급은 그대로 쓴다; `kr_crosscheck` 는 그 행을 D 행이
  없을 때처럼 쌍에서 빼고(`kr_crosscheck_min_pairs` 4 그대로) `d_row_present` 는 참으로 둔다.
  더 오래된 행의 `"-"`, 두 칸 중 한 칸만 `"-"`, 그 밖의 빈 표기, 숫자가 아닌 수급은 전처럼
  `ValueError`(fail-closed)다. 표준 출력 필드·코드·접두·rc, `rules_hash` `0dca08ac3a8a`,
  `CODE_VERSION` `swing-0.5.7`, 골든 픽스처는 그대로다.
- **Swing settle no longer keeps an unscorable plan pending forever.** A pending plan that
  still cannot be scored `SETTLE_EXPIRY_GRACE_WEEKDAYS` (10) weekdays after its holding window
  (a delisted ticker, bars that never arrive) is written as a `VOID` outcome whose `detail`
  starts with `expired: ` and is counted in `voided`. The grace is plain weekdays (exchange
  holidays are not excluded). A settle run whose live benchmark probe fails voids nothing, its
  plans stay `errors`; a failing expired plan is voided only after one fresh refetch of its own
  inputs (past the run's memo) also fails or still cannot be scored (P1 backlog F6).
- **Swing reads each store file once per run.** Entry and settle parsed the whole JSONL store
  three to four times per run (peek, claim, track record, the claim re-check under the lock);
  a `StoreView` now parses it once, and the re-check under the flock reads only the bytes
  appended since (P1 backlog F7).
- **A NaN previous close of a KR ticker is a data code, not `QUANT_ERROR`.** A missing D-1
  close from Yahoo now ends as the degraded data codes `DATA_UNAVAILABLE` / `PRICE_UNVERIFIED`
  (a Pre-Gate `NO_TRADE`) instead of an exception (P1 backlog N1).
- **The account snapshot reaches only the runs meant to carry it.** Since the
  v0.5.1 merge the interactive CLI and `backtest` built their state through
  `create_run_state()`, which read `TRADINGAGENTS_POSITION_CONTEXT`: a value left
  in the environment or `.env` sized interactive runs, and every past backtest
  cell, against today's holdings and founding plan. Both now switch the read off.
- **`propagate()` keeps the macro-news region in the run's own scope.** It wrote
  `news_region` into the caller's config dict (`DEFAULT_CONFIG` itself when none
  was passed) and the process-global config, where the next CLI stream or another
  graph read the previous ticker's region. The interactive CLI now sets the
  ticker's region too (it used Fed/S&P macro queries for Korean tickers).
- **A Yahoo outage on a US ticker reads as unavailable, not as no data.** Behind
  `main.py`'s `wisereport,yfinance` / `naver,yfinance` chains the Korean vendors'
  refusal of a non-Korean ticker counted as their "no data" verdict and masked
  upstream's `DATA_UNAVAILABLE` ("the symbol may be invalid, delisted"). The
  refusal is now a `VendorOutOfScopeError` the router passes over.
- **Derived Korean Book Value no longer reads `nan`.** Yahoo leaves the newest
  balance-sheet quarter blank for a while; the derivation took that NaN and printed
  `Book Value: nan (derived)`. It now uses the most recent reported quarter.
- **OpenDART's API key stays out of logs.** `safe_get` logged each failed attempt
  and re-raised requests' error, both quoting the full URL with `crtfc_key`; the
  key is now masked (`safe_get(..., secret=)`), as upstream's `net.get_scrubbed`
  does for its vendors (#1324).
- **`main.py` reads a `YYYYMMDD` date on Python 3.10 as well** (3.10's
  `date.fromisoformat` does not).
- **Rating read from the decision's own rating line** (upstream b690dc7, #1383,
  backported onto v0.5.1). v0.5.1's parser took the last `Rating:` label, so a
  rating the Portfolio Manager quoted in a revision note or the Founding Thesis
  replaced its own call in the signal and the memory-log tag. `main.py` prints
  the typed rating.
- **Reddit / StockTwits TLS on macOS.** The stdlib-`urllib` vendors verified
  against the OS CA bundle, which macOS Python.framework installs ship without —
  every fetch failed with `CERTIFICATE_VERIFY_FAILED`. They now build their SSL
  context from certifi's bundle (`dataflows/net.py:default_ssl_context`, already a
  transitive dependency); verification is never disabled. `requests`-based vendors
  were unaffected.

## [0.5.1] — 2026-09-24

A package layout organised by what each module holds, social posts screened by
TypeSafe's Jev when a key is set, GPT-6 Sol and Luna as the default models, and
fixes to run isolation, SEC EDGAR statements and historical runs.

### Upgrading from 0.5.0

Some modules moved, and the old import paths are gone. Update imports as follows:

- `tradingagents.dataflows.interface` is `tradingagents.dataflows.router`, and `dataflows.symbol_utils` is `dataflows.symbols`. `dataflows.utils` is gone: `get_current_date` is in `dataflows.date_window`, `safe_ticker_component` in `dataflows.symbols`.
- Vendor modules live under `tradingagents.dataflows.vendors`: `yahoo` (`ohlcv`, `market`, `fundamentals`, `news`, `snapshot`, from the former `stockstats_utils`, `y_finance`, `yfinance_news` and `market_data_validator`), `alpha_vantage` (a package, from the `alpha_vantage_*` modules), and `sec_edgar`, `fred`, `polymarket`, `reddit`, `stocktwits`.
- `tradingagents.agents.utils` is gone: the agent tools are in `agents.tools`, and `agent_utils`, `agent_states`, `rating` and `structured` are `agents.context`, `agents.state`, `agents.rating` and `agents.structured`.
- The decision log is `tradingagents.decision_log` (was `agents.utils.memory`), and `cli.utils` is `cli.prompts`.
- `backtest.summarize` takes a `run_backtest` result or the path of a decision log, in place of a `TradingMemoryLog`.
- Removed: `SignalProcessor` (the rating is parsed by `process_signal`), the `create_social_media_analyst` alias (use `create_sentiment_analyst`), the unused `project_dir` config key, and the graph attributes `curr_state`, `ticker` and `log_states_dict`, which held the previous run's state.

### Added

- **Jev post screening.** With `TYPESAFE_API_KEY` set, TypeSafe's Jev reads each StockTwits and Reddit post the Sentiment Analyst fetches: posts that are not about the company are dropped, and each source opens with a count of the rest by stance. Without the key nothing changes. (#1376)
- B3 tickers (`.SA`) are benchmarked against the Ibovespa. (#1366)

### Models

- GPT-6 Sol and GPT-6 Luna are the default deep and quick models, and Claude Opus 5.5 replaces Opus 5 in the picker. Opus 5 and GPT-5.4 Mini remain valid model IDs.

### Fixed

- Several graphs in one process each read their own data vendors. (#1369)
- SEC EDGAR cash flow statements find capital expenditure for filers that moved it to purchases of productive assets (NVIDIA since fiscal 2022, Amazon since 2016), whose recent periods read as empty. (#1370)
- SEC EDGAR annual statements list fiscal years only.
- A historical run is no longer told today's date, or a date after the run, in coverage notices and the instrument context.
- The Fundamentals Analyst can call the insider transactions tool.
- An unreachable Yahoo on insider transactions is reported as unavailable, not as a symbol without data.
- A graph reused across runs, as in a backtest, no longer keeps every run's full state.
- A checkpointed CLI run says whether it resumed or started fresh.
- A blank path variable (`TRADINGAGENTS_RESULTS_DIR` and the like) keeps the default path.
- StockTwits messages reach the prompt as plain text rather than HTML-escaped.
- The test suite is independent of the developer's `.env`, time zone and network. (#1368, #1372)

### Contributors

Thanks to everyone who reported these or sent a fix:

[@codify88](https://github.com/codify88), [@davidalmeida90](https://github.com/davidalmeida90), [@duongylinh](https://github.com/duongylinh), [@jccl2](https://github.com/jccl2), [@yuina368](https://github.com/yuina368).

## [0.5.0] — 2026-09-18

Point-in-time integrity across every dated path, decisions that are recorded as
they were made, backtesting over a grid of tickers and dates, the caller's
portfolio as run input, and SEC EDGAR fundamentals served as filed.

### Highlights

- **Fundamentals as filed.** SEC EDGAR serves US company statements as they stood on the run's date: a period that has ended but has not been filed is not served, and a figure restated later still reads as first reported. Keyless, opt-in via the vendor chain.
- **Backtesting.** `run_backtest` runs the pipeline over a ticker and date grid into its own decision log, and `summarize` scores the settled cells; `tradingagents backtest` does the same from the CLI.
- **Portfolio context.** `propagate(..., portfolio=...)` and `--portfolio` let the trader, risk and portfolio agents size against real holdings. A run without one is never treated as a flat book.
- **Decisions are recorded as made.** An unreadable decision is flagged for review everywhere instead of becoming a tradeable Hold, and a rating argued against is no longer read as the call.

### Point-in-time and honest attribution

- Dated tools take the run's date from graph state, so an omitted or later date cannot reach a vendor. (#1331, #1319, #1118)
- Insider filings and prediction-market odds are bounded by the run date; insider rows state that a trade becomes public when its Form 4 is filed.
- A feed that never observed a window reports it as unavailable rather than as an absence, across news, Reddit and StockTwits.
- The resolved company identity says when it describes today rather than the run date.
- The verification snapshot quotes the prices the vendor reported, never a gap-filled value.
- A vendor failure is a vendor failure: yfinance raises instead of returning its errors as text, an outage is not reported as a company with no data, and a chain where every vendor is unavailable says so instead of ending the run.
- The macro vintage pin is clamped to the vendor's own clock, so a run dated today cannot ask for a vintage it does not have.
- A historical run is not served a present-day company profile by either fundamentals vendor. (#1300)

### Decisions and evaluation

- The labelled rating decides, whatever separates it, and prose naming several ratings is reviewed rather than guessed.
- Decision prompts state the shape of their answer, so a provider without structured output still returns a readable decision.
- A report that was not produced says so, instead of appearing as an empty section.
- Backtest scoring reads the direction each rating claimed: a Sell that fell is a hit, and Hold reports no hit rate.
- The outcome window is configurable (`holding_period_days`), and reflection states the window it judges.
- A settled decision is not logged twice, and a failed reflection no longer stops the next run. (#645)
- The trader states entry and stop levels as prices, so a percentage no longer fails the whole proposal. (#1288)

### CLI

- `tradingagents backtest`, with `--run-id` to continue an interrupted sweep. (#1234)
- The previous run's selections come back as prompt defaults. (#1236, #920)
- A run with no readable rating says so; the live view no longer scrolls; messages that read like Python values are shown. (#649, #784)
- The state log keeps non-ASCII readable. (#1081)

### Data sources

- SEC EDGAR fundamentals vendor (US filers, keyless).
- Hong Kong and Shanghai tickers resolve to the symbols Yahoo serves. (#1342, #957, #1260)
- Reddit is fetched as one combined request per run. (#1286)
- One OHLCV cache file per symbol. (#1330)

### Models

- Current lineups for every provider: GPT-6 Astra and the GPT-5.6 family, Gemini 3.8 Flash, Claude Opus 5 and Fable 5.1, Grok 4.6, DeepSeek Flash, Qwen 3.8, GLM-5.3, MiniMax M3, Kimi K3 and the current Mistral snapshots.
- Every provider accepts a model ID the picker does not list.
- GLM traffic goes to the platform its key belongs to, and Ollama structured output no longer sends a tool_choice it rejects. (#1062)

### Changed

- The memory log records `REVIEW` for a decision with no readable rating, where it previously recorded `Hold`.
- Optional fields the model did not provide are named as such rather than omitted.
- Removed dependencies nothing imports: backtrader, redis, setuptools, langchain-experimental, parsel, tqdm. (#1353, #1070)

### Contributors

Thanks to everyone who reported these or sent a fix:

[@akashkpfreelancer](https://github.com/akashkpfreelancer), [@angziii](https://github.com/angziii), [@anupamme](https://github.com/anupamme), [@AyushKar2005](https://github.com/AyushKar2005), [@bulkypanda](https://github.com/bulkypanda), [@CadeYu](https://github.com/CadeYu), [@chiang21fcb](https://github.com/chiang21fcb), [@dajiaohuang](https://github.com/dajiaohuang), [@dewrama](https://github.com/dewrama), [@DogInfantry](https://github.com/DogInfantry), [@emitov](https://github.com/emitov), [@farukerdem34](https://github.com/farukerdem34), [@flydragon2018](https://github.com/flydragon2018), [@fusshell](https://github.com/fusshell), [@Ganesh1729-ui](https://github.com/Ganesh1729-ui), [@gyx09212214-prog](https://github.com/gyx09212214-prog), [@hamzabudeir](https://github.com/hamzabudeir), [@ihsieh31](https://github.com/ihsieh31), [@jaylew20250206](https://github.com/jaylew20250206), [@kaushik-yadav](https://github.com/kaushik-yadav), [@kbnnf](https://github.com/kbnnf), [@kevinkda](https://github.com/kevinkda), [@LudwigJMarx](https://github.com/LudwigJMarx), [@lx7720](https://github.com/lx7720), [@malandrindev](https://github.com/malandrindev), [@mhd325ic-hash](https://github.com/mhd325ic-hash), [@minhdn90](https://github.com/minhdn90), [@miznan](https://github.com/miznan), [@mmssix](https://github.com/mmssix), [@mrbob-git](https://github.com/mrbob-git), [@newnewself](https://github.com/newnewself), [@prithvirajrh](https://github.com/prithvirajrh), [@PyriteResearch](https://github.com/PyriteResearch), [@Rajatendu1](https://github.com/Rajatendu1), [@Recnelis0](https://github.com/Recnelis0), [@Rodvask](https://github.com/Rodvask), [@samhoooo](https://github.com/samhoooo), [@sheiun-xu](https://github.com/sheiun-xu), [@shivsin25](https://github.com/shivsin25), [@SmileShaun](https://github.com/SmileShaun), [@SonnyRajagopalan](https://github.com/SonnyRajagopalan), [@taro0915](https://github.com/taro0915), [@wupengbo125](https://github.com/wupengbo125), [@wxggzz](https://github.com/wxggzz), [@Yixiang-Wu](https://github.com/Yixiang-Wu), [@ZahirBodrike](https://github.com/ZahirBodrike), [@ZHUYAWEI](https://github.com/ZHUYAWEI), [@zkwang616](https://github.com/zkwang616).

## [0.4.0] — 2026-08-31

Look-ahead and point-in-time fixes across the data and memory layers, clearer
decision signals, working CLI checkpoint resume, and the GPT-5.6 / GLM-5.3 models.

### Fixed

- **FRED macro look-ahead.** Historical macro requests were served from today's
  data vintage, leaking later revisions into a backtest; both the observations
  and metadata requests now pin the vintage to the as-of date. (#1275)
- **Social sentiment look-ahead.** StockTwits and Reddit were fetched with no
  date, so a historical run showed today's chatter as if it were from the as-of
  date; the social path is now trimmed to the analysis window, via one shared
  UTC half-open window rule (`dataflows/date_window`) used by news too. (#1220)
- **Memory point-in-time guard.** `get_past_context` returned every resolved
  lesson regardless of the run date; each resolved entry now records the date
  its outcome became known, and a historical run only sees lessons resolved by
  the trade date. (#1251)
- **Premature reflection.** A decision was settled on a partial return if a rerun
  happened before its holding window fully traded; resolution now waits for the
  full window. (#1169)
- **Latest OHLCV bar dropped.** The newest bar with a NaN close was silently
  dropped before the date cutoff, making the previous trading day look like the
  latest; dates are normalized per element (DST- and non-US-market safe) and a
  missing latest close raises rather than falling back. (#1201)
- **Debate opening fabrication.** The first speaker in each debate round rebutted
  an empty opponent response, fabricating the other side; all five debators now
  open with their own case when no opponent has spoken. (#1176)
- **Silent Hold.** An unparseable Portfolio Manager rating (including a fullwidth
  colon) was coerced to a tradeable Hold; it now surfaces a `REVIEW` sentinel,
  with `parse_rating` keeping its silent default for compatibility callers. (#1170)
- **`--checkpoint` was a no-op on the CLI.** Checkpoint setup lived only in
  `propagate()`; the CLI streamed the checkpointer-less graph. The lifecycle is
  now shared, and a resume feeds `None` so LangGraph continues the interrupted
  run instead of duplicating messages. (#1249)
- **DeepSeek via OpenRouter.** `deepseek/<id>` fell through to default
  capabilities and had object-form `tool_choice` forced on it; the official
  namespace is stripped so it reuses the native DeepSeek quirks. (#1199)
- **Trader price grounding.** The Trader saw only the digested plan; it now also
  receives the technical market report so entry/stop levels anchor to real price
  structure. (#1167)

### Added

- **Configurable output-token cap.** `max_tokens` / `TRADINGAGENTS_MAX_TOKENS`,
  forwarded to every provider (Gemini as `max_output_tokens`), so a model that
  emits unbounded reasoning can be bounded instead of hanging. (#1204)
- **Latest models.** Added the GPT-5.6 family (`gpt-5.6` / `gpt-5.6-terra` /
  `gpt-5.6-luna`) and GLM-5.3 (`glm-5.3`, `glm-5.3-flash`). The default models
  are now `gpt-5.6` (deep) and `gpt-5.6-luna` (quick).

### Contributors

Thanks to everyone who reported these or sent a fix:

[@PyriteResearch](https://github.com/PyriteResearch), [@yiran1268](https://github.com/yiran1268), [@fabiolenine](https://github.com/fabiolenine), [@lx7720](https://github.com/lx7720), [@taro0915](https://github.com/taro0915), [@Jaswanth-Sriram-Veturi](https://github.com/Jaswanth-Sriram-Veturi), [@ariesy](https://github.com/ariesy), [@liangzj1999](https://github.com/liangzj1999), [@zkwang616](https://github.com/zkwang616), [@aniketshukla1](https://github.com/aniketshukla1), [@loulanyue](https://github.com/loulanyue), [@hudsonwa](https://github.com/hudsonwa), [@daleselaji-dev](https://github.com/daleselaji-dev), [@wolfoswald777-crypto](https://github.com/wolfoswald777-crypto).

## [0.3.1] — 2026-07-05

Correctness and stability patch: data look-ahead, graph-router crash-safety,
checkpoint identity, crypto sentiment sources, and configurable resilience.

### Fixed

- **Alpha Vantage look-ahead filter now runs.** The fundamentals payload is a
  JSON string, so the dict-only guard skipped filtering and future-dated reports
  leaked into historical runs; parse before filtering. (#1115, @zachthebird)
- **News analyst prompt matches the tool.** The prompt advertised
  `get_news(query, ...)` but the tool takes a ticker; aligned to stop
  hallucinated free-text query calls. (#1116, @shcheuk)
- **Shared debate/risk routers can't crash mid-run.** Both routers return more
  targets than any one edge mapped; every edge now shares the complete path map,
  so a fall-through under prompt/i18n/refactor drift stays routable.
  (#1088, @Fr3ya, @sa7an7, @Sushanth012)
- **Checkpoint resume respects graph shape.** The thread id folds in selected
  analysts, debate/risk depth, and asset mode, so a resume under different
  choices no longer continues the wrong graph. (#1089, @bossjoker1, @Ghraven)
- **Crypto sentiment sources resolve.** StockTwits lists crypto as `<BASE>.X`
  (Yahoo's `BTC-USD` 404s) and Reddit needs the base symbol to match; the social
  path now maps crypto correctly for both. (#1113, @suremadoreai)

### Added

- **Configurable LLM retry budget.** `llm_max_retries` /
  `TRADINGAGENTS_LLM_MAX_RETRIES` is forwarded to every provider, so a transient
  429 burst no longer aborts a run. (#1091, @yanggaome)
- **Bedrock API-key auth.** `AWS_BEARER_TOKEN_BEDROCK` authenticates Amazon
  Bedrock without AWS access keys and takes precedence over an ambient
  `AWS_PROFILE`. (#1103, @praxstack)
- **Latest Claude models.** Added Claude Sonnet 5 (`claude-sonnet-5`) and
  Fable 5 (`claude-fable-5`); effort control now covers the Claude 5 line.

## [0.3.0] — 2026-06-22

Stabilization and extensibility release: a CI gate, a unified verified
data-access contract, a provider and data-vendor registry, and a maintenance
sweep that hardened config precedence, the model catalog, data resilience, and
structured output.

### Added

- **CI gate.** GitHub Actions runs the pytest suite across Python 3.10-3.13,
  strict `ruff`, and a clean-install smoke that imports the package and CLI to
  catch undeclared dependencies. (#994, #197)
- **Provider registry.** OpenAI-compatible providers register as a single spec,
  and a generic `openai_compatible` endpoint covers vLLM, LM Studio, and relays.
  Adds NVIDIA NIM, Kimi, Groq, Mistral, and a native Amazon Bedrock client.
- **Macro and prediction-market vendors.** FRED macro indicators and Polymarket
  event probabilities, surfaced to the news and macro analysts.
- **Programmatic report output.** `TradingAgentsGraph.save_reports()` writes the
  same report tree the CLI produces, for headless and API runs. (#1037)
- **Env-configurable reasoning depth** via `TRADINGAGENTS_OPENAI_REASONING_EFFORT`,
  `TRADINGAGENTS_GOOGLE_THINKING_LEVEL`, and `TRADINGAGENTS_ANTHROPIC_EFFORT`,
  each gated to the models that accept it.

### Changed

- **Verified data-access contract.** Symbol normalization on every vendor path
  (identity, returns, CLI, news); the configured vendor list is the exact
  resolution chain with no silent fallback to unselected vendors; a typed
  `VendorError` taxonomy; look-ahead-safe news windows; stale-OHLCV rejection;
  inclusive yfinance date ranges.
- **Config precedence.** An explicit `TRADINGAGENTS_*` value or CLI flag now wins
  over interactive defaults for debate and risk round counts,
  `--checkpoint / --no-checkpoint`, and the Docker provider profile; invalid
  boolean env values fail loudly. (#975, #976, #977)
- **Current-generation model catalog.** Refreshed provider lineups; retired
  `gpt-4.1`, Claude Sonnet 4.5, and the Gemini 2.5 line.
- **Optional vendors degrade** instead of aborting a run: a failed macro or
  prediction-market lookup returns a no-data sentinel.
- **Analyst prompts lead with the current date** so tool-call date ranges anchor
  to the run date rather than the model's training cutoff. (#836)

### Fixed

- **Instrument identity.** Deterministic ticker-to-company resolution prevents
  wrong-company hallucination, and a verified market-data snapshot grounds price
  and indicator claims. (#814, #830)
- **Social and market data sources.** Reddit RSS-first with 429 backoff,
  StockTwits transport hardening, and Alpha Vantage timeout plus
  key-versus-rate-limit handling.
- **Structured output.** Local OpenAI-compatible servers no longer reject
  object-form `tool_choice`; a thinking model that returns no parsed result falls
  back to free text; null-ish strings in optional price fields coerce to `None`.
  (#1038, #1051, #1057)

### Removed

- The no-op `analyst_concurrency_limit` config knob; parallel analyst execution
  is planned for a later release. (#979)
- The unused committed `uv.lock`. (#1030)

### Contributors

Thanks to everyone who shaped this release through code, design, and reports:

[@CadeYu](https://github.com/CadeYu), [@Zavianx](https://github.com/Zavianx), [@weijianz-opc](https://github.com/weijianz-opc), [@naltun](https://github.com/naltun), [@brahmasky](https://github.com/brahmasky), [@nik2208](https://github.com/nik2208), [@thieucong98](https://github.com/thieucong98), [@Derekko-web](https://github.com/Derekko-web), [@LukiPrince](https://github.com/LukiPrince), [@Eddieargenal](https://github.com/Eddieargenal), [@Ghraven](https://github.com/Ghraven), [@ms32035](https://github.com/ms32035), [@yting27](https://github.com/yting27), [@nyxst4ck](https://github.com/nyxst4ck), [@KenCheung-AIxFinance](https://github.com/KenCheung-AIxFinance), [@yangyusheng2n](https://github.com/yangyusheng2n), [@fareloj](https://github.com/fareloj), [@haosenwang1018](https://github.com/haosenwang1018), [@octo-patch](https://github.com/octo-patch), [@seifenk](https://github.com/seifenk), [@CaoYuhaoCarl](https://github.com/CaoYuhaoCarl), [@mihailnica10](https://github.com/mihailnica10), [@Dado-hash](https://github.com/Dado-hash), [@Handsomemikezzz](https://github.com/Handsomemikezzz), [@ydhawesome](https://github.com/ydhawesome), [@macd2](https://github.com/macd2), [@AyushKar2005](https://github.com/AyushKar2005), [@wildhuman](https://github.com/wildhuman), [@robert23kim](https://github.com/robert23kim), [@bngness](https://github.com/bngness), [@tedix-rodrigo](https://github.com/tedix-rodrigo), [@malaccan](https://github.com/malaccan), [@rfalken78](https://github.com/rfalken78), [@dengli1971-droid](https://github.com/dengli1971-droid), [@proofconcept39](https://github.com/proofconcept39), [@prasta1](https://github.com/prasta1), [@liximin](https://github.com/liximin), [@jeffhuen](https://github.com/jeffhuen), [@mazar](https://github.com/mazar), [@soyangelromero](https://github.com/soyangelromero), [@CNQQC](https://github.com/CNQQC), [@dovetaill](https://github.com/dovetaill), [@fperdigon](https://github.com/fperdigon), [@gyx09212214-prog](https://github.com/gyx09212214-prog), [@RSXLX](https://github.com/RSXLX).

## [0.2.5] — 2026-05-11

### Added

- **Grounded Sentiment Analyst.** The renamed `sentiment_analyst` now reads
  real Yahoo News, StockTwits, and Reddit data before generating its report,
  replacing the prior flow that could fabricate social posts under prompt
  pressure. (#557, #607)
- **MiniMax provider** with the full M2.x catalog (M2.7 / M2.5 / M2.1 / M2
  plus highspeed variants, 204K context). Dual-region: Global
  (`MINIMAX_API_KEY`) and China (`MINIMAX_CN_API_KEY`).
- **Dual-region Qwen and GLM** with separate keys per region — international
  (`DASHSCOPE_API_KEY`, `ZHIPU_API_KEY`) and China (`DASHSCOPE_CN_API_KEY`,
  `ZHIPU_CN_API_KEY`), selectable via a secondary region prompt. (#758)
- **`TRADINGAGENTS_*` env-var configurability for `DEFAULT_CONFIG`.** Override
  `llm_provider`, deep/quick model IDs, `backend_url`, `output_language`,
  debate-round counts, checkpoint flag, and benchmark ticker via `.env` with
  type-aware coercion (string / int / bool). (#602)
- **Interactive API-key detection in the CLI.** When the selected provider's
  key is missing, the CLI prompts for it and persists the value to `.env`
  so the analysis run continues without restart.
- **Remote Ollama support.** `OLLAMA_BASE_URL` points the CLI and the
  programmatic client at a remote `ollama-serve`. The CLI surfaces the
  resolved endpoint and warns on common malformed inputs. Adds a
  `"Custom model ID"` option for models pulled via `ollama pull`. (#648, #768)
- **Configurable news-fetch parameters** in `DEFAULT_CONFIG` — per-ticker
  article limit, macro headline limit, lookback window, and macro search
  queries. (#606, #683)
- **Configurable alpha benchmark** for non-US tickers. Replaces hardcoded
  SPY with regional indices for `.NS` (^NSEI), `.T` (^N225), `.HK` (^HSI),
  `.L` (^FTSE), `.TO` (^GSPTSE), `.AX` (^AXJO), `.BO` (^BSESN); explicit
  `benchmark_ticker` override available. Eliminates FX drift dominating
  alpha for non-USD listings. (#628, #684)
- **Multi-language output covers every user-facing agent** — researchers,
  risk debators, research manager, and trader, ending the previous
  partial-localization reports. (#575)
- **Model catalog refresh.** OpenAI GPT-5.5 frontier, Anthropic Claude Opus
  4.7, Gemini 3.1 Flash-Lite GA, xAI Grok 4.20, Qwen 3.6 line. Versioned IDs
  only; auto-shifting aliases moved to the `"Custom model ID"` option.

### Changed

- **Sentiment Analyst** is now consistently named across the CLI dropdown,
  status panel, and final reports (previously the backend was renamed but
  the CLI still said "Social Analyst"). The `AnalystType.SOCIAL = "social"`
  wire value is kept for saved-config back-compat.

### Fixed

- **Structured output works on DeepSeek V4 / reasoner and MiniMax M2.x.**
  Those providers reject `tool_choice` per their tool-calling docs; the
  binding flow now skips it automatically via a capability table.
- **`pip install .` installations pick up the project `.env`** when running
  the CLI as a console script. (#747)
- **Reports save end-to-end** — streamed chunks were previously dropped from
  `complete_report.md`. (#719, #736)
- **Ticker prompt preserves exchange suffixes** (`.SH`, `.SZ`, `.SS`, `.HK`,
  `.T`, etc.) for A-share, HK, Tokyo, and other non-US flows. (#770)
- **Docker permission errors** no longer block first-run write to
  `~/.tradingagents/`. (#519, #627, #672, #771)
- **Config state no longer leaks between runs** when sub-dicts are mutated;
  `set_config` partial updates preserve sibling defaults. (#788)
- **`max_recur_limit` config actually applies** — previously read but not
  forwarded to the propagator. (#764)
- **Missing-API-key error** names the exact env var to set. (#680)
- **Quieter startup** — suppressed the noisy upstream
  `LangChainPendingDeprecationWarning` from langgraph-checkpoint; will be
  removed once that package ships its fix.

### Security

- **Ticker path-traversal validation** at every filesystem-path site (cache,
  checkpoint database, results) so a malicious ticker cannot escape its
  intended directory. (#618)

## [0.2.4] — 2026-04-25

### Added

- **Structured-output decision agents.** Research Manager, Trader, and Portfolio
  Manager now use `llm.with_structured_output(Schema)` on their primary call
  and return typed Pydantic instances. Each provider's native structured-output
  mode is used (`json_schema` for OpenAI / xAI, `response_schema` for Gemini,
  tool-use for Anthropic, function-calling for OpenAI-compatible providers).
  Render helpers preserve the existing markdown shape so memory log, CLI
  display, and saved reports keep working unchanged. (#434)
- **LangGraph checkpoint resume** — opt-in via `--checkpoint`. State is saved
  after each node so crashed or interrupted runs resume from the last
  successful step. Per-ticker SQLite databases under
  `~/.tradingagents/cache/checkpoints/`. `--clear-checkpoints` resets them. (#594)
- **Persistent decision log** replacing the per-agent BM25 memory. Decisions
  are stored automatically at the end of `propagate()`; the next same-ticker
  run resolves prior pending entries with realised return, alpha vs SPY, and
  a one-paragraph reflection. Override path with `TRADINGAGENTS_MEMORY_LOG_PATH`.
  Optional `memory_log_max_entries` config caps resolved entries; pending
  entries are never pruned. (#578, #563, #564, #579)
- **DeepSeek, Qwen (Alibaba DashScope), GLM (Zhipu), and Azure OpenAI**
  providers, plus dynamic OpenRouter model selection.
- **Docker support** — multi-stage build with separate dev and runtime images.
- **`scripts/smoke_structured_output.py`** — diagnostic that exercises the
  three structured-output agents against any provider so contributors can
  verify their setup with one command.
- **5-tier rating scale** (Buy / Overweight / Hold / Underweight / Sell) used
  consistently by Research Manager, Portfolio Manager, signal processor, and
  the memory log; Trader keeps 3-tier (Buy / Hold / Sell) since transaction
  direction is naturally ternary.
- **Pytest fixtures** — lazy LLM client imports plus placeholder API keys so
  the test suite runs cleanly without credentials. (#588)

### Changed

- **`backend_url` default is now `None`** rather than the OpenAI URL. Each
  provider client falls back to its native default. The previous default
  leaked the OpenAI URL into non-OpenAI clients (e.g. Gemini), producing
  malformed request URLs for Python users who switched providers without
  overriding `backend_url`. The CLI flow is unaffected.
- All file I/O passes explicit `encoding="utf-8"` so Windows users no longer
  hit `UnicodeEncodeError` with the cp1252 default. (#543, #550, #576)
- Cache and log directories moved to `~/.tradingagents/` to resolve Docker
  permission issues. (#519)
- `SignalProcessor` reads the rating from the Portfolio Manager's rendered
  markdown via a deterministic heuristic — no extra LLM call.
- OpenAI structured-output calls default to `method="function_calling"` to
  avoid noisy `PydanticSerializationUnexpectedValue` warnings emitted by
  langchain-openai's Responses-API parse path. Same typed result, no warnings.

### Fixed

- Empty memory no longer triggers fabricated past-lessons in agent prompts;
  the memory-log redesign makes this structurally impossible since only the
  Portfolio Manager consults memory and only when entries exist. (#572)
- Tool-call logging processes every chunk message, not just the last one, and
  memory score normalization handles empty score arrays. (#534, #531)

### Removed

- `FinancialSituationMemory` (the per-agent BM25 system) and the dead
  `reflect_and_remember()` plumbing; subsumed by the persistent decision log.
- Hardcoded Google endpoint that caused 404 when `langchain-google-genai`
  changed its API path. (#493, #496)

### Contributors

Thanks to everyone who shaped this release through code, design, and reports:

- [@claytonbrown](https://github.com/claytonbrown) — checkpoint resume (#594), test fixtures (#588), design feedback on cost tracking (#582) and structured validation (#583)
- [@Bcardo](https://github.com/Bcardo) — memory-log redesign (#579), empty-memory hallucination report (#572), encoding fix proposal (#570)
- [@voidborne-d](https://github.com/voidborne-d) — memory persistence design (#564), portfolio manager state fix (#503)
- [@mannubaveja007](https://github.com/mannubaveja007) — structured-output feature request (#434)
- [@kelder66](https://github.com/kelder66) — RAM-only memory issue (#563)
- [@Gujiassh](https://github.com/Gujiassh) — tool-call logging fix (#534), test stub PR (#533)
- [@iuyup](https://github.com/iuyup) — memory score normalization fix (#531)
- [@kaihg](https://github.com/kaihg) — Google base_url fix (#496)
- [@32ryh98yfe](https://github.com/32ryh98yfe) — Gemini 404 report (#493)
- [@uppb](https://github.com/uppb) — OpenRouter dynamic model selection (#482)
- [@guoz14](https://github.com/guoz14) — OpenRouter limited-model report (#337)
- [@samchenku](https://github.com/samchenku) — indicator name normalization (#490)
- [@JasonOA888](https://github.com/JasonOA888) — y_finance pandas import fix (#488)
- [@tiffanychum](https://github.com/tiffanychum) — stale import cleanup (#499)
- [@zaizou](https://github.com/zaizou) — Docker permission issue (#519)
- [@Stosman123](https://github.com/Stosman123), [@mauropuga](https://github.com/mauropuga), [@hotwind2015](https://github.com/hotwind2015) — Windows encoding bug reports (#543, #550, #576)
- [@nnishad](https://github.com/nnishad), [@atharvajoshi01](https://github.com/atharvajoshi01) — encoding fix proposals (#568, #549)

## [0.2.3] — 2026-03-29

### Added

- **Multi-language output** for analyst reports and final decisions, with a
  CLI selector. Internal agent debate stays in English for reasoning quality. (#472)
- **GPT-5.4 family models** in the default catalog, with deep/quick model split.
- **Unified model catalog** as a single source of truth for CLI options and
  provider validation.

### Changed

- `base_url` is forwarded to Google and Anthropic clients so corporate proxies
  work consistently across providers. (#427)
- Standardised the Google `api_key` parameter to the unified `api_key` form.

### Fixed

- Backtesting fetchers no longer leak look-ahead data when `curr_date` is in
  the middle of a fetched window. (#475)
- Invalid indicator names from the LLM are caught at the tool boundary instead
  of crashing the run. (#429)
- yfinance news fetchers respect the same exponential-backoff retry as price
  fetchers. (#445)

### Contributors

- [@ahmedk20](https://github.com/ahmedk20) — multi-language output (#472)
- [@CadeYu](https://github.com/CadeYu) — model catalog typing (#464)
- [@javierdejesusda](https://github.com/javierdejesusda) — unified Google API key parameter (#453)
- [@voidborne-d](https://github.com/voidborne-d) — yfinance news retry (#445)
- [@kostakost2](https://github.com/kostakost2) — look-ahead bias report (#475)
- [@lu-zhengda](https://github.com/lu-zhengda) — proxy/base_url support request (#427)
- [@VamsiKrishna2021](https://github.com/VamsiKrishna2021) — invalid indicator crash report (#429)

## [0.2.2] — 2026-03-22

### Added

- **Five-tier rating scale** (Buy / Overweight / Hold / Underweight / Sell)
  introduced for the Portfolio Manager.
- **Anthropic effort level** support for Claude models.
- **OpenAI Responses API** path for native OpenAI models.

### Changed

- `risk_manager` renamed to `portfolio_manager` to match the role description
  shown in the CLI display.
- Exchange-qualified tickers (e.g. `7203.T`, `BRK.B`) preserved across all
  agent prompts and tool calls.
- Process-level UTF-8 default attempted for cross-platform consistency
  (note: this approach did not actually take effect; replaced in v0.2.4 with
  explicit per-call `encoding="utf-8"` arguments).

### Fixed

- yfinance rate-limit errors are retried with exponential backoff. (#426)
- HTTP client SSL customisation is supported for environments that need
  custom certificate bundles. (#379)
- Report-section writes handle list-of-string content gracefully.

### Contributors

- [@CadeYu](https://github.com/CadeYu) — exchange-qualified ticker preservation (#413)
- [@yang1002378395-cmyk](https://github.com/yang1002378395-cmyk) — HTTP client SSL customisation (#379)

## [0.2.1] — 2026-03-15

### Security

- Patched `langchain-core` vulnerability (LangGrinch). (#335)
- Removed `chainlit` dependency affected by CVE-2026-22218.

### Added

- `pyproject.toml` build-system configuration; the project now installs via
  modern packaging tooling.

### Removed

- `setup.py` — dependencies consolidated to `pyproject.toml`.

### Fixed

- Risk manager reads the correct fundamental report source. (#341)
- All `open()` calls receive an explicit UTF-8 encoding (initial pass).
- `get_indicators` tool handles comma-separated indicator names from the LLM. (#368)
- `Propagation` initialises every debate-state field so risk debaters never
  see missing keys.
- Stock data parsing tolerates malformed CSVs and NaN values.
- Conditional debate logic respects the configured round count. (#361)

### Contributors

- [@RinZ27](https://github.com/RinZ27) — `langchain-core` security patch (#335)
- [@Ljx-007](https://github.com/Ljx-007) — risk manager fundamental-report fix (#341)
- [@makk9](https://github.com/makk9) — debate-rounds config issue (#361)

## [0.2.0] — 2026-02-04

This is the largest release since the initial public version. The framework
moved from single-provider to a multi-provider architecture and grew several
production-ready surfaces.

### Added

- **Multi-provider LLM support** (OpenAI, Google, Anthropic, xAI, OpenRouter,
  Ollama) via a factory pattern, with provider-specific thinking configurations.
- **Alpha Vantage** integration as a configurable primary data provider, with
  yfinance as a community-stability fallback.
- **Footer statistics** in the CLI: real-time tracking of LLM calls, tool
  calls, and token usage via LangChain callbacks.
- **Post-analysis report saving** — the framework writes per-section markdown
  files (analyst reports, debate transcripts, final decision) when a run
  completes.
- **Announcements panel** — fetches updates from `api.tauric.ai/v1/announcements`
  for the CLI welcome screen.
- **Tool fallbacks** so a single vendor outage does not stop the pipeline.

### Changed

- Risky / Safe risk debaters renamed to **Aggressive / Conservative** for
  consistency with the displayed agent labels.
- Default data vendor switched to balance reliability and quota across
  community deployments.
- Ollama and OpenRouter model lists updated; default endpoints clarified.

### Fixed

- Analyst status tracking and message deduplication in the live display.
- Infinite-loop guard in the agent loop; reflection and logging hardened.
- Various data-vendor implementation bugs and tool-signature mismatches.

### Contributors

This release is the first with substantial outside contributions; many community
PRs from late 2025 also landed here.

- [@luohy15](https://github.com/luohy15) — Alpha Vantage data-vendor integration (#235)
- [@EdwardoSunny](https://github.com/EdwardoSunny) — yfinance fetching optimisations (#245)
- [@Mirza-Samad-Ahmed-Baig](https://github.com/Mirza-Samad-Ahmed-Baig) — infinite-loop guard, reflection, and logging fixes (#89)
- [@ZeroAct](https://github.com/ZeroAct) — saved results path support (#29)
- [@Zhongyi-Lu](https://github.com/Zhongyi-Lu) — `.env` gitignore (#49)
- [@csoboy](https://github.com/csoboy) — local Ollama setup (#53)
- [@chauhang](https://github.com/chauhang) — initial Docker support attempt (#47, later reverted; the merged Docker support shipped in v0.2.4)

## [0.1.1] — 2025-06-07

### Removed

- Static site assets that had been bundled with v0.1.0; the public site now
  lives separately.

## [0.1.0] — 2025-06-05

### Added

- **Initial public release** of the TradingAgents multi-agent trading
  framework: market / sentiment / news / fundamentals analysts; bull and bear
  researchers; trader; aggressive, conservative, and neutral risk debaters;
  portfolio manager. LangGraph orchestration, yfinance data, per-agent
  BM25 memory, single-provider OpenAI integration, interactive CLI.

[0.2.4]: https://github.com/TauricResearch/TradingAgents/compare/v0.2.3...v0.2.4
[0.2.3]: https://github.com/TauricResearch/TradingAgents/compare/v0.2.2...v0.2.3
[0.2.2]: https://github.com/TauricResearch/TradingAgents/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/TauricResearch/TradingAgents/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/TauricResearch/TradingAgents/compare/v0.1.1...v0.2.0
[0.1.1]: https://github.com/TauricResearch/TradingAgents/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/TauricResearch/TradingAgents/releases/tag/v0.1.0
