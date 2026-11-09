# 단기·스윙 트레이딩 파이프라인 통합 설계서 (v1)

> 상태: **DESIGN — 브레인스토밍에서 섹션별로 승인됨(2026-10-06). 아직 구현하지 않았다.**
> 만든 과정: 코드 조사 7명 → 섹션 설계 4명 → 관점별 적대적 리뷰 4명(이슈 100건) → 통합 → 코드 사실 검증(이슈 15건 + 자체 리뷰 1건) → 스펙 리뷰 2차(4개 관점, 이슈 85건, 검증자 판정 포함) → 반영. 처리 내역은 §12.3(코드 사실 검증), §12.4(2차 리뷰)와 §12.5(P4A 개정)에 남겼다. 내용이 겹치면 §12.5, §12.4 순으로 앞선 표보다 우선한다.

- **대상**: 이 포크 저장소. main과 prod가 같은 커밋 1621a91을 가리킨다.
- **작성 기준일**: 2026-10-06
- **확정된 사용자 결정**: §1.4와 §11에 모았다.
- **표기 규칙**: 설명은 한국어로 쓰고, 코드 식별자·경로·스키마와 필드 이름·설정 키·프롬프트 초안은 영어로 둔다.
- **근거**: 이 문서가 기대는 코드 사실은 통합 과정에서 소스를 직접 읽어 확인했다(괄호 안에 `파일:라인`으로 표기). 직접 probe로 확인한 것은 두 가지다.
  - stockstats `high_20_max`가 미래를 본다: row 30에서 20행 뒤 값을 반환했다.
  - 실행마다 만드는 `Literal` id 스키마가 동작한다. pydantic 2.13.4에서 `create_model(__doc__=...)`로 만든 스키마의 enum과 description이 tool 정의에 실리는 것을 확인했다.

---

## 0. 요약

**무엇을 하나**
- 장기 파이프라인(`main.py` → `TradingAgentsGraph`) 옆에 보유 2–10세션의 롱온리 스윙 파이프라인을 새로 만든다.
- 구성은 세 부분이다.
  - 루트의 얇은 진입점 `swing_main.py`
  - 본체 `tradingagents/swing/**`
  - 데이터 I/O 전용 `tradingagents/dataflows/swing_*.py`
- **기존 Python 파일·`main.py`·`pyproject.toml`은 한 줄도 고치지 않는다.** 바꾸는 것은 문서(CLAUDE.md, docs/INTEGRATION.md, CHANGELOG.md)뿐이다.
- 기존 파일을 고칠 수밖에 없는 지점은 없다. 유일한 후보였던 `tradingagents swing` CLI 서브커맨드는 미루고, `swing_main.py`로 대신한다.

**ENTRY 흐름**은 아래 순서로 진행한다. 코드 게이트(Pre-Gate, Risk Gate)와 miss만 실행을 끝내고, LLM 역할의 거절(Setup `no_setup`, Trader NO_TRADE, Critic reject)은 권고다. 코드 게이트를 통과한 후보는 모두 10번의 CIO가 결정하고, 그 ENTER만 주문이 된다(P4B-1).

| 순서 | 단계 | 비고 |
|---|---|---|
| 1 | Quant | LLM 호출 0 |
| 2 | Pre-Gate | LLM 호출 0 |
| 3 | Setup Analyst | 등급은 권고다. `no_setup`이어도 계속되고, ENTER면 C처럼 티어 reduced. miss만 조기 종료 |
| 4 | Catalyst+Flow | |
| 5 | Sentiment | 기존 노드를 수정 없이 재사용(swing 래퍼가 `swing_llm_log`만 남김) |
| 6 | Long Advocate → No-Trade Skeptic | 1라운드 |
| 7 | Trader | 브래킷 id 하나를 늘 지명하고 PROPOSE·NO_TRADE를 권고한다(P4B-1). Risk Gate가 그 브래킷을 검사한다 |
| 8 | Risk Gate | 결정론 |
| 9 | Risk Critic | 집행 위험만 본다. 모든 verdict가 권고이고 reject도 CIO가 결정한다(P4B-1) |
| 10 | Swing PM = CIO | deep 티어. 최종 투자 결정권자다. 코드 게이트를 통과한 모든 후보를 앞 역할들의 권고와 함께 검토해, Trader가 지명하고 Critic이 검토한 브래킷을 승인하거나 거절하고 tier를 정한다. 결정문(반론 응답, 틀릴 조건 포함)으로 답하고 코드가 그 결정문을 검사한다. 브래킷을 바꾸거나 숫자를 쓰지 않는다(P4B-1) |
| 11 | Plan Validator | |

**MANAGE 흐름**
- Quant(manage) → Manage Pre-Check(강제 규칙, LLM 0) → Manage Validator 순서다.
- P4에서 Catalyst 갱신과 Position Reviewer가 추가된다.

**숫자는 전부 코드가 만든다**
- 지표·레벨·브래킷은 명목가 위에서 계산한다. 명목가는 Yahoo `Close`(분할 조정, 배당 미조정)다. KR 종목은 Naver 일봉으로 검증·교정한 뒤 Naver 기준가 비율로 신호 세션 기준에 맞춘 as-of 수정 프레임이다(`CODE_VERSION` `swing-0.5.3`, §3.2, §12.8).
- 모든 가격은 KRX 호가단위와 ±30% 가격제한을 통과해야 한다.
- LLM 스키마에는 숫자 필드가 하나도 없다. LLM은 실행마다 만든 enum에서 id만 고른다.
  - 진입 브래킷: `B1`–`B6`
  - 관리 옵션: `HOLD`, `TS1`–`TS4`, `P50`, `EXIT`

**브래킷 규칙**(단일 정의, 수치는 `rules.py` 한 곳에만)

| 항목 | 규칙 |
|---|---|
| 유효 기간 | 진입은 다음 1세션만 유효 |
| 목표가 | 하나. 가장 가까운 저항 바로 아래, 또는 보유 기간 상한 중 낮은 쪽 |
| R:R | `rr_net = (target − limit − c)/(limit − stop + c) ≥ 2.0`. 최악 체결가 `limit` 기준, 왕복비용 `c` 포함. `c = c_ceil` = `limit × cost_bps/1e4`를 1원(KRW)·0.01달러(USD) 단위로 올린 값 하나를 모든 식이 함께 쓴다 |
| 손절 거리 | `limit`에서 1 ATR 이상. R:R ≥ 2와 수평선 상한 때문에 실효 상한은 약 1.5 ATR(BO)·1.8 ATR(PB)이다(§3.9). 게이트 창 자체는 1–3 ATR |
| 시간손절 | BO 5세션, PB 7세션 |
| 이벤트 회피 | 절대 날짜 `exit_before` |

**수량은 alpha-pulse만 계산한다**
- TA는 bps 단위 정수 파라미터와 `risk_per_share`(호가 검사를 하지 않는 금액 타입 `RiskAmount`)만 내보낸다. 각 값은 pydantic 경계로 막힌다.
  - `risk_bps_of_sleeve` 50 또는 25
  - `max_position_bps_of_sleeve` ≤ 2000, 갭 리스크 상한이 적용됨
  - `max_adv_participation_bps` 100

**출력 계약**
- rc 0이면 stdout은 entry·manage에서 정확히 3줄, settle에서 1줄(`SWING_SETTLE_JSON:`)이다. `SWING_PLAN_JSON:`은 ENTRY, `SWING_MANAGE_JSON:`은 MANAGE용이다.

  ```text
  SWING_DECISION: <word>
  SWING_PLAN_JSON: {...}     또는     SWING_MANAGE_JSON: {...}
  SWING_REPORT_SAVED: <path>
  ```

- JSON 줄은 ASCII 엄격 JSON이며 LLM이 쓴 문장을 담지 않는다.
- 종료 코드는 0/1/2/3 네 가지다.
- 장기 `contract_reader`로 이 출력을 읽으면 결정·리포트·계획 모두 `None`이 나온다. 테스트로 고정한다.

**실패하면 닫힌다**

| 상황 | 결과 |
|---|---|
| ENTRY에서 데이터 미검증 | `NO_TRADE`(`degraded=true`) |
| MANAGE에서 데이터 미검증 | `REVIEW`(변경 없음) |
| 판단 노드(Setup, Trader, Critic, PM, Reviewer)가 구조화 출력에 실패 | `REVIEW`(사유 코드 포함, 주문·변경 없음) |

판단 노드는 free-text로 다시 호출하지 않는다.

**운영 안전장치**
- `TRADINGAGENTS_SWING_LIVE=off|entry|full`이다(값은 `live_level`). 기본값 `off`(shadow)에서는 ENTER가 `NO_TRADE(ENTRY_DISABLED)`와 실행 불가 사본 `shadow`로 바뀐다.
- 이 문서는 "live"를 두 낱말로 나눠 쓴다(§2.8).
  - **realtime**: `--historical`이 아닌 실행(DATE를 준 `settle`은 historical로 친다). `as_of`는 시계의 현재 시각이다. historical의 `as_of`는 `DATE 21:30 KST`이고 시계보다 늦으면 rc 3 `DATE_INVALID`다(§2.8 6단계).
  - **executable**: `live_level ∈ {entry, full}`이고 `--quant-only`·`--historical`·`--dev`가 모두 아니며 시장이 `RULES.live_markets`(P3까지 `("KR",)`)에 있는 실행. 실행 가능한 계획은 executable 실행에서만 나온다. 그 밖의 실행은 같은 계산을 shadow로만 낸다(US는 P4까지 `MARKET_SHADOW_ONLY`).
- swing 설정은 `.env`가 로드되기 전에 찍은 환경 스냅샷에서만 읽는다.
- 위험 관련 상수는 코드 상수다. env로 덮어쓸 수 없고, `rules_hash`로 함께 출력된다.
- realtime 실행에는 스키마를 통과한 swing book이 필요하다(`--dev` 제외).
- executable ENTRY에는 `sub_ledger_enforced=true`와 실행 능력 선언(capabilities)이 더 필요하다. shadow 실행에서는 이 둘이 없어도 경고 `CAPABILITY_NOT_DECLARED`만 남기고 shadow 브래킷을 만든다.

**영속성**
- 저장 위치는 `swing_root = <TRADINGAGENTS_RESULTS_DIR>/swing/`(store·리포트·상태로그)와 `swing_cache = <TRADINGAGENTS_CACHE_DIR>/swing/`(캐시, 원자적 쓰기)다. 둘 다 절대 경로로 정규화한다. 장기 파이프라인의 파일은 건드리지 않는다.
- 키 `(ticker, signal_date, mode, variant[, position_id])`(variant = `standard` | `quant_only`)는 모든 ENTER와 `shadow`가 붙은 NO_TRADE(둘 다 degraded 여부와 무관), 그리고 처음 나온 비-degraded NO_TRADE가 차지한다. REVIEW와 `shadow` 없는 degraded NO_TRADE는 차지하지 않는다(MANAGE 규칙은 §6.2). 같은 키로 다시 실행하면 저장된 계획을 그대로 다시 내보낸다(replay).
- 계획의 `degraded`는 `contract.plan_degraded` 한 곳에서 정한다: degraded 사유 코드, ENTRY의 증거 노드 miss 경고, KR 소스 경고가 있는 MANAGE HOLD(§5.5).
- `--dev`와 `--historical` 실행은 운영 키 공간과 분리된 `<swing_root>/store/nonrealtime.jsonl`에 쓴다.
- `settle` 명령이 triple-barrier 방식으로 정산한다.

**단계**

| 단계 | 내용 |
|---|---|
| P0 | 계약 동결. 골격은 `REVIEW(PIPELINE_NOT_READY)`만 낸다 |
| P1 | 결정론 quant. shadow, LLM 0, quant-only 기준선 |
| P2 | LLM ENTRY를 shadow로 운영 |
| P3 | KR ENTRY 소규모 실주문(executable)과 결정론 MANAGE |
| P4 | Reviewer, MR/GAP/PEAD, 공매도, 매크로 경고, US 아침 배치(`live_markets`에 US 추가), 백테스트 |

---

## 1. 목표·범위·비범위

### 1.1 목표

1. alpha-pulse가 기계적으로 집행할 수 있는 다음 세션용 **조건부 진입 브래킷**을 만든다.
   - 진입 조건, 손절, 목표가, 시간손절, 이벤트 회피 날짜를 담는다.
   - 매일 밤 열린 스윙 포지션을 **다시 평가**한다(HOLD / TIGHTEN_STOP / TAKE_PARTIAL / EXIT).
2. `NO_TRADE`를 정상적이고 자주 나오는 결과로 다룬다. 장기 파이프라인의 Hold와는 다른 개념이다.
3. 계약 안전을 최우선으로 한다.
   - 실패는 닫힌다(주문 없음, 변경 없음).
   - 단위와 어휘는 하나뿐이다.
   - 장기 계약과 문법이 겹치지 않는다.
4. 장기 파이프라인의 행동·출력·파일·의존성에 아무 영향도 주지 않는다.

### 1.2 범위: 전체 설계와 단계 배치

| 영역 | 전체 설계(이 문서) | MVP (P1–P3) | P4 |
|---|---|---|---|
| 셋업 | breakout, pullback-to-MA, mean-reversion, gap, post-earnings drift | **BO, PB** | MR, GAP, PEAD |
| 이벤트 | 실적, 공시, 옵션만기, MSCI, FOMC/CPI | 실적(확정·추정), 공시·거래소 공지, 기준가·권리 이벤트(**차단**) | 만기·MSCI·FOMC/CPI(**경고만**) |
| KR 신호 | 수급, 공시, 공매도, 가격제한, VI, 시간외 | 수급, 공시·공지, 가격제한, VI(경고), 시간외 | KRX 공매도 |
| 레짐 | 지수 추세·변동성(+VIX/FX/분배일) | 지수 추세 + 실현변동성 백분위 | VIX/FX 오버레이, 분배일 |
| MANAGE | 강제 규칙 + Position Reviewer | 강제 규칙 + `exit_before` 갱신 | Reviewer + Catalyst 갱신 |
| 시장 | KR(우선), US(공통 데이터) | KR executable, US shadow(`RULES.live_markets = ("KR",)`) | US 아침 배치 executable |
| 평가 | settle, PM 실적 통계, reflector, 백테스트 | settle(bar walk), 코드로 계산한 실적 통계 | reflector, 백테스트, 1시간봉 정산 |

### 1.3 비범위

- 공매도와 숏 포지션
- 장중 판단, 피라미딩(추가 매수)
- 장기 슬리브 조정
- 포트폴리오 최적화
- 주문 집행 자체(alpha-pulse 책임)
- 새 서드파티 의존성. pandas, pydantic, requests, langchain/langgraph, yfinance만 쓰고 stockstats는 쓰지 않는다.
- 체크포인트 재개(v1). replay 멱등성으로 대신한다.
- `tradingagents swing` CLI. `cli/main.py`를 고쳐야 하므로 보류하고 `swing_main.py`로 대신한다.

### 1.4 사용자 결정과 설계 위치

| 사용자 결정 | 반영 위치 |
|---|---|
| 1. alpha-pulse가 직접 주문(AUTO_EXECUTE) | §5 계약, §5.9 요구사항, §7.5 킬스위치 |
| 2. 2–10세션, 일봉, 21:30 KST 이후 조건부 계획 | §3.2 세션, §3.9 브래킷, §3.15·§5.3(`valid_sessions=1`) |
| 3. KR 우선 + US 공통 데이터 폴백 | §3.1, §3.5, §3.13(`NOT_APPLICABLE`) |
| 4. 진입 브래킷 + 야간 MANAGE | §2.4, §3.14, §5.4 |
| 5. 별도 슬리브, 장기 보유는 참고 플래그만 | §5.8 book, §5.9 A8, §4.4.8 PM |
| 6. gate-first 하이브리드 B | §2.3 토폴로지 |
| 7. 롱온리, NO_TRADE는 1급 결과 | 전체 |
| 8. LLM은 기존 심층분석(`main.py`)과 **같은 모델·effort·Vertex API·자격증명** | §2.7(동기화 테스트로 고정) |
| 9. 야간 배치 전용, 셋업이 없으면 조기 종료 | §2.3, §3.10 |
| 10. MANAGE MVP는 결정론 규칙, LLM Reviewer는 P4 / US는 P4까지 shadow | §2.4, §10, §3.15(`live_markets`, `manage_reviewer_enabled`), §5.6(`MARKET_SHADOW_ONLY`), §7.5 |
| 11. 실적을 넘겨 보유하지 않음, 날짜 미상은 reduced (Q5) | §3.6 |
| 12. 비공식 KR 소스는 fail-closed로 수용 (Q6) | §3.1, §3.10 |
| 13. alpha-pulse가 장중 감시·종가 단일가 청산 구현 (Q2) | §5.9 A6–A7 |
| 14. 장기 보유 종목과 중복 진입 허용, reduced (Q4) | §3.12, §5.9 A8 |
| 15. 위험 수치는 권장 기본값 (Q1) | §3.15, §11 |

---

## 2. 아키텍처

### 2.1 모듈 배치

```
swing_main.py                       # 루트 진입점: .env 로드 전 env 스냅샷 → runner.main
tradingagents/swing/
  __init__.py                       # docstring만. 아무것도 import하지 않음
  contract.py                       # 동결 어휘: stdout 접두사, action/stage/reason/warning enum, id 문법,
                                    #   노드 이름 N_*, 역할 키, SWING_STATE_KEYS, BRIEF_SECTIONS, env 이름, rc 표,
                                    #   canonical_json(), CODE_VERSION, market_of(), is_realtime(), is_executable(),
                                    #   REASON_META, DEGRADING_WARNINGS, plan_degraded()
  rules.py                          # 모든 수치 규칙(RULES), RULES_VERSION, rules_hash(), validate_rules()
  config.py                         # build_swing_config(environ, flags),
                                    #   validate_swing_config(cfg, *, lt_results_dir, lt_cache_dir), SwingConfigError(code)
  book.py                           # SwingBookInput(pydantic, extra=forbid), parse_book()
  schemas.py                        # 방출 모델: SwingEntryPlan, SwingManagePlan, SwingSettleSummary (+하위 모델)
  render.py                         # 결정 markdown 렌더(고정 영어 제목, Rating: 라벨 금지)
  state.py                          # SwingAgentState(MessagesState), SwingDebate
  setup.py                          # build_entry_workflow / build_manage_workflow / build_quant_only_workflow,
                                    #   라우터, 완전한 *_PATH_MAP
  graph.py                          # SwingTradingGraph(리졸버 함수 차용, run_entry/run_manage/settle)
  validator.py                      # materialize_entry_plan / materialize_manage_plan (절대 raise 안 함)
  store.py                          # SwingStore(JSONL, flock, claim/replay, stats), StoreKey(variant 포함)
  evaluate.py                       # simulate_plan(bar walk)
  settle.py                         # settle_all()
  reporting.py                      # write_swing_report_tree(), build_swing_report_header()
  output.py                         # StdoutFirewall, format_contract_lines(), guard_lines()
  runner.py                         # main(argv, *, environ, clock=None) -> int
  quant/
    sessions.py                     # as_of, 확정 세션 cutoff, 평일 투영, 지수 봉 기반 세션 수
    ticks.py                        # 호가단위·반올림·krx_daily_limits (유일 소유)
    indicators.py                   # pandas 지표(명목/수정 구분)
    regime.py   rs.py               # 지수 레짐, 상대강도
    kr_signals.py                   # 수급 요약, 공지·공시 분류, 지정/해제 추적
    events.py                       # 이벤트 항목, reaction_date, exit_before, KR 잠정실적 추정
    setups.py                       # detect_breakout(), detect_pullback() (P4: MR/GAP/PEAD)
    brackets.py                     # build_menu(): 진입×손절→목표·R:R (계획 숫자의 유일 소유)
    gates.py                        # pregate(), check_bracket()(유일한 게이트), manage_precheck()
    manage.py                       # 열린 포지션 지표, tighten 후보, 옵션
    brief.py                        # QuantSnapshot, render_brief(sections)
    builder.py                      # build_quant(): dataflows를 부르는 유일한 모듈, QuantFetchers 주입
  agents/
    prompts.py                      # 공통 블록, swing_system(market), brief_slice()
    llm.py                          # invoke_structured_or_none(), invoke_plain(), SwingCallCounter
    picks.py                        # LLM pick 스키마(정적 + 실행별 Literal 팩토리)
    setup_analyst.py catalyst_analyst.py debaters.py trader.py
    risk_critic.py portfolio_manager.py position_reviewer.py reflector.py(P4)
  backtest.py                       # (P4A) run_swing_backtest, summarize_swing, render_swing_summary,
                                    #   무작위 진입 기준선
tradingagents/dataflows/
  swing_bars.py                     # load_swing_bars(): yfinance auto_adjust=False, 자체 캐시, 원자적 쓰기,
                                    #   configure_yfinance_cache(dir)
  swing_yahoo.py                    # US 실적일
  swing_naver.py                    # basic(상태·시간외), trend(수급), disclosure(KOSCOM 공지), 페이지 뉴스
  swing_dart.py                     # 자체 _dart_get(timeout·재시도·페이지), 자체 corpCode 맵(원자적, 7일 갱신),
                                    #   list.json 공시(B), 거래소 공시 이력(I)
  (P4) swing_krx_short.py           # KRX MDC_OUT 공매도
tests/swing/ ...                    # 단위·그래프·저장소 테스트
tests/swing_contract/ ...           # swing_main.py 서브프로세스 계약 테스트 + 자체 fake 레이어 + README
```

**숫자·어휘마다 소유 모듈은 하나다.** 리뷰에서 지적된 중복 사본 문제의 해소책이다.

| 기능 | 유일한 소유 모듈 |
|---|---|
| 어휘: 접두사, enum, 코드, id 문법, 노드·역할·상태 키, env, rc | `swing/contract.py` |
| 계획 수준 `degraded` 판정(`plan_degraded`, §5.5) | `swing/contract.py` |
| 수치 규칙과 한계 | `swing/rules.py` |
| 호가단위·가격제한 | `swing/quant/ticks.py` |
| 계획에 들어가는 모든 가격·R:R·시간손절 | `swing/quant/brackets.py` |
| 게이트 판정(precheck, Trader 직후, Validator 재검증) | `swing/quant/gates.py:check_bracket` |
| 계획 materialize | `swing/validator.py`. `brackets` 결과를 복사만 하고 새 숫자를 만들지 않는다 |

**모듈 규칙**

| 규칙 | 검증 수단 |
|---|---|
| import 시점에 네트워크·파일 부작용이 없다 | 배포 walk |
| Python 3.10 호환 소스(문법과 API) | 권위 있는 검사는 기존 CI 3.10 잡이다. 그 잡에서 `tests/swing/test_import_all_swing_modules.py`가 모든 swing 모듈을 import하고 `swing_main.py`를 subprocess로 import한다. 보조로 `tests/swing/test_py310_compat.py`가 금지 이름을 AST로 검사한다(§9) |
| pyproject에 선언된 의존성만 쓴다 | 의존성 테스트 |
| `yfinance`는 `dataflows/`에서만 import한다 | `tests/test_layering.py:26-35` |
| swing은 stockstats를 import하지 않는다 | 신규 테스트 |
| `tradingagents.swing`을 import하는 비-swing 파일이 없다 | AST 테스트 |

- stockstats를 쓰지 않는 이유: 확인한 함정이 세 가지다.
  - `_N_max`류 컬럼이 미래를 본다.
  - Bollinger 결과가 요청 순서에 따라 달라진다.
  - 설정이 프로세스 전역 클래스 속성이다.
- 모든 `open()`에 `encoding="utf-8"`를 준다.
- 경로에 들어가는 티커는 반드시 `safe_ticker_component()`를 거친다.

**`swing_main.py` 전문**

```python
"""Swing pipeline entry point (alpha-pulse runs it by path; docs/INTEGRATION.md §1c).

    python swing_main.py entry  TICKER [DATE] [--quant-only] [--historical] [--dev] [--trace N]
    python swing_main.py manage TICKER POSITION_ID [DATE] [--dev] [--trace N]
    python swing_main.py settle [DATE] [--trace N]

DATE is YYYYMMDD or YYYY-MM-DD; it defaults to today in Asia/Seoul.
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
        from tradingagents.swing.runner import main   # eagerly imports every swing module
    except Exception as exc:               # an import-time failure is an input error, not a crash
        print(f"SWING_INPUT_ERROR: IMPORT_FAILED {type(exc).__name__}: {exc}", file=sys.stderr)
        return 3
    return main(sys.argv[1:], environ=caller_env)


if __name__ == "__main__":
    sys.exit(_main())
```

- `python <clone>/swing_main.py`로 실행하면 클론 디렉터리가 `sys.path[0]`이 된다. 그래서 운영 venv에 설치된 오래된 비-editable 패키지보다 클론의 소스가 먼저 잡힌다. `main.py`와 같은 원리다.
- 스냅샷과 import를 함수 안에서 한다. 모듈 최상단에서 문장 뒤에 import를 두면 ruff E402에 걸린다(CI가 `ruff check .`를 돌림).
- 스냅샷 직후 `TRADINGAGENTS_*`를 **하나도 남기지 않고** 비운다(예외 목록 없음). swing이 쓰는 값(`SWING_LIVE`, `SWING_BOOK`, `SWING_RESULTS_DIR`, `RESULTS_DIR`, `CACHE_DIR`, `LLM_MAX_RETRIES`, 시험용 `SWING_TEST_*`)은 모두 스냅샷 `environ`에서만 읽는다(§7.3). 그래서 `.env`의 `TRADINGAGENTS_*` 값은 `os.environ`에 들어오지도 않고(빈 값이 먼저 있으므로 `load_dotenv`가 덮어쓰지 않는다), swing은 어차피 스냅샷만 읽는다. `.env`의 인프라 변수(`GOOGLE_CLOUD_PROJECT`, `DART_API_KEY` 등)는 그대로 들어온다(§7.3 표).
- `swing_main.py`는 contract를 import할 수 없는 시점(패키지 import가 `.env`를 읽기 전)에 돌기 때문에 `SWING_INPUT_ERROR:`, `IMPORT_FAILED`, rc 3을 리터럴로 둔다. §5.1의 AST 어휘 규칙은 이 파일을 대상으로 하지 않고, 대신 `tests/swing/test_swing_main_sync.py`가 세 값이 contract 상수와 같은지 확인한다.
- `runner`는 모든 swing 모듈을 시작 시점에 한 번에 import한다(지연 import 금지). 배포 pull이 실행 중에 소스를 바꿔도(§5.9 A17), 한 실행 안에서 규칙과 계약 버전이 섞이지 않게 하기 위해서다. JSON에는 `rules_hash`와 `code_version`(= `swing/contract.py`의 `CODE_VERSION` 상수, `git rev-parse` 대신)을 싣는다(§5.3·§5.4·§5.7). swing 코드를 바꾸는 승격마다 `CODE_VERSION`을 올린다(§7.2 승격 체크리스트).
- `python -m tradingagents.swing` 형태의 `__main__.py`는 만들지 않는다(YAGNI).

### 2.2 클래스와 주요 인터페이스

```python
# graph.py
class SwingTradingGraph:                       # TradingAgentsGraph를 상속하지 않는다(아래 근거)
    _provider_kwargs_for = TradingAgentsGraph._provider_kwargs_for   # trading_graph.py:216-247
    _base_url_for        = TradingAgentsGraph._base_url_for          # :249-255
    _build_cached        = TradingAgentsGraph._build_cached          # :257-279
    _llm_for_tier        = TradingAgentsGraph._llm_for_tier          # :281-290
    def __init__(self, config: dict, *, store: "SwingStore", clock: Callable[[], datetime],
                 callbacks: list | None = None): ...
    def _llm_for(self, role: str): ...          # SWING_ROLE_KEYS 밖이면 KeyError(침묵 폴백 금지). §2.7
    def run_entry(self, ticker: str, trade_date: str, *, as_of: datetime, book: SwingBookInput | None,
                  flags: RunFlags) -> SwingRunResult: ...
    def run_manage(self, ticker: str, trade_date: str, position_id: str, *, as_of: datetime,
                   book: SwingBookInput, flags: RunFlags) -> SwingRunResult: ...
    def settle(self, *, as_of: datetime) -> SwingSettleSummary: ...

@dataclass(frozen=True)
class RunFlags:
    live_level: Literal["off", "entry", "full"]; quant_only: bool; historical: bool; dev: bool; trace: int

@dataclass(frozen=True)
class StoreKey:
    ticker: str; signal_date: str; mode: Literal["entry", "manage"]
    variant: Literal["standard", "quant_only"]; position_id: str | None = None

@dataclass(frozen=True)
class SwingRunResult:
    mode: str; ticker: str; trade_date: str; signal_date: str; outcome: str
    payload: dict                      # 방출 JSON(SwingEntryPlan/SwingManagePlan .model_dump(mode="json"))
    report_path: Path; state_log_path: Path | None; replayed: bool; stats: dict

# contract.py (어휘와 함께 두는 순수 함수)
def market_of(ticker: str) -> Literal["KR", "US"]: ...                     # 규칙 밖이면 ValueError → rc 3 ASSET_UNSUPPORTED(§5.7)
def is_realtime(flags: RunFlags) -> bool: ...                              # not flags.historical
def is_executable(flags: RunFlags, market: str, live_markets: tuple[str, ...]) -> bool: ...   # §2.8
def canonical_json(o) -> str: ...                                          # §5.1
def plan_degraded(mode: str, action: str, reason_codes: Sequence[str],
                  warnings: Sequence[str]) -> bool: ...                    # 계획 수준 degraded의 유일한 정의(§5.5)

# quant/builder.py
def build_quant(ticker: str, *, as_of: datetime, mode: Literal["entry", "manage"],
                book: SwingBookInput | None, position: dict | None, track_record: str,
                executable: bool,                                  # runner가 contract.is_executable(flags, market, RULES.live_markets)로 계산
                fetchers: QuantFetchers | None = None) -> QuantSnapshot: ...      # 데이터 문제로 raise하지 않는다
# executable이면 q.entry_kinds = book.capabilities.entry_kinds, 아니면 두 진입 종류 모두(§3.10). check_bracket은 q.entry_kinds만 본다.
def peek_signal_date(ticker: str, *, as_of: datetime, fetchers: QuantFetchers | None = None) -> str
                                                     # 봉이 없으면 평일 규칙으로 정한다(§3.2). None을 돌려주지 않는다

# quant/gates.py
def pregate(q: QuantSnapshot, book: SwingBookInput | None, flags: RunFlags) -> GateResult   # 모든 규칙 평가
def check_bracket(b: Bracket, q: QuantSnapshot, book: SwingBookInput | None) -> GateResult # 유일한 브래킷 게이트.
                                                     # RG_ENTRY_KIND는 q.entry_kinds(실효 진입 종류, §3.10)로 검사
def manage_precheck(q: QuantSnapshot, position: dict) -> ManagePrecheck

# validator.py — graph가 주입한 clock으로 generated_at을 찍는다. TOO_LATE는 state의 as_of로 판정한다
def materialize_entry_plan(state: Mapping, *, generated_at: datetime) -> tuple[str, dict, str]  # (outcome, payload, markdown)
def materialize_manage_plan(state: Mapping, *, generated_at: datetime) -> tuple[str, dict, str]

# store.py
class SwingStore:
    def __init__(self, path: Path): ...                       # swing_store.jsonl 또는 nonrealtime.jsonl(§6.2)
    def claimed(self, key: StoreKey) -> dict | None: ...
    def append_plan(self, record: dict) -> bool: ...          # flock 안에서 점유 확인 후 추가.
                                                              # 키가 이미 점유됐으면 추가하지 않고 False(§2.8).
                                                              # bracket_for_eval이 있는데 claims_key가 거짓이면 예외(§6.2 불변식)
    def append_outcome(self, plan_id: str, outcome: dict) -> None: ...
    def entry_plan(self, entry_plan_id: str) -> dict | None: ...
    def pending_for_settlement(self) -> list[dict]: ...
    def track_record(self, *, as_of: datetime, ticker: str) -> str: ...   # 코드로 렌더한 통계(§6.4)

# runner.py — clock은 tz-aware datetime을 돌려주는 함수(§2.8 시계)
def main(argv: list[str] | None = None, *, environ: Mapping[str, str] | None = None,
         clock: Callable[[], datetime] | None = None) -> int
```

`SwingBookInput`은 §5.8의 book 스키마이고, 위 시그니처의 book 인자는 모두 `parse_book()`이 검증한 이 모델이다(별도 `SwingBook` 타입은 없다).

**상속하지 않는 이유**
- `super().__init__`를 부르면 문제가 셋 생긴다.
  - 장기 그래프와 두 티어 LLM을 통째로 만든다.
  - `set_config`로 프로세스 전역 설정을 바꾼다(`trading_graph.py:175`).
  - swing 분석가 키를 넘기면 예외가 난다(`analyst_execution.py:66`).
- 상속을 하면 `propagate`, `settle_pending`, long-term `Reflector`가 장기 의미 그대로 호출 가능한 상태로 남는다.
- `isinstance`가 참이 되면 harness의 `propagate` spy 같은 장기 계약 표면과 섞인다.

**리졸버를 차용하는 이유**
- 네 함수는 `self.config`, `self._llm_cache`, `self.callbacks`, 그리고 서로만 읽는다. 직접 읽어서 확인했다.
- 이 함수들의 `__globals__`가 `trading_graph` 모듈이다. 따라서 CLAUDE.md가 정한 monkeypatch 대상 `tradingagents.graph.trading_graph.create_llm_client`가 swing 테스트에도 그대로 통한다.

**복사하지 않고 import만 하는 것**

| 대상 | 위치 |
|---|---|
| `run_config` | `dataflows/config.py:44-51` |
| `DEFAULT_CONFIG`, `news_region_for_ticker` | |
| `resolve_instrument_identity`, `build_instrument_context`, `get_language_instruction`, `report_or_absent`, `opponent_argument_or_opening` | |
| `NO_EXTERNAL_TOOLS` | |
| `create_sentiment_analyst` | 그대로 재사용 |
| `resolve_benchmark` | |
| `safe_ticker_component` | |
| `opendart_common.get_api_key`, `rate_limit.safe_get`, `kr_utils.is_kr_ticker` | |

**import하지 않는 것**
- `_validate_trade_date`(`trading_graph.py:43-54`): 미래 판정이 프로세스 TZ의 `date.today()`다(`date_window.py:33-35`). KST 오늘을 NY·UTC 레인에서 미래로 보고, YYYYMMDD도 받지 않는다. 날짜는 runner가 직접 파싱하고 KST로 검사한다(§2.8).
- `opendart_common.dart_get`: `timeout=20.0`을 고정하고 `safe_get` 기본 3회 시도(1–5초 backoff)를 쓴다(`opendart_common.py:113`, `rate_limit.py:75-119`). `**params`가 그대로 쿼리 문자열이 되므로 timeout을 넘길 방법도 없다. swing은 자체 `_dart_get`을 쓰고(§3.1), `dart_get`의 상태 의미는 drift 테스트로만 고정한다(§7.6).

`scrub_account_numbers`는 쓰지 않는다. swing book 스키마가 잔고 필드를 아예 거부하므로 지울 계좌 숫자가 처음부터 들어오지 않는다(§5.8).

### 2.3 ENTRY 그래프

노드 이름은 모두 `Swing ` 접두사를 붙인다. `contract.N_*` 상수로만 참조하므로 `_runtime.NODE_ROLES`나 CLI 하드코딩 이름과 충돌하지 않는다.

```
START
  │
  ▼
[Swing Quant] ─────► [Swing Pre-Gate] ──(실패: 모든 차단 사유)──────────────────────────┐
                           │ 통과                                                        │
                           ▼                                                             │
                 [Swing Setup Analyst] ──(miss → REVIEW)─────────────────────────────────┤
                           │ grade A/B/C/no_setup (권고)                                 │
                           ▼                                                             │
              [Swing Catalyst Flow Analyst]   (miss면 계속, degraded·reduced)            │
                           ▼                                                             │
                [Swing Sentiment Analyst]     (기존 노드 + swing llm_log 래퍼)          │
                           ▼                                                             │
                  [Swing Long Advocate]                                                  │
                           ▼                                                             │
                 [Swing No-Trade Skeptic]     (1라운드, 선형 엣지, 라우터 없음)          │
                           ▼                                                             │
                      [Swing Trader] ──(miss·지명 없음 → REVIEW)─────────────────────────┤
                           │ PROPOSE / NO_TRADE, 지명한 Bk (권고)                        │
                           ▼                                                             │
                    [Swing Risk Gate] ──(재검증 실패 = 버그 신호 → NO_TRADE(degr.))──────┤
                           │ 통과                                                        │
                           ▼                                                             │
                   [Swing Risk Critic] ──(miss → REVIEW)─────────────────────────────────┤
                           │ acceptable / reduce_risk / reject (모두 권고)               │
                           ▼                                                             ▼
               [Swing Portfolio Manager]                                    [Swing Early Exit]
                           ▼                                                             │
                 [Swing Plan Validator] ─────────────────► END ◄─────────────────────────┘
```

- **분석가는 순차로 돈다.** 결정론적 순서와 단순한 trace를 얻고, Naver 8 req/s 버킷을 공유하기 위해서다.
  - 새 분석가 노드는 `messages`를 반환하지 않는다. 그래서 재사용하는 sentiment 노드는 초기 `[("human", ticker)]` 메시지만 본다.
  - 재사용 sentiment 노드는 swing의 얇은 래퍼 노드(`N_SENTIMENT`) 안에서 돈다. 래퍼는 원래 factory 노드를 부른 뒤 `SwingCallCounter`의 증분(요청 수)으로 `swing_llm_log` 항목 하나를 덧붙이고, 헤더 정규식으로 miss를 판정해 `miss_code`에 남긴다(§4.4.3). 원래 factory는 수정하지 않는다.
- **Swing Early Exit**는 결정론 노드다.
  - 상태를 정해진 순서(pregate → setup → trader → gate → critic)로 읽고, `swing_llm_log`도 읽는다.
  - 그 결과로 `(outcome, decided_by, reason_codes, warnings, degraded)`를 정하고, 코드로 사유 표(ko/en)를 렌더한다. 증거 노드(Catalyst, Sentiment, 토론자)를 지난 뒤(Trader·Risk Gate·Critic 단계)에 끝나면 validator 5단계와 같은 판정으로 증거 노드 miss 경고를 `warnings`에 싣는다. `degraded`는 §5.5의 계획 수준 규칙(`contract.plan_degraded`)으로만 정한다.
  - 게이팅 역할의 obj가 None이고 그 역할의 `swing_llm_log` 항목 `miss_code`가 `LLM_BUDGET_EXCEEDED`면 `<ROLE>_MISS` 대신 `REVIEW(LLM_BUDGET_EXCEEDED, decided_by=RUNNER)`다.
  - Trader의 PROPOSE와 NO_TRADE는 둘 다 권고라 Early Exit로 오지 않는다(P4B-1). 다만 Risk Gate가 Trader가 지명한 브래킷을 거절하면 여전히 Early Exit로 와서 NO_TRADE(RISK_GATE)로 끝난다. 지명이 없거나 메뉴 밖인 pick은 SCHEMA_INVALID miss로 REVIEW(TRADER_MISS)다.
  - Critic의 reject도 권고라 Early Exit로 오지 않는다(P4B-1). Critic은 miss일 때만 Early Exit로 온다(REVIEW(CRITIC_MISS)).
  - Early Exit에서 끝나는 LLM 경로의 NO_TRADE는 Risk Gate 거절뿐이고 counterfactual이 없다. LLM 경로의 counterfactual은 CIO의 NO_TRADE에만 붙는다: Trader가 지명한 id, 메뉴에 없으면 B1. 메뉴가 비어 있으면 없음(§6.2).
  - LLM 호출은 0이다. 초안의 "no-trade note LLM"은 뺐다.
- **quant-only 변형**(P1 기준선): START → Swing Quant → Swing Pre-Gate → (통과) Swing Quant Pick → Swing Plan Validator → END. 실패하면 Early Exit로 간다.
  - LLM 노드가 그래프에 아예 없으므로 LLM 호출 0이 구조로 보장된다.
  - **Swing Quant Pick**(`N_QUANT_PICK`)은 결정론 노드다. 메뉴 1위 B1(§3.9 정렬의 첫 항목)을 고르고 `swing_quant_pick = {bracket_id: "B1", tier}`를 쓴다. `tier`는 quant가 알 수 있는 강제 사유(레짐 RESTRICTED, 장기 보유, `EARNINGS_DATE_UNKNOWN`, `WARN_DESIGNATION`) 중 하나라도 있으면 `reduced`, 아니면 `standard`다.
  - 여기서 나온 결과는 항상 shadow다: `NO_TRADE(QUANT_ONLY, …)` + `shadow`(`pm_decision = None`), `decided_by = QUANT_ONLY`(§5.6 0단계).

### 2.4 MANAGE 그래프

```
START → [Swing Quant (manage)] → [Swing Manage Pre-Check] ──┬─(검증 실패 | 강제 청산 | P3: 항상)──► [Swing Manage Validator] → END
                                                            ├─(P4, refresh)──► [Swing Manage Catalyst] ─► [Swing Position Reviewer] ─┐
                                                            └─(P4, no refresh)─────────────────────────► [Swing Position Reviewer] ─┴─► [Swing Manage Validator] → END
```

- **P3 MANAGE는 LLM을 부르지 않는다.** 데이터 검증 → 강제 규칙 → `exit_before` 갱신 → 그 외에는 HOLD(`decided_by=MANAGE_RULES`) 순서다.
- **P4**에서 Reviewer(deep, 구조화)가 켜진다. 처음에는 shadow로 돈다(§7.5).
- Reviewer를 켜는 스위치는 `RULES.manage_reviewer_enabled`다. P3에서는 `False`이고 `rules_hash`에 들어간다. P4에서 코드 변경으로만 `True`가 된다(env로 켤 수 없다). 라우터는 이 값만 읽는다.
- **모드 선택**: ENTRY와 MANAGE는 따로 컴파일한 그래프다(`workflow(mode)`를 처음 쓸 때 컴파일).
  - START에서 라우팅하지 않는다.
  - 모드마다 필요한 역할 LLM만 만든다.
  - 라우터 버그로 열린 포지션에 진입 분석이 도는 일이 구조적으로 불가능하다.

### 2.5 라우팅 규칙

| 라우터 | 조건 | 다음 노드 | 경로 맵 |
|---|---|---|---|
| `route_after_pregate` (entry 워크플로) | `swing_pregate.passed is True` | N_SETUP, 그 외 N_EARLY_EXIT | `{N_SETUP, N_EARLY_EXIT}` |
| `route_after_pregate_quant` (quant-only 워크플로) | `swing_pregate.passed is True` | N_QUANT_PICK, 그 외 N_EARLY_EXIT | `{N_QUANT_PICK, N_EARLY_EXIT}` |
| `route_after_setup` | obj가 있고 grade ∈ {A,B,C,no_setup}(모두 권고) | N_CATALYST, 그 외(miss) N_EARLY_EXIT | `{N_CATALYST, N_EARLY_EXIT}` |
| `route_after_trader` | obj.decision ∈ {PROPOSE, NO_TRADE}(모두 권고)이고 bracket_id가 있음 | N_RISK_GATE, 그 외(miss) N_EARLY_EXIT | `{N_RISK_GATE, N_EARLY_EXIT}` |
| `route_after_gate` | `swing_gate.passed is True` | N_CRITIC, 그 외 N_EARLY_EXIT | `{N_CRITIC, N_EARLY_EXIT}` |
| `route_after_critic` | obj.verdict ∈ {acceptable, reduce_risk, reject}(모두 권고) | N_PM, 그 외(miss) N_EARLY_EXIT | `{N_PM, N_EARLY_EXIT}` |
| `route_after_manage_precheck` | 검증 성공, 강제 없음, `RULES.manage_reviewer_enabled`(P4) | N_MANAGE_CATALYST 또는 N_REVIEWER, 그 외 N_MANAGE_VALIDATOR | `{N_MANAGE_CATALYST, N_REVIEWER, N_MANAGE_VALIDATOR}` |

- 라우터는 상태를 `.get`으로만 읽는다.
- 판단이 서지 않으면 언제나 안전한 쪽(Early Exit 또는 Manage Validator)으로 간다.
- 경로 맵은 워크플로마다 따로 둔다. langgraph는 경로 맵에 그 그래프에 없는 노드가 있으면 `compile()`에서 `unknown target`으로 실패한다(`langgraph/graph/state.py:1150-1155`, 설치본 1.2.11). 그래서 entry와 quant-only가 `route_after_pregate` 맵 하나를 함께 쓰면 둘 다 컴파일되지 않는다.
- 워크플로마다 두 가지를 테스트로 확인한다(#1088 교훈): 경로 맵의 모든 대상이 그 워크플로의 노드다. 라우터가 돌려줄 수 있는 모든 값이 그 맵 안에 있다.

### 2.6 상태 키 (`SwingAgentState(MessagesState)`, `contract.SWING_STATE_KEYS`)

`SwingAgentState`는 `AgentState`를 상속하지 않는다.
- `position_context`, `portfolio_context`, `past_context`, `final_trade_decision`, 장기 debate 상태는 일부러 선언하지 않는다. 장기 노드가 잘못 연결되면 계좌 정보를 조용히 읽는 대신 실패한다.
- 모든 값은 JSON 원시형이다. Pydantic 객체는 노드 안에서만 쓰고, 상태에는 `model_dump(mode="json")`한 결과를 넣는다.
- langgraph는 선언하지 않은 키를 조용히 버린다(`agents/state.py:76-79`). 그래서 모든 키를 선언하고 테스트 세 개로 지킨다(§9).

| key | type | writer | readers |
|---|---|---|---|
| `messages` | list (add_messages) | init, Sentiment | Sentiment |
| `company_of_interest`, `trade_date`, `asset_type`, `instrument_context` | str | init | LLM 노드 |
| `sentiment_report` | str | Sentiment | 토론자, Trader(헤더), PM(원문과 결정 사실 블록의 헤더), validator·Early Exit(헤더 파싱 결과 확인) |
| `swing_mode` | "entry"/"manage" | init | 라우터, validator |
| `swing_run_id` | str (uuid4 hex) | init | validator, store |
| `swing_as_of` | str (ISO, tz 포함) | init | Quant, validator |
| `swing_flags` | dict(RunFlags) | init | 라우터, validator |
| `swing_book` | dict (슬리브 요약·`long_term_holding`·`sub_ledger_enforced`·capabilities) | init | Pre-Gate, Quant Pick(장기 보유 티어), **PM 블록**, validator |
| `swing_position` | dict 또는 None (manage: 체결 사실 + store의 진입 계획 + `snapshot_sha`) | init | Quant(manage), Pre-Check, **Reviewer 블록**, Manage Validator |
| `swing_manage_since` | str 또는 None (fill_date) | init | Manage Catalyst |
| `swing_track_record` | str (store 통계, 코드 렌더) | init | brief `track_record` 섹션 |
| `swing_prior_plans` | list[dict] (같은 수준 재시도 후보 행, `store.prior_entry_plans`, ENTRY만. MANAGE는 `[]`) | init | Quant(brief `track_record` 섹션의 재시도 블록) |
| `swing_quant` | dict (QuantSnapshot) | Quant | Pre-Gate, Gate, Quant Pick(메뉴), Early Exit(counterfactual 브래킷), validator, runner(`bracket_for_eval` 구성), 리포트 |
| `swing_brief` | dict[str, str] (BRIEF_SECTIONS → 렌더 텍스트) | Quant | LLM 노드 |
| `swing_news` | str | Quant | Catalyst, Manage Catalyst(P4) |
| `swing_pregate` | dict {passed, codes, warnings, flags, degraded} | Pre-Gate | 라우터, Early Exit, Quant Pick(티어 강제 사유), validator(티어 강제 사유·경고), PM(결정 사실 블록) |
| `swing_setup_report` / `swing_setup_obj` | str / dict 또는 None | Setup | 라우터, Early Exit, 토론자, Trader, PM, validator(grade C·no_setup 강제) |
| `swing_catalyst_report` / `swing_catalyst_obj` | str / dict 또는 None | Catalyst | 토론자, Trader(헤더), Critic, PM, validator, Early Exit(miss 경고) |
| `swing_debate` | {advocate: str, skeptic: str} | Advocate, Skeptic | Trader, PM, validator·Early Exit(`DEBATE_INCOMPLETE`) |
| `swing_trader_report` / `swing_trader_obj` | str / dict 또는 None | Trader | 라우터, Early Exit, Gate, Critic, PM, validator |
| `swing_gate` | {passed, codes, bracket_id} | Risk Gate | 라우터, Early Exit, PM(결정 사실 블록) |
| `swing_critic_report` / `swing_critic_obj` | str / dict 또는 None | Critic | 라우터, Early Exit, PM, validator |
| `swing_pm_report` / `swing_pm_obj` | str / dict 또는 None | PM | validator |
| `swing_quant_pick` | dict {bracket_id, tier} 또는 None | Quant Pick(quant-only) | validator |
| `swing_manage_precheck` | {verified, forced_by, codes, options, refresh, exit_before} | Pre-Check | 라우터, Reviewer, Manage Validator |
| `swing_manage_catalyst_report` | str | Manage Catalyst | Reviewer |
| `swing_review_report` / `swing_review_obj` | str / dict 또는 None | Reviewer | Manage Validator |
| `swing_llm_log` | `Annotated[list[dict], operator.add]` {role, requests, miss_code} | 모든 LLM 노드(재사용 sentiment는 swing 래퍼가 대신 쓴다) | Early Exit, validator, 리포트, store |
| `swing_outcome` | str | validators, Early Exit | runner |
| `swing_plan` | dict | validators, Early Exit | runner, store |
| `swing_final_md` | str | validators, Early Exit | 리포트 |
| `swing_eval` | dict {eval_source, bracket_id} 또는 None (정산용 브래킷 지정, §6.2) | validators, Early Exit | runner, store |

**계좌 격리 불변식**은 토큰 스캔 테스트로 지킨다. 대상은 `tradingagents/swing/agents/**`이고 주석과 docstring은 제외한다.
- 토큰 `swing_book`은 `portfolio_manager.py`에만 나타날 수 있다.
- 토큰 `swing_position`은 `position_reviewer.py`에만 나타날 수 있다.
- 블록 빌더는 공용 context 모듈에 두지 않고 해당 두 모듈 안에 둔다.
- PM은 ENTRY의 마지막 LLM 노드이고 Reviewer는 MANAGE의 마지막 LLM 노드다. 둘이 쓴 내용은 다른 프롬프트로 흘러가지 않는다.

### 2.7 역할·티어·설정

| role key | 노드 | 티어·모델·effort |
|---|---|---|
| `swing_setup_analyst` | Swing Setup Analyst | quick: Sonnet 5.5, high |
| `swing_catalyst_analyst` | Swing Catalyst Flow Analyst | quick |
| `swing_sentiment_analyst` | Swing Sentiment Analyst | quick |
| `swing_long_advocate` | Swing Long Advocate | quick |
| `swing_no_trade_skeptic` | Swing No-Trade Skeptic | quick |
| `swing_trader` | Swing Trader | quick |
| `swing_risk_critic` | Swing Risk Critic | quick |
| `swing_portfolio_manager` | Swing Portfolio Manager | **deep: Opus 5.5, xhigh** |
| `swing_manage_catalyst` | Swing Manage Catalyst (P4) | quick |
| `swing_position_reviewer` | Swing Position Reviewer (P4) | **deep: Opus 5.5, xhigh** |
| `swing_reflector` | settle (P4) | quick |

- `SWING_DEEP_ROLES = {swing_portfolio_manager, swing_position_reviewer}`이다. 장기의 `ROLE_KEYS`·`DEEP_ROLES`(`trading_graph.py:33-40`)는 건드리지 않으므로 그 고정 테스트는 계속 통과한다.
- **LLM 블록은 기존 심층분석(`main.py`)과 같다(사용자 결정 8).** provider `vertex_anthropic`(Vertex Model Garden, ADC, `GOOGLE_CLOUD_PROJECT`), deep 역할은 Opus 5.5/xhigh, 그 외는 Sonnet 5.5/high, `anthropic_thinking="adaptive"`, `anthropic_max_tokens=32000`, `output_language="Korean"`. 자격증명(ADC, `DART_API_KEY`, `TYPESAFE_API_KEY`)도 같은 env 변수에서 읽는다.
  - **동기화 테스트** `tests/swing/test_llm_parity.py`: `build_swing_config(...)`의 (provider, deep/quick 모델, quick effort, deep effort, thinking, max_tokens, output_language)가 `main.build_config()`에서 뽑은 같은 값과 같아야 한다. 테스트만 `main`을 import한다(swing 코드는 import하지 않음). 심층분석 모델을 올리면 이 테스트가 실패해서 swing도 함께 올라간다.
  - `max` effort는 쓰지 않는다. 실측에서 thinking이 20k를 다 써서 tool 호출이 나오지 않았다(`main.py:62-67`).
  - 검증 근거: Opus 5.5/xhigh와 Sonnet 5.5/high는 운영 nightly(10-01/02/05)에서 이미 쓰이고 있다. 기존 `scripts/smoke_vertex_thinking.py`는 Opus를 `max`로 시험하므로 swing 쌍의 근거가 되지 못한다. 필요하면 swing 소유의 새 스크립트 `scripts/smoke_swing_vertex.py`(신규 파일, 기존 스크립트 수정 없음)를 P2 전에 한 번 돌린다.

```python
def build_swing_config(environ: Mapping[str, str], flags: RunFlags) -> dict:
    cfg = copy.deepcopy(DEFAULT_CONFIG)                    # main.py:69의 얕은 복사 함정 회피
    roots = _resolve_roots(environ, flags)                 # §6.1: swing_root, swing_cache, lt_results_dir,
                                                           #   lt_cache_dir. 모두 절대 경로. 빈 env 값 = 미설정
    cfg.update({
        # LLM 블록: main.py build_config(1621a91)의 값을 복사(그 모듈을 import하지 않는다)
        "llm_provider": "vertex_anthropic", "deep_think_llm": "claude-opus-5-5",
        "quick_think_llm": "claude-sonnet-5-5", "anthropic_thinking": "adaptive",
        "anthropic_max_tokens": 32000, "anthropic_effort": "high",
        "backend_url": None, "temperature": None, "max_tokens": None,
        "llm_max_retries": _opt_int(environ.get("TRADINGAGENTS_LLM_MAX_RETRIES")),   # "" = 미설정, 정수 ≥ 0 아니면 CONFIG_INVALID
        "vertex_project": None, "vertex_location": None,     # GOOGLE_CLOUD_PROJECT/LOCATION에서 해석
        "output_language": "Korean",
        "data_vendors": {**DEFAULT_CONFIG["data_vendors"], "news_data": "naver,yfinance",
                         "fundamental_data": "wisereport,yfinance"},
        "enable_kr_discussion_sentiment": True, "portfolio_notice_when_absent": False,
        "role_models": {r: {"provider": "vertex_anthropic", "model": "claude-opus-5-5",
                            "anthropic_effort": "xhigh"} for r in SWING_DEEP_ROLES},   # deep 역할만(아래 재시도 문단)
        # 장기 채널 무력화(이 프로세스 안에서)
        "position_context_from_env": False, "memory_log_path": None,
        "checkpoint_enabled": False, "benchmark_ticker": None,
        "enable_alpha_vantage_price_crosscheck": False,
        "results_dir": str(roots.swing_root),
        "data_cache_dir": str(roots.swing_cache),         # = <lt_cache>/swing. 재사용한 장기 코드가 이 프로세스에서
                                                          #   캐시를 쓰더라도 swing_cache 아래로 간다(§6.1)
        "swing_root": str(roots.swing_root),
    })
    return cfg
```

`build_swing_config`와 `validate_swing_config(cfg, *, lt_results_dir, lt_cache_dir)`는 실패하면 `SwingConfigError(code, detail)`를 던진다. 장기 루트 두 개는 `cfg`에서 읽지 않고 인자로 받는다(`cfg`의 `results_dir`·`data_cache_dir`는 이미 swing 경로로 덮였기 때문이다). runner는 예외가 가진 코드를 그대로 써서 stderr에 `SWING_INPUT_ERROR: <code> <detail>`을 남기고 rc 3으로 끝낸다.

| code | 조건 |
|---|---|
| `CONFIG_INVALID` | `role_models` 키가 `SWING_ROLE_KEYS` 밖(장기의 `portfolio_manager`를 붙여넣은 경우 포함), spec에 `provider` 또는 `model`이 없음, `anthropic_thinking`이 dict(`frozenset(build_kwargs.items())`에서 TypeError, `trading_graph.py:269`), effort가 검증된 쌍 밖, `validate_rules()` 경계 위반(§3.15), `TRADINGAGENTS_LLM_MAX_RETRIES`가 정수 ≥ 0이 아님(그대로 두면 LLM을 만들 때 `_coerce_max_retries`가 던진다, `factory.py:71-86`), `TRADINGAGENTS_SWING_TEST_NOW`가 tz 포함 ISO가 아님 |
| `LIVE_LEVEL_INVALID` | `TRADINGAGENTS_SWING_LIVE`가 `off`·`entry`·`full`·빈 값 밖(빈 값과 미설정은 `off`) |
| `PATH_COLLISION` | §6.1 충돌 규칙 |
| `SWING_ROOT_UNSET` | §6.1: swing_root를 정할 수 없음(`--dev` 밖) |
| `CACHE_ROOT_UNSET` | §6.1: `TRADINGAGENTS_CACHE_DIR`가 비었음(`--dev` 밖) |
| `TEST_CLOCK_FORBIDDEN` | §2.8 시계: 시험 시계 변수가 있는데 `live_level ≠ off` |
| `PLATFORM_UNSUPPORTED` | §2.8 0단계(POSIX와 `SIGALRM`이 없음). runner가 다른 무엇보다 먼저 검사한다 |

**재시도 횟수와 역할 해석**: `role_models`에는 deep 역할(`SWING_DEEP_ROLES`)만 넣는다.
- quick 역할은 swing의 `_llm_for`가 차용한 `_llm_for_tier("quick")`로 푼다. 이 경로의 `build_llm_kwargs`가 `llm_max_retries`를 이미 `max_retries`로 넘긴다(`factory.py:141-143`).
- deep 역할은 role 경로(`_provider_kwargs_for`, `trading_graph.py:216-247`)를 탄다. 이 경로는 `llm_max_retries`를 넘기지 않으므로, swing 자신의 `_llm_for`가 `kwargs = self._provider_kwargs_for(spec)`에 `max_retries`(설정됐을 때만)를 더한 뒤 `_build_cached`를 부른다.
- 그래서 두 티어 모두 `TRADINGAGENTS_LLM_MAX_RETRIES`를 따른다. 기존 코드는 바뀌지 않는다.
- `SWING_ROLE_KEYS` 밖의 역할은 `KeyError`다(장기 `_llm_for`처럼 조용히 tier로 떨어지지 않는다, `trading_graph.py:292-299`).
- quick 역할은 모두 같은 `(provider, model, location, kwargs)` 키라서 캐시된 클라이언트 하나를 함께 쓴다(`_build_cached`). 그래서 테스트는 `role_models`를 덮어써서 역할을 구분하지 않고, 노드 이름으로 역할을 가린다(§9).

### 2.8 실행 흐름 (runner)

**용어** (`contract.py`가 술어로 정의한다. 이 문서에서 "live"라는 낱말은 env 이름 `TRADINGAGENTS_SWING_LIVE`와 그 값 `live_level`에만 남는다)

| 용어 | 정의 | 묶인 규칙 |
|---|---|---|
| realtime | `--historical`이 아님(`is_realtime(flags)`. DATE를 준 `settle`은 historical로 친다). `as_of = clock()` | DATE는 KST 기준 오늘 또는 어제. book 필수(`--dev` 제외). BOOK_STALE. TOO_LATE 검사. I8 |
| executable | `live_level ∈ {entry, full}`이고 `quant_only`·`historical`·`dev`가 모두 아니며 `market ∈ RULES.live_markets`(`is_executable(flags, market, RULES.live_markets)`) | SUB_LEDGER_REQUIRED·EXECUTION_UNSUPPORTED가 차단 사유가 된다(§3.10). 실행 가능한 ENTER는 executable 실행에서만 나온다(§5.6 7단계) |

executable이 아닌 실행은 같은 계산을 끝까지 하고 결과를 shadow로만 낸다(`NO_TRADE` + `shadow`).

**시계**: `runner.main(argv, *, environ, clock=None)`. `clock`은 tz-aware `datetime`을 돌려주는 함수다. runner가 정하는 `as_of`, DATE 범위, BOOK_STALE, `generated_at`, `stale_after`는 모두 이 시계만 읽는다. graph와 validator는 runner가 넘긴 `clock`과 `as_of`만 쓰고 벽시계를 직접 읽지 않는다. 시계는 아래 순서로 정한다.
1. `clock` 인자가 있으면 그것(in-process 테스트).
2. 스냅샷에 `TRADINGAGENTS_SWING_TEST_MODE=1`이 있고 `live_level == off`면 `TRADINGAGENTS_SWING_TEST_NOW`(tz 포함 ISO)를 돌려주는 고정 시계(subprocess 계약 테스트). 형식이 틀리면 CONFIG_INVALID.
3. `TRADINGAGENTS_SWING_TEST_MODE`나 `TRADINGAGENTS_SWING_TEST_NOW`가 비어 있지 않은데 `live_level ≠ off`면 rc 3 `TEST_CLOCK_FORBIDDEN`. 운영은 시험 시계를 받지 않는다.
4. 그 외에는 `datetime.now(ZoneInfo("Asia/Seoul"))`.

**단계**
0. 플랫폼을 검사한다. `os.name == "posix"`이고 `signal.SIGALRM`이 있어야 한다. 아니면 rc 3 `PLATFORM_UNSUPPORTED`. env와 book을 읽기 전, argv를 읽기 전에 한다.
1. argparse로 인자를 읽는다. 사용법 오류면 rc 2. DATE와 TICKER는 문자열로 받아 아래에서 검사한다.
2. TICKER를 검사한다. `safe_ticker_component`가 거부하면 rc 3 `TICKER_INVALID`, 시장 규칙(`contract.market_of`, §5.7) 밖이면 rc 3 `ASSET_UNSUPPORTED`.
3. 스냅샷 `environ`에서 swing 변수를 읽는다(§7.3). 빈 값은 미설정과 같다. 위 규칙으로 시계를 정한다.
4. 설정을 만들고 검증한다(`build_swing_config` → `validate_swing_config(cfg, lt_results_dir=…, lt_cache_dir=…)`). 실패하면 `SwingConfigError`의 코드로 rc 3(§2.7 표).
5. `dataflows.swing_bars.configure_yfinance_cache(<swing_cache>/yfinance)`를 한 번 부른다(§3.1). 이 프로세스의 yfinance 사용(`peek_signal_date`, 종목 식별, replay, settle)은 모두 이 뒤에 온다.
6. 날짜를 검사한다. `today_kst = clock().astimezone(ZoneInfo("Asia/Seoul")).date()`.
   - DATE는 swing 자체 파서가 읽는다. 규칙은 `main._iso_date`(`main.py:20-35`)와 같고, 사본이며 import하지 않는다: 8자리 숫자면 `strptime(value, "%Y%m%d")`, 아니면 `date.fromisoformat(value)`. 둘 다 3.10에서 동작한다. ISO(YYYY-MM-DD)로 정규화하고, 형식이 틀리면 rc 3 `DATE_INVALID`.
   - DATE가 없으면 `today_kst`.
   - DATE > `today_kst`면 rc 3 `DATE_INVALID`(미래).
   - realtime이면 DATE ∈ {`today_kst`, `today_kst` − 1일}이어야 한다. 아니면 rc 3 `DATE_OUT_OF_REALTIME_RANGE`.
   - historical(`--historical`, 그리고 DATE를 준 `settle`)이면 `as_of = DATE 21:30 KST`(`RULES.historical_run_time_kst`)이고, `as_of ≤ clock()`이어야 한다. 아니면 rc 3 `DATE_INVALID`(아직 오지 않은 as_of)다. 그래서 DATE = `today_kst`는 21:30 KST부터 받는다. runner는 DATE를 준 `settle`을 historical로 다루므로(`is_realtime`이 거짓) 위 realtime 범위 검사를 받지 않는다.
     - 이유: as_of가 시계보다 뒤면 확정 세션 규칙(§3.2, `close(d) + buffer ≤ as_of`)이 아직 끝나지 않은 세션을 확정으로 본다. 예: DATE = KST 오늘로 14:00 KST에 부른 KR 실행, 같은 DATE로 03:00 KST(뉴욕 전날 14:00, 정규장 중)에 부른 US 실행. 장이 열려 있으면 yfinance는 그날의 live 행을 마지막 일봉으로 돌려주고(`yfinance/utils.py:687-711`, 1.6.0), 종목 봉과 지수 봉이 함께 부분 봉이라 기대 마지막 세션 검사도 D봉 구조 검사도 이를 잡지 못한다. `settle`은 그 값으로 운영 store에 append-only outcome을 남기고 정산된 plan은 다시 정산하지 않으므로, 잘못된 판정이 영구히 남는다(§6.3).
     - 이 조건이 있으면 `close(d) + buffer ≤ as_of ≤ clock()`이므로, as_of에서 확정으로 보는 세션은 실행 시점에 실제로 확정돼 있다. 같은 DATE로 다시 돌려도 결과가 같다.
     - realtime은 `as_of = clock()`이라 이 조건을 늘 만족한다.
   - `_validate_trade_date`는 쓰지 않는다(§2.2). 프로세스 TZ의 `date.today()`로 미래를 판정하기 때문이다.
7. book을 파싱한다(§5.8). 실패하면 rc 3. BOOK_STALE은 realtime에서만, 시계 기준으로 본다.
8. `StdoutFirewall`을 켜고 `signal.alarm(RULES.run_timeout_s[mode])`를 건다.
9. `with run_config(run_cfg):` 안에서 다음을 실행한다. `run_cfg`에는 `news_region`이 들어 있다.
   1. `peek_signal_date`로 signal_date를 정하고, store(§6.2: 운영 `swing_store.jsonl` 또는 `nonrealtime.jsonl`)에서 키 `(ticker, signal_date, mode, variant[, position_id])`의 점유 기록을 찾는다. 있으면 replay한다.
      - 저장된 `trade_date`가 요청 DATE와 같으면 저장된 JSON과 리포트 경로를 그대로 내보낸다.
      - 다르면 `NO_TRADE(ALREADY_DECIDED)`(manage는 `REVIEW(ALREADY_DECIDED)`)를 요청 DATE로 새로 만든다. `decided_by = RUNNER`, `degraded = false`, 키를 점유하지 않는다. 최소 리포트(제목, 사유 표, 원래 `plan_id`)를 새로 쓴다.
      - 어느 쪽이든 stderr에 `SWING_REPLAY`를 남기고 LLM을 부르지 않는다.
   2. 점유 기록이 없으면 그래프를 실행한다.
   3. 상태로그를 쓴다(best-effort).
   4. 리포트를 쓴다(필수).
   5. store에 기록한다(필수). `append_plan`이 False면 peek와 append 사이에 다른 프로세스가 키를 점유한 것이다. 그 점유 기록을 다시 읽어 위 규칙대로 replay하고, 자기 결과는 상태로그에만 남긴다.
10. 방출 JSON을 `model_validate`로 다시 검증한다.
11. `guard_lines`로 출력 줄을 검사한다.
12. 저장해 둔 fd 1에 계약 줄(entry·manage 3줄)을 쓴다. rc 0.

`settle [DATE]`는 0–6단계(티커 없음)를 거친 뒤 book 없이 정산한다. DATE가 있으면 `as_of = DATE 21:30 KST`이고 historical 의미(봉을 `as_of`에서 자름)로 돈다. 6단계의 historical 규칙대로 `as_of ≤ clock()`이어야 하고, 아니면 아무것도 정산·기록하지 않고 rc 3 `DATE_INVALID`다. DATE가 없으면 `as_of = clock()`이다(§6.3). 출력은 `SWING_SETTLE_JSON:` 1줄이다.

`backtest TICKER[,TICKER…] --start DATE --end DATE [--llm]`(§6.6)은 운영자 전용 경로다. 0–6단계를 아래처럼 바꿔 거치고, 7단계부터는 entry·manage의 단계 대신 §6.6의 격자를 돈다. 순서: 0 플랫폼 → 1 argv → 2 티커 목록(인자 순서대로. 빈 항목과 이미 나온 티커는 rc 3 `TICKER_INVALID`, 각 티커는 2단계 규칙) → 3 env·시계(`TRADINGAGENTS_SWING_LIVE`는 검증만 하고, 셀은 모두 `off`로 돈다) → 4 설정(`build_swing_config`의 `CONFIG_INVALID`, 그다음 `validate_swing_config`의 `PATH_COLLISION`과 나머지 `CONFIG_INVALID`) → 5 yfinance 캐시 → 6 `--start`·`--end`(형식, 1990-01-01 이전, `start > end`, `end`가 `today_kst` 뒤, `end 21:30 KST`가 시계 뒤면 rc 3 `DATE_INVALID`) → book은 읽지 않는다 → firewall과 alarm(셀마다, 날짜의 정산과 마무리 단계마다 다시 건다) → §6.6의 격자 → `guard_lines` → `SWING_BACKTEST_JSON:` 1줄(§5.7).

---

## 3. Quant 레이어 (결정론, LLM 0)

### 3.1 데이터 소스

모든 fetcher는 `dataflows/` 신규 파일에 있고 `router.py`에 등록하지 않는다. `builder.py`가 `QuantFetchers` 주입으로 직접 호출한다.

- **KR 함수**는 요청 전에 `is_kr_ticker`로 먼저 확인하고, 아니면 `VendorOutOfScopeError`를 던진다. 테스트는 US 심볼에 대해 `safe_get`이 한 번도 불리지 않았음을 단언한다.
- **반환 타입**은 각 dataflows 모듈 안에 정의한 dataclass다. swing 모듈은 import하지 않는다.
- **요청 설정**: `safe_get(..., timeout=RULES.source_timeout_s, max_retries=RULES.source_max_retries)` = 6.0초, 2회. `safe_get`의 `max_retries`는 총 시도 횟수다(`rate_limit.py:103`). DART도 같은 설정을 쓴다(자체 `_dart_get`, 아래).
- **호출 감싸기**: builder의 `source_call()`가 모든 예외를 잡아 `SourceStatus`로 바꾼다.

  | 값 | 뜻 |
  |---|---|
  | `OK` | 받았고 창을 다 덮음 |
  | `UNAVAILABLE` | 오류·시간 초과·키 없음 |
  | `PARTIAL` | 받았지만 창을 다 덮지 못함(페이지 상한) |
  | `OUT_OF_SCOPE` | 이 시장에 없는 소스(US의 `kr_*`·`dart`). 함수가 요청 전에 `VendorOutOfScopeError`를 던진다 |
  | `NOT_PIT` | 받았지만 point-in-time이 아니어서 시점 의존 값을 쓰지 않음(historical의 `kr_quote`, US `news`) |
  | `DISABLED` | 규칙으로 끈 소스(예약값. v1에는 쓰는 곳이 없다) |
  | `NOT_USED` | 이번 실행이 부르지 않음(P0 골격, replay가 새로 만든 결과) |

- **`sources` 키**(방출 JSON, 고정 8개): `bars`, `index_bars`, `kr_quote`, `kr_flow`, `kr_notices`, `dart`, `news`, `earnings`. 값은 위 `SourceStatus`다. `earnings`는 US에서 Yahoo 실적일, KR에서 DART 거래소 공시(I) 기반 추정의 상태다.
- **시간 예산**: Quant 전체에 `RULES.quant_budget_s`(60초) deadline을 둔다. 초과하면 남은 소스는 UNAVAILABLE이다.

| 함수 | 소스 | point-in-time 규칙 | 실패 시 |
|---|---|---|---|
| `load_swing_bars(symbol, *, as_of) -> SwingBars` | `yf.download(auto_adjust=False)`, 약 800일, `Open/High/Low/Close/Adj Close/Volume` | `as_of` 기준 확정 세션까지만(§3.2) | DATA_UNAVAILABLE |
| (지수) 같은 함수 | `^KS11`(.KS), `^KQ11`(.KQ), `SPY`(US). 매핑은 `resolve_benchmark(ticker, cfg)` 재사용 | 동일 | DATA_UNAVAILABLE |
| `get_us_earnings(ticker, as_of) -> list[EarningsRow]` | `Ticker.get_earnings_dates(limit=12)`, 시간대 America/New_York | 과거 행은 사실, 미래 행은 예정 | 경고 EARNINGS_DATE_UNKNOWN |
| `get_kr_quote_status(code, as_of) -> KrQuoteStatus` | `m.stock.naver.com/api/stock/{code}/basic`: `tradeStopType.name`, `tradableStatus`, `stockEndType`, `overMarketPriceInfo.overPrice`, `localTradedAt`, `marketSessionType` | 시점 의존 필드(정지 상태, 시간외 가격, `localTradedAt`, 세션)는 realtime 전용이고 `localTradedAt` 날짜가 맞아야 한다. historical에서는 이 필드를 버리고(`kr_quote = NOT_PIT`, 경고 `KR_STATUS_NOT_PIT`) 정적 필드(`stockEndType`, 종목명)만 상품 판정에 쓴다 | KR_STATUS_UNVERIFIED |
| `get_kr_investor_flow(code, as_of, sessions=21) -> list[FlowRow]` | `api/stock/{code}/trend?pageSize=&bizdate=as_of+1일`(해당일 **미만** 행 반환). 필드는 외국인·기관·개인 순매수(부호 있는 주식 수), `closePrice`, `compareToPreviousClosePrice` | as_of 이후 행 버림 | 경고 FLOW_DATA_MISSING |
| `get_kr_daily_list(code, *, before=None)` (P4B-2) | `m.stock.naver.com/front-api/stock/domestic/price/list?code=&size=100[&cursor=]`: 원주가 KRX 행(NXT 미포함)과 행마다 `basePrice`. `cursor` 없는 첫 쪽에만 D행이 있다 | 2026-09-14 이후 행의 H/L/C는 시간외 체결을 품으므로 가격으로 쓰지 않는다(§3.2). 비실시간 실행은 D 다음 첫 세션 행까지 쓰고 그 행에서는 `basePrice`만 읽는다 | 목록 실패는 Yahoo 프레임 그대로(§3.2 대체 경로) |
| `get_kr_minute_bars(code, *, start, end)` (P4B-2) | `m.stock.naver.com/front-api/chart/domesticPriceByTime/marketInfo?…timeFrame=minute&exchangeType=KRX`: KRX 분봉, 보존 약 7세션(`swing_naver.MINUTE_RETENTION_SESSIONS`) | 15:40 이전 봉을 합친 정규장 O/H/L/C만 쓴다(`sessions.KR_REGULAR_SESSION_END`) | 실패는 `minute_bars=None`: D가 확인 불가가 되고 과거 행은 그대로 교정된다 |
| `get_kr_adjusted_chart(code, *, start, end)` (P4B-2) | `api.stock.naver.com/chart/domestic/item/{code}/day`: 수정주가 차트 | 가격이 아니라 기업행사 날짜와 계수만 쓴다(§3.3) | 실패는 `chart_rows=None`: 저장된 확인 행사로 증명되면 계속, 아니면 대체 경로 |
| `load_kr_bar_store(cache_dir, ticker)` / `save_kr_bar_store(...)` (P4B-2) | `<swing_cache>/kr_bars/<SAFE_TICKER>.json`: 목록 행, 검증한 정규장 봉, 확인한 기업행사 | 운영 실시간 실행만 쓴다(§6.1). 읽기는 깨진 파일을 없는 것으로 본다 | 쓰기 실패는 기록만 하고 밤을 막지 않는다 |
| `get_kr_exchange_notices(code, as_of) -> NoticeList` | `api/stock/{code}/disclosure?page=` (KOSCOM 공지, ISO datetime) | `datetime ≤ as_of`. 30일을 다 덮지 못하면 PARTIAL | NOTICES_UNVERIFIED |
| `get_kr_news(code, start, as_of) -> str` | `api/news/stock/{code}`, page 1..5, `datetime` YYYYMMDDHHMM으로 **분 단위 cutoff** | `≤ as_of`, `≥ start` | 뉴스 블록 DATA_UNAVAILABLE |
| `get_disclosures(code, as_of, days=60)` | DART `list.json` `pblntf_ty=B`(주요사항보고). `corp_code`, `bgn_de = as_of − days`, `end_de = as_of`, `page_count=100`, 아래 페이지 규칙 | `rcept_dt ≤ as_of`(날짜 단위) | 실패·PARTIAL이면 DISCLOSURES_UNVERIFIED |
| `get_exchange_filings(code, as_of, days=730)` | DART `list.json` `pblntf_ty=I`(거래소공시), 같은 페이지 규칙. 잠정실적 이력, 관리종목·지정 공시, 그리고 최근 60일의 I 공시(LANDMINE·CORP_ACTION·CATALYST 분류 입력) | 동일 | 실패·PARTIAL이면 DISCLOSURES_UNVERIFIED. 최근 I 공시가 지뢰 판정 입력이므로 경고로 넘기지 않는다 |
| `swing_corp_code_for(code)` | DART `corpCode.xml`, **자체 캐시** `<swing_cache>/dart_corpcode.zip` | 7일마다 갱신. 임시 파일에 쓰고 `os.replace`로 교체 | DISCLOSURES_UNVERIFIED |
| (US 뉴스) `get_news.func(t, start, end)` | 기존 도구. 라우터가 naver 범위 밖으로 판정해 yfinance로 넘김 | 기존 규칙 | 뉴스 블록 DATA_UNAVAILABLE |

**소스를 이렇게 다루는 이유**
- **OHLCV 캐시**
  - swing은 `<swing_cache>/bars/<SAFE>-raw.csv`를 임시 파일에 쓰고 `os.replace`로 바꾼다.
  - 장기 파이프라인의 `{sym}-YFin-data.csv`는 절대 열지 않는다. 장기 쪽은 `auto_adjust=True`이고 쓰기가 원자적이지 않다(`ohlcv.py:224-256`, `:234 on_bad_lines="skip"`). 두 프로세스가 같은 파일을 만지는 경로를 없애는 것이 목적이다.
  - 캐시는 기대 마지막 세션의 확정 시각 이후, 같은 날 안에 쓴 경우에만 유효하다.
- **corpCode**: 장기 파일 `opendart_corpcode.zip`은 원자적이지 않게 써지고 갱신되지도 않는다(`opendart_common.py:66-72`). 그래서 swing은 자체 사본을 쓴다.
- **DART 호출은 swing 자체 `_dart_get`이다**
  - `swing_dart.py`는 `_dart_get(path, params, *, timeout=RULES.source_timeout_s, max_retries=RULES.source_max_retries)`를 둔다. 안에서 `safe_get(url, params={**params, "crtfc_key": key}, timeout=…, max_retries=…, secret=key)`를 부르고 응답 JSON의 `status`를 직접 읽는다. 장기 쪽에서는 `get_api_key()`만 재사용한다.
  - 장기 `dart_get`을 쓰지 않는 이유: `timeout=20.0` 고정에 `safe_get` 기본 3회 시도(1–5초 backoff)라서 한 호출이 약 70초까지 걸려 Quant 60초 예산을 넘는다(`opendart_common.py:113`, `rate_limit.py:75-119`). `**params`가 그대로 쿼리 문자열이 되므로 timeout을 넘길 수도 없다.
  - 상태 처리: `000` → OK. `013`("그 기간에 공시 없음")은 `list.json`에서 **정상 결과**이므로 빈 목록 OK로 바꾼다. 조용한 종목이 `DISCLOSURES_UNVERIFIED`로 막히지 않게 하기 위해서다. `020` → `RATE_LIMITED`, `010`/`011` → `KEY_ERROR`, 그 밖 → `OTHER`. 셋 다 결과는 `DISCLOSURES_UNVERIFIED`(fail-closed)이고, 구분은 stderr `SWING_STATS`와 알림용이다. 상태 코드는 JSON에서 읽으므로 오류 메시지를 파싱하지 않는다.
  - 장기 `dart_get`의 의미(`013` → `NoMarketDataError`, 그 밖 → `RuntimeError("OpenDART error {status}: ...")`, `opendart_common.py:116-119`)는 drift 테스트로 고정만 한다. swing은 실행 중에 `dart_get`을 부르지 않는다(§7.6).
  - **페이지 규칙**: `bgn_de = 창 시작일`, `end_de = as_of 날짜`, `page_count = RULES.dart_page_count`(100, list.json의 상한)로 요청한다. 결과는 최신순이다. `total_page`에 닿을 때까지(받은 가장 오래된 `rcept_dt` ≤ 창 시작일) 다음 쪽을 받는다. `RULES.dart_max_pages`(5)쪽 안에 창을 다 덮지 못하면 PARTIAL → `DISCLOSURES_UNVERIFIED`다. 잘리는 쪽이 창의 가장 오래된 공시이므로, 잘린 목록을 OK로 보면 지뢰·지정 검사가 조용히 열린다.
  - **유형**: `pblntf_ty`는 B(주요사항보고)와 I(거래소공시)만 묻는다. §3.5의 LANDMINE·CORP_ACTION·EARNINGS 키워드가 모두 이 두 유형에 속하고(2차 리뷰 판단, P1 probe로 확인), 양이 많은 D(지분공시)가 빠져 페이지 수가 준다.
  - `sources.dart`는 B 조회, I 조회, corpCode 중 가장 나쁜 상태다.
  - corp_code 매핑은 `corp_code_for`/`_load_corp_map`을 쓰지 않는다. 그 함수들은 장기 캐시 `opendart_corpcode.zip`을 읽고 쓰기 때문이다(I4). `swing_corp_code_for`가 자체 사본을 쓴다.
- **yfinance 자체 캐시**
  - yfinance는 `platformdirs.user_cache_dir()/py-yfinance`(Linux `~/.cache/py-yfinance`)에 sqlite 캐시(tz, cookie, isin)를 둔다(`yfinance/cache.py:54`).
  - `dataflows/swing_bars.py`가 `configure_yfinance_cache(dir)`를 공개한다. 이 함수는 공개 API `yfinance.set_tz_cache_location(dir)`를 부르고, 설치된 1.6.0에서 이것은 `set_cache_location`을 불러 tz·cookie·isin 캐시를 모두 옮긴다(`yfinance/cache.py:625-638`).
  - runner가 설정 검증 직후, `peek_signal_date`·종목 식별·replay·settle보다 먼저 `<swing_cache>/yfinance`로 한 번 부른다(§2.8 5단계). 같은 프로세스의 다른 yfinance 사용자도 이 뒤에 온다: 차용한 `resolve_instrument_identity → get_company_profile → yf.Ticker().info`(`context.py:59-79`, `fundamentals.py:266-270`)와 재사용 sentiment의 `_resolve_company_name`(`sentiment_analyst.py:69`).
  - `swing_bars.py` 안에서 늦게(첫 봉 요청 때) 부르면 안 된다. yfinance는 "캐시를 쓰기 전에 불러야 한다"고 적고(`cache.py:629`), 늦게 부르면 앞선 호출이 이미 HOME 캐시에 sqlite 파일을 만들어 I8을 깬다. 같은 날 봉 캐시가 맞으면 `load_swing_bars`가 yfinance를 아예 부르지 않을 수도 있다.
  - yfinance import는 `dataflows/`에서만 가능하므로(`tests/test_layering.py:26-35`) 이 함수가 `swing_bars.py`에 있고 runner는 이 함수만 부른다.
  - 테스트(I8): `yf.Ticker`와 `yf.download`에 spy를 걸어 `configure_yfinance_cache`가 그보다 먼저 불렸음을 단언한다. 새 HOME으로 subprocess를 돌린 뒤 `user_cache_dir()/py-yfinance`가 생기지 않았음을 단언한다.
- **US 뉴스는 날짜 단위다**: `get_news`는 YYYY-MM-DD를 받고, Naver 벤더도 기사 시각을 날짜로 자른다(`naver_news.py:33-36`). 그래서 분 단위 cutoff는 KR 뉴스(`swing_naver.get_kr_news`)에만 있다. realtime에서는 `as_of = now`라서 문제가 없고, 창은 `as_of`의 ET 날짜에서 끝난다. realtime이 아닌 빌드(`--historical`과 모든 백테스트 셀)의 `as_of`(d 21:30 KST = d 07:30/08:30 ET)는 US d 세션, 즉 plan의 진입 세션보다 앞선다. 그 뉴스는 swing Catalyst 분석가가 읽으므로(`swing_news`, §4.4.2), d에서 끝나는 날짜 단위 창은 진입 세션의 기사를 Catalyst·Critic·PM에게 넘긴다. 그래서 realtime이 아닌 빌드의 창은 `as_of`의 ET 날짜 전날에서 끝나고 폭은 같다(`[d − 1 − news_window_days, d − 1]`). yfinance 벤더는 창을 UTC `[start, end + 1일)`로 자르므로 d 00:00 UTC(전날 20:00 EDT / 19:00 EST)부터 `as_of`까지의 기사도 읽지 않는다(보수적인 손실이다). `--historical`에서는 US 뉴스에 `NOT_PIT` 라벨(`sources.news = NOT_PIT`)도 붙인다. yfinance는 지금의 최신 기사 목록만 주므로 창을 당겨도 point-in-time이 아니다. 재사용 sentiment는 historical에서 스텁으로 바뀐다(§4.4.3).
- **KR 유니버스**: v1은 `^[0-9]{6}\.(KS|KQ)$` 형태만 KR로 받는다(§5.7 시장 규칙). 접미 없는 6자리 코드는 `is_kr_ticker`는 받지만 `resolve_benchmark`가 SPY로, `news_region_for_ticker`가 None으로 풀어 레짐·세션 기준이 틀어진다(`kr_utils.py:20-28`, `settlement.py:30-35`, `default_config.py:247-258`). 그래서 그런 코드와 `0015G0` 같은 영숫자 코드는 rc 3 `ASSET_UNSUPPORTED`다.
- **Alpha Vantage**는 호출하지 않는다. 장기 파이프라인의 하루 25회 쿼터를 보존한다.

**종목당 요청 예산**
- KR(ENTRY): Naver 4–7회에 더해 P4B-2의 일봉 목록·분봉·수정주가 차트(저장이 있으면 3회, 첫 밤은 목록 쪽이 늘어 약 8회, 한 실행의 목록 쪽 상한 `rules.KR_DAILY_LIST_MAX_PAGES` 8), DART 보통 2회·최대 10회(B·I 각 1–5쪽. corpCode는 7일마다 1회), Yahoo 2회(종목 + 지수, 지수는 하루 캐시).
- US: Yahoo 2–3회.

### 3.2 세션, 신선도, 교차검증 (`quant/sessions.py`)

**as_of**
- realtime에서는 `clock()`(KST, tz 포함. 운영은 현재 시각, 테스트는 주입한 시계, §2.8)이다.
- `--historical`(백테스트·dev)과 DATE를 준 `settle`에서는 `DATE 21:30 KST`다. 이 값은 시계보다 늦을 수 없다. `DATE 21:30 KST > clock()`이면 runner가 rc 3 `DATE_INVALID`로 거절한다(§2.8 6단계). 그래서 아래 확정 세션 규칙이 확정으로 보는 세션은 실행 시점에 실제로 끝나 있다(`close(d) + buffer ≤ as_of ≤ clock()`). 이 상한이 없으면 장중(KR 14:00 KST, US 03:00 KST)의 부분 봉이 확정 봉으로 읽힌다.
- 모든 시간 계산은 프로세스 TZ에 의존하지 않고 `zoneinfo`로 명시한다(Asia/Seoul, America/New_York).

**확정 세션**: 세션 날짜 d는 `close(d) + buffer ≤ as_of`이면 확정이다.

| 시장 | 마감 | buffer |
|---|---|---|
| KR | 15:30 KST | 60분 (Naver `closePriceSendTime 1630`과 일치) |
| US | 16:00 ET | 30분 |

`as_of` 이후에 확정되는 봉(부분 봉)은 버린다.

**신호 세션**(`signal_date`)
- 종목 봉 중 확정된 마지막 세션이다.
- KR 21:30 실행 → KR D.
- US는 21:30 KST에 돌든 07:00 KST에 돌든 US D−1이다.
- **봉이 없을 때**(종목 봉을 받지 못함, 또는 P0 골격): `close(d) + buffer ≤ as_of`인 가장 최근 평일 d를 signal_date로 쓴다(평일 투영). 그래서 `signal_date`와 `stale_after`는 언제나 정해지고, store 키도 언제나 있다. 그 계획은 degraded다. 봉이 없으면 Pre-Gate·MANAGE 검증이 `DATA_UNAVAILABLE`을, P0 골격이 `PIPELINE_NOT_READY`를 내고, 둘 다 degraded ✔ 사유 코드이기 때문이다(§5.5 계획 수준 규칙 1번).

**과거 세션 판정**
- 지수 봉을 권위 있는 기준으로 쓴다. 종목 봉은 거래정지로 빠질 수 있기 때문이다.
- 미래 세션은 평일로만 투영한다. 휴장일 표가 없으므로 근사치다(§5.9 A13이 alpha-pulse 달력을 권위로 정한다).

**stale 판정**: 기대 마지막 세션이 종목 봉이나 지수 봉에 없으면 `DATA_STALE`이다(ENTRY는 NO_TRADE, MANAGE는 REVIEW). 기대 마지막 세션을 정하는 방법은 시장마다 다르다.

| 시장 | 기대 마지막 세션 |
|---|---|
| KR (realtime) | Naver `basic.localTradedAt`의 날짜. 소스가 없으면 KR_STATUS_UNVERIFIED로 어차피 차단된다 |
| KR (historical) | `as_of` 시점 지수 봉의 마지막 확정 세션. basic은 point-in-time이 아니므로 쓰지 않는다 |
| US (realtime, MANAGE) | 확정 시각을 지난 최근 평일. 작은 NYSE 전일 휴장 표(2026–2027)는 휴장과 지연을 구분하는 데만 쓴다 |
| US (historical ENTRY) | `as_of` 시점 지수 봉의 마지막 확정 세션(§6.6). 휴장 표가 2026–2027만 덮으므로 그 밖의 휴장 다음 날을 지연으로 읽지 않는다. 달력 경고는 그대로 싣는다 |

US 휴장 표의 커버리지가 끝나면 다음과 같이 동작한다.
- 빠진 평일은 stale로 처리한다(실패하면 닫힘).
- JSON에 `CALENDAR_TABLE_EXPIRED` 경고를 싣고, 만료 `RULES.calendar_expiring_warn_days`(60)일 전부터는 `CALENDAR_TABLE_EXPIRING`을 싣는다.
- alpha-pulse가 이 경고로 알림을 보낸다.

**KR 피드 의미 (2026-09-14 KRX 시간외 시장 출범 이후)**
- Yahoo 일봉 OHLC는 정규장 공식값이다. 레벨과 정규장 손절 집행 기준으로 맞다.
- Naver chart·trend의 `closePrice`, H/L, 거래량은 시간외 체결을 포함한다.
- Naver `basic.closePrice`도 시간외 시장 도중에는 의미가 바뀐다. 19:05에는 272,000(정규장 값)이었지만, 리뷰어 probe에서는 19:49에 overPrice와 같아졌다.
- 그래서 **Naver `closePrice`는 정규장 종가로 절대 읽지 않는다.**

**KR 지연 교차검증**(`PRICE_UNVERIFIED`)
- Naver trend 행 d의 기준가 `base(d) = closePrice(d) − compareToPreviousClosePrice(d)`는 직전 세션의 공식 정규장 종가다. 리뷰어 예시: 269,500 − (−3,000) = 272,500 = Yahoo 09-29 종가.
- **세는 기준은 Yahoo 세션이다.** Yahoo 봉 기준 최근 `RULES.kr_crosscheck_sessions`(5)세션(≤ D) 가운데 Naver trend 행이 있는 날 d마다 `base(d)`와 Yahoo `Close(prev(d))`를 비교한다. `prev`도 Yahoo 세션 기준 직전 세션이다.
- 통과 조건: 비교한 쌍이 모두 `RULES.kr_crosscheck_tol_ticks`(1)틱 이내로 일치하고, 쌍이 `RULES.kr_crosscheck_min_pairs`(4)개 이상이다.
- P4B-2부터 검증된 경로에서는 비교하는 Yahoo 종가 자리에 교정한 `raw` 종가가 들어간다(교정 전 Yahoo로 돌리면 이미 고친 오류가 계속 `BASE_MISMATCH`를 낸다). 그래서 교정 뒤의 교차검증은 Naver 대 Naver이고 독립 출처 검증이 아니다(§12.8, 설계 §5.14 14번).
- **D행이 없으면**(21:30에 흔하다, 아래 수급 D행) D를 건너뛴다. 그 밤에는 `Close(D−1)`과 `Close(D)`가 검증되지 않고, 다음 밤 실행의 D행과 D+1행이 확인한다. 이때 경고 `SIGNAL_DAY_FLOW_MISSING`을 남긴다(이 경고의 발생 조건이 이것이다).
- Naver 행의 날짜에 Yahoo 봉이 없으면 바로 `PRICE_UNVERIFIED`다(어느 한쪽이 세션을 빠뜨렸다).
- 최근 20세션의 O/H/L/C는 호가단위 위에 있어야 한다. 단위를 벗어난 값은 최근 자본 변동 조정을 뜻했다(P4B-2 이전). 2025-03-04 이후 세션의 고가·저가는 KRX 중간가호가 값이어도 정상이다(`ticks.is_kr_midpoint`, `ticks.KRX_MIDPOINT_START`). 다만 Naver가 그 값을 확인해야 한다(Naver의 정확한 값과 같거나, Naver가 범위만 알 때는 범위 안, §12.8 U6). 시가·종가는 언제나 호가 위다.
- **KR 봉 검증(P4B-2, `quant/kr_bars.py`).** Yahoo가 1차이고, Naver 일봉 목록(원주가 KRX 행)·KRX 분봉·수정주가 차트가 모든 행을 검증해 틀린 값을 고친다. 정규장 값은 2026-09-14 이전 세션은 일봉 목록이고, 그 이후 세션의 H/L/C(시간외 체결 포함)는 가격으로 쓰지 않는다. 그 세션은 검증된 저장 봉 또는 분봉이 정확한 값이고, 없으면 목록 시가·다음 세션 `basePrice`·목록 H/L 범위다. 신호 세션 D(실시간)는 15:40 이전 분봉을 합친 정규장 봉이고, 분봉이 없으면 D는 확인 불가라 `PRICE_UNVERIFIED`다. Yahoo 프레임에 D가 없으면 지금처럼 `DATA_STALE`이다(Naver는 D를 만들지 않는다). Yahoo에 없고 목록에 있는 D 이전 세션은 행으로 넣는다. 프레임은 둘이다: 검증한 원주가 `raw`(교차검증, 호가 이력, 가격제한, 상·하한가 고착)와 신호 세션 기준 수정 계열 `adj`(지표, 셋업, bracket, 브리프, MANAGE, settle walk). `adj(D) = raw(D)`다.
- **Naver를 쓸 수 없는 밤(대체 경로).** 일봉 목록 실패·빈 응답·형식 오류, 목록이 `since`에 닿지 못함(`list_incomplete`), 확인할 수 없는 기업행사, 차트 실패(저장된 행사로 증명 못 함)는 Yahoo 프레임 그대로 지금의 규칙(20행 모두 호가 위)으로 돈다(막는 쪽). 분봉만 없으면 과거 행은 교정하고 D만 확인 불가다. `kr_daily`가 설정되지 않은 가짜와 US는 이 경로를 거치지 않고 Yahoo 규칙 그대로다.
- 신호 세션 D 자체는 아래 두 검사만 받는다. D의 종가는 다음 밤 실행의 지연 검증에서 확인된다. 가격제한 검사는 KRX가 만들 수 없는 값만 걸러 낸다.
  - **구조 검사**: H ≥ max(O,C), L ≤ min(O,C), Volume > 0, 호가단위 정렬.
  - **가격제한 검사(KR, F1)**: 기준가는 검증된 경로에서는 Naver 일봉 목록의 `basePrice(D)`다(KRX가 실제로 쓴 기준가라 분할·병합·재상장일에도 맞다, P4B-2 C14). 대체 경로에서는 `base = Close(prev(D))`다. prev(D)는 직전 Yahoo **종목** 봉이다(정지로 빈 세션은 건너뛴다. `LIMIT_LOCKED` 검사가 쓰는 종가와 같다). 허용 구간은 `krx_daily_limits(base)`(§3.8)를 양쪽으로 t = `RULES.kr_crosscheck_tol_ticks`(1)틱 넓히고, 하한 쪽은 기준가의 호가단위 하나 이상 넓힌 것이다(C-12). 하한 끝은 `min(lower에 tick_down을 t번 적용한 값, lower − tick_size(base))`다. `tick_down`은 가장 낮은 양의 호가에서 멈추고, `lower − tick_size(base)`가 0 이하이면(기준가 1) 쓰지 않는다. 상한 끝은 `n_ticks_up(upper, t)`다. ENTRY와 MANAGE가 같은 구간을 쓴다.
    - ENTRY는 D의 시가·고가·저가·종가를, MANAGE는 D의 종가만 검사한다(2026-10-13 사용자 답).
    - 검사한 가격 중 하나라도 구간 밖이거나, 유한하지 않거나, 0 이하이면 검사가 실패한다(`ticks.in_daily_band`는 예외를 던지지 않는다) → `PRICE_UNVERIFIED`.
    - 실행 전체로 보면 0 이하인 D봉 가격(시가·고가·저가·종가 어느 것이든)은 기존 검사(종가는 `ticks.krx_daily_limits`, 시가·고가·저가는 `kr_signals.tick_history_check`)가 예외를 던져 `QUANT_ERROR`다(가격제한 검사는 0 이하를 실패로 돌려줄 뿐 예외를 던지지 않는다). ENTRY는 `NO_TRADE [QUANT_ERROR]`, MANAGE는 `REVIEW [QUANT_ERROR]`이고 강제 규칙은 돌지 않는다(P4A 이전과 같다, §12.5 P4B로 넘긴 것). 유한하지 않은 D봉 가격은 `BAR_NAN`이다. 시가·고가·저가가 유한하지 않으면 호가 이력 검사가 실패해 `PRICE_UNVERIFIED`가 함께 붙는다. 종가가 유한하지 않으면 MANAGE는 `PRICE_UNVERIFIED`도 붙지만, ENTRY는 가격제한·호가 이력 검사가 돌지 않아 `BAR_NAN`만이다(P4A 이전과 같다).
    - 직전 종목 봉이 없으면(상장 첫 세션) 통과한다. 직전 종가가 유한하지 않으면 가격제한 검사를 하지 않는다. ENTRY는 이미 `unevaluable`로 `DATA_UNAVAILABLE`이고, 호가 이력 검사가 실패해 두 모드 모두 `PRICE_UNVERIFIED`다.
    - US에는 일일 가격제한이 없으므로 검사하지 않는다.
  - 이유: P3 최종 리뷰 F1, 2026-10-13 사용자 승인. KRX는 정규장에서 가격제한 밖의 체결을 받지 않고, Yahoo OHLC는 정규장 값이다(위 "KR 피드 의미"). 구조 검사만으로는 호가에 맞는 잘못된 봉 하나가 MANAGE에서 점유된 `STOP_BREACHED`·`INVALIDATION_CLOSE` EXIT나 조용한 HOLD를, ENTRY에서 점유된 `NO_TRADE(LIMIT_LOCKED)`를 냈고, 점유가 그 오류를 replay했다. 가격제한 밖의 종가는 언제나 `locked`를 켜므로 ENTER나 shadow까지는 가지 않았지만, 종가가 구간 안이고 O/H/L이 틀리면 돌파 trigger가 움직일 수 있다.
  - 하한 쪽 여유는 실제 하한가 고착(C = 하한가)을 검증된 값으로 남겨, 그 밤이 여전히 `STOP_BREACHED` EXIT가 되게 한다(A12). 이 여유는 식이 거래소 공표 쌍으로 고정되기 전에 정했으므로(`tests/swing/test_limits_published.py`, README P1 probe 점검표 5번 행), 하한 여유는 아래 초안 식의 하한가까지 덮도록 t틱이 아니라 기준가 1호가 이상이다(C-12). 2026-10-15 장 마감 뒤 고정한 공표 쌍 7개(세 구간마다 2개, 상한이 호가 구간을 넘는 1개; Naver polling과 Daum 시세가 같은 값)와 그날 KOSPI·KOSDAQ 일반 주식 2,739개(신규 상장 첫날 제외) 전부가 정정된 식과 같았고, 초안 식은 세 구간의 쌍마다 틀렸다. 여유는 그대로 둔다(규칙 동결, C-1): 정정된 식에는 필요한 것보다 넓을 뿐 실패하면 닫히는 방향이다.
    - 초안의 단순 식(하한 `ceil_tick(0.7 × base)`)은 기준가의 호가단위가 하한의 호가단위보다 큰 세 구간(base 2,010–2,845, 20,100–28,450, 201,000–284,500. 1,000–700,000의 호가 기준가 6,001개 가운데 306개)에서 정정된 식보다 하한의 2–4틱 아래다(예: base 20,150은 14,150 대 14,110, 201,500은 141,500 대 141,100, 2,015는 1,415 대 1,411). 상한은 어디서도 갈리지 않는다. t틱 여유뿐이면 실제 공식이 그쪽일 때 그 구간의 실제 하한가 종가가 구간 밖이라, 가장 나쁜 밤의 손절이 `STOP_BREACHED` EXIT 대신 `REVIEW [PRICE_UNVERIFIED]`가 된다. 기준가 1호가(5, 50, 500)는 그 구간의 하한 호가(1, 10, 100) 4틱보다 넓어서, 6,001개 기준가 모두에서 두 식의 하한가 종가가 구간 안이다(하한 끝: 20,150은 14,100, 201,500은 141,000, 2,015는 1,410). 기준가 1호가는 400원 이상의 기준가에서 가격의 0.25% 이하라, F1이 막으려는 잘못된 봉(잘못 조정된 분할, ±30%를 넘는 점프)은 그대로 걸러진다.
    - 공표 쌍은 그래도 세 구간마다 기준가를 하나 이상 담아야 하고(`test_limits_published.F1_LOWER_CROSSING_RANGES`), P4A 운영자 게이트가 그 테스트의 통과를 요구한다(§10). 식은 `LIMIT_LOCKED`와 day-1 한도도 정하고, 두 식 밖의 공식이면 하한 여유가 모자랄 수 있다.
  - 기준가가 바뀌는 날(권리락, 배당락, 분할·합병·감자 뒤 재상장, 정리매매)은 구간 밖일 수 있다. 그때는 실패하면 닫힌다: ENTRY는 degraded이고 키를 점유하지 않는 NO_TRADE, MANAGE는 §3.14(가격을 읽지 않는 강제 규칙은 그대로 돌고, 아니면 REVIEW)다. 키워드 예외는 두지 않는다(critic R3를 C-3이 대체했다, §12.5).
- 20세션보다 오래된 행은 고칠 수 있는 것은 고치고 막지 않는다. 경고 `HISTORY_ADJUSTED`는 검증된 경로에서는 `adj`에 계수 ≠ 1인 행(D 이전 확정 기업행사의 앞 행)이 있을 때 붙고, 대체 경로에서는 20세션보다 오래된 off-tick 봉에 붙는다(지금의 판정식). 대체 경로에서 레벨은 틱으로 반올림되므로 영향은 무시할 만하다.

P1 probe 과제였던 21:30 Naver `integration.totalInfos` D 당일 검사는 P4B-2가 대신한다. D의 정규장 O/H/L/C는 KRX 분봉에서 얻고 일봉 목록의 D행 시가와 대조한다(§12.8, 설계 부록 C).

**신호일 거래량은 잠정값이다.** 19:49 probe에서 Yahoo 당일 거래량이 Naver보다 11% 많았고, 과거 일자는 일치했다. 그래서 다음과 같이 다룬다.
- **게이트에 쓰는 거래량 지표는 D−1까지의 확정 세션으로만 계산한다**(`adv20_shares`, `adv20_value`).
- D의 거래량은 참고 정보로만 표시한다.
- 이렇게 하면 realtime과 백테스트(historical)가 같다.

**수급 D행**: 21:30에 없을 수 있다(19:11 probe에서 없었다). 있으면 포함하고 brief에 포함 여부를 적는다. 없으면 위 교차검증 규칙대로 건너뛰고 `SIGNAL_DAY_FLOW_MISSING`을 남긴다. 수급은 게이트가 아니라 LLM 근거로만 쓰인다. 백테스트에서는 D행 가용성을 모델링하지 않으므로 "non-PIT" 라벨을 붙인다.

### 3.3 지표 (`quant/indicators.py`, pandas만 사용)

**가격 레벨이 되거나 가격과 비교되는 모든 시계열은 명목 프레임에서 계산한다.**
- 명목 프레임은 Yahoo `Close`다. 분할과 자본 변동은 조정되어 있고 배당은 조정되지 않았다.
  - KR 종목은 P4B-2부터 검증을 통과한 경로에서 `adj` 프레임이다. 검증한 원주가 `raw`의 각 행에 그 행 뒤, D 이전 또는 D에 일어난 기업행사 계수(수정주가 차트 시가 ÷ 목록 시가의 계단, `basePrice` 비율로 확인)를 곱한 것이다(가격은 곱하고 거래량은 나눈다). Yahoo의 배율 봉은 쓰지 않는다. 대체 경로에서는 Yahoo `Close` 그대로다.
- 수정 프레임은 `factor_t = AdjClose_t / Close_t`를 그날의 O/H/L에 곱한 것이다(종가는 `Adj Close`). 수익률 기반 지표에만 쓴다. KR `adj`의 `Adj Close`는 `adj` 종가 × 그 행의 Yahoo 배당 조정 비율이다.
- 리뷰에서 지적된 "배당 조정된 MA를 명목 주문가로 쓰는 문제"가 이것으로 해소된다.

| 프레임 | 컬럼 |
|---|---|
| 명목(레벨) | `sma20`, `sma50`, `sma200`, `ema10` (Close)<br>`atr14` (Wilder, 아래 규약. TR = max(H−L, \|H−C₋₁\|, \|L−C₋₁\|), 첫 봉 TR = H−L)<br>`hh20_incl = H.rolling(20).max()` (**t 포함**), `hh15`, `hh55`, `hh60`, `hh250`, `ll10`(모두 t 포함). `min_periods`는 창 크기와 같음<br>`range10_atr = (max H₁₀ − min L₁₀)/atr`<br>`ext_ema10_atr = (C − ema10)/atr`<br>`clv = (C−L)/(H−L)`, H=L이면 0.5<br>`sma50_slope10 = sma50/sma50.shift(10) − 1`<br>pivot(아래 정의), 최근 `RULES.pivot_lookback`(120)세션<br>`gap_p99_adverse` = 250세션 동안 `max(0, (C₋₁ − O)/C₋₁)`의 99분위<br>`adv20_value = mean(C·V)` (D−1까지 20세션)<br>`adv20_shares = mean(V)` (D−1까지 20세션, 주식 수. 방출 `MarketRef.adv20_shares`는 `floor`한 int) |
| 수정(수익률) | `ret_5`, `ret_15`, `ret_20`, `ret_60` (`ret_n = C/C₋ₙ − 1`), `rsi14` (Wilder, 아래 규약), `rs_line = AdjClose/IndexClose` |

**pivot**(좌우 `RULES.pivot_fractal_bars` = 2봉 fractal)
- pivot high at i ⟺ `H_i > max(H_{i−2}, H_{i−1})`이고 `H_i ≥ max(H_{i+1}, H_{i+2})`. 왼쪽은 엄격, 오른쪽은 비엄격이다. KRX 호가가 굵어 같은 고가가 흔하므로, 같은 고가가 이어지면 첫 봉이 pivot이 된다.
- pivot low at i ⟺ `L_i < min(L_{i−2}, L_{i−1})`이고 `L_i ≤ min(L_{i+1}, L_{i+2})`.
- i + 2 ≤ t일 때만 확정이다.

**계산 규약**(골든 숫자를 정하므로 `indicators.py` docstring과 짧은 합성 시계열의 리터럴 출력 fixture로 고정한다)
- Wilder ATR·RSI: 처음 14개 값(TR, 또는 상승폭·하락폭)의 단순평균으로 시작하고, 그다음부터 `x_t = x_{t−1} + (v_t − x_{t−1})/14`(alpha = 1/14)로 재귀한다. `ewm(adjust=False)`를 첫 봉부터 돌리는 방식이 아니다.
- 실현변동성(레짐 `vol_pct`): 일간 로그수익률 `ln(C_t/C_{t−1})`(수정 종가)의 20세션 표준편차(`ddof=1`, pandas 기본) × √252.
- 신호 전 거래량(`volume_profile(frame)`, **계산된 증거일 뿐 어떤 규칙의 입력도 아니다**): 명목 `Close`·`Volume`만 읽고 신호일 행은 쓰지 않는다. `prior`는 마지막 행 앞 `VOLUME_PRIOR_SESSIONS`(5)개 행의 거래량(D−1이 첫째)이고, `prior_vs_adv20`은 각 값을 마지막 행 앞 정확히 `VOLUME_BASE_SESSIONS`(20)개 행의 평균 거래량으로 나눈 값이다(`adv20_shares` 규칙: 행이 모자라거나 NaN이 섞이거나 평균이 0 이하이면 `None`). 같은 20개 행을 각각의 전일 종가와 비교해 상승일(종가 > 전일 종가)·하락일(<)의 세션 수와 거래량 합(`up_sessions`, `down_sessions`, `up_volume`, `down_volume`)을 세고(보합은 어느 쪽도 아님), `up_down_ratio = up_volume / down_volume`이다. 행이 22개 미만이면 합산 필드는 `None`이고, `down_volume`이 0이거나 유한하지 않으면 비율이 `None`이다. NaN은 모두 `None`이라 JSON-native다. ENTRY 빌드에서만 계산하고(`QuantSnapshot.volume_profile`, MANAGE는 `None`) 계산이 실패해도 `None`일 뿐 `quant_error`가 아니다.

- 최소 이력은 **260세션**이다. hh250과 SMA200 워밍업 때문이다. 부족하면 DATA_INSUFFICIENT.
- **look-ahead 불변성 테스트**: 미래 봉 30개를 덧붙여도 t 시점의 snapshot이 바이트 단위로 같아야 한다.

### 3.4 레짐과 상대강도 (`regime.py`, `rs.py`)

**지수 레짐**: 지수 선택은 `.KS`→`^KS11`, `.KQ`→`^KQ11`(참고로 ^KS11도 표시), US→SPY.

`trend_state`:

| 상태 | 조건 |
|---|---|
| UPTREND | C > SMA20, C > SMA50 > SMA200, 기울기 > 0 |
| UPTREND_PULLBACK | SMA50 > SMA200, 기울기 > 0, C ≤ SMA20, C > SMA200 |
| DOWNTREND | C < SMA50 < SMA200, 기울기 < 0 |
| BEAR | DOWNTREND, C < SMA200, hh250 대비 낙폭 ≥ 20% |
| RANGE | 그 외 |

모든 값은 지수 봉 위의 값이고, "기울기"는 지수의 `sma50_slope10`(§3.3)이다.

`vol_pct`는 지수의 20세션 실현변동성(§3.3 규약)을 252세션 안에서 매긴 백분위다. KR과 US에 같은 방식을 쓴다. VIX는 P4다.

`gate`:

| gate | 조건 | 효과 |
|---|---|---|
| CLOSED | BEAR 또는 vol_pct ≥ 95 | REGIME_OFF |
| RESTRICTED | DOWNTREND 또는 vol_pct ≥ 80 | RS STRONG 셋업만 남기고, 티어를 reduced로 강제 |
| OPEN | 그 외 | |

**상대강도(RS)**
- `rel_n = ret_n(종목) − ret_n(지수)`, n ∈ {5, 20, 60}.
- `rs_state`:
  - STRONG: rel_60 > +5%이고 rs_line > rs_line의 SMA(`RULES.rs_sma_window` = 50)
  - WEAK: rel_60 < −5%이고 rs_line < 그 SMA
  - NEUTRAL: 그 외
- 60세션 기준을 쓰는 이유: 눌림목은 20세션 RS를 일시적으로 떨어뜨린다. 단기 RS로 판정하면 PB를 부당하게 불리하게 만든다.
- 섹터 RS는 point-in-time 섹터 맵이 없어서 하지 않는다.

**점수는 순위용**(0–100, `setup_score`)
- 계산: 50 + 20·[STRONG] − 20·[WEAK] + 10·[OPEN] + 10·[압축] − 10·[ext_ema10_atr > 1.5] + 10·[C ≥ 0.9·hh250], 0–100으로 자른다.
  - 점수는 항목의 합을 0–100으로 자른 값이다. `rs.setup_score_terms`가 `(라벨, 점수)` 쌍을 돌려주고(첫 항목 `base 50`, 이어서 해당하는 항목만), `setup_score`는 그 합을 자른다. 비교의 한쪽이 NaN이면 그 항목은 붙지 않는다. 브리프는 같은 항목을 셋업 줄에 보인다(§3.13).
  - 압축 = `range10_atr ≤ RULES.bo_range10_atr_max`(4.0). BO는 검출 조건에 이미 들어 있으므로 BO에서는 늘 참이다.
  - 가중치와 문턱(50, 20, 10, 10, −10, 1.5, 10, 0.10)은 모두 `RULES.setup_score_*`에 있다(§3.15).
  - §5.3 예시의 70 = 50 + 10(OPEN) + 10(압축). RS는 NEUTRAL, ext ≤ 1.5이고, hh250 ≥ hh55 = 79,400이라 C/hh250 ≤ 71,200/79,400 = 0.897 < 0.9이므로 52주 고점 항목은 0이다.
- **점수로 차단하지 않는다.** 초안에서는 RESTRICTED에 "≥ 70" 기준이 있었는데, 수급 항목이 없는 US는 구조적으로 그 점수에 도달할 수 없었다. 이 구조적 배제를 제거했다.
- 테스트: 최상 조건의 US 셋업이 OPEN과 RESTRICTED 레짐 모두에서 통과해야 한다.

### 3.5 KR 신호 (`kr_signals.py`)

**수급**
- 외국인·기관·개인 순매수를 `adv20_shares`(주식 수)로 정규화해 f1/f5/f20, i1/i5/i20을 만든다.
- `foreign_streak`(외국인 연속 순매수 일수)를 함께 계산한다.
- 라벨은 FLOW_SUPPORTIVE / FLOW_ADVERSE / FLOW_NEUTRAL이다.
- 수급은 게이트가 아니다. 근거로만 쓴다.

**상태**(basic)
- TRADING_HALTED: `tradeStopType.name ≠ TRADING`이거나 `tradableStatus ≠ tradable`. realtime 전용이다. historical에서는 이 필드를 쓰지 않고, point-in-time 소스만으로 판정한다: `as_of` 이전 KOSCOM 정지 공지, DART 거래소 공시, 마지막 봉 거래량 0(§3.10).
- UNSUPPORTED_INSTRUMENT: `stockEndType ≠ "stock"`(ETF·ETN 등), 종목명에 "스팩"이 들어 있음, 우선주(종목명 접미 "우", "우B" 등). 정적 속성이라 historical에서도 쓴다.

**KOSCOM 공지 분류**(30일, realtime·MANAGE 최대 `notice_max_pages`(3)쪽, historical ENTRY 최대 `HISTORICAL_NOTICE_MAX_PAGES`(10)쪽, 이후의 "해제" 공지가 앞선 지정을 취소)

| 분류 | 키워드 | 효과 |
|---|---|---|
| BLOCK | 투자경고, 투자위험, 매매거래정지, 단기과열, 정리매매, 관리종목 | ALERT_DESIGNATED 또는 TRADING_HALTED |
| WARN | 투자주의, 지정예고 | 경고 WARN_DESIGNATION, 티어 reduced |
| REF_PRICE | 권리락, 배당락, 기준가 | 보유 창(§3.6) 안이면 REF_PRICE_EVENT |

- 30일이 덮이지 않으면(PARTIAL) NOTICES_UNVERIFIED로 차단한다. historical도 같다. KOSCOM 공지는 최신순 페이지라서, `notice_max_pages`(3)쪽 안에 `as_of` 기준 30일 창이 닿지 않는 먼 과거 셀은 차단된다. realtime이 아닌 ENTRY 빌드(백테스트 셀과 단독 `entry --historical`)는 최대 `rules.HISTORICAL_NOTICE_MAX_PAGES`(10)쪽까지 넘긴다. 이 값은 `SwingRules` 밖의 `rules.py` 모듈 상수다(§3.15). realtime과 MANAGE는 `notice_max_pages`(3)를 그대로 쓴다. 페이지 크기 `PAGE_SIZE`는 20 그대로다. 서버가 조용히 줄이는 큰 페이지는 마지막 페이지처럼 보여 fail-open이 된다. 10쪽으로도 창이 닿지 않는 셀은 그대로 `NOTICES_UNVERIFIED`이고, 백테스트 요약이 종목별로 센다(§6.6). 비용: realtime이 아닌 KR ENTRY 셀 하나는 Naver 공지 요청을 최대 10번 한다(백테스트는 응답 memo가 있어 종목마다 서로 다른 쪽 최대 10개. 빈 쪽과 실패한 쪽은 다음 셀이 다시 묻는다). 요청마다 `source_timeout_s`(6초) × 시도 2회라, 느린 응답이 이어지면 10쪽이 `quant_budget_s`(60초)를 넘길 수 있다. 그러면 뒤에 오는 소스가 `UNAVAILABLE`("budget")이 되어 실패하면 닫힌다.
- 장기 지정(관리종목, 투자주의환기, 상장적격성)은 DART 거래소 공시 730일에서 지정/해제 쌍으로 보완한다.
- 급등 프록시: ret_5 ≥ +60% 또는 ret_15 ≥ +100%이면 ALERT_DESIGNATED로 차단한다(`ret_15`는 §3.3). 투자경고 요건의 근사치다.

**KR 미시구조 경고**(선택된 브래킷, 즉 ENTER나 shadow의 브래킷에 대해 계산한다. 차단하지 않는다)

| 경고 | 조건 |
|---|---|
| `STATIC_VI_NEAR` | KR이고 `trigger` 또는 `limit` ≥ `Close(D) × (1 + RULES.static_vi_warn_pct)`(0.08). 정적 VI는 기준가 ±10%에서 걸린다 |
| `AFTERMARKET_ABOVE_LIMIT` | `after_market_price > limit`. 다음 시가가 limit 위에서 열려 진입이 취소될 수 있다 |
| `AFTERMARKET_BELOW_STOP` | `after_market_price ≤ stop`. 다음 시가가 손절 아래에서 열려 arm되지 않을 수 있다 |

`after_market_price`가 없으면(historical, US, 소스 실패) 시간외 경고는 계산하지 않는다.

**DART 공시 분류**(`rm`에 '철'이 있으면 철회로 보고 무시)

| 분류 | 보고서명 키워드 | 효과 |
|---|---|---|
| LANDMINE | 유상증자결정, 전환사채권·신주인수권부사채권·교환사채권발행결정, 감자결정, 회생, 감사의견, 횡령, 배임, 상장적격성, 관리종목, 불성실공시, 상장폐지 | 30일 내면 LANDMINE_DISCLOSURE |
| CORP_ACTION | 무상증자결정, 주식분할결정, 주식병합결정, 합병결정, 분할결정 | 60일 내면 CORP_ACTION_PENDING. 권리락일은 본문에만 있어 v1은 보수적으로 차단 |
| EARNINGS | 잠정실적, 매출액또는손익구조 | 이벤트 추정 입력 |
| CATALYST | 자기주식취득결정, 단일판매ㆍ공급계약 | 근거만 |
| OTHER | 그 외 | 근거만 |

### 3.6 이벤트와 `exit_before` (`events.py`)

`EventItem` 필드: `{kind, date_local, reaction_date, source, confidence: confirmed|estimated, blocking}`

**반응일(reaction_date) 매핑**

| 이벤트 | 반응일 |
|---|---|
| US 실적, 장전(BMO) | 당일 |
| US 실적, 장후(AMC) | 다음 평일 |
| US 실적, 시간 불명 | 당일(보수적으로 이른 쪽) |
| KR 잠정실적 추정 | 아래 "KR 잠정실적 추정" 규칙. 대상 분기 창의 **창 시작일**을 반응일로 둔다 |
| KR, 이력 부족 | 최근 `RULES.kr_earnings_recent_report_days`(120)일 안에 보고일 r이 있었으면 창 = r + `kr_earnings_fallback_days`(91) ± `kr_earnings_fallback_tol_days`(10)일, 반응일 = 창 시작일(r + 81) |
| 추정 자체 불가 | 경고 EARNINGS_DATE_UNKNOWN, 티어 reduced. 차단하지 않음(§11 Q5) |

**KR 잠정실적 추정**(입력: `get_exchange_filings`의 I 공시 730일, `as_of` 이전 공시만)
1. EARNINGS 분류 공시 f마다 분기 `q(f)` = `rcept_dt`보다 앞선 가장 최근 분기말(3/31, 6/30, 9/30, 12/31)이고, 지연 `lag(f) = rcept_dt − q(f)`(일)이다.
2. 대상 분기: `as_of` 이하인 가장 최근 분기말 q0에 매핑된 공시가 이미 있으면(보고됨) 다음 분기말 q0 + 1분기가 대상이다. 없으면 q0이 대상이다. 이미 보고된 분기는 건너뛴다. 그래서 10월 초에는 다음 12월 말이 아니라 아직 보고되지 않은 9월 말 분기가 대상이 된다.
3. 서로 다른 분기의 이력이 `RULES.kr_earnings_min_history`(2)건 이상이면 창 = [q + min(lag) − pad, q + max(lag) + pad], pad = `kr_earnings_window_pad_days`(2)일이다. 모자라면 위 "이력 부족" 행을 쓴다.
4. 창 시작일 ≤ D < 창 끝이면 이미 시작된 창이다. 반응일을 D+1로 보고 EVENT_TOO_CLOSE로 차단한다.
5. 대상 분기(q0) 창이 공시 없이 D 전에 끝났으면 그 분기는 추정 실패로 본다(EARNINGS_DATE_UNKNOWN, reduced, 차단 안 함). 다음 분기말이 지나면 다음 분기가 대상이 된다.

**보유 창**: 브래킷의 첫 세션 s1(D 다음 평일)부터 `s1 + (time_stop_sessions + RULES.event_window_holiday_slack_weekdays)`평일까지다(평일 투영, slack = 3).
- 시간손절은 N번째 세션 종가(또는 `exit_at_close=false`면 N+1번째 세션 시가)에 청산하므로 [s1, s1 + N평일]이 최대 보유 구간이다.
- 평일 투영은 휴장을 모른다. 추석·설 연휴가 끼면 실제 N번째 세션이 투영보다 늦어진다. 그래서 창 끝을 3평일 늘려 연휴 뒤 실적 반응이 창 밖으로 빠지지 않게 한다. 달력 권위는 여전히 alpha-pulse에 있다(A13).
- REF_PRICE의 "보유 창"(§3.5)도 같은 창이다. Pre-Gate의 REF_PRICE_EVENT와 EVENT_TOO_CLOSE는 검출된 셋업 중 가장 긴 time_stop의 창을 쓴다(보수적). 브래킷별 `exit_before`와 RG_EVENT는 그 브래킷의 time_stop으로 계산한다.

**`exit_before` 계산**
- `exit_before`는 반응일이 보유 창 안에 있는 차단 이벤트들의 반응일 중 가장 이른 날이다. 창 밖의 이벤트는 `exit_before`를 만들지 않는다(그 전에 시간손절로 나간다). 다음 분기 KR 추정은 늘 있으므로, 이 범위가 없으면 KR `exit_before`는 null이 될 수 없다.
- 의미: alpha-pulse는 그 날짜 **개장 시점에 스윙 주식을 한 주도 갖고 있지 않아야 한다**. 체결일이나 목표가 체결 여부와 상관없이 적용된다.

**EVENT_TOO_CLOSE**
- 첫 세션(포함)부터 `exit_before`(제외)까지의 평일 수가 `min_hold_sessions`(2)보다 작으면 차단한다.
- 이미 시작된 추정 창은 반응일이 D+1인 것으로 보고 차단한다.

**예시(§5.3 golden, 005930.KS, signal 2026-09-17 목)**
- 가정한 이력: 과거 잠정실적 지연이 분기말 + 5–10일이다. 6/30 분기는 7월 초에 이미 보고됐다.
- 대상 분기는 9/30이고, 창 = 9/30 + [5 − 2, 10 + 2]일 = 10-03 – 10-12, 반응일은 10-03이다.
- BO(time_stop 5)의 보유 창은 s1 = 09-18(금)부터 09-18 + (5 + 3)평일 = 09-30(수)까지다.
- 10-03은 창 밖이므로 `exit_before = null`, `warnings = []`이다. 다른 차단 이벤트와 REF_PRICE 공지도 없다고 가정한다. 이 예시는 실적 창이 보유 창에 걸리지 않는 날짜를 일부러 골랐다.

**매크로·만기·MSCI는 P4다.** 차단하지 않고 경고만 한다. 정적 표에 `COVERAGE_END`를 두고, 만료가 가까워지면 JSON 경고로 알린다.

### 3.7 셋업 규칙 (`setups.py`)

검출기는 순수 함수다. 모든 조건의 값을 `evidence`에 남기고, 셋업 id는 `S1`–`S3`이다.

**BO: 압축 돌파 대기 (BREAKOUT)**

| 항목 | 규칙 |
|---|---|
| 추세 | C > SMA50 > SMA200, `sma50_slope10 > 0` |
| 고점 근접 | 0 ≤ (hh20_incl − C)/ATR ≤ 1.0 (**오늘 포함 고점**) |
| 압축 | `range10_atr ≤ 4.0` |
| 과열 아님 | `ext_ema10_atr ≤ 2.0` |
| 52주 고점 | C ≥ 0.75·hh250 |
| RS | WEAK 아님. RESTRICTED 레짐이면 STRONG 필수 |
| 거절 봉 제외 | 오늘 장중 hh20_prev(t−1까지 20세션 최고가)를 넘었는데(H_t > hh20_prev) 종가가 그 아래이고(C_t < hh20_prev) CLV ≤ 0.4이면 셋업이 아님. 플래그 BO_REJECTION_DAY |
| 진입 | BUY_STOP_LIMIT. trigger = `tick_up(hh20_incl)`, limit = `max(trigger, floor_tick(trigger + 0.3·ATR))` |
| 구조 손절 후보 | 두 후보: (1) 최근 `RULES.bo_structure_pivot_lookback`(15)세션 안(인덱스 [t−14, t−2])에서 **가장 최근** 확정 pivot low − buffer, (2) `ll10` − buffer. 둘 다 `floor_tick`. buffer = max(0.2·ATR, 2틱) |
| 무효화(체결 후) | `invalidation_close_below = floor_tick(hh20_incl − RULES.bo_invalidation_atr·ATR)`(0.25). 손절가보다 높을 때만 둔다 |
| 시간손절 | 5세션 |

**PB: 이동평균 눌림 (PULLBACK)**

| 항목 | 규칙 |
|---|---|
| 추세 | SMA20 > SMA50 > SMA200, `sma50_slope10 > 0` |
| 최근 고점 | 고점 봉 = 최근 `RULES.pb_recent_high_lookback`(15)세션(인덱스 [t−14, t]) 안에서 `H == hh60`(60세션 신고가, `pb_high_window`)인 **가장 최근** 봉. 없으면 셋업이 아니다. 고점 봉이 D 또는 D−1이면 눌림이 아직 형성되지 않았으므로 셋업이 아니다 |
| 눌림 깊이 | 1.0 ≤ (hh15 − C)/ATR ≤ 4.0. 이 조건에서는 hh15 = hh55 = hh60이다 |
| 지지 | C ≥ SMA50, min(L_t, L_{t−1}) ≤ max(EMA10, SMA20) + 0.25·ATR |
| 거래량 | 고점 봉 다음 세션부터 D−1까지(D 제외. 고점 봉이 D−2 이전이므로 비지 않음)의 평균 거래량 ≤ adv20_shares |
| 모멘텀 | RSI14(수정) ∈ [35, 60] |
| RS | WEAK 아님. RESTRICTED 레짐이면 STRONG 필수 |
| 진입 E1 | BUY_STOP_LIMIT, trigger = `tick_up(H_t)`, limit = `max(trigger, floor_tick(trigger + 0.3·ATR))` (BO와 같은 식) |
| 진입 E2 | 실효 진입 종류(§3.10)에 LIMIT이 있을 때만. LIMIT = `floor_tick(max(EMA10, SMA20))`, 단 C − 0.2·ATR 이하일 때 |
| 구조 손절 | `floor_tick(눌림 저점 − buffer)`. 눌림 저점 = 고점 봉 **다음** 봉부터 D까지의 min(L) |
| 무효화 | `floor_tick(SMA50)`(신호 시점 고정값) |
| 시간손절 | 7세션 |

**PB의 실효 눌림 깊이**(R:R 게이트와 저항 규칙이 함께 만드는 결과. `pb_depth_atr`는 그대로 두고 quant-only shadow 데이터로 판단한다)
- PB 조건에서는 60세션 고점(hh15 = hh55 = hh60)이 E1 진입가 위의 저항이므로 목표 T ≤ `floor_tick(hh60 − 0.1·ATR)`이다.
- E1은 E ≈ H_t + 1틱 + 0.3·ATR이고 손절이 1 ATR 이상 아래다. rr_net ≥ 2이려면 T − E ≥ 2·(E − S) + 3c이므로, 대략 hh60 − H_t ≥ (2.4 + 3κ)·ATR(κ = c/ATR)가 필요하다. κ가 0.03(US)–0.1(KR)이면 약 2.5–2.7 ATR 이상 눌려야 E1이 통과한다.
- E2(LIMIT)는 진입가가 C − 0.2·ATR 이하라서 1–2 ATR의 얕은 눌림도 통과할 수 있다.
- 그래서 PB 양성 fixture는 E1용으로 깊이 ≥ 2.7 ATR(KR)을 쓰거나 E2를 쓴다.

**P4 셋업**(요약). 초안의 결함은 고친 상태로 기록한다.
- **MR**: C > SMA200, RSI2 ≤ 10 등. RS는 감점하지 않고 60세션 RS가 WEAK이 아니면 된다.
- **GAP / PEAD**: 신호일 거래량 조건이 있다. Yahoo 당일 거래량 의미가 확인되기 전에는 D−1 기준 조건으로 바꾸거나 한 세션 지연한다. PEAD는 대형주에 감점(Martineau 2022).

### 3.8 호가단위와 가격제한 (`quant/ticks.py`, Decimal 산술)

**KRX 호가단위**(KOSPI·KOSDAQ 통합, 2023-01 이후)

| 가격 | < 2,000 | < 5,000 | < 20,000 | < 50,000 | < 200,000 | < 500,000 | ≥ 500,000 |
|---|---|---|---|---|---|---|---|
| 틱 | 1 | 5 | 10 | 50 | 100 | 500 | 1,000 |

- 구간 경계는 모두 다음 구간 틱의 배수다. 그래서 floor·ceil이 잘 정의된다(성질 테스트로 확인).
- US는 $1 이상에서 $0.01이다. $5 가격 하한이 있으므로 그 아래 구간은 나오지 않는다.

**함수**

| 함수 | 정의 |
|---|---|
| `tick_size(p, m)` | 가격 p의 틱 |
| `floor_tick(p, m)` | p 이하에서 가장 큰 호가 |
| `ceil_tick(p, m)` | p 이상에서 가장 작은 호가 |
| `tick_up(p, m)` | p보다 **엄격히 큰** 가장 작은 호가 |
| `tick_down(p, m)` | p보다 **엄격히 작은** 가장 큰 호가. 경계에서는 바로 아래 가격의 틱을 쓴다 |
| `is_on_tick(p, m)` | 호가 정렬 여부 |

**`krx_daily_limits(base)` (정정된 식)**

```
width = floor(base × 0.30 / tick_size(base)) × tick_size(base)    # 기준가의 호가단위 미만 절사
upper = floor_tick(base + width)
lower = ceil_tick(base − width)
```

- 예: 272,000 → width 81,500 → (190,500, 353,500). 초안의 식은 190,400을 줬다.
- 예: 55,500 → (38,900, 72,100). 단순 계산은 38,850이다.
- 고정 fixture는 식에서 뽑지 않는다. P1에서 거래소가 공표한 상·하한가 쌍 5개 이상을 수집해 고정한다. 구간을 넘나드는 사례를 포함한다.
- day-1 base = Yahoo `Close(D)`(KR 검증 경로에서는 검증한 `raw`의 `Close(D)`, `adj(D) = raw(D)`). 권리락·배당락 등으로 기준가가 바뀌면 REF_PRICE_EVENT로 이미 차단된다. alpha-pulse는 매 세션 실제 한도로 다시 잘라낸다(A7).
- §3.2의 가격제한 검사는 검증된 경로에서 기준가로 Naver `basePrice(D)`를, 대체 경로에서 `Close(prev(D))`를 쓴다. day-1 한도(기준가 `Close(D)`)와 기준가가 다르지만 식은 같은 `krx_daily_limits`다.

**반올림 정책**

| 가격 종류 | 반올림 |
|---|---|
| buy-stop trigger | `tick_up` |
| 진입 limit, LIMIT 진입가 | `floor_tick` |
| ATR 손절 | `floor_tick` |
| 구조 손절 | 저점에서 buffer를 뺀 뒤 `floor_tick` |
| 목표가 | `floor_tick` |
| 저항 | `floor_tick(res − 0.1·ATR)` |

**출력 형식**: KRW는 int, USD는 소수 둘째 자리까지. 방출 모델이 불변식 3이 꼽은 가격 필드에 `is_on_tick`을 다시 검사한다(§5.3). 금액인 `risk_per_share`는 검사 대상이 아니다.

### 3.9 브래킷(후보 메뉴) 구성 (`quant/brackets.py`)

**후보 열거**: 셋업당 (진입 1–2개) × (손절: ATR 1.0/1.5 + 구조 손절 1–2개)를 만든다. `E = limit`(최악 체결가)로 두고 각 후보를 아래처럼 계산한다. ATR 손절은 `S_m = floor_tick(E − m·ATR)`, m ∈ `RULES.atr_stop_multiples` = (1.0, 1.5)이다(기준점은 trigger나 C가 아니라 E = limit).

| 항목 | 계산 |
|---|---|
| 비용 | `c_ceil = ceil_to_unit(E × cost_bps/1e4, unit)`, unit = 1원(KRW) 또는 0.01달러(USD), Decimal 산술. KR 30bps(거래세 0.20% + 수수료 + 슬리피지), US 10bps. **이 한 값**을 `rr_net`, `risk_per_share`, settle의 R(§6.3), MANAGE의 `open_r`·TS1(§3.14)이 모두 쓴다. 아래 식의 c는 모두 c_ceil이다 |
| 저항 집합 | E보다 높은 것만: 확정 pivot high(120세션), hh55, hh250. hh15는 넣지 않는다(PB 조건에서 hh15 = hh55 = hh60이라 중복) |
| 수평선 상한 | `hcap = E + 1.5·ATR·√time_stop` (BO 3.35 ATR, PB 3.97 ATR) |
| 목표 | `T = min(floor_tick(가장 가까운 저항 − 0.1·ATR), floor_tick(hcap))`. 저항이 없으면 `floor_tick(hcap)`. basis는 RESISTANCE 또는 HORIZON_CAP |
| R:R | `rr_net = (T − E − c)/(E − S + c)`. **이 하나만이 R:R 정의다.** 목표 하나, 최악 체결가 기준, 비용 포함. T ≤ E면 실패. Decimal로 계산하고 게이트는 반올림 전 값으로 판정한다. 방출 값은 소수 둘째 자리로 내림한다 |
| 1주당 위험 | `risk_per_share = E − S + c_ceil`(정확히, 반올림 없음). 타입은 `RiskAmount`(KRW int ≥ 1, USD 소수 둘째 자리 이하, 호가 검사 없음)다. 주문 가격이 아니라 거리와 비용의 합이기 때문이다 |

**실효 손절 상한**(분석적 경계. `stop_atr_window` 1–3 ATR보다 좁다)
- rr_net ≥ 2이면 T − E ≥ 2(E − S) + 3c이다. 수평선 상한 때문에 T − E ≤ k·ATR·√ts(k = `target_horizon_k` = 1.5, ts = time_stop)다.
- 따라서 `max_stop_atr = (E − S)/ATR ≤ (k·√ts − 3κ)/2`, κ = c/ATR이다.
- BO(ts 5): (1.5·√5 − 3κ)/2 = 1.677 − 1.5κ. PB(ts 7): (1.5·√7 − 3κ)/2 = 1.984 − 1.5κ. KR의 보통 κ ≈ 0.1이면 약 1.5 ATR(BO), 1.8 ATR(PB)이다.
- 그래서 ATR 2.0 후보는 어느 셋업에서도 통과할 수 없어 뺐다(`ATR_2_0` basis도 없앴다). 구조 손절도 이 상한 안에 있어야 통과한다.
- `validate_rules()`는 모든 m ∈ `atr_stop_multiples`가 κ = 0에서의 상한 k·√ts/2(BO 1.677, PB 1.984)를 넘지 않는지 확인한다. 넘는 배수는 늘 탈락하는 죽은 후보다.

- **R:R 정의를 하나로 정했다.** 초안 두 개가 서로 모순이었다. 하나는 50/50 혼합 R:R이었고, 다른 하나는 T1 net 기준이어서 위 식대로 계산하면 어떤 브래킷도 통과하지 못했다.
- 이 방식은 구조를 먼저 보고 R을 나중에 본다. 그래서 "목표 = E + 2R" 같은 순환이 없고, 가까운 저항이 있으면 자연히 탈락한다.
- **목표가 2단(50/50) 분할과 T1 이후 본전 손절은 P4다.** 주문 연동(OCO 축소, 부분 체결, 손절 이동)이 복잡해지기 때문이다.

**precheck와 노출**
- 모든 후보를 `check_bracket`(§3.11)으로 검사한다.
- 통과한 후보를 정렬한다: rr_net 내림차순 → 손절 ATR 배수 오름차순 → setup_score 내림차순 → 생성 순서.
- 상위 6개에 `B1`–`B6`를 붙여 LLM에게 보여 준다.
- 모든 후보와 실패 사유는 snapshot에 남긴다(감사용).

**예시(KR)**
- 입력: C = 71,200, ATR = 2,150, hh20_incl = 72,300, hh55 = 79,400.
- BO 진입: trigger = `tick_up(72,300)` = 72,400, limit = `floor_tick(72,400 + 645)` = `floor_tick(73,045)` = 73,000.
- ATR_1_0 손절 = `floor_tick(73,000 − 2,150)` = `floor_tick(70,850)` = 70,800. limit에서 2,200/2,150 = 1.02 ATR 거리다.
- c_ceil = `ceil_to_unit(73,000 × 30/1e4 = 219.0, 1원)` = 219. R = risk_per_share = 73,000 − 70,800 + 219 = 2,419.
- 저항 79,400에서 0.1 ATR(215) 아래 → 79,185 → floor 79,100. hcap은 73,000 + 1.5 × 2,150 × √5 = 80,211.3 → 80,200이므로 저항 쪽이 낮다. 목표 = 79,100(RESISTANCE).
- rr_net = (79,100 − 73,000 − 219)/2,419 = 5,881/2,419 = 2.4311… → **2.43**. 통과.
- 같은 셋업의 ATR_1_5 후보: S = `floor_tick(73,000 − 3,225)` = `floor_tick(69,775)` = 69,700(3,300/2,150 = 1.53 ATR), R = 73,000 − 69,700 + 219 = 3,519. 목표 79,100에서 rr_net = 5,881/3,519 = 1.67이고, 목표를 hcap 80,200까지 올려도 (80,200 − 73,000 − 219)/3,519 = 6,981/3,519 = 1.98이다. RG_RR로 탈락한다. κ = 219/2,150 = 0.102이므로 실효 상한은 1.677 − 1.5 × 0.102 = 1.52 ATR이고, 1.53 ATR은 그 위다.
- US 비용 예: limit 123.45, 10bps → 123.45 × 10/1e4 = 0.12345 → c_ceil = 0.13(0.01달러 단위 올림). stop 119.80이면 risk_per_share = 123.45 − 119.80 + 0.13 = 3.78이다.

### 3.10 Pre-Gate (`gates.pregate`, LLM 0)

- 모든 규칙을 평가하고 중간에 멈추지 않는다. 사유 전체를 기록한다.
- 차단 사유가 하나라도 있으면 NO_TRADE다(`decided_by=PRE_GATE`).
- 데이터 계열 사유는 `degraded=true`로 표시한다.
- 시장 판정은 Pre-Gate가 아니라 runner의 시장 규칙이 먼저 한다(§5.7). KR·US 밖의 티커는 rc 3 `ASSET_UNSUPPORTED`이고 Pre-Gate까지 오지 않는다.

**실효 진입 종류**(`q.entry_kinds`): executable 실행이면 `book.capabilities.entry_kinds`, 아니면(shadow) 두 종류 모두(`BUY_STOP_LIMIT`, `LIMIT`)다. 메뉴(§3.9, PB E2)와 RG_ENTRY_KIND(§3.11)가 이 값을 쓴다.

| 코드 | 규칙 | degraded |
|---|---|---|
| `DATA_UNAVAILABLE` | 종목 봉 또는 지수 봉 없음 | ✔ |
| `DATA_STALE` | 기대 마지막 세션 누락(§3.2) | ✔ |
| `BAR_NAN` | 마지막 확정 봉(종목 또는 지수)의 O/H/L/C/V 중 NaN | ✔ |
| `DATA_INSUFFICIENT` | 260세션 미만 | |
| `PRICE_UNVERIFIED` | KR 가격 검증 실패: 지연 교차검증(§3.2), 최근 20세션 중 off-tick이면서 Naver가 확인하지 못한 값이나 확인 불가 세션·칸(P4B-2, 중간가 고가·저가는 확인된 칸만), Naver로 확인하지 못한 신호 세션 D 봉(KRX 분봉이나 D 목록 행 없음, 또는 검사 실패), 또는 신호 세션 D 봉이 KRX 가격제한 밖(§3.2) | ✔ |
| `KR_STATUS_UNVERIFIED` | KR basic 소스 불가. historical에서는 정적 필드 조회가 실패할 때만이다(시점 필드는 쓰지 않고 경고 `KR_STATUS_NOT_PIT`) | ✔ |
| `NOTICES_UNVERIFIED` | KOSCOM 공지 소스 상태가 OK가 아님(불가, PARTIAL, NOT_PIT, OUT_OF_SCOPE, DISABLED, NOT_USED. builder 예외로 NOT_USED가 된 소스는 QUANT_ERROR가 대신한다) | ✔ |
| `DISCLOSURES_UNVERIFIED` | `dart` 소스 상태가 OK가 아님(`NOTICES_UNVERIFIED`와 같은 규칙): DART 키 없음, 020, 오류, corp_code 없음, B·I 조회 PARTIAL(§3.1) | ✔ |
| `INSTRUMENT_UNVERIFIED` | US quote_type 불명(`resolve_instrument_identity` 실패) | ✔ |
| `QUANT_ERROR` | builder 내부 예외 | ✔ |
| `UNSUPPORTED_INSTRUMENT` | ETF·ETN·SPAC·우선주, US quote_type ≠ EQUITY | |
| `TRADING_HALTED` | 거래정지 상태(realtime: basic)·정지 공지(`as_of` 이전), 마지막 봉 거래량 0 | |
| `ALERT_DESIGNATED` | §3.5 BLOCK 지정(해제 안 됨), 장기 지정, 급등 프록시 | |
| `LANDMINE_DISCLOSURE` | 30일 내 LANDMINE | |
| `CORP_ACTION_PENDING` | 60일 내 CORP_ACTION 결정 | |
| `REF_PRICE_EVENT` | 보유 창(§3.6) 안의 REF_PRICE 공지 | |
| `LIMIT_LOCKED` | KR 종가가 상·하한가 `RULES.limit_locked_ticks`(1)틱 이내(기준가는 검증된 경로의 `basePrice(D)`, 대체 경로의 `Close(D−1)`). 가격제한 밖의 종가에는 `PRICE_UNVERIFIED`도 붙는다 | |
| `ILLIQUID` | `adv20_value` < 30억원 또는 $20M, 또는 최근 `RULES.illiquid_zero_volume_sessions`(20)세션 중 거래량 0인 날 | |
| `PRICE_FLOOR` | C < 1,000원 또는 $5 | |
| `REGIME_OFF` | 레짐 gate CLOSED | |
| `EVENT_TOO_CLOSE` | §3.6 | |
| `NO_SETUP` | BO·PB 미검출. RESTRICTED에서 STRONG 셋업이 없는 경우 포함 | |
| `NO_VALID_BRACKET` | precheck 통과 브래킷 0 | |
| `ALREADY_IN_SWING` | book.positions에 같은 티커가 열려 있음(피라미딩 금지) | |
| `ENTRY_PENDING` | book.working_entries에 같은 티커 | |
| `SLEEVE_FULL` | 열린 포지션 + working 수 ≥ max_positions | |
| `HEAT_FULL` | open_risk_bps + risk_bps(standard) > max_heat_bps | |
| `SUB_LEDGER_REQUIRED` | `sleeve.sub_ledger_enforced == false`. **executable 실행에서만** 차단 | |
| `EXECUTION_UNSUPPORTED` | `capabilities.intraday_stop == false`, 또는 지원하는 entry kind가 없음. **executable 실행에서만** 차단 | |

- **executable이 아닌 실행**에서는 SUB_LEDGER_REQUIRED·EXECUTION_UNSUPPORTED 조건이 차단 사유가 아니다. 대신 경고 `CAPABILITY_NOT_DECLARED`를 한 번 남기고, 메뉴는 두 진입 종류로 만든다. 그래서 alpha-pulse가 sub-ledger와 watcher를 만드는 P3 전(P1·P2)에도 shadow 브래킷이 나온다.
- 사유 표시는 결정론이다. `REASON_TEXT[lang][code]`(ko/en)로 렌더하고 LLM을 쓰지 않는다.
- book이 없는 경우
  - realtime에서는 `--dev`에서만 허용한다. 이때 슬리브 규칙을 건너뛰고 결과를 DEV_MODE shadow로 바꾼다. `--dev`가 아닌 realtime 실행에 book이 없으면 rc 3 `BOOK_MISSING`이다.
  - historical에서는 book이 선택이다. 없으면 슬리브 규칙(ALREADY_IN_SWING, ENTRY_PENDING, SLEEVE_FULL, HEAT_FULL)을 건너뛴다. 백테스트는 book을 쓰지 않는다: 시뮬레이션 포지션이 열린 종목의 셀은 실행 전에 건너뛰고 원장 `cells.jsonl`에 `ALREADY_IN_SWING`으로 남긴다. ENTRY_PENDING·SLEEVE_FULL·HEAT_FULL·CAPABILITY_NOT_DECLARED는 백테스트에서 생기지 않는다(라벨 `SLEEVE_CAPS_NOT_SIMULATED`, §6.6).

### 3.11 Risk Gate: `check_bracket` (유일한 게이트)

같은 함수를 세 번 쓴다.
1. 메뉴를 만들 때(precheck)
2. Trader가 고른 직후(Swing Risk Gate 노드)
3. Validator의 재검증

2와 3은 정상이라면 항상 통과한다. 실패는 버그 신호이므로 `degraded=true`로 표시한다.

| 코드 | 규칙 |
|---|---|
| `RG_UNKNOWN_ID` | 이번 실행 메뉴의 통과 id가 아님 |
| `RG_TICK` | 모든 가격이 호가 정렬 |
| `RG_ORDER` | BUY_STOP_LIMIT: S < trigger ≤ limit < T. LIMIT: S < limit < T |
| `RG_STOP_ATR` | 1.0 ≤ (limit − S)/ATR ≤ 3.0 |
| `RG_STOP_TICKS` | limit − S ≥ 3틱 |
| `RG_STOP_PCT` | (limit − S)/limit ≤ 15% |
| `RG_TRIGGER_FAR` | stop-limit: (trigger − C)/ATR ≤ 1.5. LIMIT: (C − limit)/ATR ≤ 1.5 |
| `RG_RR` | rr_net ≥ 2.0 |
| `RG_HORIZON` | T − limit ≤ 1.5·ATR·√time_stop |
| `RG_LIMIT` | KR: trigger, limit, T ≤ day1_upper이고 S ≥ day1_lower |
| `RG_EVENT` | `exit_before`까지 평일 최소 보유 2세션 |
| `RG_TIME_STOP` | time_stop ∈ [2, 10]이고 셋업 상수와 같음 |
| `RG_ENTRY_KIND` | kind ∈ 실효 진입 종류 `q.entry_kinds`(§3.10. executable이면 book capabilities, shadow면 두 종류 모두) |

성질 테스트: 무작위 합성 봉에서 메뉴에 오른 모든 브래킷은 `check_bracket`을 통과하고, `SwingEntryPlan`으로 materialize했을 때 `model_validate`도 통과해야 한다. 무작위 입력은 seed를 고정한 `numpy.random.default_rng(seed)`(pandas가 끌고 오는 numpy)를 반복문으로 돌려 만든다. hypothesis는 선언된 의존성이 아니므로 쓰지 않는다.

### 3.12 사이징 파라미터 (TA는 수량을 내지 않는다)

**티어별 위험 예산**
- `risk_bps_of_sleeve`: standard 50, reduced 25. 기준은 **슬리브 equity**다. 슬리브 equity의 정의는 alpha-pulse가 하나로 정한다.

**reduced 강제 조건**(코드가 강제하고, 각각 경고 코드를 남긴다)
- 레짐 RESTRICTED
- 장기 보유 존재
- Critic이 reduce_risk 또는 reject(reject는 CIO가 ENTER할 때만 닿는다, P4B-1: 같은 `TIER_REDUCED_CRITIC`)
- Setup grade C 또는 `no_setup`(P4B-1: 같은 `TIER_REDUCED_SETUP_C`)
- catalyst_bias가 adverse 또는 binary_risk
- 증거 노드 miss: Catalyst, Sentiment, 토론자
- EARNINGS_DATE_UNKNOWN
- WARN_DESIGNATION
- PM이 reduced를 선택

quant-only 경로(§2.3 Quant Pick)는 이 가운데 quant가 아는 넷(레짐, 장기 보유, EARNINGS_DATE_UNKNOWN, WARN_DESIGNATION)만 쓴다.

**포지션 상한**
- `max_position_bps_of_sleeve = min(2000, floor(3 × risk_bps / max(stop_pct, gap_p99_adverse)))`, `stop_pct = (limit − stop)/limit`
- 의미: 250세션 p99 불리 갭(`gap_p99_adverse`)이 났을 때 손실을 계획 위험의 약 3배(`gap_loss_multiple`) 이하로 묶는다.
- 이 상한은 드물게 걸린다. q_risk가 정하는 포지션은 `risk_bps / (risk_per_share/limit)`이고, 상한이 그보다 작아지려면 g_p99가 대략 9–10%를 넘어야 한다. 예시(§3.9): stop_pct = 2,200/73,000 = 0.030137(3.01%), 상한 = min(2000, floor(3 × 50/0.030137)) = min(2000, 4977) = 2000bps. q_risk 쪽은 50/(2,419/73,000) = 1,509bps라서 그쪽이 먼저 묶는다.
- 하한가(−30%) 갭은 묶지 않는다. 2000bps 포지션이면 슬리브의 600bps(표준 위험 50bps의 12배)를 잃을 수 있다. 이 꼬리 위험은 슬리브 크기(NAV 5%)와 alpha-pulse의 자체 하드 캡(A4)이 받는다.

**그 외 출력**
- `max_adv_participation_bps` = 100(1%)
- `risk_per_share`(`RiskAmount`, §3.9)
- `cost_bps_roundtrip`

**경계**: 방출 모델에 pydantic 경계가 있어 범위를 벗어난 값은 출력되지 않는다.
- `1 ≤ risk_bps_of_sleeve ≤ 100`
- `1 ≤ max_position_bps_of_sleeve ≤ 2500`
- `1 ≤ max_adv_participation_bps ≤ 200`
- 단위 실수가 있으면 검증에서 실패하므로, 결과는 실패로 닫힌다.

### 3.13 Quant Brief 렌더링 (`quant/brief.py`)

**섹션 이름**

`BRIEF_SECTIONS = ("header", "data_status", "regime", "trend_rs", "setups", "brackets", "events", "kr_flow", "kr_status", "disclosures", "manage", "track_record")`

- 프롬프트가 요청하는 섹션 이름은 전부 이 enum 안에 있어야 한다. 예외는 하나다. `trend_rs (returns line only)`는 `trend_rs`의 `returns: ` 줄만 `### TREND_RS (RETURNS LINE ONLY)` 아래에 싣는 이름이고(그 줄이 없으면 섹션의 첫 줄), Catalyst만 쓴다.
- quant는 KR과 US 모두에서 모든 섹션을 렌더한다. US의 `kr_flow`, `kr_status`, `disclosures`는 다음 문구로 채운다: `NOT_APPLICABLE: US listing — investor-flow, exchange-notice and DART sections do not exist for this market; their absence is not a signal.`
- 소스 실패는 `DATA_UNAVAILABLE: <source> — <status>`로 표시한다.
- 미검증은 `UNVERIFIED: ...`로 표시한다.

**`header` 문구**

```
QUANT BRIEF — computed by code. As of {as_of_kst} KST; signal session {signal_date} ({market}); price basis
NOMINAL (regular-session prices); rules {rules_version}. Every number in this block is authoritative. The
signal session's own volume is provisional and is never used by any rule below.
```

**브래킷 표**: 코드가 렌더하고, 천 단위 구분자를 쓴다.

```
| id | setup | entry | trigger | limit | stop (basis, ×ATR from limit) | invalidation (close below, from the fill) | target (basis) | R:R net | time stop | exit before | flags |
|---|---|---|---|---|---|---|---|---|---|---|---|
| B1 | S1 BREAKOUT | BUY_STOP_LIMIT | 72,400 | 73,000 | 70,800 (ATR_1_0, 1.02×) | 71,700 | 79,100 (RESISTANCE) | 2.43 | 5 | — | — |
```

- 표는 12열이고 무효화 열이 손절 바로 뒤에 온다. 값은 브래킷의 `invalidation_close_below`이고, 없으면 `—`다.
- 셋업 줄의 무효화는 체결 후 규칙과 신호 종가까지의 ATR 거리를 함께 쓴다: `  invalidation: after the fill, a close below 71,700 exits at the next open (signal close 71,200, 0.23 ATR below it)`. 거리는 `(신호 종가 − 무효화) / ATR14`의 절댓값이고, 종가가 무효화 위에 있으면 `above`, 아래에 있으면 `below`다. ATR이나 종가가 유한하지 않으면 `(signal close C, distance n/a)`, 셋업에 무효화가 없으면 `  invalidation: none for this setup`이다. `invalidation`이라는 단어는 셋업의 이 한 줄에만 나온다.
- 셋업 줄은 점수 구성과 스캐너가 보장하는 조건을 보인다. 첫 줄 바로 뒤에 `  score terms: base 50, gate OPEN +10, range10 at most 4 ATR +10, within 10% of the 250-session high +10 = 80`을 쓴다. 항목은 셋업 evidence의 `rs_state`, `regime_gate`, `range10_atr`, `ext_ema10_atr`, `close`와 `levels["hh250"]`로 `rs.setup_score_terms`가 만들고, `base`는 부호 없이, 나머지는 `{라벨} {값:+d}`로 쓴다. 합이 100을 넘으면 `, capped at 100`, 0 미만이면 `, floored at 0`을 덧붙인다. 그 바로 뒤 세 줄이 항목을 나눈다(P4B-5, §12.11): `  score terms every BREAKOUT candidate earns (not evidence): base 50, range10 at most 4 ATR +10`와 `  score terms beyond the scanner, this stock's own (evidence for this one): within 10% of the 250-session high +10`, `  score term from tonight's ^KS11 regime (the same for every candidate on ^KS11 tonight; not a scanner condition): gate OPEN +10`(없으면 `none`; 지수는 그 종목의 기준 지수다). 게이트 항목은 스캐너 조건이 아니지만 그 밤 같은 지수의 모든 후보에 같은 시장 사실이라 이 종목의 근거와 따로 적는다(P4B-5 1차 측정 n16). 나누는 규칙은 `brief.scanner_guarantees_term(label, kind, gate)`다. base는 늘, range10 항목은 BREAKOUT일 때(스캐너의 range10 상한이 그 항목의 상한이다), relative strength STRONG은 RESTRICTED 게이트일 때(스캐너가 거기서 STRONG을 요구한다), 250세션 고점 항목은 스캐너의 하한(`bo_min_frac_52w_high`)이 그 항목에 닿을 때만 보장이다. 게이트 항목과 이격 감점은 보장되지 않는다. 무효화 줄 바로 뒤, 값 줄 앞에 `  every BREAKOUT candidate passed (scanner conditions: passing them is not evidence for this one; how far inside a threshold a value sits can be): <조건>`을 쓴다. `<조건>`은 `brief.scanner_conditions(kind)`이고 `RULES` 값(`:g` 숫자)으로 검출 조건을 그대로 적는다. PULLBACK의 고점 창은 `2 to {pb_recent_high_lookback − 1} sessions ago`다. 통과 자체는 그 종류의 모든 후보에게 같아 이 후보의 근거가 아니지만, 값이 기준 안쪽으로 얼마나 여유 있는지는 근거일 수 있다. 그 바로 뒤 `  how far inside the scanner limits (evidence): range10 2.11 ATR (limit 4); close 0.71 ATR above EMA10 (limit 2); 20-session high 0.30 ATR above the close (limit 1); close at 0.98 of the 250-session high (floor 0.75)`가 그 여유를 `RULES` 한도와 함께 적는다(`brief.scanner_headroom`; PULLBACK은 깊이, RSI14, 고점 뒤 거래량/ADV20; 값이 없으면 `n/a`). 숫자는 마지막 줄 `  values the scanner and the score read: close=…`(P4B-4까지 `  evidence: …`)가 말한다.
- `trend_rs`의 ATR 줄은 250세션 고점 뒤에 종가까지의 ATR 거리를 쓴다: `250-session high 72,300 (0.50 ATR above the close)`(`(hh250 − close) / atr14`, 유한하지 않으면 `n/a`). ADV20 줄과 RS 줄 사이에 세 줄이 더 온다: `pre-signal volume vs ADV20 shares (oldest to newest; D−1 is the session before the signal): D−5 … | D−4 … | D−3 … | D−2 … | D−1 1.00×`, `pre-signal volume trend (code): D−3→D−1 falling (each session below the one before); 3 of 5 sessions above ADV20`, `up/down-session volume, D−20..D−1 (close vs the previous close): 15 up 8,700,000 / 5 down 2,000,000 shares → 4.35`. 둘째 줄은 `brief.volume_trend_text`가 보이는 정밀도(소수 둘째 자리)로 만든다. D−3, D−2, D−1이 차례로 엄격히 커지면 rising, 작아지면 falling, 아니면(같은 값 포함) mixed(`not each session above, nor each below, the one before`; 검토에서 바꾼 표현, 처음의 `neither rising nor falling`은 줄었다가 평평한 모양에서 거짓이었다)이고, 셋 중 하나가 없으면 `D−3→D−1 n/a`다. 개수는 값이 있는 세션 중 1.00을 넘는 것이고, 값이 하나도 없으면 줄 전체가 `n/a`다(P4B-5: P4B-1의 역할들이 최신 순 목록을 왼쪽부터 시간 순서로 읽었다). `volume_profile`이 없으면 각각 `pre-signal volume vs ADV20 shares: n/a`, `pre-signal volume trend (code): n/a`, `up/down-session volume, D−20..D−1: n/a`이고, 값 하나가 없으면 그 자리만 `n/a`다. 둘 다 판단 재료일 뿐 규칙에 쓰지 않는다(§3.3).
- `regime`의 둘째 줄은 250세션 고점 아래 낙폭을 부호 없이 쓴다(`0.19% below the 250-session high`, 유한하지 않으면 `distance to the 250-session high n/a`).
- historical(non-realtime) 빌드의 `data_status`는 마지막 줄에 `STRUCTURAL (historical run): kr_quote NOT_PIT, news PARTIAL, sentiment (a fixed stub) -- missing on every historical run by how the run is built, not a signal about this candidate, and no reason by itself to lower confidence or the tier.`를 쓴다. 항목은 `STRUCTURAL_SOURCE_KEYS = ("kr_quote", "news")` 중 상태가 `NOT_PIT` 또는 `PARTIAL`인 소스와 고정 스텁인 센티먼트다. 실시간 빌드의 `data_status`는 그대로다.

**섹션별 소비 역할**

| 역할 | 섹션 |
|---|---|
| Setup | header, data_status, regime, trend_rs, setups, brackets |
| Catalyst | header, data_status, trend_rs (returns line only), events, kr_flow, kr_status, disclosures |
| Advocate, Skeptic | header, regime, trend_rs, setups, brackets, events, kr_flow, kr_status, track_record |
| Trader | header, data_status, regime, trend_rs, setups, brackets, events, kr_flow, kr_status, track_record |
| Critic | header, data_status, events, kr_status (+ 선택 브래킷 행) |
| PM (CIO) | header, data_status, regime, trend_rs, setups, brackets, events, kr_flow, kr_status, disclosures, track_record (`manage`만 뺀 전체; + 선택 브래킷 행, 결정 사실 블록; §4.4.8) |
| Reviewer | header, data_status, regime, trend_rs, events, kr_status, manage |

### 3.14 MANAGE quant (`quant/manage.py`)

**입력**: book의 포지션 체결 사실과 store의 진입 계획. 진입 계획은 `entry_plan_id`로 찾고, 셋업·초기 손절·목표·시간손절·무효화·`exit_before`·PM thesis·`risk_per_share`를 담고 있다. `c_ceil`은 계획에 따로 싣지 않고 `risk_per_share − (limit_price − stop.price)`로 되살린다(불변식 5 때문에 §3.9 식의 값과 정확히 같다).

**계산**
- `sessions_held`: 지수 봉 기준으로 fill_date부터 signal_date까지(포함) 센다. book 값과 다르면 SESSIONS_MISMATCH → REVIEW.
- 1R: `open_r = (C − avg_fill − c_ceil)/risk_per_share`. `c_ceil`과 `risk_per_share`는 진입 계획의 값이다(§3.9). settle의 `planned_r`(§6.3)과 같은 정의라서, 목표가에서 MANAGE와 settle이 같은 R을 낸다: (79,100 − 73,000 − 219)/2,419 = 2.43.
- 체결 이후 봉으로 `mfe_r = (체결 후 최고 H − avg_fill − c_ceil)/risk_per_share`, `mae_r = (체결 후 최저 Lo − avg_fill − c_ceil)/risk_per_share`를 구한다.
- 목표까지 거리, 무효화 상태.
- 체결 이후 새 공시·공지(분류 포함), 새 차단 이벤트(§3.6 보유 창의 남은 구간).

**처리 순서**

1. **검증** (실패하면 REVIEW, 강제 행동 없음. 가격제한 검사만 실패한 밤은 아래 예외다. 사유 코드는 모두 `decided_by=MANAGE_RULES`, degraded)
   - 봉 존재(DATA_UNAVAILABLE)와 builder 예외(QUANT_ERROR)
   - 신선도(DATA_STALE)
   - 마지막 봉 NaN 여부(BAR_NAN)
   - KR 가격 검증(PRICE_UNVERIFIED): 지연 교차검증, 최근 20세션 호가 정렬, 신호 세션 종가의 가격제한 검사(§3.2)
     - **가격제한 검사만 실패한 밤**(C-3): 다른 데이터 코드가 없고, 교차검증과 호가 이력은 통과했고, 교차검증 detail이 `OUT_OF_BAND`인 밤이다. 종가를 읽는 `STOP_BREACHED`와 `INVALIDATION_CLOSE`는 평가하지 않고, `ALERT_OR_HALT`·`LANDMINE`·`CORP_ACTION`·`TIME_STOP`은 그날의 입력으로 평가한다. 하한가 고착 종가(초안 식의 하한가 포함)는 §3.2의 하한 여유(기준가 1호가 이상, C-12) 안이라 이 밤이 아니라 검증된 밤이고, `STOP_BREACHED`가 EXIT를 낸다.
       - `FORCED_CODES` 순서로 처음 참인 것이 `EXIT`를 낸다: `decided_by=MANAGE_RULES`, `NEXT_OPEN`, 100, `forced_by` = 그 코드, `reason_codes` = 참인 비가격 강제 코드 전부와 `PRICE_UNVERIFIED`를 `REASON_CODES` 순서로(그래서 `PRICE_UNVERIFIED`가 먼저 온다. 예: `[PRICE_UNVERIFIED, TIME_STOP]`). degraded이고, 실행 행동이므로 키를 점유한다.
       - 참인 것이 없으면 전처럼 `REVIEW [PRICE_UNVERIFIED]`다.
       - 그 밖의 데이터 실패는 혼자든 가격제한 실패와 함께든 강제 규칙 없이 실패 코드를 모두 실은 검증 우선 REVIEW다(예: `[DATA_STALE, PRICE_UNVERIFIED]`).
       - 이벤트로 `exit_before`를 앞당기는 갱신(3단계)은 이 밤에도 돌지 않는다. REVIEW와 EXIT는 기존 `exit_before`(E0)를 그대로 싣는다. 검증이 실패한 다른 밤과 같고, 새 이벤트의 반영은 검증된 다음 밤이 한다.
       - 이유: 사용자 승인은 "가격 기반 강제 청산은 REVIEW"다. 지정·공시·세션 수로 정하는 EXIT는 봉의 가격을 읽지 않는다. 이 규칙이 첫 정리매매 밤의 `ALERT_OR_HALT` EXIT를 지킨다.
   - sessions_held 일치(SESSIONS_MISMATCH)
   - KR 상태·공지·DART 소스 상태가 OK가 아니면 REVIEW로 막지 않고 경고(KR_STATUS_UNVERIFIED, NOTICES_UNVERIFIED, DISCLOSURES_UNVERIFIED)만 남긴다. 이때 강제 규칙 ALERT_OR_HALT·LANDMINE·CORP_ACTION을 다 볼 수 없으므로 결과 HOLD는 `degraded=true`다(§5.5 계획 수준 규칙 3번). 그래서 그 HOLD는 키를 점유하지 않고, 소스가 돌아온 재실행이 강제 규칙을 다시 본다(§6.2).
2. **강제 규칙** (먼저 해당하는 것 하나, 실행은 EXIT@NEXT_OPEN)

   | 코드 | 조건 |
   |---|---|
   | `STOP_BREACHED` | C ≤ current_stop. 하한가 고착, 거래정지 등으로 손절이 미집행된 경우 |
   | `INVALIDATION_CLOSE` | C < invalidation_close_below |
   | `ALERT_OR_HALT` | 투자경고, 위험, 단기과열, 정지, 정리매매, 관리종목 |
   | `LANDMINE` | 체결 이후 LANDMINE 공시 |
   | `CORP_ACTION` | 체결 이후 CORP_ACTION 결정 공시 |
   | `TIME_STOP` | sessions_held ≥ time_stop. 백스톱이며 alpha-pulse가 이미 집행했어야 한다 |

3. **`exit_before` 갱신** (강제 행동이 아니라 필드 갱신이며, 앞당기기만 한다)
   - 새로 발견된 차단 이벤트의 반응일 r이 기존 값보다 이르면 `exit_before = r`로 바꾼다.
   - alpha-pulse는 r 직전 세션 종가 단일가에 청산한다.
   - r = t+1이면 피할 수 없다. 개장 시가에 이미 반영되기 때문이다. 이때는 경고 `EVENT_UNAVOIDABLE`만 남기고 기존 손절과 목표를 유지한다. 강제로 개장 매도하면 갭만 확정된다.
4. **Reviewer 옵션** (P4)

   | 옵션 | 내용 | 제시 조건 |
   |---|---|---|
   | `HOLD` | 변경 없음 | 항상 |
   | `TS1` | 본전 손절: `tick_up(avg_fill + c_ceil)`(진입 계획의 c_ceil) | MFE ≥ 1R |
   | `TS2` | 샹들리에: `floor_tick(체결 후 최고가 − 2.5·ATR)` | |
   | `TS3` | 체결 후 확정 pivot low − buffer | |
   | `TS4` | `floor_tick(EMA10 − 0.25·ATR)` | open_r ≥ 1.5 |
   | `P50` | 남은 물량의 50%를 다음 시가에 매도 | 아직 부분 매도 안 함, open_r ≥ 1.0 |
   | `EXIT` | 전량 다음 시가 매도 | 항상 |

   TS 후보는 모두 다음 조건을 만족해야 한다: current_stop보다 1틱 이상 높음, last_close − max(0.5·ATR, 2틱) 이하, 호가 정렬, KR은 day1_lower 이상.
   - **TS id의 의미는 고정이다**: TS1 본전, TS2 샹들리에, TS3 pivot, TS4 EMA10. 번호를 다시 매기지 않는다.
   - 조건을 통과한 후보만 메뉴에 올린다. 그래서 빈 번호가 생길 수 있다(예: TS1, TS3만 제시).
   - 두 후보의 가격 차이가 1틱 미만이면(같은 가격) 낮은 id 하나만 남긴다.
   - 실행별 `Literal[options]`, store 기록, 테스트가 모두 이 고정 id를 쓴다.

### 3.15 RULES 상수 (`rules.py`, env override 없음)

```
RULES_VERSION = "swing-rules/1"         rules_hash = sha256(canonical_json(RULES))[:12]   # canonical_json: §5.1
시장     live_markets=("KR",)                      # executable 시장. P4에서 코드 변경으로만 ("KR","US")
시간     kr_settle_buffer_min=60, us_settle_buffer_min=30, historical_run_time_kst="21:30",
         arm_margin_min=15, stale_after_days=4, book_max_age_min=30, calendar_expiring_warn_days=60
데이터   min_history_sessions=260, kr_crosscheck_sessions=5, kr_crosscheck_min_pairs=4,
         kr_crosscheck_tol_ticks=1, kr_recent_on_tick_sessions=20,
         notice_window_days=30, notice_max_pages=3, landmine_window_days=30, corp_action_window_days=60,
         designation_window_days=730, dart_page_count=100, dart_max_pages=5,
         news_window_days=7, news_max_pages=5, quant_budget_s=60, source_timeout_s=6.0, source_max_retries=2
유동성   adv_floor={"KR":3_000_000_000,"US":20_000_000}, price_floor={"KR":1000,"US":5.0},
         illiquid_zero_volume_sessions=20, limit_locked_ticks=1
레짐·RS  vol_window=20, vol_rank_window=252, vol_restricted_pct=80, vol_closed_pct=95, bear_drawdown=0.20,
         rs_strong_rel60=0.05, rs_weak_rel60=-0.05, rs_sma_window=50, alert_proxy_ret5=0.60, alert_proxy_ret15=1.00
점수     setup_score_base=50, setup_score_rs=20, setup_score_open=10, setup_score_compression=10,
         setup_score_extension=-10, setup_score_ext_atr=1.5, setup_score_near_high=10,
         setup_score_near_high_frac=0.10
셋업     bo_near_high_atr=1.0, bo_range10_atr_max=4.0, bo_ext_ema10_atr_max=2.0, bo_min_frac_52w_high=0.75,
         bo_rejection_clv_max=0.4, bo_structure_pivot_lookback=15, bo_invalidation_atr=0.25,
         pivot_fractal_bars=2, pb_recent_high_lookback=15, pb_high_window=60, pb_depth_atr=(1.0,4.0),
         pb_rsi14=(35,60), pb_ma_touch_atr=0.25, max_setups=3
이벤트   kr_earnings_min_history=2, kr_earnings_window_pad_days=2, kr_earnings_recent_report_days=120,
         kr_earnings_fallback_days=91, kr_earnings_fallback_tol_days=10,
         event_window_holiday_slack_weekdays=3, manage_refresh_event_weekdays=3
브래킷   entry_cap_atr=0.30, trigger_max_atr=1.5, limit_entry_min_below_close_atr=0.2,
         atr_stop_multiples=(1.0,1.5), structure_stop_buffer_atr=0.20, structure_stop_buffer_ticks=2,
         stop_atr_window=(1.0,3.0), stop_min_ticks=3, stop_pct_max=0.15, target_resistance_buffer_atr=0.10,
         target_horizon_k=1.5, pivot_lookback=120, rr_min_net=2.0, cost_bps_roundtrip={"KR":30,"US":10},
         time_stop_sessions={"BREAKOUT":5,"PULLBACK":7}, min_hold_sessions=2, valid_sessions=1,
         max_brackets_shown=6, static_vi_warn_pct=0.08
사이징   risk_bps={"standard":50,"reduced":25}, max_position_bps=2000, max_adv_participation_bps=100,
         gap_loss_multiple=3.0, gap_window=250
MANAGE   tighten_min_gap_atr=0.5, tighten_min_ticks=2, chandelier_atr=2.5, ema10_trail_atr=0.25,
         ema10_trail_min_open_r=1.5, breakeven_min_mfe_r=1.0, partial_min_open_r=1.0, partial_pct=50,
         manage_reviewer_enabled=False             # P4에서 코드 변경으로만 True(§2.4)
LLM·실행 llm_request_cap={"entry":16,"manage":6}, run_timeout_s={"entry":1200,"manage":600,"settle":900},
         llm_backtest_min_date="2026-07-01"
```

- 규칙에 쓰이는 숫자는 모두 여기에 있다. 위 절들이 `RULES.<이름>`으로 가리키는 값이 이것이다. 호가 표와 ±30% 가격제한 같은 시장 구조 상수만 `ticks.py`가 소유한다(§2.1).
- 예외: realtime 계획을 바꾸지 않는 숫자는 `SwingRules`와 `rules_hash` 밖의 `rules.py` 모듈 상수다. `SETTLE_EXPIRY_GRACE_WEEKDAYS`(10, P3), `HISTORICAL_NOTICE_MAX_PAGES`(10), `BACKTEST_DART_MEMO_MAX_PAGES`(20), `BACKTEST_RANDOM_SEED`(20261006), `BACKTEST_RANDOM_DRAWS_PER_PLAN`(3), `BACKTEST_SMALL_SAMPLE_FILLS`(30), `BACKTEST_LLM_ERROR_BREAKER`(3), 같은 수준 재시도 이력(§6.4)의 `SAME_LEVEL_TRIGGER_ATR`(0.25)·`SAME_LEVEL_LOOKBACK_SESSIONS`(20, P4B-1). 재시도 기준값은 계획이 아니라 브리프의 증거만 바꾸지만, standard 셀의 입력을 바꾸므로 백테스트 identity에 들어간다. historical 계획의 `rules_hash`는 이 값들을 드러내지 않으므로, 백테스트의 `backtest_id`·`manifest.json`·요약이 `rules.backtest_constants()`를 기록한다(§6.1, §6.6). P4A는 `SwingRules` 필드를 더하지도, 빼지도, 바꾸지도 않는다(`rules_hash` `0dca08ac3a8a`, 필드 104개).
- `live_markets`와 `manage_reviewer_enabled`도 `rules_hash`에 들어가므로, 운영 JSON의 `rules_hash`가 어느 시장·기능이 켜진 코드인지 알려 준다.

`validate_rules()`는 아래 경계 중 하나라도 어기면 rc 3 `CONFIG_INVALID`다. 소스를 실수로 고친 경우를 막는 다층 방어이며, 단위 테스트로도 고정한다.
- `rr_min_net ≥ 2.0`
- `1.0 ≤ stop_atr_window[0] < stop_atr_window[1] ≤ 3.0`
- `atr_stop_multiples`가 손절 창 안에 있고, 셋업마다 모든 배수 m ≤ `target_horizon_k·√time_stop/2`(κ = 0에서의 실효 손절 상한, §3.9: BO 1.677, PB 1.984)
- `risk_bps["reduced"] < risk_bps["standard"] ≤ 100`
- `max_position_bps ≤ 2500`, `max_adv_participation_bps ≤ 200`
- `valid_sessions == 1`
- 시간손절 ∈ [2, 10], `min_hold_sessions == 2`
- `entry_cap_atr ≤ 0.5`
- 비용 하한: KR ≥ 20bps, US ≥ 5bps
- `live_markets`는 비어 있지 않은 `{"KR", "US"}`의 부분집합
- `manage_reviewer_enabled`는 bool
- `book_max_age_min ≤ 120`, `dart_max_pages ≥ 1`

---

## 4. LLM 에이전트와 프롬프트

### 4.1 공통 원칙

- **데이터 도구 없음.** 모든 근거는 코드가 `as_of` cutoff를 적용해 미리 가져와 프롬프트에 넣는다. Vertex Claude는 스키마를 유일한 tool로 바인딩하므로, 다른 tool이 끼면 #1130 실패가 재현된다(`structured.py:31-39`).
- **모델은 고르고, 코드는 계산한다.** 스키마에 가격·비율·날짜·세션 수 필드가 없다. 시간손절과 exit style은 브래킷이 정한다. 부분 매도 비율은 50으로 고정한다.
- **거부권 사슬.** 코드 게이트(Pre-Gate, Risk Gate)만 실행을 끝낸다. Setup·Trader·Critic의 거절은 권고이고 CIO가 결정한다(§12.7). Trader는 NO_TRADE여도 브래킷 하나를 지명하고, Risk Gate가 그 브래킷을 검사한다. PM은 남은 한 건만 승인하거나 거절한다.
- **PM은 검토된 브래킷만 승인한다.** PM 스키마에는 bracket_id가 없다. Critic이 보지 않은 브래킷에 주문이 나가는 경로가 원천 차단된다.
- **NO_TRADE 편향을 조정한다.**
  - "기본은 NO_TRADE"라는 문구는 FRAME과 Skeptic에만 둔다.
  - Trader 기준은 대칭으로 쓴다("깨끗한 후보를 신중해 보이려고 거절하지 말라").
  - CIO(PM)에게는 ENTER가 증명 책임을 진다. edge가 불분명하면 NO_TRADE이고, reduced는 edge에 대한 의심을 대신하는 출구가 아니다. 브리프에 있는 것을 "없다"며 거절하는 것과 스캐너 통과만으로 승인하는 것은 둘 다 오류다(§4.4.8).
  - 실행을 끝낸 단계는 `decided_by`로 기록하고 역할별 권고는 `recommendations`로 남긴다(§6.2). 역할별 권고율과 CIO 결정을 모니터링한다(§10 P2 7번).
- **메시지 구조**는 `[SystemMessage(swing_system(market)), HumanMessage(body)]`다.
  - body 순서: instrument context → brief 조각 → 근거 → 역할 지시 → 출력 사양 → `NO_EXTERNAL_TOOLS` → `get_language_instruction()` → `ID_RULE`. ID_RULE이 언어 지시보다 뒤, 마지막 문장이다.
  - 공통 근거를 앞에 두고 역할 지시를 뒤에 둔다. 나중에 prompt caching을 쓸 수 있게 하기 위해서다.
  - 언어 지시는 호출 시점에 `run_config` 안에서 붙는다. 그래서 Korean이 된다.
- **LLM 출력 숫자는 권위가 아니다.** NUMBERS_RULE은 코드가 렌더한 블록(QUANT BRIEF, SWING SLEEVE/OPEN SWING POSITION, DECISION FACTS)의 숫자만 권위로 인정한다. 분석가에게 숫자 표를 요구하지 않는다.

### 4.2 구조화 호출 헬퍼 (`agents/llm.py`)

```python
def invoke_structured_or_none(llm, schema: type[BaseModel], messages, *, role: str,
                              counter: SwingCallCounter) -> StructuredResult:
    """One structured call, no free-text fallback. StructuredResult(obj|None, raw_text, miss_code|None)."""
    if counter.requests >= counter.cap:
        return StructuredResult(None, "", "LLM_BUDGET_EXCEEDED")
    try:
        out = llm.with_structured_output(schema, include_raw=True).invoke(messages)
    except Exception as exc:                       # 429/네트워크 등: SDK 재시도 후
        return StructuredResult(None, "", "LLM_ERROR")
    raw = out.get("raw"); text = raw.content if isinstance(getattr(raw, "content", None), str) else ""
    if out.get("parsed") is not None:
        return StructuredResult(out["parsed"], text, None)
    return StructuredResult(None, text, _classify(out.get("parsing_error"), raw))  # NO_TOOL_CALL | SCHEMA_INVALID | CUT_SHORT

def invoke_plain(llm, messages, *, role, counter) -> str      # 토론자: 실패 시 "" (miss 기록)
```

**동작 근거와 결정 사항**
- Vertex Claude의 `with_structured_output(schema, include_raw=...)`는 `auto_tool_structured_output(..., include_raw=...)`로 전달된다(`vertex_clients.py:40-41`).
- `include_raw=True`이면 `{raw, parsed, parsing_error}`가 반환된다(`claude_structured.py:106-111`).
- 재질문은 그 안에서 최대 1회이므로 노드당 요청은 **최대 2회**다(`:82-97`). 노드의 재질문은 공통 헬퍼의 산문 재질문이거나 swing의 구조화 재질문(§12.9) 가운데 하나이고 둘 다는 아니다. 그래서 요청은 여전히 최대 2회다.
- 기존 `invoke_structured_or_freetext`는 실패하면 같은 프롬프트로 한 번 더 전체 호출을 한다(`structured.py:87-94`). 판단 노드에는 쓰지 않는다. 그 free-text로는 계획을 만들 수 없으니 순수한 비용이다.
- 기존 헬퍼는 재사용하는 sentiment 노드 안에서만 쓰인다.
- `SwingCallCounter`는 swing 자체 `BaseCallbackHandler`다. `on_chat_model_start`를 세고 토큰을 합산한다.
  - `cli/stats_handler.py`를 import하지 않는다. tradingagents가 cli에 의존하지 않게 하기 위해서다.
  - 실행당 상한은 ENTRY 16, MANAGE 6이다.
  - 재사용 sentiment 노드는 세기만 하고 막지는 않는다(≤ 3). 그 노드를 감싼 swing 래퍼가 호출 전후의 카운터 증분으로 `swing_llm_log` 항목 `{role: swing_sentiment_analyst, requests, miss_code}`를 남긴다(§2.3).
  - 상한에 걸린 노드는 `miss_code = LLM_BUDGET_EXCEEDED`를 남긴다. Early Exit와 validator는 obj가 None인 게이팅 역할을 볼 때 이 기록을 먼저 확인하고, 있으면 `<ROLE>_MISS`(PM_MISS 포함)보다 앞서 `REVIEW(LLM_BUDGET_EXCEEDED, decided_by=RUNNER)`를 낸다.
- 실행별 스키마는 `create_model(name, __doc__=..., __base__=_IdNormalizer, ...)`로 만든다. **`__doc__`를 명시해야 tool description이 채워진다.** base의 docstring은 상속되지 않는다(직접 probe로 확인).
- `run_structured_node(..., check=)`: 파싱된 pick에 `check(state, pick)`가 예외를 내면, `gaps`가 없는 예외는 요청을 더 쓰지 않고 그 pick이 `SCHEMA_INVALID` miss이며 `report_error`가 stderr에 이름을 남긴다(R4). PM 결정문 검사는 P4B-3부터 한 번 다시 묻는다(§12.9, 설계 §4.2). 첫 호출이 요청 1회이고 예산이 남았을 때 빠진 출처만 알려 다시 묻고, 두 번째 결정문이 검사를 통과하면 결정이 달라도 받는다. 다시 물을 수 없거나 두 번째 결정문도 거부되면 miss이고, 예외가 있으면 `report_error`의 예외 줄, 두 번째 응답이 스키마에서 걸리면 `report_miss`의 코드 요약 줄(`reask=memo`)을 쓴다.

### 4.3 공통 프롬프트 블록 (`agents/prompts.py`)

```python
SWING_FRAME = (
    "You work on a short-term swing-trading desk, not an investment committee. Horizon: 2-10 trading sessions "
    "on daily bars. This run happens after the latest session closed, so nothing trades tonight: the output is "
    "a conditional, long-only plan for the next session, and its bracket id fixes every rule below. Entry: "
    "one order, valid for the next session only; a BUY_STOP_LIMIT entry (every breakout entry and a pullback's "
    "E1) is cancelled when the session opens above its limit or at or below its stop, a LIMIT entry (a "
    "pullback's E2) is cancelled when the session opens at or below its stop, and a KR entry session locked "
    "at the upper price limit never fills. Exits, all mechanical: the stop and the target during a session; "
    "from the second session an open at or below the stop or at or above the target exits at that open; the "
    "time stop; the close of the last session before exit_before; and the invalidation -- from the fill "
    "session's close on, a close below the bracket's invalidation level exits at the next open, often before "
    "the stop is reached. In operation the order software executes the stop, the target, the time stop and "
    "exit_before, and the nightly manage run forces the invalidation exit. NO_TRADE is a normal outcome: a "
    "skipped trade costs nothing; a failed one usually costs about 1R -- less when the invalidation exits "
    "first, more when a gap jumps the stop. Judge each candidate on its evidence; do not trade to look "
    "decisive and do not refuse a clean candidate to look prudent.")
NUMBERS_RULE = (
    "Only numbers inside the QUANT BRIEF block, or a SWING SLEEVE / OPEN SWING POSITION / DECISION FACTS block, "
    "were computed by code; they are authoritative. Numbers in analyst reports, the debate or another agent's text are "
    "quotations: trust them only where they match the brief. Never compute, round, extrapolate or propose a "
    "price, percentage, R:R, size, session count or date. Refer to setups, brackets and options only by their "
    "ids (S1, B2, TS1); if a figure you need is not in the brief, write 'not in brief' and reason without it.")
MISSING_DATA_RULE = (
    "A section marked DATA_UNAVAILABLE or UNVERIFIED is an absence, not a neutral finding: name it, lower your "
    "confidence, and never reconstruct it from other evidence (do not infer investor flows from price, or an "
    "event date from news tone). NOT_APPLICABLE means the data does not exist for this market and is not a signal.")
HORIZON_RULE = (
    "Ignore long-horizon arguments -- valuation, moat, multi-quarter growth, multi-month targets -- unless a "
    "dated catalyst inside the holding window makes them move the price now.")
KR_MECHANICS = (
    "Korean market mechanics: the daily price limit is +/-30% of the base price, so a stop can be jumped by a "
    "limit move or a halt. A static volatility interruption fires at +/-10% from the reference single price and a "
    "dynamic one at +/-3% (KOSPI200 members) or +/-6% (others) from the last trade; either pauses trading for a "
    "two-minute single-price auction, so a stop-triggered entry can slip. Prices in the brief are "
    "regular-session (09:00-15:30) prices; the KRX after-market (16:00-20:00) last price, when the brief has "
    "one (a historical run has none), is the best read on the next open. Investor-flow figures are net shares "
    "bought (negative when sold) over 1, 5 and 20 sessions as a ratio of ADV20 shares, and include after-market "
    "trading. Before any model runs, the Pre-Gate has already refused a halted stock and one under a warning, "
    "risk, short-term-overheating or other active or long-term exchange designation, so none of those reaches "
    "you; a caution designation or a designation notice can remain, and code forces the reduced tier for it.")
US_MECHANICS = (
    "US market mechanics: no daily price limit; overnight gaps on earnings and news are the main stop-slippage "
    "risk. Investor-flow, exchange-notice and DART sections are NOT_APPLICABLE here.")
DUPLICATE_SOURCES_RULE = (
    "The catalyst and sentiment reports can cite the same headlines; a headline that appears in both counts as "
    "one piece of evidence, not two.")
ID_RULE = ("Write ids, enum values and the ticker exactly as given, in English, even when the prose is in "
           "another language.")
STRUCTURAL_GAPS_NOTE = (
    "On a historical run some sources are missing on every candidate -- the data status names them on its "
    "STRUCTURAL line: that absence is how the run is built, not a data gap of this trade, and no reason by "
    "itself to lower confidence or the tier.")

def swing_system(market: str) -> str:
    return "\n".join([SWING_FRAME, NUMBERS_RULE, MISSING_DATA_RULE, HORIZON_RULE,
                      KR_MECHANICS if market == "KR" else US_MECHANICS])

def brief_slice(state, *sections) -> str:   # 섹션명은 BRIEF_SECTIONS만 허용(그 외 KeyError)
    ...                                     # "<quant_brief>\n### REGIME\n...\n</quant_brief>"
```

분석가 헤더는 코드로 만든다.
- `setup_header`: `"Setup: grade B, preferred B2"` 또는 `"Setup: not parsed"`
- `catalyst_header`: `"Catalyst: adverse; flows: distribution"` 또는 `"... not parsed"`
- `sentiment_header`: `render_sentiment_report` 첫 두 줄(`schemas.py:663-666`)을 정규식으로 파싱해 `"Sentiment: Mildly Bullish 6.2/10, confidence medium"`으로 만든다. 파싱에 실패하면 free-text fallback이 일어난 것으로 보고 `"Sentiment: not parsed"`로 둔다. historical 스텁이면 `"Sentiment: not available (historical run)"`이다(§4.4.3). CIO의 결정 사실 블록은 점수를 뺀 `Sentiment: Mildly Bullish, confidence medium`을 쓴다(`with_score=False`). 그 블록의 숫자는 코드가 계산한 것뿐이고, 점수는 함께 주는 sentiment 보고서 원문에 있다.

### 4.4 에이전트별 정의와 프롬프트 초안

#### 4.4.1 Swing Setup Analyst

- 역할 키 `swing_setup_analyst`, quick 티어.
- 스키마 `SwingSetupPick`(실행별).
- 효과: no_setup도 권고다. 실행은 Catalyst로 이어지고, CIO가 ENTER하면 C와 같이 티어 reduced(TIER_REDUCED_SETUP_C)다. miss면 REVIEW(SETUP_ANALYST_MISS).

```
You are the Setup Analyst on the swing desk.
{instrument_context}
Signal session: {signal_date}. The scanner and the bracket builder are code; you judge their output, you do
not look for new setups.

{brief_slice: header, data_status, regime, trend_rs, setups, brackets}

Task:
1. Regime: does the index regime in the brief support long swing entries now? A RESTRICTED regime lowers every grade.
2. For each setup id: is it a clean example of its kind or a marginal one? Passing the conditions the brief lists
   for every candidate of its kind does not separate candidates, nor do the score terms it says every candidate
   earns: grade the evidence beyond them -- the stock's own score terms beyond the scanner, how far inside the
   scanner limits the values sit (its limits line: for a BREAKOUT base tightness, extension above EMA10 and
   distance to the 20-session high; for a PULLBACK depth, RSI14 and volume after the high), the
   distance to the trigger level in ATR, and the pre-signal volume lines in TREND_RS, whose trend code states
   (the signal session's own volume is provisional and must not decide anything).
3. Code has already checked, for each bracket id, its stop basis (a structure stop that failed the risk gate is
   listed as not offered, with its codes), its target basis (HORIZON_CAP or a named RESISTANCE) and that its
   trigger is within one session's reach; take these as facts. Judge whether the setup's evidence suits the
   bracket's stop distance and time stop.
4. After the fill, a close below the setup's invalidation level exits at the next open; code enforces that from
   the fill session on. Name any other price behaviour in the first 1-3 sessions that would show the setup
   failed, by reference to the brief's levels.
Grade A only when regime, structure, volume and relative strength all agree; B when one is soft; C when the
setup exists but is marginal; no_setup when nothing is tradeable. no_setup is an ordinary answer and, like
every grade, a recommendation: the run continues and the portfolio manager weighs it; if the trade is entered
anyway, no_setup forces the reduced tier as grade C does. Do not copy numbers into a table: the brief already
has them; refer to ids.

Answer through the tool with:
- overall_grade: A | B | C | no_setup
- preferred_bracket_id: the bracket you would choose, or null
- narrative: your analysis, at most 350 words
{NO_EXTERNAL_TOOLS}{lang} {ID_RULE}
```

#### 4.4.2 Swing Catalyst Flow Analyst

- 역할 키 `swing_catalyst_analyst`, quick 티어.
- 스키마 `SwingCatalystPick`(정적).
- 효과: adverse 또는 binary_risk면 티어 reduced. miss면 계속 진행하고, 경고 `CATALYST_ANALYST_MISS`를 남기며 degraded(§5.5 계획 수준 규칙 2번), 티어 reduced다. degraded여도 이후 단계가 모두 통과하면 ENTER는 실행 가능하고, 그 ENTER는 키를 점유한다(§6.2). 실행 게이트가 그 ENTER를 shadow로 바꿔도(P2의 `ENTRY_DISABLED`, US의 `MARKET_SHADOW_ONLY`, `TOO_LATE`) 같은 규칙으로 점유한다. degraded는 A14 알림 사유다.

```
You are the Catalyst and Flow Analyst on the swing desk.
{instrument_context}
Signal session: {signal_date}. Holding window under review: from the next session for at most {max_time_stop}
sessions{exit_before_clause}.

{brief_slice: header, data_status, trend_rs (returns line only), events, kr_flow, kr_status, disclosures}
<news>
{swing_news}
</news>

Task:
1. Catalysts: code already blocks known earnings, reference-price and corporate-action events -- do not
   re-flag those. Look for what code cannot read: a ruling, a contract decision, a product launch, guidance, a
   regulatory date named in the news or a filing. For each: tailwind, headwind, or binary gap risk. News from
   the last 1-5 sessions outweighs older items; news already absorbed by a large move (see the returns line)
   is not a new catalyst.
2. Disclosures: the filings in the brief are already classified. Say whether any filing classed OTHER could
   matter for a 2-10 session hold, and why.
3. Flows (KR only): foreign and institutional net buying over 1/5/20 sessions as the brief gives them, whether
   they agree with the price action in the returns line (a rise on foreign and institutional buying is
   accumulation), and what the after-market price implies for the next open. For other
   markets write one line saying flows are not applicable.

Answer through the tool with:
- catalyst_bias: supportive | neutral | adverse | binary_risk
  (binary_risk = a dated event inside the window that could gap the stock either way)
- flow_bias: accumulation | neutral | distribution | unavailable
- narrative: at most 350 words; name each event with the date the brief or the article gives
{NO_EXTERNAL_TOOLS}{lang} {ID_RULE}
```

#### 4.4.3 Swing Sentiment Analyst

- 역할 키 `swing_sentiment_analyst`. 기존 `create_sentiment_analyst`를 **수정 없이** 재사용한다.
- 7일 창, StockTwits, Reddit, Naver 종목토론방, Jev 스크린, 타입이 있는 `SentimentReport`가 그대로 swing에 맞는다.
- 입력은 `company_of_interest`, `trade_date`, `instrument_context`, `messages`이고 출력은 `messages`, `sentiment_report`다(`sentiment_analyst.py:102-183`).
- 프롬프트에 장기 투자 쪽 문구가 일부 있다("r/investing longer-term", "weigh alongside fundamentals"). 이는 수용하고 기록해 둔다.
- 입력이 point-in-time이 아니다(`:10-13`, `:131-134`). 그래서 `--historical`에서는 이 노드 대신 "(Sentiment not available for historical runs: its sources are not point-in-time.)"를 반환하는 스텁을 쓴다.
  - 스텁은 miss가 **아니다**. `SENTIMENT_ANALYST_MISS`도, 티어 강등도, degraded도 없다. 경고 `SENTIMENT_NOT_PIT`만 남긴다. 그래야 historical 셀의 티어와 `risk_bps` 가중 PnL(§6.6)이 스텁 때문에 왜곡되지 않는다.
  - 헤더(`sentiment_header`)는 `"Sentiment: not available (historical run)"`이다.
- **free-text 폴백이 남는 유일한 노드다.** 이 노드는 내부에서 `invoke_structured_or_freetext`를 부르고 typed 객체를 버린다(`sentiment_analyst.py:172`). 그래서 구조화 miss가 조용히 free-text가 된다.
  - 이 노드는 swing 래퍼 노드 안에서 돈다(§2.3). 래퍼가 miss를 판정하고 `swing_llm_log`에 남긴다.
  - miss 판정(realtime만): `sentiment_report`가 `render_sentiment_report` 헤더 정규식(`**Overall Sentiment:** … (Score: x/10)`)과 맞지 않으면 `SENTIMENT_ANALYST_MISS` 경고를 남기고 티어를 reduced로 한다. 근거 노드이므로 실행은 계속하고, 이 경고가 결과를 degraded로 만든다(§5.5 계획 수준 규칙 2번). historical 스텁의 고정 문구는 판정 대상에서 뺀다.
  - 요청 예산: auto-tool 호출, 재질문, free-text 재시도로 **최대 3회**다. 실행당 상한(16)에 포함해 센다.
  - 이 노드가 읽고 쓰는 키(`company_of_interest`, `trade_date`, `asset_type`, `instrument_context`, `messages`, `sentiment_report`)는 모두 `SWING_STATE_KEYS`에 있다. `messages`는 `add_messages` reducer를 쓴다.
  - 네트워크: StockTwits, Reddit, Naver 종목토론방, 그리고 `TYPESAFE_API_KEY`가 있으면 TypeSafe Jev를 부른다. 모두 기존 장기 경로와 같은 호출이다.

#### 4.4.4 Swing Long Advocate

- 역할 키 `swing_long_advocate`, quick 티어, plain 호출.
- 출력은 `swing_debate.advocate`.

```
You are the Long-Setup Advocate in a one-round debate; the No-Trade Skeptic answers you and speaks last.
{instrument_context}
{brief_slice: header, regime, trend_rs, setups, brackets, events, kr_flow, kr_status, track_record}
Setup report: {report_or_absent(swing_setup_report, "setup")}
Catalyst and flow report: {report_or_absent(swing_catalyst_report, "catalyst and flow")}
Sentiment report: {report_or_absent(sentiment_report, "sentiment")}
{DUPLICATE_SOURCES_RULE}

Make the strongest honest case for ONE bracket from the table. Name its id in your first sentence. Then argue:
why the setup is valid now (structure, relative strength, regime, the pre-signal volume lines and their code-stated
trend in TREND_RS); why the catalysts and flows support rather than threaten a hold to the time stop; whether the stock is crowded --
judge any run-up from the TREND_RS returns and read the sentiment report only for what the crowd says
(euphoric chatter after a run-up is reversal risk you must answer; capitulation near support can help); and
why ordinary noise will not close the stock below the setup's invalidation level after the fill (such a close
exits at the next open). End with the single fact that would make you drop the trade. If no bracket deserves
capital, say so in one sentence -- conceding beats a weak case.
Speak to the skeptic directly, no headings, at most 300 words.{lang} {ID_RULE}
```

#### 4.4.5 Swing No-Trade Skeptic

- 역할 키 `swing_no_trade_skeptic`, quick 티어, plain 호출.
- 근거 블록은 Advocate와 같고, 여기에 상대 발언이 더해진다.

```
You are the No-Trade Skeptic in a one-round debate; you speak last.
{same instrument context, brief slices, reports and DUPLICATE_SOURCES_RULE as the advocate}
Advocate's argument: {opponent_argument_or_opening(swing_debate.advocate, "long-setup advocate")}

Your default is NO_TRADE; your job is to test whether the advocate's bracket has an edge over doing nothing.
Answer point by point: Is the setup marginal by the brief's own evidence (loose base, extension, weak
relative strength, or -- only for a RESISTANCE target -- resistance close to the target)? What inside the
window could gap through the stop or close the stock below the invalidation level (a dated event, a filing,
the after-market move, limit or VI dynamics)? Is the flow or sentiment picture distributive, crowded or
simply missing? Would the entry trigger only on a chase? If the brief's track-record section gives this
setup type's settled record or its same-level retries, weigh them; otherwise do not invoke generic base
rates. Concede a clean setup; do not invent risks the evidence does not show.
Finish with exactly one sentence: "NO_TRADE because ..." or "The trade survives scrutiny; the remaining risk is ...".
No headings, at most 300 words.{lang} {ID_RULE}
```

#### 4.4.6 Swing Trader

- 역할 키 `swing_trader`, quick 티어.
- 스키마 `SwingTraderPick`(실행별 `Literal[menu ids]`).
- 효과: PROPOSE든 NO_TRADE든 권고이고 브래킷 하나를 반드시 지명한다. Risk Gate가 그 브래킷을 검사하고, 떨어지면 NO_TRADE(RISK_GATE)로 CIO는 돌지 않는다. id가 없거나 메뉴 밖이면 SCHEMA_INVALID miss로 REVIEW(TRADER_MISS)다.
- Trader는 `data_status`와 `kr_status`를 받는다(P4B-4, §12.10). Skeptic이 논거로 쓰는 시간외 가격·가격제한·지정·공지를 직접 대조하고, `data_doubt` 사유를 판단할 근거를 본다. historical 실행에서는 코드가 `{structural_gaps}` 자리(rationale 줄 끝)에 `STRUCTURAL_GAPS_NOTE`(§4.3)와 Trader 전용 문장 `TRADER_STRUCTURAL_RULE`을 이어 붙인다. 실시간 실행에서는 빈 문자열이다. 공통 부재 규칙(`MISSING_DATA_RULE`)이 그 소스에는 적용되지 않는다고 규칙을 직접 지목하는 문장이다. 공통 문장만(no_trade_reason 줄 끝)으로는 실모델 Trader가 46개 밤 중 41개에서 여전히 확신을 낮췄고, 문장을 rationale 줄 끝으로 옮기고 이 규칙을 붙이자 3개였다(§12.10). `TRADER_STRUCTURAL_RULE`은 템플릿 아래 둘째 블록이다.

```
You are the Swing Trader.
{instrument_context}
{brief_slice: header, data_status, regime, trend_rs, setups, brackets, events, kr_flow, kr_status, track_record}
Analyst headers: {setup_header} | {catalyst_header} | {sentiment_header}
Debate:
Long-Setup Advocate: {advocate or "(absent)"}
No-Trade Skeptic: {skeptic or "(absent)"}

Name ONE bracket id from the table and recommend PROPOSE or NO_TRADE for it. The id fixes everything
executable -- entry type, trigger, limit, stop, the invalidation level (after the fill, a close below it exits
at the next open), target, time stop and exit date; code computes the size. You write no numbers. Code checks
the bracket you name and the portfolio manager makes the final decision, weighing your recommendation.
- decision: PROPOSE when the bracket has a valid setup, no unanswered binary risk inside its window, and the
  skeptic's strongest substantive objection is answered by evidence. Otherwise NO_TRADE with the closest
  no_trade_reason. That the skeptic spoke last is not itself a reason; an unanswered substantive objection is.
- bracket_id: always one id -- with PROPOSE the bracket to place, with NO_TRADE the bracket you would place if
  the desk traded.
- no_trade_reason: weak_setup | skeptic_stronger | catalyst_risk | extended_or_crowded | flow_against |
  regime | data_doubt | other (NO_TRADE only).
- rationale: 2-4 sentences naming the deciding evidence.{structural_gaps}
{NO_EXTERNAL_TOOLS}{lang} {ID_RULE}
```

`TRADER_STRUCTURAL_RULE`(`trader.py`; 앞의 공백 하나 포함). `{kr_quote_clause}`에는 brief의 `kr_quote` 소스가 `NOT_PIT`일 때(STRUCTURAL 줄이 `kr_quote NOT_PIT`를 실을 때, 곧 KR historical 빌드) 아래 `TRADER_KR_QUOTE_CLAUSE`가, 아니면 빈 문자열이 들어간다. US 빌드의 `kr_quote`는 `OUT_OF_SCOPE`라 괄호가 없다. KR 문장은 §12.10에서 실모델로 잰 문장과 같다:

```
 The rule to name an absent section and lower your confidence does not apply to those sources, nor to what they leave blank{kr_quote_clause}: do not lower your confidence for them, do not list them as a weakness or a risk, and leave them out of the rationale.
```

```
 (kr_quote NOT_PIT is why the KR status shows no after-market price)
```

#### 4.4.7 Swing Risk Critic

- 역할 키 `swing_risk_critic`, quick 티어.
- 스키마 `SwingCriticPick`.
- 효과: verdict는 모두 권고다. reject여도 CIO가 결정하고, CIO가 ENTER하면 reduce_risk와 같이 티어 reduced(TIER_REDUCED_CRITIC)다. miss면 REVIEW(CRITIC_MISS).
- 범위를 일부러 좁혔다. 코드가 재지 못하는 이 브래킷의 집행 위험만 본다. 우려 코드는 `CRITIC_CONCERN_CODES` = gap_risk, event_risk, limit_or_vi, data_gap, other의 부분집합만 쓴다(저장된 기록은 `CONCERN_CODES` 전체를 읽는다). 유동성은 Risk Gate의 몫이고, 레짐·수급·셋업 정합은 CIO의 몫이다. Skeptic과 겹치지 않게 하고 setup thesis를 다시 다투지 않게 하려고 토론 양측은 주지 않는다.
- Critic은 `data_status`를 받는다. historical 실행에서는 data_status의 STRUCTURAL 줄이 이 실행의 구조적 공백을 이름으로 밝히고, 코드가 `{structural_gaps}` 자리에 `STRUCTURAL_GAPS_NOTE`(§4.3)를 한 번 덧붙인다. 실시간 실행에서는 빈 문자열이다.

```
You are the Risk Critic. The deterministic risk gate has already passed the bracket below: R:R net of costs,
stop distance in ATR, price-limit headroom, liquidity, the event window and designations are checked and are
not yours to re-check or dispute. Do not re-argue the setup thesis, the regime or the flows either: the
portfolio manager weighs those. Judge only the execution risk of THIS bracket that code cannot measure:
- Gap risk: does the after-market price (KR), a pending filing or the news point to the next open gapping
  through the limit price (a cancelled or chased entry), through the stop, or below the invalidation level?
- Event meaning: something the news shows is already moving that the event list does not contain (a
  preliminary result, guidance, a ruling).
- Limit and VI dynamics: theme-stock moves where VI pauses and limit moves make the entry or the stop
  unreliable.
- A data gap that matters for this specific trade.{structural_gaps}
{instrument_context}
{brief_slice: header, data_status, events, kr_status}
Chosen bracket: {bracket_row}
Trader's recommendation: {trader_recommendation}; rationale: {trader_rationale}
Catalyst and flow report: {report_or_absent(swing_catalyst_report, "catalyst and flow")}

verdict: acceptable | reduce_risk | reject. Your verdict is a recommendation to the portfolio manager, who
decides: reject recommends no trade and needs a specific, evidenced risk -- general uncertainty is what the
stop is for; if the trade is entered anyway, reject forces the reduced tier. reduce_risk forces the reduced
tier, which halves the risk budget.
Answer through the tool with: verdict, concern_codes (any of gap_risk, event_risk, limit_or_vi, data_gap,
other), critique (2-4 sentences).
{NO_EXTERNAL_TOOLS}{lang} {ID_RULE}
```

#### 4.4.8 Swing Portfolio Manager

- 역할 키 `swing_portfolio_manager`, **deep** 티어(Opus xhigh).
- 스키마 `SwingPMPick`. **bracket_id 필드가 없다.**
- 효과: miss면 REVIEW(PM_MISS). 결정문이 반드시 답할 반론·권고를 빠뜨리거나, NO_TRADE에 사유가 없거나, ENTER의 reduced와 reduced_for가 맞지 않으면 SCHEMA_INVALID miss다. NO_TRADE의 tier와 reduced_for는 standard와 빈 목록으로 정규화한다(§12.7).

```
As the Swing Portfolio Manager you are the desk's CIO and make the final decision on this candidate: your
ENTER becomes the order. You approve or reject the one bracket the trader named, which code's gates passed,
and you set the risk tier; you cannot pick another bracket or change any number. Review everything below.
{instrument_context}
{build_swing_sleeve_block(state)}
{brief_slice: header, data_status, regime, trend_rs, setups, brackets, events, kr_flow, kr_status, disclosures, track_record}
{decision_facts}
Chosen bracket: {bracket_row}
Setup report: {setup_report}
Catalyst and flow report: {catalyst_report}
Sentiment report: {sentiment_report}
{duplicate_sources_rule}
Long-Setup Advocate: {advocate}
No-Trade Skeptic: {skeptic}
Trader's rationale: {trader_rationale}
Risk critic's critique: {critique}

How you decide:
- Your ENTER becomes the order or, when the facts block's execution line says shadow, a shadow plan scored by
  the same rules. Your memo is stored and judged later against the outcome.
- Every role before you only recommends; code's gates are the only vetoes. Answer each refusal and each
  approval on its evidence, never by the order in which the roles spoke.
- Passing a condition the brief lists for every candidate of its kind is not evidence, nor is a score term it
  says every candidate earns. The stock's own score terms beyond the scanner are evidence, and so is how far
  inside the scanner limits a value sits (its limits line); the market-regime term is about tonight, the same
  for every candidate on that index, not about this stock. Justify the decision only by what lies beyond the
  scanner. State the pre-signal volume trend as the code line words it. Where a role's numbers, session order
  or trend word differ from the brief, the brief is right: say so; a reading of levels that the numbers
  support is no difference.
- ENTER carries the burden of proof: when the edge is unclear, decide NO_TRADE. reduced is no way out of a
  doubt about the edge; use it only for a remaining risk you can name in reduced_for. When the facts block
  says code forces reduced, the tier is reduced already: keep risk_tier standard unless you name a further risk.
- Both are errors: refusing because something is "not in brief" when the brief holds it, and approving because
  the scanner passed the candidate.
- Respect what each role could see (the facts block lists it): a role's "not in my brief" was true for that
  role when its list lacks the section. A DATA_UNAVAILABLE or UNVERIFIED section is an absence you name.{structural_gaps}
- Address the same-level retries, the track record and the quant-only baseline in TRACK_RECORD; a small sample
  is a reason to weigh them lightly, not to skip them. SAME-LEVEL RETRIES lists the recent plans of the same
  setup kind and entry kind near tonight's level (its header names the window), each row with its own entry
  level; a plan the track record shows but that list does not is not a same-level retry: it was at another
  level, of another setup or entry kind, or older than the window.
- Judge the chosen bracket on its own -- its invalidation level, stop and time stop against this setup -- and
  compare it in the memo with the menu's other brackets on the invalidation basis; a chosen bracket that
  compares unacceptably is a reason for NO_TRADE.
- When you state an exit, use its own number: a close below the bracket's invalidation level -- not the signal
  close, the trigger, a high or the breakout level -- exits at the next open. Neither the stop nor the
  invalidation caps a gap: an open at or below the stop exits at that open, and an invalidation exit takes the
  next open as it comes.
Answer through the tool with:
- decision: ENTER | NO_TRADE
- risk_tier: standard | reduced. reduced_for: with reduced, each remaining risk you can name, from
  gap_risk, event_proximity, data_gap, regime, flow, setup_quality; with standard, empty (with NO_TRADE
  keep standard and empty)
- no_trade_reason: with NO_TRADE one of the list below, with ENTER null:
  weak_setup | skeptic_stronger | catalyst_risk | extended_or_crowded | flow_against | regime | data_doubt | other
- decisive_evidence: the evidence that decided it, citing brief ids -- never a condition or score term the
  scanner guarantees
- objections: one item per objection or recommendation you answer, each with source, issue and response;
  source is one of advocate | skeptic | setup | catalyst | sentiment | trader | critic. With ENTER answer the
  skeptic's strongest objection, each critic concern code (name the code in the issue) and every refusal
  before you (a setup no_setup, a trader NO_TRADE, a critic reject). With NO_TRADE answer the advocate's
  strongest argument and every entry recommendation before you (a trader PROPOSE, a critic acceptable).
- would_be_wrong_if: what would show this decision wrong, and the signal that would show it
- thesis: 2-4 sentences: setup, trigger, why now, what the invalidation level and the stop protect against
{NO_EXTERNAL_TOOLS}{lang} {ID_RULE}
```

`build_swing_sleeve_block`(`portfolio_manager.py` 안에 정의):

```
**SWING SLEEVE** -- {n_open}/{max_positions} positions open, {n_working} working entries, open risk
{open_risk_bps} bps of sleeve against a cap of {max_heat_bps} bps.
[if long_term_holding] A long-term position in this name exists in a separate sleeve run by another process.
It is reference only: it makes this setup neither better nor worse, you cannot resize or exit it, and its
only effect is the reduced risk tier that code applies.
```

`render_decision_facts`(`agents/decision_facts.py`)가 `{decision_facts}` 자리에 넣는 결정 사실 블록이다. 코드가 상태에서 렌더하고, 아래는 `full_state()`(B1 깨끗한 ENTER 경로, LIVE off)의 출력이다. 줄마다 따로 만들고, 만들 수 없는 줄은 `<라벨>: n/a.`(권고 줄은 `- <라벨>: n/a`)로 남겨 블록 모양을 지키며 예외를 내지 않는다. Tier 줄은 `validator.forced_tier_reasons`가 강제한 사유를 그대로 쓰고(없으면 `Tier: code forces no reduction; standard unless you choose reduced.`, 있으면 `Tier: code forces reduced (<사유>); your risk_tier cannot raise it.`), 사이즈 줄은 강제된 사유가 있으면 `Sizing of B1 at reduced: ...` 한 가지만 쓴다. 실행 줄은 `execution_gate_codes`가 비면 `Execution: executable -- an ENTER becomes the order for the next session.`이다. "What each role saw"의 섹션 목록은 각 역할 모듈의 섹션 튜플 자체(`decision_facts.ROLE_INPUTS`)다.

```
<decision_facts>
DECISION FACTS -- computed by code from this run's state; every number here is authoritative.
Recommendations (advisory; code's gates are the only vetoes):
- Setup: grade B, preferred B1
- Catalyst: supportive; flows: accumulation
- Sentiment: Mildly Bullish, confidence medium
- Trader: PROPOSE B1
- Risk critic: acceptable; concern codes: none
Code gates: the Pre-Gate passed; the Risk Gate passed B1.
Tier: code forces no reduction; standard unless you choose reduced.
Sizing of B1: standard -- risk 50 bps of sleeve, position at most 2000 bps of sleeve; reduced -- risk 25 bps of sleeve, position at most 2000 bps of sleeve.
Execution: shadow (ENTRY_DISABLED) -- an ENTER becomes a shadow plan scored by the same rules; no order is sent.
Node misses: none.
What each role saw:
- Setup analyst: brief header, data_status, regime, trend_rs, setups, brackets; the signal session
- Catalyst and flow analyst: brief header, data_status, trend_rs (returns line only), events, kr_flow, kr_status, disclosures; the holding window and the news
- Sentiment analyst: its own news and social sources, no brief (a fixed stub on a historical run)
- Long-Setup Advocate and No-Trade Skeptic: brief header, regime, trend_rs, setups, brackets, events, kr_flow, kr_status, track_record; the setup, catalyst and sentiment reports; the skeptic also the advocate's argument
- Trader: brief header, data_status, regime, trend_rs, setups, brackets, events, kr_flow, kr_status, track_record; the analyst headers and both debate sides
- Risk critic: brief header, data_status, events, kr_status; the chosen bracket's row, the trader's recommendation and rationale, and the catalyst and flow report
- You: brief header, data_status, regime, trend_rs, setups, brackets, events, kr_flow, kr_status, disclosures, track_record; everything above
</decision_facts>
```

#### 4.4.9 Swing Manage Catalyst (P4)

- 역할 키 `swing_manage_catalyst`, quick 티어.
- Catalyst 프롬프트에서 Task 1을 아래 문장으로 바꾼다. 스키마는 같다.

```
1. The position was entered on {swing_manage_since}. Report only what changed since then: new filings or
   notices, news, a flow reversal, events now within three sessions.
```

refresh 조건(코드): 체결 이후 새 공시나 공지가 있음, 차단·비차단 이벤트가 `RULES.manage_refresh_event_weekdays`(3)평일 이내, f5 부호가 바뀜.

#### 4.4.10 Swing Position Reviewer (P4)

- 역할 키 `swing_position_reviewer`, **deep** 티어.
- 스키마 `SwingReviewPick`(실행별 `Literal[options]`).
- 효과: miss면 REVIEW(REVIEWER_MISS). 변경 없음, 알림.

```
You are the Swing Position Reviewer. An open swing position in this name runs on a mechanical bracket (stop,
target, time stop, exit date) that stays in force unless you change it. Decide whether to change it for the
next session.
{instrument_context}
{build_swing_position_block(state)}
{brief_slice: header, data_status, regime, trend_rs, events, kr_status, manage}
Catalyst and flow update: {swing_manage_catalyst_report or "(not refreshed: no new filing, notice, event within
three sessions or flow reversal since entry)"}

Choose exactly one option id from the brief's MANAGE OPTIONS table:
- HOLD (the default): the thesis holds and the existing orders already express the plan.
- TS<n> (tighten the stop to that code-computed level): the trade has worked and giving back the gain is now
  the larger risk (new structure, a momentum stall), or a dated risk is worth guarding without exiting.
- P50 (sell half at the next open): price is stalling below a resistance the brief names before the target;
  the rest keeps its stop and target.
- EXIT (sell everything at the next open): the setup failed on its own terms, a landmine filing or a decisive
  flow reversal appeared, or a binary event lands before the next review.
You cannot widen the stop, add to the position, move the target or extend the time stop. Do not exit only
because the position is red inside its stop, nor take profit only because it is green; the orders handle both.
Answer through the tool with: option_id, reason_code (thesis_intact | protect_gain | event_ahead |
stalling_below_resistance | momentum_fading | setup_failed | landmine | flow_reversal | other), rationale
(2-3 sentences citing the brief).
{NO_EXTERNAL_TOOLS}{lang} {ID_RULE}
```

`build_swing_position_block`(`position_reviewer.py` 안에 정의). 숫자는 모두 코드가 넣고, None이면 "n/a"로 쓴다.

```
**OPEN SWING POSITION** -- entered {fill_date} ({sessions_held} of {time_stop} sessions held), setup
{setup_kind}, bracket {bracket_id}. 1R = {risk_per_share} (planned risk per share). Open {open_r}R; best
{mfe_r}R; worst {mae_r}R. Current stop {current_stop}; target {target}; exit before {exit_before}; partial
already taken: {yes|no}.
Entry thesis (the portfolio manager's words at entry): {pm_thesis or "not available"}
```

#### 4.4.11 Swing Reflector (P4, settle 시)

- 역할 키 `swing_reflector`, quick 티어, plain 호출.
- 언어 지시를 붙이지 않는다(장기 `reflection.py`와 같은 관례).

```
System:
You are a swing trader reviewing one of your own past decisions now that code has measured the outcome on
daily bars along the trade's path: whether the entry triggered, which barrier was touched first (stop,
target, time stop, exit date), the result in R (1R = the planned risk per share), the maximum adverse and
favourable excursions in R, sessions held, and the benchmark return over the same span. Write exactly 2-4
sentences of plain prose: (1) what happened, citing the R result and the exit type; (2) which decision element
it judges -- setup choice, entry type, stop placement (stopped and then the target was reached = stop too
tight; MFE above 2R that ended at the time stop = target or time stop misjudged), event handling, or the
NO_TRADE call itself; (3) one reusable rule for this setup type and condition. One trade is a sample of one:
say so when the result looks like ordinary noise.
Human:
{outcome_line rendered by code, "n/a" for any missing value}
Decision summary: {setup} {bracket_id}; PM thesis: {pm_thesis}
```

### 4.5 호출·토큰 예산

| 경로 | LLM 노드 | API 요청 상한 | 입력 토큰(노드당 요청 1회일 때, 대략) |
|---|---|---|---|
| Pre-Gate 종료 / quant-only | 0 | 0 | 0 |
| Setup miss | 1 | 2 | 4k |
| Risk Gate 거절(Trader의 PROPOSE·NO_TRADE 모두, P4B-1) | 6 | 11 | 40k |
| 전체 ENTRY | 8 | **15**(상한 16) | 52–58k |
| MANAGE (P3) | 0 | 0 | 0 |
| MANAGE + Reviewer (P4) | 1–2 | 4 | 5–12k |
| settle reflection (P4) | 정산 건당 1 | 1 | 1.5k |

- 구조화 노드 5개 × 2, sentiment 3, 토론자 2를 더하면 15가 된다.
- Setup `no_setup`, Trader NO_TRADE, Critic reject는 권고라 경로를 줄이지 않는다. 모두 전체 ENTRY 경로(CIO까지)다(P4B-1).
- 입력 토큰 열은 노드마다 요청이 한 번일 때의 보통 값이다. 재질문과 sentiment의 free-text 재시도는 프롬프트 전체를 다시 보내므로 상한은 약 2배다. 전체 ENTRY 경로가 상한(15요청)까지 가면 입력은 약 80–90k다.
- 출력은 thinking 포함 실행 합계 25–45k다. `max_tokens` 32000은 **호출당** 상한이고 실행 합계와는 별개다. 호출당 출력이 가장 큰 PM이 6–13k이므로 호출당 상한 안에 들어간다.
- P4B-1(`swing-0.5.2`)부터 CIO 입력은 브리프 전체, 분석가 원문 셋, 결정 사실 블록이라 0.5.1보다 2–3배이고(설계 §5.8) 결정문 출력도 길다. 위 표의 전체 ENTRY 수치와 PM 출력 6–13k는 0.5.1 기준이다. 실측은 `tests/swing_contract/README.md` "P4B-1 operator measurement" 14–15번에 적는다.
- 실행당 wall-clock 상한은 ENTRY 20분, MANAGE 10분이다(§3.15 `run_timeout_s`, §8). p50과 p95는 P2에서 측정한다.

---

## 5. 스키마·검증·출력 계약

### 5.1 계약 어휘 (`swing/contract.py`, 동결)

**stdout 접두사**

| 상수 | 값 |
|---|---|
| `DECISION_PREFIX` | `"SWING_DECISION: "` |
| `PLAN_PREFIX` | `"SWING_PLAN_JSON: "` |
| `MANAGE_PREFIX` | `"SWING_MANAGE_JSON: "` |
| `REPORT_PREFIX` | `"SWING_REPORT_SAVED: "` |
| `SETTLE_PREFIX` | `"SWING_SETTLE_JSON: "` |
| `BACKTEST_PREFIX` | `"SWING_BACKTEST_JSON: "`(운영자 전용 `backtest`, §5.7·§6.6. alpha-pulse는 부르지 않고 읽지 않는다) |

stderr 전용 접두사: `SWING_INPUT_ERROR:`, `SWING_STATS:`, `SWING_REPLAY:`, `SWING_TIMEOUT`.

**action 어휘(단계별)**

| 대상 | 값 |
|---|---|
| ENTRY 결과 | `ENTER` \| `NO_TRADE` \| `REVIEW` |
| MANAGE 결과 | `HOLD` \| `TIGHTEN_STOP` \| `TAKE_PARTIAL` \| `EXIT` \| `REVIEW` |
| Trader | `PROPOSE` \| `NO_TRADE` |
| PM | `ENTER` \| `NO_TRADE` |
| Critic | `acceptable` \| `reduce_risk` \| `reject` |

**`decided_by` 단계**

`PRE_GATE | SETUP_ANALYST | TRADER | RISK_GATE | RISK_CRITIC | PM | VALIDATOR | QUANT_ONLY | MANAGE_RULES | REVIEWER | RUNNER`

**id 문법**

| 대상 | 정규식 |
|---|---|
| 셋업 | `^S[1-3]$` |
| 브래킷 | `^B[1-6]$` |
| 관리 옵션 | `^(HOLD\|TS[1-4]\|P50\|EXIT)$` |
| plan_id | `^sw1-[0-9a-f]{16}$` |
| position_id | `^[A-Za-z0-9_-]{1,64}$` |
| backtest_id | `^bt-[0-9a-f]{16}$`(`BACKTEST_ID_RE`, §6.1) |

**그 밖에 이 모듈이 소유하는 것**
- 노드 이름 `N_*`, 역할 키 `SWING_ROLE_KEYS`, `SWING_DEEP_ROLES`
- 상태 키 `SWING_STATE_KEYS`, `BRIEF_SECTIONS`
- env 이름(§7.3), rc 표와 rc 3 코드(§5.7), 시장 규칙 `market_of`(§5.7)
- 사유 코드 `ReasonCode`와 경고 코드 `WarningCode`(§5.5). 둘은 **별개의 Literal 네임스페이스**다. 같은 문자열이 양쪽에 있을 수 있다(예: `DISCLOSURES_UNVERIFIED`는 ENTRY에서는 사유, MANAGE에서는 경고).
- 사유 코드 매핑 `REASON_META: dict[ReasonCode, tuple[frozenset[Stage], bool]]` = 코드 → (`allowed_stages`, `degraded`). 한 코드가 여러 단계에서 나올 수 있으므로(예: `DATA_STALE`은 PRE_GATE와 MANAGE_RULES, `RG_*`는 RISK_GATE와 VALIDATOR) 단계는 집합이다. `degraded`는 코드마다 하나의 값이다. 방출 모델은 모든 사유 코드에 대해 `decided_by ∈ allowed_stages`를 검사한다. 경고 코드에는 단계와 코드별 degraded 값이 없다.
- 계획 수준 `degraded`의 유일한 정의 `plan_degraded(mode, action, reason_codes, warnings) -> bool`과 그 입력인 경고 묶음 `DEGRADING_WARNINGS`(§5.5). Early Exit, validator, runner가 모두 이 함수로 `degraded`를 정한다.
- 술어 `is_realtime(flags)`, `is_executable(flags, market, live_markets)`(§2.8)
- 백테스트 어휘(P4A, §6.6): `MODE_BACKTEST`(`RUN_MODES`에만 있고 `MODES`에는 없다), `BACKTEST_ID_PREFIX`·`BACKTEST_ID_RE`, 원장 기록 `RECORD_CELL`·`LEDGER_RECORD_TYPES`(store의 `RECORD_TYPES`에는 넣지 않는다), 셀 상태 `BACKTEST_CELL_STATUSES`(`ALREADY_IN_SWING`, `CONTAMINATED_PRE_CUTOFF`, `CELL_TIMEOUT`), `CELL_PLANS`·`BACKTEST_CELL_COUNTS`, 비-PIT 라벨 `PIT_*`와 `BACKTEST_PIT_LABELS`. 사유 코드(94개)와 경고 코드(29개)는 늘지 않는다.
- `CODE_VERSION: str`. 방출 JSON의 `code_version`이다. swing 코드를 바꾸는 승격마다 올린다.
- `canonical_json`. 해시(`plan_id`, `rules_hash`, `position_snapshot_sha`)는 모두 이 함수 하나로 만든다. alpha-pulse가 같은 값을 다시 계산해야 하므로 INTEGRATION.md §1c(A3)에 아래 정의를 그대로 옮긴다.

  ```python
  def canonical_json(o) -> str:
      return json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
  ```

**어휘 재정의 금지 규칙**(AST 테스트 `test_contract_vocab.py`)
- 범위: `tradingagents/swing/**`. `contract.py`(소유자)와 `output.py`의 가드 상수는 제외한다. `agents/prompts.py`의 프롬프트 템플릿과 모든 docstring도 제외한다.
- 규칙 1: 모듈 최상위의 문자열 상수가 contract의 접두사나 코드 값과 **정확히 같으면** 안 된다. 더 긴 프롬프트 문장 안에 `NO_TRADE` 같은 낱말이 들어가는 것은 허용한다.
- 규칙 2: contract 어휘에 대한 `Literal[...]`은 모두 contract의 튜플로 만든다(예: `Literal[CRITIC_VERDICTS]`). `picks.py`·`schemas.py`에 어휘 낱말을 직접 쓴 `Literal["acceptable", ...]`은 실패다.
- `swing_main.py`는 이 규칙의 범위 밖이다(contract를 import할 수 없는 시점에 돈다, §2.1). 대신 `tests/swing/test_swing_main_sync.py`가 그 파일의 `SWING_INPUT_ERROR:` 접두사, `IMPORT_FAILED` 코드, rc 3이 contract 상수와 같은지 확인한다. `swing_main.py`가 `TRADINGAGENTS_*`를 하나도 남기지 않으므로 동기화할 env 목록은 없다.

### 5.2 LLM pick 스키마 (`agents/picks.py`)

| 스키마 | 필드 | 비고 |
|---|---|---|
| `SwingSetupPick` (실행별) | `overall_grade: Literal["A","B","C","no_setup"]`<br>`preferred_bracket_id: Literal[ids] \| None = None`<br>`narrative: str` | `none` 대신 `no_setup`을 쓴다. `none`은 `_NULLISH_FLOAT`(`schemas.py:30`)에 들어 있어 placeholder 처리와 충돌한다 |
| `SwingCatalystPick` | `catalyst_bias: Literal["supportive","neutral","adverse","binary_risk"]`<br>`flow_bias: Literal["accumulation","neutral","distribution","unavailable"]`<br>`narrative: str` | |
| `SwingTraderPick` (실행별) | `decision: Literal["PROPOSE","NO_TRADE"]`<br>`bracket_id: Literal[ids]` (필수)<br>`no_trade_reason: PassReason \| None = None`<br>`rationale: str` | `bracket_id`는 PROPOSE·NO_TRADE 모두 필수다(P4B-1). 없거나 placeholder거나 메뉴 밖이면 SCHEMA_INVALID miss |
| `SwingCriticPick` | `verdict: Literal["acceptable","reduce_risk","reject"]`<br>`concern_codes: list[Literal[CRITIC_CONCERN_CODES]] = []`<br>`critique: str` | `concern_codes`는 관대하게 받는다. null이면 [], 모르는 코드는 "other"다. Critic이 쓰지 않게 된 코드(`liquidity`, `crowding`, `weak_regime`, `flow_against`, `extended_entry`, `incoherent_setup`)를 모델이 써도 "other"가 된다. verdict는 모두 권고이고 reject도 CIO에게 간다(P4B-1) |
| `SwingPMPick` | `decision: Literal["ENTER","NO_TRADE"]`<br>`risk_tier: Literal["standard","reduced"] = "standard"`<br>`reduced_for: list[Literal[REDUCED_FOR_CODES]] = []`<br>`no_trade_reason: PassReason \| None = None`<br>`decisive_evidence: str`<br>`objections: list[SwingObjection]` (`source: Literal[OBJECTION_SOURCES]`, `issue: str`, `response: str`)<br>`would_be_wrong_if: str`<br>`thesis: str` | bracket_id 없음. CIO의 결정문이다(P4B-1). ENTER는 reduced일 때만 `reduced_for`에 남은 위험을 적는다. NO_TRADE는 사유가 필수이고, tier와 `reduced_for`는 standard와 빈 목록으로 정규화한다. `source`는 역할 이름으로 써도 그 역할로 읽고(`Risk Critic` → critic), `reduced_for`는 대소문자·공백·하이픈만 정규화한다. 반드시 답할 반론과 권고는 PM 노드가 검사한다(§4.4.8) |
| `SwingReviewPick` (실행별) | `option_id: Literal[options]`<br>`reason_code: ManageReason`<br>`rationale: str` | partial_pct 없음(50 고정) |

- `PassReason`은 Trader 프롬프트의 8개 값이다. `ManageReason`은 Reviewer 프롬프트의 9개 값이다.
- **before-validator**: id류는 strip·upper하고, placeholder면 None으로 바꾼다. 그래서 `" b2 "`는 `"B2"`가 되고, `"PB1.B2"`는 literal_error다(probe로 확인). enum 필드 여섯 개(`overall_grade`, `decision`, `verdict`, `risk_tier`, `catalyst_bias`, `flow_bias`)는 P4B-3부터 앞뒤 공백, 공백·하이픈의 `_` 치환, 대소문자를 접어 그 필드 자신의 `Literal` 값과 같을 때만 받는다(`Reduce_Risk`, `no-trade`)(`picks.fold_token`). 번역, 유사어, 부분 일치는 literal_error 그대로다. `no_trade_reason`과 `concern_codes`는 이전처럼 lenient라서 모르는 값은 `other`가 되고(CIO NO_TRADE의 `weak-setup`은 `PM_OTHER`), `reduced_for`는 기존 `enum_token`을 쓴다. 브래킷 id의 `b1`→`B1`은 접기가 아니라 id 정규화(strip·upper)가 한다(§12.9).
- **필수 필드는 판단 필드와 문장 필드 하나뿐이다.** Trader의 `bracket_id`와 PM 결정문의 항목만 예외다(P4B-1).
- 모든 스키마는 docstring에 NO_TRADE 기본값과 id 규칙을 적는다.
- PM 결정문만 필드 8개, 깊이 2(objections 목록)이고 나머지는 깊이 1, 필드 4개 이하로, 검증된 상한인 PortfolioDecision(약 13필드, 깊이 3)보다 훨씬 작다.
- 실행별 스키마에서 모델이 메뉴에 없는 id를 내면 Literal 검증에 실패한다. 그러면 miss로 분류되어 REVIEW가 된다. Validator도 메뉴 소속을 다시 확인한다(다층 방어).

### 5.3 방출 모델 `SwingEntryPlan` (`swing/schemas.py`)

모든 방출 모델의 공통 설정:
- `ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)`
- 가격 필드(`Price`)는 KR이면 `int`, US면 소수 둘째 자리 이하 `float`이다. 모델 validator가 시장에 맞는 타입인지 검사한다. 호가 정렬은 불변식 3이 이름으로 꼽은 필드에만 검사한다.
- 금액 필드(`RiskAmount`, `Sizing.risk_per_share`)는 KR이면 `int ≥ 1`, US면 소수 둘째 자리 이하 `float > 0`이다. 가격이 아니라 거리와 비용의 합이므로 호가 검사를 하지 않는다. 예: 2,419원은 2,000–5,000 구간 틱 5의 배수가 아니지만(2,419 mod 5 = 4) 올바른 값이다.
- Enum 클래스를 쓰지 않고 Literal 문자열만 쓴다. 그래서 3.11에서 `PortfolioRating.SELL`처럼 찍히는 함정이 없다.

| 필드 | 타입 | 설명 |
|---|---|---|
| `schema_version` | `Literal[1]` | |
| `pipeline` | `Literal["swing"]` | |
| `mode` | `Literal["entry"]` | |
| `plan_id` | str | `"sw1-" + sha256(canonical_json(payload − {plan_id, run_id, generated_at, code_version}))[:16]` |
| `run_id` | str | 로그 상관용(uuid4 hex 32자). **소비자가 키로 쓰면 안 된다** |
| `code_version` | str | `contract.CODE_VERSION`. 정보용이고 `plan_id` 해시에서 뺀다 |
| `ticker` | str | 요청을 그대로 되돌려 준 값(거래소 접미 유지) |
| `market` | `Literal["KR","US"]` | 시장 규칙(§5.7)의 결과 |
| `currency` | `Literal["KRW","USD"]` | |
| `trade_date` | date | 요청 DATE를 ISO(YYYY-MM-DD)로 정규화한 값. argv가 YYYYMMDD여도 JSON은 ISO다 |
| `signal_date` | date | 사용한 신호 세션. US는 보통 trade_date − 1. 봉이 없으면 평일 규칙(§3.2) |
| `generated_at` | datetime(tz 포함) | runner 시계(§2.8) 기준 |
| `stale_after` | datetime(tz 포함) | 거래소 현지 기준 signal_date + 4일 23:59:59 |
| `action` | `Literal["ENTER","NO_TRADE","REVIEW"]` | |
| `decided_by` | Stage | 모든 사유 코드의 `allowed_stages` 안에 있어야 한다(§5.1) |
| `degraded` | bool | `contract.plan_degraded`(§5.5)가 정한 값. 불변식 9 |
| `reason_codes` | `list[ReasonCode]` | NO_TRADE·REVIEW이면 비어 있으면 안 됨 |
| `warnings` | `list[WarningCode]` | |
| `setup` | `Literal["BREAKOUT","PULLBACK"] \| None` | ENTER, 또는 `shadow`가 있는 NO_TRADE에서 채운다(정보용) |
| `setup_score` | `int(0..100) \| None` | alpha-pulse 순위용. 채우는 조건은 `setup`과 같다 |
| `bracket_id` | `str \| None` | 채우는 조건은 `setup`과 같다 |
| `rr_net` | `float \| None` | 채우는 조건은 `setup`과 같다 |
| `entry` | `EntrySpec \| None` | ENTER일 때만 |
| `stop` | `StopSpec \| None` | ENTER일 때만 |
| `target` | `TargetSpec \| None` | ENTER일 때만 |
| `exit_rules` | `ExitRules \| None` | ENTER일 때만 |
| `sizing` | `Sizing \| None` | ENTER일 때만 |
| `market_ref` | `MarketRef \| None` | 가능하면 항상(감사용) |
| `long_term_holding` | bool | |
| `rules_version`, `rules_hash` | str | |
| `sources` | `dict[SourceKey, SourceStatus]` | 소스 건강. 키는 고정 8개(`bars`, `index_bars`, `kr_quote`, `kr_flow`, `kr_notices`, `dart`, `news`, `earnings`), 값은 `OK`·`UNAVAILABLE`·`PARTIAL`·`OUT_OF_SCOPE`·`NOT_PIT`·`DISABLED`·`NOT_USED`(§3.1) |
| `shadow` | `ShadowBracket \| None` | **실행 불가 사본**. 실행 게이트 사유(QUANT_ONLY, ENTRY_DISABLED, MARKET_SHADOW_ONLY, HISTORICAL, DEV_MODE, TOO_LATE) 중 하나 이상이 있을 때만(§5.6 7단계) |

**하위 모델**

| 모델 | 필드 |
|---|---|
| `EntrySpec` | `kind: Literal["BUY_STOP_LIMIT","LIMIT"]`<br>`trigger_price: Price \| None` (stop-limit만)<br>`limit_price: Price` (최악 체결가, 사이징 기준)<br>`cancel_if_open_above: Price \| None` (= limit, stop-limit만)<br>`cancel_if_open_at_or_below: Price` (= stop)<br>`valid_sessions: Literal[1]`<br>`arm_rule: Literal["AFTER_OFFICIAL_OPEN"]` |
| `StopSpec` | `price: Price`<br>`basis: Literal["ATR_1_0","ATR_1_5","STRUCTURE"]`<br>`atr_multiple: float`<br>`execution: Literal["MARKET_ON_TOUCH_REGULAR"]` |
| `TargetSpec` | `price: Price`<br>`basis: Literal["RESISTANCE","HORIZON_CAP"]` |
| `ExitRules` | `time_stop_sessions: int(2..10)` (체결 세션 = 1)<br>`time_exit_execution: Literal["CLOSING_AUCTION","NEXT_OPEN"]`: `capabilities.exit_at_close`가 참이면 CLOSING_AUCTION, 거짓이면 NEXT_OPEN. book이 없으면(`--dev`, historical) CLOSING_AUCTION<br>`exit_before: date \| None`<br>`exit_before_reason: Literal["EARNINGS","EARNINGS_WINDOW_EST"] \| None`<br>`invalidation_close_below: Price \| None`<br>`min_hold_sessions: Literal[2]` |
| `Sizing` | `tier: Literal["standard","reduced"]`<br>`risk_bps_of_sleeve: int(1..100)`<br>`max_position_bps_of_sleeve: int(1..2500)`<br>`max_adv_participation_bps: int(1..200)`<br>`risk_per_share: RiskAmount`<br>`cost_bps_roundtrip: int(5..100)` |
| `MarketRef` | `last_close: Price`, `atr14: float`, `adv20_shares: int`(= `floor(adv20_shares 지표)`, §3.3), `adv20_value: float`, `tick_size: float`<br>`day1_upper: Price \| None`, `day1_lower: Price \| None`, `after_market_price: Price \| None`<br>`price_basis: Literal["NOMINAL"]` |
| `ShadowBracket` | `pm_decision: Literal["ENTER"] \| None`(LLM 경로에서 PM이 ENTER를 낸 경우만. quant-only는 None), `bracket_id`, `setup`, `entry`, `stop`, `target`, `exit_rules`, `sizing`, `rr_net` |

**모델 불변식**(`model_validator(mode="after")`)
1. `action == ENTER`이면 `entry`, `stop`, `target`, `exit_rules`, `sizing`, `bracket_id`가 모두 있다. 아니면 다섯 실행 하위 모델(`entry`, `stop`, `target`, `exit_rules`, `sizing`)이 모두 None이고 `reason_codes`가 비어 있지 않다. 실행 가능한 하위 모델은 ENTER에만 있다. 최상위 `setup`·`setup_score`·`bracket_id`·`rr_net`은 정보용이라 shadow가 붙은 NO_TRADE에서도 채운다.
2. 가격 순서: BUY_STOP_LIMIT은 `stop < trigger ≤ limit < target`, LIMIT은 `stop < limit < target`.
3. 호가 정렬 필드는 다음이 전부다: `entry.trigger_price`, `entry.limit_price`, `entry.cancel_if_open_above`, `entry.cancel_if_open_at_or_below`, `stop.price`, `target.price`, `exit_rules.invalidation_close_below`, `market_ref.last_close`, `market_ref.day1_upper`, `market_ref.day1_lower`. `shadow` 안의 같은 필드에도 적용한다. `risk_per_share`(금액)와 `market_ref.after_market_price`(참고값)는 검사하지 않는다.
4. KR은 `trigger`, `limit`, `target` ≤ `day1_upper`이고 `stop` ≥ `day1_lower`다.
5. `risk_per_share == limit − stop + c_ceil(limit, cost_bps_roundtrip, currency)`. **정확히 같아야 한다.** `c_ceil`은 §3.9의 식 하나이고, 비교는 각 값을 `Decimal(str(x))`로 바꿔서 한다(USD float 오차를 피한다).
6. `cancel_if_open_at_or_below == stop`이고, stop-limit이면 `cancel_if_open_above == limit`이다.
7. `plan_id`가 payload 해시와 일치한다.
8. `shadow`가 있으면 `action == NO_TRADE`이고, 최상위 `bracket_id`·`setup`·`rr_net`이 `shadow`의 값과 같다. `shadow`는 위 2–6을 그대로 만족한다(같은 검사를 거친 브래킷이다).
9. `degraded == plan_degraded("entry", action, reason_codes, warnings)`(§5.5). 결과를 만드는 쪽이 모두 같은 함수를 쓰므로 정상이면 늘 맞는다. 어긋나면 코드 버그이고 모델 검증 실패다.

**예시(ENTER, 실제로는 한 줄). 설명용이다.** `plan_id`, `rules_hash`는 자리표시 값이라 불변식 7을 만족하지 않는다. golden fixture는 이 블록을 복사하지 않고 코드가 생성해 `tests/swing_contract/fixtures`에 동결한다(§5.10).

```json
{"schema_version":1,"pipeline":"swing","mode":"entry","plan_id":"sw1-4c1d0a9be27f3315",
 "run_id":"7f0c2a9e4b1d4c3a8e5f6a7b8c9d0e1f","code_version":"swing-0.1.0",
 "ticker":"005930.KS","market":"KR","currency":"KRW","trade_date":"2026-09-17","signal_date":"2026-09-17",
 "generated_at":"2026-09-17T23:04:11+09:00","stale_after":"2026-09-21T23:59:59+09:00",
 "action":"ENTER","decided_by":"PM","degraded":false,"reason_codes":[],"warnings":[],
 "setup":"BREAKOUT","setup_score":70,"bracket_id":"B1","rr_net":2.43,
 "entry":{"kind":"BUY_STOP_LIMIT","trigger_price":72400,"limit_price":73000,"cancel_if_open_above":73000,
          "cancel_if_open_at_or_below":70800,"valid_sessions":1,"arm_rule":"AFTER_OFFICIAL_OPEN"},
 "stop":{"price":70800,"basis":"ATR_1_0","atr_multiple":1.02,"execution":"MARKET_ON_TOUCH_REGULAR"},
 "target":{"price":79100,"basis":"RESISTANCE"},
 "exit_rules":{"time_stop_sessions":5,"time_exit_execution":"CLOSING_AUCTION","exit_before":null,
               "exit_before_reason":null,"invalidation_close_below":71700,"min_hold_sessions":2},
 "sizing":{"tier":"standard","risk_bps_of_sleeve":50,"max_position_bps_of_sleeve":2000,
           "max_adv_participation_bps":100,"risk_per_share":2419,"cost_bps_roundtrip":30},
 "market_ref":{"last_close":71200,"atr14":2150.0,"adv20_shares":580000,"adv20_value":41200000000.0,
               "tick_size":100.0,"day1_upper":92500,"day1_lower":49900,"after_market_price":71400,"price_basis":"NOMINAL"},
 "long_term_holding":false,"rules_version":"swing-rules/1","rules_hash":"a1b2c3d4e5f6",
 "sources":{"bars":"OK","index_bars":"OK","kr_quote":"OK","kr_flow":"OK","kr_notices":"OK","dart":"OK","news":"OK","earnings":"OK"},
 "shadow":null}
```

- 숫자는 §3.9 예시와 같다: c_ceil 219, `risk_per_share` 2,419, rr_net 2.43, 무효화 `floor_tick(72,300 − 0.25 × 2,150)` = `floor_tick(71,762.5)` = 71,700, 가격제한(기준가 71,200) 49,900–92,500. `setup_score` 70의 계산은 §3.4, `exit_before = null`의 근거는 §3.6 예시다.
- `warnings = []`인 이유: `after_market_price` 71,400은 limit 73,000 아래이고 stop 70,800 위다. trigger 72,400과 limit 73,000은 `71,200 × 1.08 = 76,896`보다 낮다(§3.5). 이 밤에는 Naver trend D행이 있었다고 가정한다(§3.2).

### 5.4 방출 모델 `SwingManagePlan`

| 필드 | 타입 | 설명 |
|---|---|---|
| 공통 | `schema_version`, `pipeline`, `mode: Literal["manage"]`, `plan_id`, `run_id`, `code_version`, `ticker`, `market`, `currency`, `trade_date`, `signal_date`, `generated_at`, `degraded`, `reason_codes`, `warnings`, `rules_version`, `rules_hash`, `sources` | 의미는 §5.3과 같다. `plan_id` 해시에서 빼는 필드도 같다(`plan_id`, `run_id`, `generated_at`, `code_version`) |
| `stale_after` | datetime(tz 포함) | **MANAGE는 다음 세션의 공식 개장 시각**이다: signal_date 다음 평일 KR 09:00 KST, US 09:30 ET(평일 투영, 달력 권위는 A13). A3가 이 시각 뒤에 받은 계획을 버린다 |
| `position_id`, `entry_plan_id` | str | 요청을 그대로 되돌려 준 값 |
| `position_snapshot_sha` | str | `sha256(canonical_json(position))`의 16진 64자. `position`은 `TRADINGAGENTS_SWING_BOOK`을 `json.loads`한 결과의 `positions` 항목 dict **그대로**다(pydantic 변환 전. 변환하면 118800이 118800.0이 되고 날짜가 정규화되어 해시가 달라진다). compare-and-set용 |
| `action` | `Literal["HOLD","TIGHTEN_STOP","TAKE_PARTIAL","EXIT","REVIEW"]` | |
| `decided_by` | `Literal["MANAGE_RULES","REVIEWER","VALIDATOR","RUNNER"]` | |
| `forced_by` | `Literal["STOP_BREACHED","INVALIDATION_CLOSE","ALERT_OR_HALT","LANDMINE","CORP_ACTION","TIME_STOP"] \| None` | 강제 코드 전체를 담는 합집합 |
| `execution` | `Literal["NEXT_OPEN"] \| None` | TAKE_PARTIAL·EXIT일 때만. 다음 시가 외의 청산을 만드는 규칙이 없으므로 NEXT_CLOSE는 두지 않는다 |
| `sell_pct_of_remaining` | `Literal[50, 100] \| None` | PARTIAL은 50, EXIT은 100 |
| `previous_stop_price` | Price | compare-and-set용 |
| `new_stop_price` | `Price \| None` | TIGHTEN_STOP일 때만. previous보다 1틱 이상 높아야 함 |
| `exit_before` | `date \| None` | 앞당기기만 가능한 현재 값(변경이 없어도 함께 보냄) |
| `shadow_action` | `str \| None` | 실행하지 않는 행동의 기록: Reviewer 재량 행동이 비활성일 때 원래 고른 행동, 또는 `--dev`에서 계산된 행동(강제 행동 포함) |

**불변식**
- REVIEW이면 `execution`, `sell_pct`, `new_stop`이 모두 None이다.
- **강제 코드가 있으면 action은 EXIT이어야 한다.** 예외는 `--dev` 하나다: 그때는 `REVIEW(DEV_MODE)`이고 `shadow_action == "EXIT"`다(실행 불가 디버그 실행). 이 계획을 만들지 못하면 HOLD로 떨어지지 않고 rc 1이다. alpha-pulse 알림과 기계적 손절이 남아 있다.
- `--dev`이면 action은 언제나 `REVIEW`, `reason_codes`는 `[DEV_MODE]`(decided_by VALIDATOR), `shadow_action`은 계산된 행동이다. 강제 코드는 `forced_by`에만 남는다(강제 코드의 `allowed_stages`는 MANAGE_RULES뿐이므로 VALIDATOR 결과의 사유에 넣지 않는다).
- `degraded == plan_degraded("manage", action, reason_codes, warnings)`(§5.5). 그래서 KR 소스 경고가 있는 HOLD는 degraded다. `--dev`의 `REVIEW(DEV_MODE)`는 HOLD가 아니고 DEV_MODE가 ✘이므로 degraded false다.

### 5.5 사유·경고 코드 (닫힌 집합, `contract.py`)

**사유 코드(`ReasonCode`)**: 코드 → (`allowed_stages`, `degraded`). 방출 모델은 모든 사유 코드에 대해 `decided_by ∈ allowed_stages`를 검사한다(§5.1).

| 코드 | allowed_stages | degraded | 결과·비고 |
|---|---|---|---|
| §3.10의 Pre-Gate 코드(아래 공유 코드 제외) | {PRE_GATE} | §3.10 표대로 | NO_TRADE |
| `DATA_UNAVAILABLE`, `DATA_STALE`, `BAR_NAN`, `PRICE_UNVERIFIED`, `QUANT_ERROR` | {PRE_GATE, MANAGE_RULES} | ✔ | ENTRY는 NO_TRADE, MANAGE는 REVIEW |
| `SETUP_NONE` | {SETUP_ANALYST} | ✘ | NO_TRADE. 어휘로 남고 LLM 경로에서는 나오지 않는다(P4B-1) |
| `SETUP_ANALYST_MISS` | {SETUP_ANALYST} | ✔ | REVIEW |
| `TRADER_WEAK_SETUP`, `TRADER_SKEPTIC_STRONGER`, `TRADER_CATALYST_RISK`, `TRADER_EXTENDED_OR_CROWDED`, `TRADER_FLOW_AGAINST`, `TRADER_REGIME`, `TRADER_DATA_DOUBT`, `TRADER_OTHER` | {TRADER} | ✘ | NO_TRADE. 어휘로 남고 LLM 경로에서는 나오지 않는다(P4B-1: Trader의 NO_TRADE는 권고) |
| `TRADER_INCOMPLETE` | {TRADER} | ✔ | NO_TRADE. 어휘로 남고 LLM 경로에서는 나오지 않는다(P4B-1: `bracket_id`가 필수라 지명 없는 pick은 TRADER_MISS) |
| `TRADER_MISS` | {TRADER} | ✔ | REVIEW |
| `RG_*`(§3.11) | {RISK_GATE, VALIDATOR} | ✔(버그 신호) | NO_TRADE. VALIDATOR에서는 `VALIDATION_FAILED`와 함께 나온다 |
| `CRITIC_REJECT` | {RISK_CRITIC} | ✘ | NO_TRADE. 어휘로 남고 LLM 경로에서는 나오지 않는다(P4B-1: Critic의 reject는 권고이고, CIO가 ENTER하면 `TIER_REDUCED_CRITIC`이다) |
| `CRITIC_MISS` | {RISK_CRITIC} | ✔ | REVIEW |
| `PM_<PASS_REASON>`(8종) | {PM} | ✘ | NO_TRADE. 사유가 null이면 PM_OTHER |
| `PM_MISS` | {PM} | ✔ | REVIEW |
| `VALIDATION_FAILED` | {VALIDATOR} | ✔ | ENTRY는 NO_TRADE, MANAGE는 REVIEW |
| `QUANT_ONLY` | {QUANT_ONLY} | ✘ | NO_TRADE + shadow |
| `ENTRY_DISABLED`, `MARKET_SHADOW_ONLY`, `HISTORICAL`, `TOO_LATE` | {VALIDATOR, QUANT_ONLY} | ✘ | NO_TRADE + shadow(실행 게이트, §5.6 7단계) |
| `DEV_MODE` | {VALIDATOR, QUANT_ONLY} | ✘ | ENTRY는 NO_TRADE + shadow, MANAGE는 REVIEW + `shadow_action` |
| `LLM_BUDGET_EXCEEDED` | {RUNNER} | ✔ | REVIEW(두 모드). Early Exit와 validator가 `swing_llm_log`로 판정하고 `<ROLE>_MISS`보다 우선한다 |
| `PIPELINE_NOT_READY` | {RUNNER} | ✔ | REVIEW. P0–P1의 standard entry(`--quant-only`가 아닌 entry. LLM entry workflow는 P2에서 생긴다), P0–P2의 manage 골격(§10) |
| `ALREADY_DECIDED` | {RUNNER} | ✘ | entry는 NO_TRADE, manage는 REVIEW. 저장된 trade_date와 다른 요청의 replay(§2.8). 키를 점유하지 않는다 |
| `NO_CHANGE` | {MANAGE_RULES} | ✘ | HOLD |
| 강제 코드 6종(§3.14) | {MANAGE_RULES} | ✘ | EXIT |
| `SESSIONS_MISMATCH` | {MANAGE_RULES} | ✔ | REVIEW |
| `REVIEW_<MANAGE_REASON>`(9종) | {REVIEWER} | ✘ | P4 |
| `REVIEWER_MISS` | {REVIEWER} | ✔ | REVIEW |
| `DISCRETIONARY_DISABLED` | {REVIEWER} | ✘ | HOLD + `shadow_action` |

MANAGE의 모든 REVIEW 경로는 위 코드 가운데 하나를 갖는다: 데이터(`DATA_UNAVAILABLE`, `DATA_STALE`, `BAR_NAN`, `PRICE_UNVERIFIED`, `QUANT_ERROR`, `SESSIONS_MISMATCH`), 검증(`VALIDATION_FAILED`), LLM(`REVIEWER_MISS`, `LLM_BUDGET_EXCEEDED`), 실행(`DEV_MODE`, `PIPELINE_NOT_READY`, `ALREADY_DECIDED`).

**경고 코드(`WarningCode`, 별도 네임스페이스. 단계와 코드별 degraded 값이 없다)**: 코드마다 발생 규칙이 하나 있다. 계획 수준 degraded에 들어가는 경고는 아래 `DEGRADING_WARNINGS` 두 묶음뿐이다.

| 분류 | 경고 | 발생 규칙 |
|---|---|---|
| 데이터 | `EARNINGS_DATE_UNKNOWN` | §3.6 추정 불가(이력·최근 보고 없음, 공시 없이 지난 창), US 실적일 소스 실패 |
| | `SIGNAL_DAY_FLOW_MISSING` | §3.2 Naver trend D행 없음 |
| | `FLOW_DATA_MISSING` | 수급 소스(`get_kr_investor_flow`) 실패 |
| | `HISTORY_ADJUSTED` | §3.2 `adj` 프레임에 D 이전 기업행사로 수정된 행이 있음(대체 경로: 20세션보다 오래된 off-tick 봉) |
| | `KR_STATUS_NOT_PIT` | historical KR 실행(basic의 시점 필드를 쓰지 않음, §3.1) |
| 시장 미시구조 | `AFTERMARKET_ABOVE_LIMIT`, `AFTERMARKET_BELOW_STOP`, `STATIC_VI_NEAR` | §3.5 KR 미시구조 경고 표 |
| | `WARN_DESIGNATION` | §3.5 WARN 분류 공지 |
| 실행 능력 | `CAPABILITY_NOT_DECLARED` | executable이 아닌 실행에서 SUB_LEDGER_REQUIRED·EXECUTION_UNSUPPORTED 조건(§3.10) |
| 증거 노드 | `CATALYST_ANALYST_MISS` | Catalyst 구조화 miss |
| | `SENTIMENT_ANALYST_MISS` | §4.4.3 헤더 정규식 불일치(historical 스텁 제외) |
| | `DEBATE_INCOMPLETE` | `swing_debate.advocate` 또는 `swing_debate.skeptic`이 빈 문자열(`invoke_plain` 실패) |
| 티어 강제 | `TIER_REDUCED_REGIME`, `TIER_REDUCED_LONG_TERM`, `TIER_REDUCED_CRITIC`, `TIER_REDUCED_SETUP_C`, `TIER_REDUCED_CATALYST`, `TIER_REDUCED_EVIDENCE_MISS`, `TIER_REDUCED_EARNINGS_UNKNOWN`, `TIER_REDUCED_WARN_DESIGNATION`, `TIER_REDUCED_PM` | §3.12 강제 사유마다 하나 |
| MANAGE | `EVENT_UNAVOIDABLE` | §3.14 r = t+1 |
| | `DISCLOSURES_UNVERIFIED`, `KR_STATUS_UNVERIFIED`, `NOTICES_UNVERIFIED` | MANAGE에서 해당 소스 상태가 OK가 아님(HOLD는 degraded, §3.14) |
| 달력 | `CALENDAR_TABLE_EXPIRING`, `CALENDAR_TABLE_EXPIRED` | §3.2 |
| historical | `SENTIMENT_NOT_PIT` | historical sentiment 스텁(§4.4.3) |

**계획 수준 `degraded`**(`contract.plan_degraded(mode, action, reason_codes, warnings) -> bool`, 유일한 정의): 방출 JSON의 `degraded`는 아래 조건 중 하나라도 맞으면 true, 아니면 false다. Early Exit, 두 validator, runner(replay가 새로 만든 `ALREADY_DECIDED`, P0 골격)가 모두 이 함수로만 정하고, 방출 모델이 같은 값인지 다시 검사한다(§5.3 불변식 9, §5.4).

| # | 조건 | 해당 결과 |
|---|---|---|
| 1 | `any(REASON_META[c].degraded for c in reason_codes)` | 위 사유 표에서 degraded ✔인 코드(데이터, miss, 검증 실패, RG, `PIPELINE_NOT_READY` 등) |
| 2 | `mode == "entry"`이고 `warnings`에 `DEGRADING_WARNINGS["entry"]` = {`CATALYST_ANALYST_MISS`, `SENTIMENT_ANALYST_MISS`, `DEBATE_INCOMPLETE`} 중 하나가 있음 | 증거 노드 miss. 근거 노드는 실행을 멈추지 않으므로 사유 코드가 아니라 경고로만 남는다 |
| 3 | `mode == "manage"`, `action == HOLD`이고 `warnings`에 `DEGRADING_WARNINGS["manage"]` = {`KR_STATUS_UNVERIFIED`, `NOTICES_UNVERIFIED`, `DISCLOSURES_UNVERIFIED`} 중 하나가 있음 | 강제 규칙 ALERT_OR_HALT·LANDMINE·CORP_ACTION을 다 보지 못한 HOLD(§3.14) |

- ENTER와 shadow NO_TRADE는 2번으로만 degraded가 된다. ENTER에는 사유 코드가 없고, shadow의 사유는 실행 게이트 코드(§5.6 7단계)뿐이며 모두 ✘이기 때문이다. 그래서 shadow의 degraded는 실행 게이트가 바꾸기 전 ENTER 후보의 degraded와 언제나 같고, 점유 규칙도 ENTER와 같다(§6.2).
- 그 밖의 경고(`EARNINGS_DATE_UNKNOWN`, `SENTIMENT_NOT_PIT`, `CAPABILITY_NOT_DECLARED`, `TIER_REDUCED_*` 등)는 degraded를 만들지 않는다.
- 점유(§6.2), 정산 대상(§6.3), alpha-pulse의 잠금(A11)과 알림(A14)은 모두 이 값 하나를 읽는다.

**테스트**: 게이트·validator·노드가 낼 수 있는 모든 코드는 해당 네임스페이스의 원소다. 모든 `ReasonCode`는 (`allowed_stages`, `degraded`)와 `REASON_TEXT` ko/en을 가지고, 모든 `WarningCode`는 위 발생 규칙의 테스트와 `REASON_TEXT` ko/en을 가진다. 방출 모델의 `decided_by ∈ allowed_stages` 검사도 고정한다. `plan_degraded`는 세 조건과 "그 밖의 경고는 영향 없음"을 표 단위로 고정한다.

### 5.6 Validator 단계

**`materialize_entry_plan`**: 절대 raise하지 않는다. 내부 예외는 `VALIDATION_FAILED`(degraded)로 바뀐다.

0. **quant-only 분기**: `flags.quant_only`면 PM 관련 1–3단계를 건너뛴다. `bracket = menu[swing_quant_pick.bracket_id]`, 티어는 `swing_quant_pick.tier`로 두고 4–8단계(재검증, 티어 경고, 사이징과 `model_validate`, 실행 게이트, 렌더)를 돈다. 단 5단계는 quant가 아는 강제 사유 4개의 `TIER_REDUCED_*` 경고만 내고, **증거 노드 miss 검사(`CATALYST_ANALYST_MISS`, `SENTIMENT_ANALYST_MISS`, `DEBATE_INCOMPLETE`)는 하지 않는다.** quant-only workflow에는 그 노드들이 없기 때문이다. 그래서 정상 quant-only shadow는 `degraded = false`다. 검사를 통과하면 결과는 언제나 NO_TRADE + `shadow`(`pm_decision = None`), `decided_by = QUANT_ONLY`이고, `reason_codes`는 7단계 규칙으로 모은 사유 전체다(첫 항목은 늘 `QUANT_ONLY`). `swing_eval = {eval_source: SHADOW, bracket_id: "B1"}`. 4·6단계 검사가 실패하거나 `swing_quant_pick`이 None이면 NO_TRADE(VALIDATION_FAILED, degraded), `decided_by = VALIDATOR`다(메뉴가 비면 Pre-Gate가 NO_VALID_BRACKET으로 이미 막으므로 정상 경로에서는 일어나지 않는다).
1. (LLM 경로) `swing_llm_log`에 `miss_code == LLM_BUDGET_EXCEEDED`인 항목이 있고 그 때문에 PM obj가 없으면 REVIEW(LLM_BUDGET_EXCEEDED, `decided_by=RUNNER`). PM_MISS보다 우선한다.
2. `swing_pm_obj`가 None이면 REVIEW(PM_MISS).
3. PM이 NO_TRADE면 NO_TRADE(`PM_<reason>`, 사유가 없으면 PM_OTHER). 5단계와 같은 판정으로 증거 노드 miss 경고를 싣는다. 비-degraded면 Trader가 고른 브래킷을 counterfactual로 `swing_eval = {eval_source: COUNTERFACTUAL, bracket_id}`에 남긴다(store에만, stdout에는 넣지 않음). 증거 노드 miss로 degraded면(§5.5 2번) 점유하지 않으므로 `swing_eval = None`이다(§6.2 불변식).
4. ENTER면 `bracket = menu[trader.bracket_id]`로 가져오고 `check_bracket`을 다시 돌린다. 실패하면 NO_TRADE(VALIDATION_FAILED + RG 코드, degraded).
5. 티어를 정한다: PM이 reduced를 골랐거나 강제 사유(§3.12)가 있으면 reduced. 사유마다 `TIER_REDUCED_*` 경고를 남긴다. 강제 사유는 `swing_pregate`(레짐, 장기 보유, 실적일 미상, WARN 지정), `swing_setup_obj`(grade C 또는 no_setup), `swing_catalyst_obj`, `swing_critic_obj`, `swing_llm_log`와 `sentiment_report`·`swing_debate`(증거 노드 miss)에서 읽는다. 증거 노드 miss는 `TIER_REDUCED_EVIDENCE_MISS`와 함께 miss 경고 자체(`CATALYST_ANALYST_MISS`, `SENTIMENT_ANALYST_MISS`, `DEBATE_INCOMPLETE`)도 남긴다. 이 경고가 계획의 `degraded`를 정한다(§5.5 2번).
6. 사이징 파라미터를 계산하고 ENTER 후보로 `SwingEntryPlan.model_validate`를 돈다. 실패하면 NO_TRADE(VALIDATION_FAILED, degraded). 그래서 shadow도 언제나 이 검사를 통과한 브래킷이다.
7. **실행 게이트**: 아래 사유를 이 고정 순서로 **모두** 모은다. 하나라도 있으면 NO_TRADE(모은 사유 전체) + `shadow`(실행 불가 사본)다.

   | 순서 | 사유 | 조건 |
   |---|---|---|
   | 1 | `QUANT_ONLY` | `flags.quant_only` |
   | 2 | `ENTRY_DISABLED` | `live_level ∉ {entry, full}` |
   | 3 | `MARKET_SHADOW_ONLY` | `market ∉ RULES.live_markets`(P3까지 US 전부) |
   | 4 | `HISTORICAL` | `flags.historical` |
   | 5 | `DEV_MODE` | `flags.dev` |
   | 6 | `TOO_LATE` | realtime이고 (첫 세션 예상 개장 − `arm_margin_min`(15분)) < `as_of`. 첫 세션 = signal_date 다음 평일, 개장 = KR 09:00 KST, US 09:30 ET. historical이면 검사하지 않는다 |

   - 1–5가 하나도 없음 ⟺ executable(§2.8)이다. 그러니 실행 가능한 ENTER는 executable이고 TOO_LATE가 아닐 때만 나온다.
   - `decided_by`는 LLM 경로면 VALIDATOR, quant-only면 QUANT_ONLY다. `shadow.pm_decision`은 LLM 경로면 "ENTER", quant-only면 None이다.
   - 최상위 `setup`·`setup_score`·`bracket_id`·`rr_net`은 shadow와 같은 값으로 채운다(정보용, 불변식 1·8). `swing_eval = {eval_source: SHADOW, bracket_id}`.
   - `degraded`는 ENTER 후보에 §5.5 규칙을 적용한 값 그대로다. 실행 게이트 사유는 모두 ✘이므로 증거 노드 miss가 있었을 때만 true다. degraded든 아니든 shadow는 ENTER처럼 키를 점유한다(§6.2). 그래서 같은 키로 다시 실행하면 LLM을 다시 부르지 않고 같은 `plan_id`를 replay하고, 정산 대상(SHADOW)은 (key, variant)마다 하나다(§6.3).
   - TOO_LATE는 벽시계가 아니라 `as_of`로 판정한다. realtime의 `as_of`는 실행 시작 시각이므로, 실행 중(≤ `run_timeout_s`)의 지연은 A3(첫 세션 개장 뒤 수신분 폐기)가 막는다.
   - 사유가 없으면 ENTER이고 `swing_eval = {eval_source: ENTER, bracket_id}`.
8. 결정 markdown을 렌더한다. 고정 영어 제목 `**Swing Decision**`, `**Bracket**`, `**Sizing**`, `**Reason Codes**`, `**Warnings**`, `**Thesis**`를 쓰고, `Rating:` 라벨은 절대 쓰지 않는다. 그래서 `parse_rating`이 swing 리포트를 5단계 등급으로 읽을 수 없다.

**`materialize_manage_plan`**
- 검증에 실패하면 REVIEW(§3.14 검증 코드, §5.5).
- 강제 코드가 있으면 EXIT@NEXT_OPEN.
- P3에서 그 외에는 HOLD(NO_CHANGE)이고, `exit_before`를 갱신한다. KR 소스 경고가 있으면 그 HOLD는 degraded다(§3.14, §5.5 3번).
- P4 Reviewer 경로(`RULES.manage_reviewer_enabled`):
  - miss면 REVIEW(REVIEWER_MISS). 상한 초과면 REVIEW(LLM_BUDGET_EXCEEDED, RUNNER).
  - 옵션 id를 행동으로 매핑한다.
  - TS 가격을 §3.14 조건으로 다시 검증한다. 실패하면 REVIEW(VALIDATION_FAILED).
  - live_level ≠ full이면 재량 행동을 HOLD(DISCRETIONARY_DISABLED)로 바꾸고 `shadow_action`을 남긴다.
- **강제 행동은 live_level과 상관없이 항상 그대로 나간다.** 보호 목적이기 때문이다.
- **예외는 `--dev`뿐이다.** `--dev` manage는 실행 불가 디버그 실행이므로 결과를 언제나 `REVIEW(DEV_MODE)`로 내고(`decided_by=VALIDATOR`, degraded false), 계산된 행동(강제 EXIT 포함)은 `shadow_action`에만 남긴다.
- `stale_after`는 다음 세션의 공식 개장 시각이다(§5.4).

### 5.7 stdout 계약과 rc

**출력 순서**: 모든 작업(리포트, store, 상태로그)을 마친 뒤에야 출력한다.

```
SWING_DECISION: <ENTER|NO_TRADE|REVIEW>                         (manage: HOLD|TIGHTEN_STOP|TAKE_PARTIAL|EXIT|REVIEW)
SWING_PLAN_JSON: {…}                                             (manage: SWING_MANAGE_JSON: {…})
SWING_REPORT_SAVED: <swing_root>/reports/<SAFE_TICKER>_<YYYYmmdd_HHMMSS>_<entry|manage>/complete_report.md
```

- entry·manage에서 rc 0이면 **정확히 이 3줄**이다. JSON 줄은 REVIEW에도 출력되며, 사유 코드가 들어 있고 실행 가능한 필드는 없다.
- `settle`은 `SWING_SETTLE_JSON: {"schema_version":1,"pipeline":"swing","mode":"settle","as_of":…,"settled":n,"still_pending":m,"voided":v,"errors":k,"run_id":…,"code_version":…}` **1줄**이다. P0 골격의 settle은 모든 개수가 0이다.
- `backtest`(운영자 전용이고 alpha-pulse는 부르지 않는다, §6.6)는 rc 0이면 `SWING_BACKTEST_JSON: {…}` **1줄**이다. 필드: `schema_version` 1, `pipeline`, `mode` "backtest", `backtest_id`, `run_id`, `tickers`, `start`, `end`, `llm`, `cells`(variant → `{plans, ALREADY_IN_SWING, CONTAMINATED_PRE_CUTOFF, CELL_TIMEOUT}`. 실행 디렉터리 전체의 누계이고 앞선 호출도 포함한다. plan 기록이 있는 셀의 원장 줄은 세지 않는다. 이번 호출만의 수는 stderr `SWING_STATS`에 있다), `summary_path`(절대 경로), `as_of`(마지막 정산의 값), `code_version`, `rules_hash`.
  - 셀의 거절·건너뜀·타임아웃은 세는 것이지 오류가 아니다. 격자를 끝내면 셀이 무엇을 냈든 rc 0이다.
  - rc 1: 셀·사전 조회·정산·요약에서 빠져나온 예외, 다른 프로세스가 잡은 실행 잠금, LLM_ERROR 차단기, 실행 디렉터리가 이미 담은 결과보다 앞선 날짜에 새 셀이 생긴 격자(§6.6), 타임아웃, guard 위반.
  - rc 3은 기존 코드만 쓴다(§2.8의 `backtest` 문단).
- 리포트 줄 정규식: `^SWING_REPORT_SAVED: (?P<path>/.+/reports/(?P<t>[A-Za-z0-9._^=+-]+)_(?P<stamp>\d{8}_\d{6})_(?P<mode>entry|manage)/complete_report\.md)$`. swing_root를 절대 경로로 정규화하므로(§6.1) 경로는 언제나 `/`로 시작한다.

**`output.guard_lines(lines)`**: 아래 중 하나라도 해당하면 출력하지 않고 rc 1로 끝난다.
- 어떤 줄이 `TRADE_PLAN_JSON`을 포함함
- `Report saved:`로 시작함
- 소문자로 바꿨을 때 `report saved`를 포함함
- strip·lower한 결과가 {buy, overweight, hold, underweight, sell, review} 중 하나
- `\n`, `\r`, U+2028/2029/0085를 포함함
- JSON 줄이 ASCII가 아님(LLM 문장이 없으므로 항상 ASCII여야 함)

장기 리더(`contract_reader.py:50-58, 105-137`)와 겹치지 않는 근거:
- `SWING_DECISION: HOLD`를 strip·lower하면 "swing_decision: hold"이므로 결정 단어가 아니다.
- `SWING_PLAN_JSON`은 `TRADE_PLAN_JSON:`으로 시작하지 않는다.
- 테스트: swing stdout에 `read_stdout`을 적용하면 `(None, None)`, `read_trade_plan`은 `None`이다.

**StdoutFirewall**(필수)
- flush 후 `saved = os.dup(1)`, `os.dup2(2, 1)`로 실행 전체 동안 fd 1을 stderr로 돌린다. 그래서 `print`, `pretty_print`, C 수준 쓰기, 자식 프로세스 출력이 모두 stderr로 간다.
- 계약 줄은 마지막에 `os.fdopen(saved, "w", encoding="utf-8", newline="\n")`로만 쓴다.
- trace는 stderr에 쓴다. 수준 1은 `[swing HH:MM:SS] <node> <요약>`, 수준 2는 LLM 원문이다.
- 끝에 stderr로 `SWING_STATS: {...}`를 남긴다. 역할별 요청 수, miss, 토큰, wall 시간, 소스 상태가 들어 있다.

| rc | 의미 |
|---|---|
| 0 | 계약 줄 출력. NO_TRADE, REVIEW, HOLD 포함 모든 결과 |
| 1 | 예상하지 못한 예외, 타임아웃(`SWING_TIMEOUT`), 가드 위반, 리포트·store 쓰기 실패. **stdout은 비어 있음** |
| 2 | argparse 사용법 오류 |
| 3 | LLM 호출 전 거절(stderr `SWING_INPUT_ERROR: <CODE> <detail>`) |

rc 3 코드:
- 날짜: `DATE_INVALID`(형식, KST 기준 미래, 또는 `--historical`·`settle DATE`에서 `DATE 21:30 KST`가 시계보다 뒤, §2.8 6단계. `backtest`의 `--start`·`--end`는 여기에 1990-01-01 이전과 `start > end`를 더한다, §2.8 `backtest` 문단), `DATE_OUT_OF_REALTIME_RANGE`(realtime인데 KST 오늘·어제가 아님)
- 티커: `TICKER_INVALID`(`safe_ticker_component` 거부. `backtest`는 티커 목록의 빈 항목과 두 번 나온 티커도, §2.8 `backtest` 문단), `ASSET_UNSUPPORTED`(아래 시장 규칙 밖)
- book: `BOOK_MISSING`(빈 값 포함), `BOOK_INVALID`, `BOOK_STALE`
- MANAGE 대상: `POSITION_NOT_FOUND`, `ENTRY_PLAN_NOT_FOUND`, `ENTRY_PLAN_NOT_EXECUTABLE`. 별도의 `POSITION_NOT_OPEN`은 없다(`OpenPosition.status`가 `Literal["OPEN"]`이라 다른 상태는 `BOOK_INVALID`다)
- 설정·경로: `CONFIG_INVALID`, `LIVE_LEVEL_INVALID`, `SWING_ROOT_UNSET`, `CACHE_ROOT_UNSET`, `PATH_COLLISION`, `TEST_CLOCK_FORBIDDEN`(§2.7 표)
- 실행 환경: `IMPORT_FAILED`(패키지 import 실패, §7.3), `PLATFORM_UNSUPPORTED`(POSIX가 아니거나 `SIGALRM`이 없음, §2.8 0단계)

**시장 규칙**(`contract.market_of`, 대소문자를 바꾸지 않는다)

| 티커 | 시장 |
|---|---|
| `^[0-9]{6}\.(KS\|KQ)$` | KR |
| `^[A-Z]{1,5}([.-][A-Z])?$`(접미 없음, 또는 `BRK.B`·`BRK-B` 같은 한 글자 클래스 주식) | US |
| 그 밖(접미 없는 6자리 코드, `.T`·`.PA` 같은 다른 거래소, 영숫자 KR 코드) | rc 3 `ASSET_UNSUPPORTED` |

**소비자 규칙**: 다음 조건을 모두 만족할 때만 행동한다.
- rc == 0
- 해당 접두사의 JSON 줄이 있음
- `pipeline == "swing"`, `schema_version == 1`
- `mode`, `ticker`, `trade_date`(manage는 `position_id`도)가 요청과 일치. `trade_date`는 둘 다 ISO로 정규화해 비교한다(요청이 YYYYMMDD여도 JSON은 ISO다)
- `code_version`은 정보용이다(행동 조건이 아니다)

### 5.8 입력: `TRADINGAGENTS_SWING_BOOK` (manage 입력 JSON 스키마 포함)

```python
class Capabilities(BaseModel):   # extra=forbid
    entry_kinds: list[Literal["BUY_STOP_LIMIT", "LIMIT"]]      # min 1
    intraday_stop: bool                                        # 정규장 체결가 감시로 손절 집행 가능
    exit_at_close: bool                                        # 종가 단일가/MOC 청산 가능
class Sleeve(BaseModel):
    max_positions: int (1..20); open_risk_bps: int (0..10000); max_heat_bps: int (1..10000)
    sub_ledger_enforced: bool                                  # §5.9 A8을 alpha-pulse가 구현했음을 선언
class OpenPosition(BaseModel):
    position_id: str; ticker: str; entry_plan_id: str; fill_date: date
    avg_fill_price: float (>0); current_stop: float (>0); remaining_pct_of_initial: int (1..100)
    partial_taken: bool; sessions_held: int (1..30); exit_before: date | None; status: Literal["OPEN"]
class WorkingEntry(BaseModel):
    entry_plan_id: str; ticker: str; expires_at: datetime(aware)
class SwingBookInput(BaseModel):
    schema_version: Literal[1]; as_of: datetime(aware)
    sleeve: Sleeve; capabilities: Capabilities
    long_term_tickers: list[str]; positions: list[OpenPosition]; working_entries: list[WorkingEntry]
```

예시(2026-09-17 목요일 밤 KR 배치 직전에 만든 book. 같은 밤의 §5.3 예시와 짝이다)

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

- `sessions_held` 4 = 09-14(월), 09-15, 09-16, 09-17(목)이다. 이 사이에 KRX 휴장일이 없다(추석 연휴는 09-24–09-25). §3.14가 지수 봉으로 세는 값과 같으므로 SESSIONS_MISMATCH가 아니다.

**규칙**
- **잔고 정보는 없다.** cash, NAV, 수량 같은 필드는 `extra="forbid"`라서 들어오면 rc 3이다.
- 모든 ticker는 `safe_ticker_component`를 통과해야 한다.
- `positions` 안에 ticker가 중복되면 오류다.
- realtime에서는 `as_of`가 runner 시계 기준 `RULES.book_max_age_min`(30분) 안의 값이어야 한다. 아니면 BOOK_STALE. alpha-pulse는 호출마다 직전에 book을 새로 만든다(A1). BOOK_STALE은 runner 시작 때 한 번만 본다.
- **realtime ENTRY**: 스키마를 통과한 book이 필수다. 없거나(빈 값 포함) 깨지면 rc 3이다. 없음을 허용하는 것은 `--dev`뿐이고, 그때는 결과가 shadow로 강제된다. historical에서는 선택이다(§3.10).
- **실행 능력**(`sub_ledger_enforced`, `capabilities`)은 executable 실행에서만 차단 조건이다. shadow 실행(P1·P2 포함)에서는 alpha-pulse가 아직 구현하지 않은 능력을 false로 보내도 되고, 결과에는 경고 `CAPABILITY_NOT_DECLARED`가 붙는다(§3.10).
- **MANAGE**(P3부터): `positions`에 argv의 `POSITION_ID`가 있고 ticker가 일치해야 한다. store에 `entry_plan_id` 기록이 있고 그 action이 ENTER여야 한다. 하나라도 어긋나면 rc 3. P0–P2 골격은 book 검증만 하고 store 조회를 건너뛴 뒤 `REVIEW(PIPELINE_NOT_READY)`를 낸다(§10).
- MANAGE는 store의 진입 계획에서 thesis, invalidation, 초기 손절, 목표, 시간손절, `exit_before`, `risk_per_share`(와 거기서 되살린 `c_ceil`, §3.14)를 읽는다. alpha-pulse는 **체결 사실만** 보낸다(단일 소유).
- `position_snapshot_sha`는 이 env 값을 `json.loads`한 결과의 해당 `positions` 항목을 그대로 `canonical_json`해 만든다(§5.4). **`book.py`가 파싱할 때(pydantic 변환 전) 계산해 `swing_position.snapshot_sha`로 상태에 싣는다.** 상태에는 `model_dump` 값만 있으므로 Manage Validator가 `swing_position`을 다시 해시하면 안 된다. 예시 항목은 `avg_fill_price`가 int `118800`이므로 해시도 `118800`으로 계산된다(pydantic의 `118800.0`이 아니다). book → sha의 golden 쌍을 `tests/swing_contract/fixtures`에 동결한다.

### 5.9 alpha-pulse 요구사항 (docs/INTEGRATION.md §1c에 그대로 옮긴다)

**A1. 호출**
- ENTRY는 종목당 `python <clone>/swing_main.py entry TICKER YYYYMMDD`, MANAGE는 포지션당 `manage TICKER POSITION_ID YYYYMMDD`로 부른다. DATE는 YYYY-MM-DD도 받는다. 생략하면 KST 오늘이다.
- 각 배치 전에 `settle`을 한 번 돌린다.
- v1은 **순차 실행**(동시성 1)이다.
- **호출마다 직전에 `TRADINGAGENTS_SWING_BOOK`을 새로 만든다.** 배치 하나에 book 하나를 재사용하지 않는다. ENTRY 한 건이 최대 20분이고 순차로 돌기 때문에, 배치 시작 때 만든 book은 뒤쪽 종목에서 `RULES.book_max_age_min`(30분)을 넘겨 BOOK_STALE이 된다.
- KR swing 배치는 **장기 배치가 끝난 뒤** 시작한다.
- US 배치는 KST 07:00경에 돈다(P4). 그 전까지 US는 shadow다. TA가 `RULES.live_markets`로 이를 강제하므로(`MARKET_SHADOW_ONLY`) LIVE 단계와 상관없이 US ENTER는 나오지 않는다.
- `cwd`는 클론 디렉터리, `TZ=Asia/Seoul`이다.
- env: `TRADINGAGENTS_RESULTS_DIR`, `TRADINGAGENTS_CACHE_DIR`, `TRADINGAGENTS_SWING_BOOK`, `TRADINGAGENTS_SWING_LIVE`, `GOOGLE_CLOUD_PROJECT`. 할당량 격리를 원하면 swing 전용 GCP 프로젝트를 쓴다. 시험용 `TRADINGAGENTS_SWING_TEST_*`는 운영에서 절대 설정하지 않는다(LIVE ≠ off면 rc 3 `TEST_CLOCK_FORBIDDEN`).

**A2. 파싱**
- rc 0이고 entry·manage는 3줄, settle은 1줄이어야 한다. 해당 접두사 JSON을 엄격 JSON으로 읽는다.
- §5.7 소비자 규칙을 적용한다(`trade_date`는 ISO로 정규화해 비교).
- 모르는 선택 필드는 무시한다. `code_version`은 정보용이다.
- 모르는 reason·warning 코드는 정보로만 다루고 알림을 보낸다. **행동 허가로 해석하지 않는다.**
- `shadow`와 `shadow_action`은 절대 실행하지 않는다. shadow가 붙은 NO_TRADE의 최상위 `bracket_id`·`setup`·`rr_net`도 정보용이다.

**A3. 실행 조건**
- ENTRY: action == ENTER이고 하위 객체가 모두 있으며, `stale_after` 전이고, **첫 세션 개장 전에 수신했어야** 한다. 개장 후 수신분은 버린다. `degraded=true`인 ENTER도 실행 조건은 같다(degraded는 A14 알림 사유다). 그런 ENTER도 TA store의 키를 점유하므로, 재실행은 같은 `plan_id`를 replay한다(A11).
- MANAGE: 실행 가능한 행동이고, `stale_after`(다음 세션 공식 개장 시각, §5.4) 전에 수신했으며, `position_snapshot_sha`와 `previous_stop_price`가 자기 원장과 일치해야 한다(compare-and-set). 불일치하거나 늦게 받았으면 버리고 알림을 보낸다.
- `position_snapshot_sha` 재계산: 자기가 보낸 book 문자열을 `json.loads`한 뒤 그 position dict에 아래 함수를 적용한 값의 sha256(16진 64자)이다. TA의 `contract.canonical_json`과 글자 하나까지 같아야 한다.

  ```python
  def canonical_json(o) -> str:
      return json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
  ```

**A4. 재검증**
- 자체 호가 표로 호가 정렬을 확인한다. 대상은 §5.3 불변식 3이 꼽은 가격 필드뿐이다. `risk_per_share`는 금액이므로 호가 검사를 하지 않는다.
- 가격 순서를 확인한다.
- `risk_per_share`를 TA와 같은 식으로 다시 계산해 **정확히** 일치하지 않으면 거절한다: `c_ceil = ceil_to_unit(limit × cost_bps_roundtrip/1e4, 1원 또는 0.01달러)`, `risk_per_share = limit − stop + c_ceil`(Decimal 산술). 예: KR 73,000/70,800/30bps → 219, 2,419. US 123.45/119.80/10bps → 0.13, 3.78.
- bps 필드의 경계를 확인한다.
- 자체 하드 캡(종목당 최대 금액, 일일 신규 위험 등)을 TA 값과 상관없이 적용한다.

**A5. 수량은 alpha-pulse만 계산한다**
- `q = min(q_risk, q_pos, q_adv, q_cash)`
  - `q_risk = floor(E_sleeve × risk_bps/1e4 / risk_per_share)`
  - `q_pos = floor(E_sleeve × max_position_bps/1e4 / limit_price)`
  - `q_adv = floor(adv20_shares × adv_bps/1e4)`
  - `q_cash = floor(swing_cash / (limit_price × (1 + fee)))`
- 1 미만이면 건너뛴다.
- 슬리브 equity의 정의는 하나로 고정한다.

**A6. 진입 집행**(`arm_rule = AFTER_OFFICIAL_OPEN`, evaluator와 같은 모델)
- 공식 시가가 확정된 뒤 판단한다.
- BUY_STOP_LIMIT:
  - 시가 > limit, 또는 시가 ≤ stop이면 arm하지 않는다.
  - 시가 ≥ trigger면 즉시 limit 가격으로 지정가 매수한다.
  - 그 외에는 **정규장 체결가**(KR 09:00–15:20 연속매매)를 감시하다가 trigger 이상이 찍히면 limit 가격으로 지정가 매수한다. NXT, 장전, 시간외 체결가는 무시한다.
- LIMIT: 시가 ≤ stop이면 arm하지 않고, 그 외에는 limit 가격으로 지정가 매수한다.
- 미체결 잔량은 첫 세션 정규장 마감에 취소한다. 부분 체결은 허용한다.

**A7. 체결 후**
- 손절: 정규장 체결가가 stop 이하가 되면 시장가 또는 하한가 이내 지정가로 매도한다(market-on-touch).
- 목표: 지정가 매도를 걸어 둔다. 매 세션 그날 가격 범위로 다시 잘라내고, 범위 밖이면 들어올 때 건다.
- 손절과 목표는 OCO다.
- 시간손절: N번째 세션(체결 세션 = 1)에 잔량을 종가 단일가(KR 15:20–15:30, US MOC)에 매도한다. `exit_at_close`가 false면 다음 시가에 매도한다.
- `exit_before`: 그 날짜 개장 전까지 전량 청산한다. 직전 세션 종가 단일가를 쓴다.
- 손절, 목표, 시간손절, `exit_before` 중 **가장 먼저 오는 것**이 이긴다.
- 특수 시간(수능일, 연초 개장 지연)의 경매 시간은 alpha-pulse 달력으로 처리한다.

**A8. 슬리브·원장 분리**(차단 요건이며, TA는 `sub_ledger_enforced=true` 없이는 실행 가능한(executable) ENTER를 내지 않는다. shadow에서는 경고만 남긴다)
- (a) 슬리브별로 수량과 원가를 분리해 원장을 둔다. 주문과 포지션에 `sleeve=swing`, `entry_plan_id`, `position_id` 태그를 단다.
- (b) **장기 `TRADINGAGENTS_POSITION_CONTEXT`는 장기 슬리브 원장만으로 만든다.** `held_qty`와 `avg_price`에서 swing 물량을 빼고, `cash`에서 swing 예산을 뺀다. 이 계좌 정보는 장기 PM 프롬프트로 간다(`context.py:241-256`).
  - 슬리브를 떼어 내는 일 자체(결정 5)가 장기 입력의 NAV를 바꾼다는 점을 운영 결정으로 명시한다.
- (c) swing 매도 수량은 해당 `position_id`의 swing 원장 수량에서 계산하고, 그 값을 넘지 않는다. 브로커 잔고에서 계산하지 않는다.
- (d) swing 매도 후 브로커 잔고가 장기 원장 수량보다 작아진다면 그 주문을 거절한다.
- (e) 같은 종목에 슬리브 간 반대 방향 주문을 동시에 두지 않는다(자기 체결 방지). 그날 밤 장기 결과가 Sell 또는 Underweight인 종목의 swing ENTER는 그 세션에서 건너뛴다.

**A9. 슬롯과 heat**
- alpha-pulse가 최종 결정권을 가진다. 같은 밤에 먼저 나온 ENTER는 아직 working entry가 아니어서 다음 run의 book에 없을 수 있고, TA의 SLEEVE_FULL·HEAT_FULL은 book에 있는 것만 본다.
- 여러 ENTER가 있으면 `setup_score` → `rr_net` → `generated_at` 순으로 결정론적으로 순위를 매긴다.

**A10. MANAGE 집행**

| 행동 | 집행 |
|---|---|
| TIGHTEN_STOP | 다음 시가 전에 손절을 올린다. 올리기만 한다 |
| TAKE_PARTIAL | 다음 시가에 잔량의 50%를 매도한다. 나머지는 손절과 목표를 유지한다 |
| EXIT | 지정된 execution(NEXT_OPEN)에 전량 매도한다 |
| `exit_before` | 더 이를 때만 반영한다 |
| HOLD | 다른 변경 없음 |
| REVIEW | 변경 없음, 알림 |

**A11. 멱등성**
- 키 `(ticker, signal_date, entry)` 또는 `(position_id, signal_date, manage)`마다 **처음 받은 잠금 결정**이 키를 잠근다. 잠금 결정은 TA store의 점유 규칙(§6.2)과 같다.
  - ENTRY: 처음 받은 ENTER, 또는 처음 받은 `shadow`가 붙은 NO_TRADE(둘 다 degraded 여부와 무관), 또는 처음 받은 비-degraded NO_TRADE.
  - MANAGE: 처음 받은 실행 행동(TIGHTEN_STOP, TAKE_PARTIAL, EXIT. degraded 여부와 무관), 또는 처음 받은 비-degraded HOLD.
  - REVIEW, `shadow`가 없는 degraded NO_TRADE, degraded HOLD는 잠그지 않는다. 그 뒤에 온 결정이 키를 잠글 수 있다.
  - degraded 여부는 JSON의 `degraded` 필드를 그대로 쓴다(TA가 정하는 규칙 하나로 계산된 값이다).
- 같은 `plan_id`가 다시 오면 아무것도 하지 않는다.
- 이미 잠긴 키에 다른 `plan_id`가 오면 거절하고 알림을 보낸다.
- `reason_codes`에 `ALREADY_DECIDED`가 있는 결과는 정보용이다. 키 잠금과 비교하지 않고 무시한다.
- 잠금에는 플래그 없이 부른 standard 실행의 결과만 쓴다. `--quant-only`·`--dev`·`--historical`로 부른 결과는 기록용이고 키를 잠그지 않는다. **alpha-pulse는 이 구분을 자기가 붙인 호출 플래그로 한다. `reason_codes`로 판별하지 않는다.** Pre-Gate나 Early Exit에서 끝난 결과에는 `QUANT_ONLY`·`DEV_MODE`·`HISTORICAL` 코드가 붙지 않기 때문이다(그 코드들은 validator 7단계에서만 붙는다). 사유 코드는 정보로만 쓴다. TA store도 그 결과를 운영 키(variant `standard`)와 다른 키 공간에 둔다(§6.2). 같은 밤에 quant-only 기준선과 standard 실행을 둘 다 불러도 서로 막지 않는다.
- standard 실행의 shadow 결과(`ENTRY_DISABLED`, `MARKET_SHADOW_ONLY`, `TOO_LATE`)는 ENTER처럼 degraded 여부와 상관없이 키를 잠근다. TA store도 같은 결과로 키를 점유하므로 재실행은 같은 `plan_id`를 replay한다. 실행하지 않는 결과라 실행에는 영향이 없다.
- `run_id`를 키로 쓰지 않는다.

**A12. 정지와 지정**
- 단기과열이나 거래정지 종목은 손절이 단일가 경매에서만 체결될 수 있다.
- TA의 MANAGE 강제 EXIT 주문은 재개될 때까지 유지한다.

**A13. 달력 권위는 alpha-pulse에 있다**
- 다음은 alpha-pulse가 자기 브로커 달력으로 해석한다: 첫 세션, 세션 수, `exit_before` 직전 세션.
- 자기 달력으로 따졌을 때 첫 세션(포함)부터 `exit_before`(제외)까지가 `min_hold_sessions`보다 작으면 arm하지 않는다.
- 첫 세션 날짜가 `stale_after`보다 뒤면 버린다.

**A14. 모니터링** — 다음에 대해 알림을 보낸다.
- REVIEW, `degraded=true`, rc ≠ 0
- `SWING_SETTLE_JSON.errors > 0`
- 소스 건강 이상(예: 그날 밤 KR 종목의 절반 이상이 `*_UNVERIFIED`)
- `CALENDAR_TABLE_*` 경고
- swing 실행 시간대에 장기 run이 `TRADE_PLAN_JSON`을 잃은 경우

**A15. 활성화**
- TA 쪽 `TRADINGAGENTS_SWING_LIVE`와 별개로, alpha-pulse 자체에도 enable 플래그를 둔다.

**A16. 체결 정보 전달**
- MANAGE book의 `positions`가 체결 사실(fill_date, avg_fill_price, current_stop, remaining_pct, partial_taken, sessions_held, exit_before)을 담아 보낸다.

**A17. 배포 pull 가드 확장**
- alpha-pulse 의 TA 소스 갱신 작업이 실행 중인 TA 프로세스를 볼 때 `main.py` 만이 아니라 `swing_main.py` 도 보게 넓힌다. 지금은 swing 실행 중에 `git checkout -f`가 소스를 바꿀 수 있다.
- 같은 김에 TA 를 돌리는 일회성 잡 컨테이너도 가드 대상에 넣는다. 현재 가드는 상주 웹 컨테이너만 본다(알려진 위험).

**A18. 위험 수치 기본값**(사용자 결정 15). TA 쪽 RULES 값과 alpha-pulse 쪽 설정이 함께 맞아야 한다.

| 항목 | 값 | 소유 |
|---|---|---|
| 슬리브 크기 | NAV의 5%로 시작 | alpha-pulse |
| 거래당 위험 | 슬리브의 0.5% (reduced 0.25%) = `risk_bps` 50/25 | TA RULES |
| 종목 상한 | 슬리브의 20% (p99 갭 상한 적용, §3.12) = `max_position_bps` 2000 | TA RULES |
| 동시 최대 포지션 | 5 = book `sleeve.max_positions` | alpha-pulse |
| 총 오픈 위험(heat) | 슬리브의 3% = book `sleeve.max_heat_bps` 300 | alpha-pulse |
| ADV 참여 | 1% = `max_adv_participation_bps` 100 | TA RULES |
| 유동성 하한 | ADV20 30억원 / $20M | TA RULES |

### 5.10 버전 정책

- **reason·warning 코드 추가**: `schema_version`은 1로 둔다. 소비자는 모르는 코드를 정보로 다룬다(A2).
- **필드 의미 변경이나 필수 필드 추가**: `schema_version`을 2로 올린다. alpha-pulse 파서와 TA golden fixture를 같은 변경에서 함께 바꾼다.
- **golden fixture**: `tests/swing_contract/fixtures/*.json`. ENTER, NO_TRADE(shadow 포함), REVIEW, MANAGE 각 행동, SETTLE, 그리고 book → `position_snapshot_sha` 쌍을 담는다.
  - 모든 fixture는 코드가 생성해 동결한다. `plan_id`와 `rules_hash`는 계산한 값이고, `run_id`는 32자 16진 값이다. §5.3·§5.8의 예시 블록은 설명용이므로 복사하지 않는다.
  - 생성 시계는 고정 시각 `2026-09-17T23:00:00+09:00`(목)이다(§9).
- **`code_version`**: swing 코드를 바꾸는 승격마다 `CODE_VERSION`을 올린다. 계약 버전이 아니므로 `schema_version`과 무관하다.

---

## 6. 영속성·평가

### 6.1 경로

모든 경로는 스냅샷 env에서 정한다. 빈 값은 미설정과 같다. 결과 경로는 `Path(p).expanduser().resolve()`로 절대 경로가 된다(리포트 줄 정규식이 `/`로 시작하는 경로를 요구한다).

**장기 루트(비교 대상, swing이 쓰지 않음)**: 같은 env로 `main.py`가 쓸 위치다.
- `lt_results_dir` = 스냅샷 `TRADINGAGENTS_RESULTS_DIR`, 없으면 `~/.tradingagents/logs`
- `lt_cache_dir` = 스냅샷 `TRADINGAGENTS_CACHE_DIR`, 없으면 `~/.tradingagents/cache`
- 기본값은 `default_config.py:77-78`의 기본값과 같은 명시 상수다. swing은 `.env`를 읽은 뒤의 `DEFAULT_CONFIG` 값을 경로로 쓰지 않는다.

**swing_root**(필수, HOME 기본값 없음)
- `TRADINGAGENTS_SWING_RESULTS_DIR`(스냅샷)이 있으면 그것을 쓴다.
- 없으면 `TRADINGAGENTS_RESULTS_DIR`(스냅샷) + `/swing`을 쓴다.
- 둘 다 없고 `--dev`도 아니면 rc 3 `SWING_ROOT_UNSET`이다.
- `--dev`에서만 `~/.tradingagents/swing`을 허용한다.
- 운영 HOME은 영속되지 않는다. 기존 계약 테스트가 "HOME에 쓰지 않음"을 지키고 있으므로 swing에도 같은 테스트를 둔다.

**swing_cache** = `<lt_cache_dir>/swing` = `cfg["data_cache_dir"]`
- `--dev`가 아니면 스냅샷 `TRADINGAGENTS_CACHE_DIR`가 필수다. 없으면 rc 3 `CACHE_ROOT_UNSET`이다(HOME 캐시로 떨어지지 않는다).
- `--dev`에서는 스냅샷 `TRADINGAGENTS_CACHE_DIR`, 없으면 `~/.tradingagents/cache`(명시 상수) + `/swing`이다.
- swing의 모든 캐시 경로는 swing_cache 기준이다: `<swing_cache>/bars/`, `<swing_cache>/dart_corpcode.zip`, `<swing_cache>/yfinance/`, `<swing_cache>/kr_bars/<SAFE_TICKER>.json`(P4B-2, 아래). 이 문서에서 `<swing_cache>`는 언제나 이 디렉터리를 뜻하고, 장기 캐시는 `<lt_cache>`로 쓴다.
- `cfg["data_cache_dir"]`가 swing_cache이므로, 이 프로세스에서 재사용한 장기 코드가 `get_config()["data_cache_dir"]`로 캐시를 쓰더라도(예: `opendart_common._corp_code_zip_path`, `opendart_common.py:53-59`) swing_cache 아래로 간다. 장기 캐시 파일은 생기지도 바뀌지도 않는다(I4).

**백테스트 트리**(§6.6) `<swing_root>/backtest/<backtest_id>/`
- `store.jsonl`(+ `.lock`), `cells.jsonl`(셀 원장), `manifest.json`, `reports/<SAFE_TICKER>_<YYYY-MM-DD>_<variant>[-n]/`, `state_logs/`, `random_baseline.jsonl`, `summary.json`, `summary.md`, `.lock`(실행 잠금).
- `backtest_id = "bt-" + sha256(canonical_json(identity))[:16]`. identity = `{tickers(정렬), start, end, llm, rules_hash, code_version, constants: rules.backtest_constants()}`. `manifest.json`은 identity와 `backtest_id`를 한 번만 쓴다. 이미 있으면 실행 잠금 안에서 그 둘과 같은 객체인지 보고, 다르거나 읽을 수 없으면 실행을 멈춘다(§6.6 완료와 재개).
- 캐시는 기존 `<swing_cache>/{bars, dart_corpcode.zip, yfinance}`뿐이다. 백테스트는 KR 봉 저장소 `<swing_cache>/kr_bars/`를 읽지도 쓰지도 않는다(§12.8 C16). 백테스트는 운영 store, `nonrealtime.jsonl`, `<swing_root>/reports`에 쓰지 않는다.

**경로 충돌 검증**(`validate_swing_config(cfg, *, lt_results_dir, lt_cache_dir)`, rc 3 `PATH_COLLISION`)
- `cfg["results_dir"]`·`cfg["data_cache_dir"]`는 이미 swing 경로로 덮였으므로 비교하지 않는다. 인자로 받은 장기 루트와 비교한다.
- swing_root가 다음 중 하나면 거절한다.
  - `lt_results_dir`와 같음
  - `lt_results_dir`의 상위 디렉터리
  - `<lt_results_dir>/reports` 내부
  - `<lt_cache_dir>/checkpoints` 내부
- swing_cache가 `<lt_cache_dir>/checkpoints` 내부이거나 `lt_cache_dir` 자신이면 거절한다(구성상 `<lt_cache>/swing`이라 정상 경로에서는 일어나지 않는다).
- 이 밖의 경로 규칙은 아래 표와 같다.

| 자원 | 장기 | swing |
|---|---|---|
| 결정 기록 | `memory_log_path`(운영에서는 종목별 .md) | `<swing_root>/store/swing_store.jsonl`(+ `.lock`). `--dev`·`--historical`은 `<swing_root>/store/nonrealtime.jsonl`(+ `.lock`, §6.2). `memory_log_path=None`으로 장기 로그는 no-op |
| 상태로그 | `<lt_results>/<T>/TradingAgentsStrategy_logs/full_states_log_<date>.json`(덮어씀) | `<swing_root>/state_logs/<SAFE_T>/swing_<mode>_<signal_date>_<HHMMSS>_<run8>.json`(덮어쓰지 않음) |
| 리포트 | `<lt_results>/reports/<T>_<stamp>/` | `<swing_root>/reports/<SAFE_T>_<stamp>_<mode>/` |
| 체크포인트 | `<lt_cache>/checkpoints/<T>.db` | 없음(v1) |
| OHLCV·corpCode | `<lt_cache>/{sym}-YFin-data.csv`, `<lt_cache>/opendart_corpcode.zip` | `<swing_cache>/bars/…`, `<swing_cache>/dart_corpcode.zip`(원자적 쓰기) |
| yfinance sqlite | `platformdirs.user_cache_dir()/py-yfinance` | `<swing_cache>/yfinance/`(§3.1) |
| KR 정규장 봉·목록 행 (P4B-2) | 없음 | `<swing_cache>/kr_bars/<SAFE_TICKER>.json`(임시 파일 + `os.replace`, `"v": 1`): 목록 행(확정 세션의 원주가와 `basePrice`), 검증한 정규장 봉(분봉은 약 7세션만 남기 때문이다), 확인한 기업행사와 `events_through`. 운영 실시간 실행만 쓴다: `entry`·`manage`(`--dev`·`--historical` 아님)와 DATE 없는(또는 오늘) `settle`. `--dev` 실시간 실행은 읽기만 하고, `--historical`·backtest·이전 DATE의 `settle`은 읽지도 쓰지도 않는다 |

**리포트 트리**
```
complete_report.md
1_quant/{brief,pregate}.md          # + kr_bars.md when the Naver check ran (P4B-2)
2_analysts/{setup,catalyst_flow,sentiment}.md
3_debate/{advocate,skeptic}.md
4_trade/{trader,risk_gate,risk_critic}.md
5_decision/{portfolio_manager,plan}.md
```
- manage는 `4_manage/{precheck,catalyst,reviewer}.md`와 `5_decision/manage.md`를 쓴다. Naver 검증이 돈 KR 실행(`bars_path`가 있을 때)은 ENTRY에 `1_quant/kr_bars.md`, MANAGE에 `4_manage/kr_bars.md`를 더 쓴다(교정 종류별 수, 최근 20행 교정 목록, 확인 불가 세션, 기업행사 계수; LLM 입력이 아니다).
- 제목은 `# Swing Trading Report: <Company (TICKER)> — <entry|manage> <signal_date>`이다. 장기 제목 형식이 아니다.
- 헤더(`build_swing_report_header`)는 swing 역할·모델 표를 swing 모듈 안에서 직접 만들고 `cli.report_meta`를 import하지 않는다.
- 리포트는 `.get`으로만 읽는다.
- 리포트 파일의 모든 텍스트는 `reporting.neutralize_report_text`를 거친다. 모델 문장이나 가져온 제목이 줄 어디에든(줄 중간, 대시 뒤, 인용 안, 전각 표기) "rating" 라벨 뒤에 등급 단어를 쓰면 그 값을 백틱으로 감싼다. 그래서 장기 리더(`agents/rating.py`)의 세 판독(자기 줄을 여는 라벨, 줄 어디든 있는 라벨, 하나뿐인 등급 단어)이 모든 swing 리포트 파일에서 `REVIEW`를 읽는다. 모든 swing 리포트 파일은 `reporting.TIER_WORDS_LINE`으로 끝난다. 상태로그는 원문을 그대로 둔다.

### 6.2 Swing store (`store.py`)

**형식**: append-only, 이벤트 소싱 JSONL. 레코드 종류는 `plan`, `outcome`, `reflection`(P4), `timeout`(감사용)이다.

**store 파일과 키 공간**

| 실행 | 파일 | variant |
|---|---|---|
| realtime, 플래그 없음 | `<swing_root>/store/swing_store.jsonl`(운영) | `standard` |
| realtime `--quant-only` | 같은 운영 파일 | `quant_only` |
| `--dev`, `--historical`(조합 포함) | `<swing_root>/store/nonrealtime.jsonl` | 플래그에 따라 `standard`·`quant_only` |
| 백테스트 | `<swing_root>/backtest/<backtest_id>/store.jsonl`(§6.6) | `quant_only`(항상) + `standard`(`--llm`). 같은 파일 안에서 variant마다 키 공간이 따로다 |

- 키 = `StoreKey(ticker, signal_date, mode, variant, position_id)`. replay와 점유는 **같은 파일, 같은 variant** 안에서만 일어난다. 그래서 quant-only 기준선과 LLM 실행이 같은 밤 같은 종목에서 서로의 결과를 replay하지 않는다.
- 실행 가능한 계획은 운영 파일의 variant `standard`에서만 나온다. A11의 키 `(ticker, signal_date, entry)`는 바뀌지 않는다.
- `nonrealtime.jsonl`의 이름은 "운영 실시간 키 공간이 아님"을 뜻한다. `--dev` 실행은 realtime(`as_of = now`)이지만 운영 키를 점유하면 안 되므로 여기에 쓴다. 운영 서버에서 개발자가 그날 밤 종목으로 `--dev`를 돌려도 그 밤의 운영 실행을 막지 않는다. 같은 점유 규칙이 이 파일 안에서도 적용되고, 지워도 운영에 영향이 없다.
- MANAGE의 진입 계획 조회(`entry_plan(entry_plan_id)`)는 `--dev`에서도 운영 파일을 읽기만 한다. 결과 기록만 `nonrealtime.jsonl`로 간다.
- 정산(`settle`)과 실적 통계는 운영 파일만 다룬다. `nonrealtime.jsonl`은 정산하지 않는다(디버그 기록). 백테스트 store는 백테스트가 직접 정산한다.

**plan 레코드**

```json
{"type":"plan","v":1,"key":{"ticker":"005930.KS","signal_date":"2026-09-17","mode":"entry","variant":"standard","position_id":null},
 "claims_key":true,"run_id":"…","created_at":"…","plan":{…방출 JSON…},
 "bracket_for_eval":{…ENTER 또는 shadow/counterfactual 브래킷…}|null,"eval_source":"ENTER|SHADOW|COUNTERFACTUAL|null",
 "pm_thesis":"…","pm_memo":{…SwingPMPick 결정문…}|null,
 "recommendations":{"setup":{…}|null,"catalyst":{…}|null,"trader":{…}|null,"critic":{…}|null}|null,"brief_digest":{"signal_bar":{"o":…,"h":…,"l":…,"c":…,"v":…},"atr14":…,"regime_gate":"OPEN",
 "setups":["BREAKOUT"],"rs_state":"NEUTRAL"},"report_path":"…","llm":{"requests":15,"misses":[]}}
```

`pm_memo`는 CIO 결정문 전체다(PM이 유효하게 답하지 않았으면 null). `recommendations`는 표준 변형에서 앞 역할들의 권고다(`agents/decision_facts.py:role_recommendations`: Setup의 `overall_grade`·`preferred_bracket_id`, Catalyst의 `catalyst_bias`·`flow_bias`, Trader의 `decision`·`bracket_id`·`no_trade_reason`, Critic의 `verdict`·`concern_codes`, 그 역할의 pick이 없으면 null). quant-only, MANAGE, ALREADY_DECIDED 기록은 둘 다 null이다(P4B-1).

`kr_bars`(P4B-2, `RECORD_VERSION` 1 그대로, 더하기만 한 키)는 KR 봉 검증의 `KrBarsResult.summary()`다: `path`(`NAVER_VERIFIED`·`NAVER_FALLBACK`), `detail`, 종류별 교정 수, `corrected`, 최근 20행 안의 교정 목록, 확인 불가 세션, 확인한 기업행사(날짜·계수·방법)와 `base_price`. 검증이 설정되지 않은 실행(US, `kr_daily` 없음)과 ALREADY_DECIDED 기록은 null이다.

**정산용 브래킷(`bracket_for_eval`, `eval_source`)**: runner가 state의 `swing_eval`에서 옮겨 적는다.
- `ENTER`: 실행 가능한 ENTER의 브래킷.
- `SHADOW`: shadow가 붙은 NO_TRADE의 브래킷(LLM 경로와 quant-only 모두, degraded 여부와 무관. shadow는 언제나 점유한다).
- `COUNTERFACTUAL`: LLM 경로의 비-degraded NO_TRADE 모두. PM NO_TRADE(PM_*)가 해당한다(Setup의 `no_setup`, Trader의 NO_TRADE, Critic의 reject는 권고라 실행을 끝내지 않는다, P4B-1). 브래킷은 Trader가 지명한 id, 메뉴에 없으면 B1이다. 메뉴가 비었으면 없음(null). 그래서 §6.6의 CIO(PM) NO_TRADE counterfactual 기대값을 잴 수 있다(0.5.2 이전 기록의 Setup·Trader·Critic NO_TRADE는 단계 없음으로 센다). 증거 노드 miss로 degraded가 된 PM NO_TRADE는 점유하지 않으므로 counterfactual도 없다.
- 그 밖(REVIEW, Pre-Gate NO_TRADE, shadow 없는 degraded NO_TRADE, `ALREADY_DECIDED`): null.
- **불변식**: `bracket_for_eval`이 null이 아니면 `claims_key = true`다. ENTER와 shadow는 언제나 점유하고, COUNTERFACTUAL은 비-degraded NO_TRADE에만 붙기 때문이다. `append_plan`이 기록 전에 검사하고, 어기면 코드 버그이므로 rc 1이다. §6.3의 "(key, variant)마다 정산 대상은 많아야 하나"가 이 불변식에서 나온다.

**키 점유(claim)**
- ENTRY: `claims_key = (action == ENTER) or (shadow is not None) or (action == NO_TRADE and not degraded)`. `degraded`는 §5.5의 계획 수준 규칙(`plan_degraded`)이 정한 방출 JSON의 값이다. 단, `ALREADY_DECIDED` 결과는 점유하지 않는다(키가 이미 점유돼 있다).
- MANAGE: `claims_key = action ∈ {TIGHTEN_STOP, TAKE_PARTIAL, EXIT} or (action == HOLD and not degraded)`. ENTRY와 같은 원칙이다(실행 가능한 행동은 언제나 점유한다).
- 즉 **모든 ENTER와 shadow NO_TRADE(와 MANAGE 실행 행동)는 degraded 여부와 상관없이 키를 점유한다.**
  - ENTER: 근거 노드 miss로 degraded가 된 ENTER도 alpha-pulse가 실행할 수 있으므로, 재실행이 다른 `plan_id`의 두 번째 ENTER를 만들면 중복 진입이 된다. 점유하면 재실행은 같은 `plan_id`를 replay한다.
  - shadow: 실행 게이트(§5.6 7단계)가 ENTER 후보를 바꾼 결과이고, degraded도 그 ENTER 후보의 값이다(§5.5). 그래서 ENTER와 같은 규칙으로 점유한다. 점유하지 않으면 P2(와 P3까지의 US)에서 degraded shadow가 재실행마다 LLM을 다시 부르고 같은 키에 SHADOW 기록을 하나씩 더 쌓는다. 또 `claims_key = true`만 세는 track_record(§6.4)가 degraded shadow를 모두 빼는 반면 P3의 executable 통계는 degraded ENTER를 세므로, shadow 통계와 executable 통계가 서로 다른 표본 규칙을 갖게 된다.
- REVIEW, shadow 없는 degraded NO_TRADE, degraded HOLD는 점유하지 않는다. 일시적 장애 뒤 다시 실행하면 새로 계산한다.
- 점유를 확인하고 추가하는 전체 과정이 `fcntl.flock`(사이드카 `.lock`) 안에서 일어난다. 키가 이미 점유됐으면 `append_plan`은 기록을 추가하지 않고 False를 돌려주고, runner는 그 점유 기록을 replay한다(§2.8 9.5단계).
  - `fcntl`은 POSIX 전용이다. 모듈 최상단이 아니라 lock 함수 안에서 import한다. 그래야 Windows에서도 swing 모듈 import와 배포 walk가 깨지지 않는다(upstream은 Windows 사용자를 지원한다, CLAUDE.md의 cp1252 관례).
  - 플랫폼 검사는 store가 아니라 runner의 맨 처음에서 한다(§2.8 0단계, rc 3 `PLATFORM_UNSUPPORTED`). 그래서 Windows에서는 `signal.alarm`이나 store에 닿기 전에 끝난다. 운영(Linux)과 개발(macOS)은 POSIX다.
- 기록은 append → flush → fsync 순서다.
- 읽을 때 찢어진 줄이나 파싱할 수 없는 줄은 경고를 남기고 건너뛴다.

**timeout 기록**(SIGALRM 처리기): 처리기는 store lock을 **절대 잡지 않는다**. 메인 스레드가 lock을 쥔 채 신호를 받으면, 같은 프로세스에서 다시 연 lock 파일에 `LOCK_EX`를 거는 순간 영원히 막힌다(flock은 프로세스가 아니라 열린 파일 설명에 걸린다). 처리기는 다음만 한다.
1. stderr에 `SWING_TIMEOUT`을 쓴다.
2. 4 KiB 이하의 JSONL `timeout` 기록 한 줄을 `os.open(path, O_WRONLY | O_APPEND)` 후 `os.write` **한 번**으로 붙인다(best-effort, lock 없음). 줄 앞에 `\n`을 붙여, 중간에 끊긴 앞 줄과 섞이지 않게 한다. 읽는 쪽은 빈 줄과 찢어진 줄을 건너뛴다.
3. `os._exit(1)`.

**replay**
- 점유된 키로 다시 실행하면 저장된 JSON과 리포트 경로를 그대로 내보낸다. LLM 호출은 0이다.
- 저장된 `trade_date`가 요청 DATE와 다르면(예: KR 실행을 자정 뒤 DATE=오늘로 다시 불러 같은 signal_date가 된 경우) 저장된 JSON을 내보내지 않는다. 소비자 규칙(trade_date 일치)에서 버려지기 때문이다. 대신 `NO_TRADE(ALREADY_DECIDED)`(manage는 `REVIEW(ALREADY_DECIDED)`)를 요청 DATE로 새로 만든다. `decided_by=RUNNER`, degraded false이고, 원래 `plan_id`를 리포트에 적는다(§2.8). 이 결과는 `claims_key=false`, `bracket_for_eval=null` 기록으로 store에 남는다(감사용).
- 내보내는 직전에 죽어도 같은 `plan_id`가 나오므로 alpha-pulse는 아무것도 하지 않는다(A11).

**잔고 비저장**: book 스키마가 잔고를 거부한다. 그래서 `scrub_account_numbers`가 필요 없다. 보관된 swing 문장은 장기 로그로 절대 들어가지 않는다.

### 6.3 정산 (`settle` 명령, `evaluate.simulate_plan`)

**실행 시점**: `python swing_main.py settle [DATE]`만 정산한다. ENTRY와 MANAGE 실행은 정산하지 않는다. 이중 정산과 경합을 없애기 위해서다.
- DATE가 있으면 `as_of = DATE 21:30 KST`이고 historical 의미로 돈다. 봉을 `as_of`에서 자르고, 그때까지 다 거래된 구간만 정산한다.
  - `as_of ≤ clock()`일 때만 돈다. 아니면 아무것도 정산·기록하지 않고 rc 3 `DATE_INVALID`다(§2.8 6단계).
  - 이 상한이 없으면 KST 오늘 14:00이나, US 세션이 거래 중인 03:00 KST에 부른 `settle <오늘>`이 그날의 부분 봉(Yahoo live 행)을 확정 봉으로 읽는다. outcome은 append-only이고 정산된 plan은 다시 정산하지 않으므로, 부분 종가로 판정한 TIME_STOP·무효화·EXIT_BEFORE_EVENT가 그대로 남아 PM에게 가는 track_record(§6.4)에 들어간다.
  - 이 상한 덕분에 `as_of`까지의 확정 봉은 실행 시점에 이미 최종값이다. 그래서 과거 날짜로 다시 돌려도 결과가 바뀌지 않는다.
- DATE가 없으면 `as_of = clock()`(§2.8)이다.

**대상**: 운영 store(`swing_store.jsonl`)에서 `bracket_for_eval`이 있고 outcome이 아직 없는 plan. ENTER, shadow(standard와 quant_only variant, degraded 포함), LLM 비-degraded NO_TRADE의 counterfactual이 모두 포함된다. `bracket_for_eval`은 점유 기록에만 있으므로(§6.2 불변식. ENTER와 shadow는 degraded여도 점유한다) (key, variant)마다 정산 대상은 많아야 하나다.

**bar walk**
- 대상 구간은 `signal_date` 다음 세션부터다. 명목 봉(`load_swing_bars`)과 지수 봉을 날짜로 정렬해 맞춘다(위치 정렬 아님).
- **KR 종목 봉은 ENTRY와 같은 규칙으로 검증한다(P4B-2).** `QuantFetchers.kr_daily`가 설정되어 있으면 종목 프레임은 `kr_bars.verify_with`가 교정하고 walk는 이 호출의 as_of에 맞춘 `adj` 프레임 위에서 돈다(지수 봉은 검증하지 않는다). `live_bars` 재조회도 같은 검증을 거친다. 대체 경로는 소스 장애다(`KrBarsUnavailableError`): 그 계획은 pending으로 남고 errors가 하나 늘며, 만료 void도 되지 않는다(§12.8 P-11). DATE 없는(또는 오늘) 운영 settle만 실시간으로 검증하고 KR 봉 저장소를 읽고 쓴다. 이전 DATE의 settle과 backtest의 settle은 저장소를 읽지도 쓰지도 않는다.
- 표기: 시가 O, 고가 H, 저가 Lo, 종가 C, 진입가 Lim, 손절 S, 목표 Tg. 슬리피지는 불리한 방향 1틱이다.
- R 계산의 c는 계획의 `c_ceil`(§3.9)이다. MANAGE의 `open_r`와 같은 값을 쓴다.

1. **corp action 검사**: 다시 받은 신호 세션 OHLC가 `brief_digest`와 1틱 넘게 다르면 `VOID_CORP_ACTION`이다.
2. **세션 1 진입**(arm-after-open, A6과 같은 모델)
   - KR 상한가 고착(O=H=Lo=C=상한)이면 `NO_FILL`.
   - stop-limit:
     - O > Lim이면 `CANCEL_GAP_UP`.
     - O ≤ S면 `CANCEL_GAP_DOWN`.
     - trigger ≤ O ≤ Lim이면 min(Lim, O+slip)에 체결.
     - O < trigger ≤ H면 min(Lim, trigger+slip)에 체결.
     - 그 외 `NO_FILL`.
   - LIMIT:
     - O ≤ S면 `CANCEL_GAP_DOWN`.
     - O ≤ Lim이면 O에 체결.
     - Lo < Lim(관통)이면 Lim에 체결.
     - 그 외 `NO_FILL`.
3. **봉 안 경로 휴리스틱**: C ≥ O면 O→Lo→H→C, 아니면 O→H→Lo→C로 본다.
   - 체결 봉과 이후 봉에서 손절과 목표를 이 경로 순서로 판정한다.
   - 손절과 목표가 같은 봉에 있고 순서가 휴리스틱에 의존하면 `ambiguous=true`로 표시한다.
   - 보수적 변형(손절 우선)도 함께 저장한다.
   - 장중 체결이면 체결 지점(trigger에 닿은 지점) 이전의 경로는 무시한다. 그래서 돌파 직전의 눌림이 −1R로 잘못 기록되지 않는다.
4. **세션마다의 판정 순서**(체결 봉 포함, 먼저 해당하는 것이 이긴다. A7의 "가장 먼저 오는 것이 이긴다"와 같다)
   1. **시가 판정**(체결 봉 다음 봉부터): KR 하한가 고착이면 매도 불가, 다음 봉으로 넘긴다. O ≤ S면 `GAP_STOP`(O−slip). O ≥ Tg면 `TARGET`(O).
   2. **장중 판정**(경로 휴리스틱, 3번): Lo ≤ S면 `STOP`(S−slip), H ≥ Tg면 `TARGET`(Tg). 체결 봉에서는 체결 이후 구간만 본다.
   3. **이 세션 종가 청산**: 다음 세션이 `exit_before` 이상이면 이 종가에 `EXIT_BEFORE_EVENT`. 아니면 이 세션이 N번째 세션(체결 세션 = 1)이면 `TIME_STOP`(이 종가, 또는 `exit_at_close=false`면 다음 시가). 이 둘은 무효화보다 앞선다. alpha-pulse가 이 세션 종가 단일가에 이미 청산하기 때문이다.
   4. **무효화**: C < invalidation이면 다음 시가에 `INVALIDATION_EXIT`. 체결 세션의 종가부터 적용한다.
5. **마지막 봉 처리**: `as_of`까지의 마지막 봉에서 "다음 세션 ≥ `exit_before`"를 판정해야 하면, 다음 평일이 `exit_before` 이상일 때만 확정한다(휴장은 다음 세션을 늦출 뿐이므로 확실하다). 아니면 판정할 수 없으므로 pending으로 둔다.
6. **결과 필드**: `exit_class`, `fill_date/price`, `exit_date/price`, `planned_r`, `realized_r`, `mae_r`, `mfe_r`, `sessions_held`, `bench_ret`, `alpha`, `ambiguous`, `conservative_r`
   - `planned_r = (exit − fill − c_ceil)/risk_per_share_plan`
   - `realized_r = (exit − fill − c_ceil)/(fill − S + c_ceil)`
   - `mae_r = (min Lo − fill − c_ceil)/risk_per_share_plan`, `mfe_r = (max H − fill − c_ceil)/risk_per_share_plan`. 구간은 체결 지점부터 청산 지점까지다: 체결 봉은 체결 이후 경로만, 장중 청산 봉은 청산 지점까지의 경로만, 종가·시가 청산이면 그 봉 전체 또는 그 시가까지를 쓴다. 예: 장중 체결한 양봉(O 72,000, Lo 70,500, H 74,000, trigger 72,400)에서 70,500은 체결 전 저점이라 MAE에 들어가지 않는다.
   - 벤치마크는 체결 세션 시가부터 청산 세션 종가까지다. 체결 전 야간 갭을 포함하지 않는다.
   - NO_FILL과 CANCEL은 R = 0이다. 승률에서는 빼고 계획당 기대값에는 넣는다.
7. **미완료 처리**: 구간이 아직 다 거래되지 않았거나 5번에서 판정할 수 없으면 pending으로 남긴다.

이 bar walk는 P1에서 구현한다. quant-only shadow 계획도 같은 방식으로 채점해 기준선을 만든다.

### 6.4 PM에게 주는 실적 (`track_record` 섹션, 코드로 렌더)

```
SWING TRACK RECORD (code-computed from simulated plan outcomes settled by {as_of}; small samples are noise):
- BREAKOUT: n=12 settled (9 filled, 4 executed) — win 44%, expectancy +0.21R per filled plan, +0.16R per plan, time-stop 33%, ambiguous 1
- PULLBACK: n=5 settled (3 filled, 0 executed) — …
- This ticker, last 3: 2026-09-11 BREAKOUT B1 STOP -1.02R in 2 sessions; …
QUANT-ONLY BASELINE (same rules, no LLM review; not decisions of this desk):
- BREAKOUT: n=20 settled (14 filled) — …
```

- **집계 범위**: 운영 store의 variant `standard`, `claims_key = true`, `eval_source ∈ {ENTER, SHADOW}`인 plan만 센다. 키마다 하나다. "executed"는 그중 `eval_source = ENTER`의 수다.
  - degraded ENTER와 degraded shadow도 점유하므로 함께 들어간다(§6.2). 그래서 shadow 기간(P2, 그리고 P3까지의 US)의 통계와 executable 기간(P3 KR)의 통계가 같은 표본 규칙을 따른다.
- 백테스트 셀(track_record를 받는 Advocate, Skeptic, Trader, CIO)은 자기 실행 store의 실적을 본다. 같은 규칙을 셀의 `as_of` 시점에 적용하므로, 날짜 순서로 종목을 가로지른 실적이다. 백테스트는 운영 store를 읽지 않는다(§6.6).
- quant-only(variant `quant_only`)는 같은 형식의 별도 블록으로만 보인다. 같은 브래킷을 고른 quant-only와 LLM 결과가 한 통계에 두 번 들어가지 않는다.
- COUNTERFACTUAL은 실적 통계에 넣지 않는다. 기회비용 지표(§6.6, CIO NO_TRADE counterfactual 기대값)에만 쓴다.
- point-in-time 조건: `exit_date ≤ as_of`.
- **같은 수준 재시도 이력**(P4B-1, 설계 2026-10-16 §5.5): 오늘 밤 셋업이 하나 이상이면 위 실적 블록 뒤에 코드가 붙인다. 셋업이 없으면(NOT_EVALUATED, NO_SETUP) 블록도 없다.

```
SAME-LEVEL RETRIES (code-computed: this ticker and variant, the same setup kind with an entry level within 0.25 ATR of tonight's, signal sessions in the last 20 weekdays; only plans with a scored bracket are listed -- entered, shadow, or a NO_TRADE scored as a counterfactual -- so gate refusals, degraded refusals and REVIEWs are not; outcomes only of plans that were taken, never counterfactuals; each row names its own entry level, tonight's are in the setup's parentheses):
- S1 BREAKOUT (tonight: E1 trigger 72,400): 2026-09-16 SHADOW (VALIDATOR: ENTRY_DISABLED) B1 at trigger 72,400 TARGET +1.20R in 3 sessions; 2026-09-15 NO_TRADE (PM: PM_REGIME) B2 at trigger 72,950; 2026-09-14 ENTER (PM) B1 at trigger 71,850 pending
```

  - **선택**(`store.prior_entry_plans`, 실적과 같은 store 뷰): 그 실행의 store(운영이면 운영 store, 백테스트면 run store)에서 mode `entry`, 같은 종목, 같은 variant, `claims_key = true`, `bracket_for_eval`이 있고, 신호 세션이 오늘 밤 신호 세션보다 1 … `SAME_LEVEL_LOOKBACK_SESSIONS`(20) 평일 앞선 plan 기록이다. 최신순이다. 점수가 매겨진 bracket이 있는 plan만 남으므로 ENTER, shadow, 그리고 counterfactual로 채점된 NO_TRADE만 들고, 게이트 거절·degraded 거절·REVIEW는 빠진다. 읽을 수 없는 기록(키, 날짜, `bracket_for_eval["entry"]`, outcome)은 건너뛴다. 그래서 망가진 줄이 entry 실행을 멈추지 않는다.
  - **대조**(`brief.same_level_retries`): 셋업마다 같은 셋업 종류이고, 진입 종류가 같은 진입의 수준(`BUY_STOP_LIMIT`은 trigger, `LIMIT`은 limit)과 기록의 수준 차이가 `SAME_LEVEL_TRIGGER_ATR`(0.25) × ATR14 이하인 행만 보인다. ATR이 유한하지 않거나 행의 수준이 숫자가 아니면 아무것도 맞지 않는다(`none`).
  - **행과 셋업 줄의 수준**(P4B1-13a): 셋업 줄의 괄호는 `(tonight: …)`로 오늘 밤 진입 수준만 보인다. 각 행은 bracket id 뒤에 자기 진입 수준을 셋업 줄과 같은 말로 `at trigger {가격}`(`BUY_STOP_LIMIT`) 또는 `at limit {가격}`(`LIMIT`)으로 적는다. 헤더도 행마다 자기 진입 수준이 있고 오늘 밤 수준은 셋업 괄호에 있다고 밝힌다. 그래서 CIO가 오늘 밤 수준을 과거 plan에 붙이지 않는다. 수준이 유한한 숫자가 아닌 행은 대조에서 이미 빠지지만, 렌더는 그래도 `at {말} n/a`로 끝나고 예외를 내지 않는다.
  - **결과**: ENTER와 SHADOW 행에만 붙는다. counterfactual 결과는 보이지 않는다. 정산은 `exit_date ≤ as_of`의 KST 날짜일 때만 `{exit_class} {R} in {n} sessions`(R은 실적과 같은 `planned_r`, 없으면 0)이고, `VOID`는 outcome 기록의 `as_of`가 오늘 밤 `as_of` 이전일 때만 `void`다(무효는 보유 창 뒤 10평일에 정해지므로, 그보다 늦은 무효는 `--historical`에서 미래 정보다). 그 밖(outcome 없음, 더 늦은 `exit_date`, 더 늦은 무효, PENDING)은 `pending`이다.
  - 기준값 둘은 `SwingRules` 밖의 `rules.py` 모듈 상수다(§3.15). `rules_hash`는 그대로다.
- **LLM이 쓴 교훈과 shadow NO_TRADE 회고는 프롬프트에 넣지 않는다.**
- 셋업 유형별 정산이 n ≥ 30이 되고 사용자가 옵트인하기 전까지는 코드 통계만 넣는다. 실행 쪽 PM이 교훈을 통해 표류하는 경로를 막기 위해서다.

### 6.5 Reflector (P4)

- 결정론적 outcome을 먼저 기록하고, reflection은 best-effort다. 실패하면 `""`이고 정산 상태에 영향을 주지 않는다. 장기 쪽은 반대로 reflection 오류가 정산을 pending에 머물게 한다(`settlement.py:107-120`).
- 프롬프트의 결과 줄은 코드가 렌더하고 None은 "n/a"로 쓴다. 숫자 format spec에 None이 들어가는 TypeError를 원천 차단하기 위해서다.
- 정산 1회당 reflection 수에 상한을 둔다.

### 6.6 백테스트·지표 (P4A, `backtest.py`, `swing_main.py backtest`)

```
python swing_main.py backtest TICKER[,TICKER…] --start DATE --end DATE [--llm] [--trace {0,1,2}]
```

- **명령**: 운영자 전용이다. alpha-pulse는 부르지 않는다.
  - DATE는 YYYYMMDD 또는 YYYY-MM-DD다(§2.8 6단계의 파서).
  - TICKER 목록은 인자 하나를 `,`로 나눈다. 빈 항목이나 두 번 나온 티커는 rc 3 `TICKER_INVALID`이고, 각 티커는 시장 규칙(§5.7)을 따른다. 요청은 티커를 정렬해 둔다.
  - `--quant-only`, `--historical`, `--dev`, 위치 인자 DATE는 없다(rc 2). 입력 검사 순서와 rc 3은 §2.8의 `backtest` 문단, stdout과 rc는 §5.7을 따른다.
- **격자**
  - [start, end]의 모든 달력 날짜를 swing 소유의 사본으로 만든다. 장기 `iter_grid`의 달력 순회를 복사한 것이다(그 함수는 프로세스 TZ의 `date.today()`를 읽는다, §2.2). 그중 평일만 남긴다.
  - 종목마다 벤치마크 지수 프레임을 `historical_as_of(start)`에서 한 번 읽는다. `L(d)`는 그 프레임에서 `confirm_time ≤ historical_as_of(d)`인 마지막 세션이다. `L(d)`가 있고, 그 종목이 직전에 남긴 날짜의 `L`과 다를 때만 d를 남긴다. KR은 KRX 지수 세션이고, US는 d 21:30 KST까지 확정된 새 SPY 세션이다. 그래서 US 월요일 휴장 다음의 KST 화요일은 빠진다.
  - 날짜는 종목들의 합집합을 오름차순으로 돌고, 한 날짜 안에서는 종목을 정렬 순서로 돈다. 장기 `backtest.py`는 종목 우선이지만, 여기서는 종목 간 교차 실적(§6.4)이 시간 순서를 지켜야 하므로 날짜를 먼저 돈다.
  - 격자가 비면 실행 파일만 쓰고 셀 0개로 rc 0이다.
  - 격자의 날짜도 §2.8 6단계의 historical 규칙(`날짜 21:30 KST ≤ clock()`)을 따른다. `--end`가 이를 어기면 rc 3 `DATE_INVALID`다. 그래서 마지막 셀이 진행 중인 세션의 부분 봉을 확정 봉으로 읽지 않는다.
- **셀**은 (날짜, 종목, variant)다.
  - 기본값은 `quant_only`만 돈다(`RunFlags(off, quant_only, historical)`). `--llm`이면 `quant_only` 셀을 먼저, 그다음 `standard` 셀(`RunFlags(off, historical)`)을 돈다.
  - 모든 셀의 live level은 `off`다. env 값은 검증만 한다. env의 book은 읽지 않는다. 그래서 결과가 운영자의 env에 따라 달라지지 않는다.
  - 셀의 `as_of`는 날짜 21:30 KST(`historical_as_of`)다. US 셀은 KST 날짜 d에 US d − 1을 분석하므로, 첫 US 신호 세션은 `--start`보다 앞선다.
  - 셀마다 그 종목의 `news_region`을 넣은 `run_config` 안에서 돈다.
- **정산 주기**: 남긴 날짜마다 그 날짜의 셀 전에(셀이 모두 완료된 날짜에도) 실행 store를 `historical_as_of(d)`에서 정산한다. 그래서 중단 뒤 재개한 실행과 한 번에 끝낸 실행이 같은 `as_of`로 같은 outcome을 쓴다. 마지막 날짜 뒤에 `clock()`에서 한 번 더 정산한다. 그래도 pending인 plan은 센다.
- **`ALREADY_IN_SWING`**: 날짜의 정산 뒤, 실행 store에 그 종목·variant의 plan 가운데 `eval_source`가 ENTER 또는 SHADOW이고 아직 outcome이 없는 것이 있으면 그 (종목, variant) 셀을 건너뛴다. 원장 줄의 detail은 처음 막은 `plan_id`다.
  - COUNTERFACTUAL plan은 막지 않는다.
  - 시뮬레이션 book은 없다. ENTRY_PENDING·SLEEVE_FULL·HEAT_FULL·CAPABILITY_NOT_DECLARED는 생기지 않는다(§3.10).
  - 날짜 우선 순회와 정산 우선 규칙 때문에 "pending"은 "열려 있거나 아직 체결되지 않음"을 뜻한다. 기간이 겹쳐 서로 상관된 셀이 생기지 않는다.
- **완료와 재개**(앞으로만)
  - 실행 store에 그 종목·variant·`plan.trade_date`의 entry plan 기록이 있거나(점유 여부와 상관없이, ALREADY_DECIDED 포함) `cells.jsonl`에 그 셀의 줄이 있으면 셀은 완료다. 완료한 셀은 다시 돌지 않는다(REVIEW 셀도 재시도하지 않는다).
  - 완료한 백테스트를 다시 돌리면 캐시된 봉으로 격자를 다시 만들고 정산만 하고(마지막 정산은 새 시계에서) 요약 파일을 다시 쓴다. plan 기록은 늘지 않는다. 남은 셀이 없는 KR 종목은 DART를 사전 조회하지 않고, 남은 `standard` 셀이 없으면 LLM 클라이언트도 만들지 않는다.
  - 격자는 호출마다 지금의 지수 프레임으로 다시 만든다. 첫 실행 때 없던 지수 세션이 나중에 생겨, 실행 디렉터리가 이미 담은 결과(가장 늦은 plan·원장 날짜의 21:30 KST, 또는 그보다 늦은 outcome `as_of`)보다 앞선 날짜에 아직 결정하지 않은 셀이 생기면, 그 셀의 pending 집합은 point-in-time이 아니다(그 뒤에 정산된 plan이 그 날짜에 열려 있었다는 것이 보이지 않는다). 그래서 사전 조회와 정산을 포함해 아무것도 하기 전에 `[swing error] backtest: run <backtest_id> already holds results after <date> (the grid changed); delete it to start afresh`(그 date는 아직 결정하지 않은 가장 이른 셀의 날짜다)를 남기고 rc 1로 멈춘다. 실행 디렉터리를 지우고 다시 시작한다.
  - `cells.jsonl`에서는 이 실행의 줄만 센다. `backtest_id`가 이 실행의 것이고, 티커가 요청에 있고, 날짜가 [start, end] 안이고, variant가 요청이 도는 것이고, 상태가 원장 상태(`C.BACKTEST_CELL_STATUSES`)인 줄이다. 형식은 맞지만 그 밖인 줄(복사했거나 손으로 고친 원장)은 셀을 완료로 만들지도, 셀 수나 위의 "이미 담은 결과"에 들지도 않는다. 호출마다 한 번 stderr에 `[swing error] backtest: cells.jsonl: <n> lines not of run <backtest_id> ignored (lines <처음 10개의 줄 번호>)`로 남긴다(더 있으면 번호 뒤에 `, ...`를 붙인다).
  - 실행 잠금 안에서 맨 먼저 기존 `manifest.json`을 요청의 identity와 `backtest_id`에 맞춰 본다. 같은 객체가 아니거나(고친 manifest) 읽을 수 없으면(JSON이 아니거나 객체가 아님) 아무것도 하기 전에 `[swing error] backtest: run <backtest_id> has a manifest.json that is not its identity (edited or unreadable); delete it to start afresh`를 남기고 rc 1로 멈춘다. 요약의 identity(`backtest_id`, `tickers`, `start`, `end`, `llm`)는 엔진이 넘긴 요청에서 온다. 그래서 요약이 stdout 줄과 다른 실행을 말하지 않는다.
  - 실행 디렉터리를 지우면 처음부터 시작한다.
  - 실행 잠금(`<run_dir>/.lock`에 non-blocking `flock`)을 다른 프로세스가 잡고 있으면 rc 1이다(`[swing error] backtest: run <backtest_id> is in progress (lock held)`).
  - 셀 실행, 사전 조회, 격자, 정산, 요약에서 빠져나온 예외는 stderr에 `[swing error] backtest: <ticker 또는 -> <date 또는 -> <ExceptionType>`을 남기고 rc 1이다. 완료한 셀은 남고, 재개가 이어 간다.
- **`--llm` 경로**
  - KST 격자 날짜가 `RULES.llm_backtest_min_date`(2026-07-01, 모델 학습 컷오프) 이전인 `standard` 셀은 조회 전에 거부한다. fetch도, 클라이언트도, plan도 없고 원장 줄 `CONTAMINATED_PRE_CUTOFF`(detail "before 2026-07-01")만 남긴다. 그 날짜의 quant 셀은 돈다. 거부한 셀이 있으면 stderr에 개수를 한 줄 남긴다. rc 3은 아니다. 단독 `entry --historical`은 바뀌지 않는다(컷오프 이전 날짜의 결과는 오염된 것이다).
  - 컷오프 이후의 날짜에 아직 돌지 않은 `standard` 셀이 하나라도 있으면 첫 날짜 전에 standard 워크플로를 만든다. 그래서 ADC·GCP 설정이 없으면 셀을 돌기 전에 rc 1이다. 모두 컷오프 이전이거나 남은 `standard` 셀이 없으면 클라이언트를 만들지 않는다.
  - 새로 돈 `standard` 셀이 연속 `BACKTEST_LLM_ERROR_BREAKER`(3)개 `LLM_ERROR` miss가 있는 REVIEW로 끝나면 실행을 멈춘다(rc 1, `[swing error] backtest: LLM_ERROR circuit open after 3 cells`, stdout과 요약 없음). 다른 결과의 standard 셀은 횟수를 0으로 되돌리고, quant 셀과 건너뛴 셀은 횟수를 건드리지 않는다. 재개는 다음 셀부터 이어 간다.
  - 셀은 자기 실행 store의 실적을 본다(§6.4). 같은 수준 재시도 이력도 그 run store에서 온다.
  - 재시도 기준값 `SAME_LEVEL_TRIGGER_ATR`(0.25)·`SAME_LEVEL_LOOKBACK_SESSIONS`(20)은 standard 셀의 입력을 바꾸므로 `rules.backtest_constants()`에 들고, `backtest_id`·`manifest.json`·요약의 `constants`에 기록된다(§6.1, §3.15).
  - LLM과 quant_only의 비교는 컷오프 이후 두 variant가 모두 plan을 낸 셀과 realtime forward shadow 결과로만 한다. standard 셀이 REVIEW로 끝났거나 단계가 결정하지 않은 셀은 그 비교에서 빠진다(아래 '정의').
- **타임아웃**: alarm은 runner가 소유한다. 셀마다, 그리고 격자와 KR 종목마다의 사전 조회 전에 `RULES.run_timeout_s["entry"]`(1200초)로, 날짜마다의 정산 전과 마무리의 세 단계(마지막 정산, 무작위 기준선, 요약) 앞마다 `["settle"]`(900초)로 다시 건다. 타임아웃이면 `SWING_TIMEOUT backtest exceeded <n>s`를 쓰고(실패한 DART memo를 다시 조회하던 중이면 끝에 ` (DART retry)`를 붙인다), 셀이 돌던 중이면 `CELL_TIMEOUT` 원장 줄(detail `exceeded <n>s`)을 lock 없이 `O_APPEND` 한 번으로 남긴 뒤 `os._exit(1)`로 끝난다(rc 1). 재개는 그 셀을 완료로 본다. 실행 전체의 상한은 없다.
- **리포트**: `<run_dir>/reports/<SAFE_TICKER>_<trade_date>_<variant>/`. 리포트를 쓴 뒤 기록 전에 중단된 셀의 고아 디렉터리가 있으면, 다음 실행은 `-2` … `-1000`을 붙인다. 상태로그는 `<run_dir>/state_logs/` 아래에서 기존 이름 규칙을 쓴다(`--llm`에서 한 셀의 두 variant는 `-2` 접미로 갈린다).
- **소스**: 실행마다 프로세스 안의 memo 하나를 쓴다.
  - Naver basic, KOSCOM 공지 페이지, 뉴스 페이지는 응답을 그대로 memo한다(이 URL들은 `as_of`를 싣지 않으므로 같은 요청은 같은 응답이다). 실패는 저장하지 않으므로 다음 셀이 다시 조회한다. 빈 응답과 형식이 다른 응답도 저장하지 않는다(basic은 비어 있지 않은 객체, 공지·뉴스 쪽은 비어 있지 않은 목록만 저장한다). 그래서 일시적인 빈 쪽이 실행 전체의 "공지 없음"이 되지 않는다. 수급 trend는 셀마다 실제로 조회한다.
  - US 실적일과 종목 식별은 종목마다 한 번 조회한다(`is_past`는 셀마다 다시 계산한다). 예외는 저장하지 않는다.
  - DART B·I는 격자 전에 아직 돌 셀이 있는 KR 종목마다 범위 조회를 한 번 한다(B [first − 60일, last], I [first − 730일, last], 100건짜리 페이지를 최대 `BACKTEST_DART_MEMO_MAX_PAGES`(20)쪽, quant 예산 밖). 셀마다 자기 창으로 자르고 실시간 상한을 흉내 낸다: 창 안 공시가 500건(`dart_page_count × dart_max_pages`)을 넘으면 최신 500건으로 PARTIAL, 잘린 memo에서 가장 오래된 날짜 이전에서 시작하는 창은 PARTIAL이다. 예외나 UNAVAILABLE로 끝난 memo는 날짜마다 그 날짜의 정산 전에 한 번 다시 조회한다. 다만 다시 조회한 memo가 전송 실패(연결 오류나 시간 초과, 실패 종류 HTTP)로 UNAVAILABLE이 되면 그 날짜에는 남은 memo를 더 조회하지 않는다. OpenDART에 닿지 않으면 조회마다 시간 초과와 backoff를 다 쓰므로, 실패한 memo를 모두 다시 조회하면 정산 alarm(900초)을 넘겨 재개가 매번 첫 정산에서 멈추기 때문이다. 남은 memo는 저장된 그대로 그 날짜의 셀에 돌아가고(fail-closed, `DISCLOSURES_UNVERIFIED`) 다음 날짜에 다시 조회한다. 멈춘 날짜는 stderr에 `[swing error] backtest: <ticker> <date> DART HTTP: retries stopped for this date (<n> failed lists kept until the next date)` 한 줄을 남기고 실행은 이어 간다. 범위 밖 셀은 실제 조회로 돌아간다.
  - 봉은 지금의 swing 캐시(`<swing_cache>/bars`)에서 온다. KR 종목 봉은 종목마다 한 번 받은 Naver 묶음(일봉 목록·차트)으로 셀마다 같은 교정을 거친다(`BacktestSources`가 `kr_daily`를 감싼다; 기본 fetchers에 `kr_daily`가 없으면 감싸지 않는다). 묶음은 목록이 완전하고 차트가 있을 때만 남기고, 불완전한 묶음과 예외는 그 호출에만 쓴다(R-79). 분봉 범위도 저장소도 쓰지 않으므로 2026-09-14 이후 세션은 범위 칸이다. `SWING_STATS`의 `requests`에 카운터 `naver_daily`가 더해졌다(한 번이 여러 Naver 요청일 수 있다).
  - 실제 요청 수는 `SWING_STATS`의 `requests`에 남는다.
- **historical 입력 규칙**
  - KR 뉴스: OK 조회가 창 시작에 닿지 못한 채 `news_max_pages`(5)쪽을 다 쓰면 `sources.news = PARTIAL`이다(realtime은 그대로). quant-only 셀도 뉴스를 조회한다(단독 `entry --historical --quant-only`와 `plan_id`가 같아야 한다).
  - KOSCOM 공지: realtime이 아닌 ENTRY는 최대 `HISTORICAL_NOTICE_MAX_PAGES`(10)쪽까지 넘긴다(§3.5). 그래도 닿지 않는 셀은 NOTICES_UNVERIFIED이고, 요약이 종목별로 센다.
  - US 뉴스: realtime이 아닌 빌드의 창은 `as_of`의 ET 날짜 전날에서 끝나고 폭은 같다(§3.1). 셀의 `as_of`(d 21:30 KST)는 US d 세션, 즉 진입 세션보다 앞서므로 d에서 끝나는 날짜 단위 창은 Catalyst·Critic·PM에게 진입 세션의 기사를 넘긴다. `sources.news`는 그대로 NOT_PIT이다(지금의 yfinance 목록이다). realtime은 그대로다.
  - US 기대 마지막 세션: historical US ENTRY는 `as_of`에서 확정된 지수 프레임의 마지막 세션을 기대한다(NYSE 휴장표는 2026–2027만 덮는다). US MANAGE와 realtime은 평일 규칙을 그대로 쓴다.
  - 지정·정지는 PIT 소스로만 판정한다: `datetime ≤ as_of`인 KOSCOM 공지, `as_of` 이전 DART 거래소 공시(I), 거래량 0 봉. 그 소스가 창을 덮지 못하면 realtime과 같이 차단한다(NOTICES_UNVERIFIED, DISCLOSURES_UNVERIFIED).
  - 기대 마지막 세션은 `as_of` 시점 지수 봉으로 정한다(§3.2).
  - KR 잠정실적 추정 창은 `as_of` 이전 공시만으로 계산한다.
  - historical 실행은 executable이 될 수 없으므로(§2.8) 이 완화가 실주문에 닿지 않는다.
- **비-PIT 라벨**(`C.BACKTEST_PIT_LABELS`, 요약의 `pit_labels`. 정보용이고 결정을 바꾸지 않는다. plan마다의 `sources`는 지금처럼 kr_quote NOT_PIT, US news NOT_PIT, `SENTIMENT_NOT_PIT`에 KR 뉴스 PARTIAL만 더한다)
  - `SENTIMENT_STUB`(standard plan이 있을 때): sentiment는 스텁이다(경고 `SENTIMENT_NOT_PIT`, miss도 티어 강등도 아니다, §4.4.3). realtime과 다른 구성이다.
  - KR plan이 있을 때: `KR_QUOTE_TIME_FIELDS_UNUSED`(Naver basic의 시점 필드인 정지 상태, 시간외 가격, `localTradedAt`을 쓰지 않는다. `sources.kr_quote = NOT_PIT`, 경고 `KR_STATUS_NOT_PIT`이고 차단 사유가 아니다), `DART_DATE_GRANULAR`(DART 공시는 날짜 단위라 같은 날 21:30 이후에 제출된 공시가 섞일 수 있다. 또 나중에 철회된 공시는 지금의 목록에서 `rm`의 '철'로 빠지므로, 철회 전 날짜의 셀에서도 보이지 않는다), `FLOW_D_ROW_UNMODELLED`(Naver 수급의 D행이 그 시점에 있었는지 모델링하지 않는다), `KOSCOM_BATCH_STAMPS`(KOSCOM 공지의 시각은 대부분 게시 시각이 아니라 일괄 기록 시각이라, D 21:30 셀에 D 21:30 이후의 공지가 섞일 수 있다), `KRX_RULES_CURRENT`(지금의 KRX 호가표 — 2023-01 이후 통합, `ticks.py:17` — 와 지금의 ±30% 가격제한 `KRX_LIMIT_PCT`를 모든 날짜에 적용한다. 가격제한은 2015-06-15 이전에 ±15%였다(일반 지식이고 KRX 문서로 확인하지 않았다). 그래서 오래된 KR 셀은 LIMIT_LOCKED, F1 가격제한 검사, off-tick 이력을 잘못 판정할 수 있다).
  - `US_EARNINGS_HINDSIGHT`(US plan이 있을 때): US 실적일은 지금 조회한 목록이다.
  - 항상: `SPLIT_BACK_ADJUSTED`(봉은 지금 공개된 자료로 소급 조정한 값이다. US와 대체 경로의 KR은 Yahoo의 소급 조정 봉이고, 검증된 KR은 나중에 공개된 Naver 자료로 고친 원주가를 각 셀의 신호 세션 기준으로 수정한 as-of 수정 계열이다. 라벨 수는 그대로다), `SURVIVORSHIP`(지금 고른 종목만 돈다), `MANAGE_NOT_SIMULATED`(MANAGE는 시뮬레이션하지 않는다. 정산은 진입 브래킷만 걷는다), `SLEEVE_CAPS_NOT_SIMULATED`(슬리브 한도를 시뮬레이션하지 않는다).
- **지표(`summarize_swing`)**: 실행 디렉터리의 파일만 읽는 순수 함수다(fetch·시계·env 없음). 운영 store 파일도 읽기 전용으로 받는다.
  - 규모와 결정: n_plans, `decided_by`·사유별 NO_TRADE 수, 단계별 거부율
  - 체결과 결과: fill rate, 승률(체결 기준), 평균 이익과 손실(계획 R)
  - 기대값: 체결당 기대값과 계획당 기대값(NO_FILL = 0), profit factor
  - 경로: MAE·MFE의 p50과 p90, 청산 유형 비율(target, stop, gap, time, event, invalidation), 평균 보유 세션
  - 성과: 평균 alpha, `risk_bps`로 가중한 슬리브 % PnL(티어 효과 평가용)
  - 견고성: ambiguous 비율, 보수적 판정과 휴리스틱 판정의 차이
  - 기회비용: CIO(PM 단계)의 NO_TRADE counterfactual 기대값(§6.2). Setup, Trader, Critic은 권고라 단계가 아니다(P4B-1).
  - 권고 대 CIO(`recommendations`, standard만, `summary_version` 2): CIO가 결정한 plan(수락, 또는 `decided_by` PM의 NO_TRADE)마다 저장된 `recommendations` 기록(§6.2)의 Setup `overall_grade`, Trader `decision`, Critic `verdict` 값별로 `n`, CIO가 진입한 수(`cio_enter`)와 거절한 수(`cio_no_trade`), 진입한 plan의 성과(`entered`, 평가된 ENTER·SHADOW)와 거절한 plan의 성과(`declined`, COUNTERFACTUAL)를 보인다. 값은 계약 순서대로 모두 싣는다(`SETUP_GRADES`, `TRADER_DECISIONS`, `CRITIC_VERDICTS`). `recommendations` 기록이 없는 이전 기록은 `unrecorded`로만 센다.
  - 기준선: quant_only, 무작위 진입(같은 종목·같은 브래킷 규칙·seed 고정 무작위 날짜)
  - 체결 표본이 n < 30이면 경고한다(`small_sample`).
  - **정의**: `n_plans`는 ALREADY_DECIDED와 book 전용 거부를 뺀다. VALIDATOR·QUANT_ONLY shadow는 통과로 센다. VALIDATION_FAILED와 RUNNER plan은 단계에 넣지 않는다. 승은 `planned_r > 0`이다. 손실 체결이 없으면 profit factor는 null이다. MAE p90은 `mae_r`의 10번째 백분위수(선형, type 7)다. plan마다 슬리브 PnL = `min(risk_bps, max_position_bps × risk_per_share / limit_price) × R`(A5). `small_sample` = `n_filled < BACKTEST_SMALL_SAMPLE_FILLS`(30). Decimal로 계산하고 소수 넷째 자리에서 half-even으로 반올림한다. 단계별 퍼널은 코드 게이트와 CIO(`PRE_GATE`, `RISK_GATE`, `PM`)다. 역할 노드가 끝낸 REVIEW는 그 노드가 멈춘 게이트(`SETUP_ANALYST`·`TRADER`는 `PRE_GATE`, `RISK_CRITIC`은 `RISK_GATE`)의 `review`로 센다. 더는 결정하지 않는 역할의 이전 NO_TRADE는 단계에 넣지 않는다(`unstaged`). counterfactual 기대값은 `decided_by`가 PM인 NO_TRADE의 것만이다(서로 겹치고 상관된 표본이라고 표시한다). LLM과 quant의 비교는 컷오프 이후 두 variant가 모두 plan을 낸 셀만 쓴다. 그중 standard 기록이 평가되는 수락(ENTER·SHADOW)도, 단계가 결정한 NO_TRADE도 아닌 셀은 비교에서 빠진다(`paired.cells`, `llm_took`, `llm_declined`, `standard` 어디에도 들지 않는다). REVIEW(LLM_ERROR, `*_MISS`, LLM_BUDGET_EXCEEDED), ALREADY_DECIDED 답, book 코드만의 Pre-Gate 거부, 단계에 넣지 않는 VALIDATION_FAILED·RUNNER plan이 그렇다. 장애는 선택이 아니고 REVIEW 셀은 재시도하지 않으므로, 이를 거절로 세면 `llm_declined`가 quant 평균 쪽으로 끌린다. 그래서 `llm_declined`는 standard funnel의 단계가 결정한 NO_TRADE 옆의 quant 수락만이다. 빠진 셀은 standard 블록(REVIEW 사유별 수 등)에 그대로 남는다. 요약의 R은 모두 계획 R(`planned_r`)이다. settle이 함께 남기는 `realized_r`(실제 체결가 기준 R, §6.3)는 outcome 기록에만 있다. 시장별 블록은 없다: KR과 US를 한 번에 돌리면 `evaluated`·`by_setup`·`by_tier`가 두 시장을 합쳐 세므로, 시장별 수치는 시장마다 따로 돌린다.
- **무작위 진입 기준선**: (종목, 셋업 종류)마다 `BACKTEST_RANDOM_DRAWS_PER_PLAN`(3) × 그 종목·종류의 정산된 quant-only SHADOW plan 수만큼 날짜를 뽑는다.
  - 후보는 그 종목이 남긴 날짜 d마다의 신호 세션 s다. s는 `historical_as_of(d)`까지 확정된 마지막 벤치마크 세션이다(KR은 d, US는 d 전의 US 세션, §6.6 셀). 그 가운데 s에 종목 봉이 있고 `holding_window(s, time_stop)[1] ≤ --end`인 것만 남긴다. `sha256("<seed>|<ticker>|<kind>|<s>")`(`BACKTEST_RANDOM_SEED` 20261006) 오름차순으로 비복원 추출한다(기간 겹침은 허용한다).
  - 브래킷의 프레임은 `confirm_time(s)`에서 자른다. US 세션은 다음 날 05:00 KST 이후에 확정되므로 `historical_as_of(d)`의 d를 그대로 쓰면 US 후보가 하나도 남지 않는다.
  - 브래킷은 셋업 없는 메뉴에 pullback-E1 진입을 넣어 `brackets.build_menu` + `gates.check_bracket_ctx`로 만든 standard 티어의 B1이다. 이벤트와 무효화는 없다. 메뉴가 비면 `no_bracket`으로 세고 다음 순위의 날짜를 쓴다.
  - 신호 세션의 고가나 종가가 0 이하이거나, 신호 세션부터 보유 창 끝(`holding_window(s, time_stop)[1]`)까지의 종목·벤치마크 봉에 유한한 양수가 아닌 가격이 있어도 `no_bracket`이다(NaN은 시뮬레이션이 빠진 봉으로 다루므로 여기에 들지 않는다). 그래서 정지일 행(시가·고가·저가 0) 하나나 inf 하나가 호출마다 rc 1이 되지 않는다(셀과 정산은 이미 그런 행을 견딘다). 채점은 두 프레임을 신호 세션부터 읽고, 보유 창 뒤의 첫 그런 봉 앞에서 자른다. 그 봉까지 걸어야 하는 plan은 pending으로 남고, 그런 봉이 없으면 점수는 그대로다.
  - 마지막 정산의 `as_of`에서 `simulate_plan`으로 채점한다.
- **파일**: `summary.json`(정렬한 키, 들여쓰기 2, `allow_nan=False`), `summary.md`(등급 단어 줄 `TIER_WORDS_LINE`으로 끝나고 "rating"이라는 낱말이 없다), `random_baseline.jsonl`. 모두 원자적으로 쓴다(§6.1 백테스트 트리).
- **운영 규칙**: §7.4(별도 OpenDART 키, 야간 배치 시간 밖, `--llm`은 운영 시간 밖이나 다른 GCP 프로젝트).

---

## 7. 격리·운영 안전

### 7.1 불변식

| # | 불변식 |
|---|---|
| I1 | swing 이전부터 있던 파일(기준 커밋 `SWING_BASELINE = 1621a91`, swing 직전의 prod)은 수정하지 않는다. 기존 Python 파일, `main.py`, `pyproject.toml`, CI 설정이 모두 여기에 든다. 그중 바꾸는 파일은 CLAUDE.md, docs/INTEGRATION.md, CHANGELOG.md 셋뿐이다. swing 단계가 새로 만든 파일은 이후 단계에서 자유롭게 바뀐다(§7.2(4)) |
| I2 | `tradingagents/swing/**`, `dataflows/swing_*.py`, `swing_main.py`, `tests/swing*`, `scripts/smoke_swing_vertex.py` 밖의 어떤 파일도 swing 모듈을 import하지 않는다. 따라서 `main.py`의 import 폐쇄는 바뀌지 않는다. smoke 스크립트는 swing이 고정한 값을 그대로 쓰려고 `tradingagents.swing.config`를 import할 수 있다 |
| I3 | swing은 `set_config`를 호출하지 않는다. 설정을 읽는 경로는 모두 `run_config(run_cfg)` 안에서 돈다. 정산과 리포트도 마찬가지다 |
| I4 | swing은 장기 파일을 열지 않는다. 대상: 메모리 로그, `<lt_results>/reports`, `TradingAgentsStrategy_logs`, `<lt_cache>/checkpoints`, `*-YFin-data.csv`, `<lt_cache>/opendart_corpcode.zip`(§6.1) |
| I5 | swing의 stdout 문법은 장기 문법과 교집합이 없다(§5.7 guard) |
| I6 | swing 설정은 caller 환경 스냅샷의 화이트리스트에서만 읽는다(§7.3) |
| I7 | 계좌·포지션 정보는 Swing PM과 Position Reviewer 프롬프트에만 들어간다. 장기 `TRADINGAGENTS_POSITION_CONTEXT`는 어떤 swing 프롬프트에도 나타나지 않는다 |
| I8 | `--dev`가 아닌 실행(realtime과 historical 모두)은 HOME에 아무것도 쓰지 않는다. swing_root와 swing_cache가 env에서만 오고(없으면 rc 3), yfinance 자체 sqlite 캐시도 다른 yfinance 사용보다 먼저 `<swing_cache>/yfinance`로 옮긴다(§3.1, §2.8 5단계). fake 레이어는 yfinance를 대체하므로, 이 이동은 fake 실행 비교가 아니라 호출 순서 spy와 새 HOME subprocess로 따로 검사한다 |

### 7.2 장기 경로가 바뀌지 않았다는 증명

1. **기존 계약 테스트**
   - `tests/alphapulse_contract` 전체를 수정 없이 3.11과 KST에서 통과시킨다(`TZ=Asia/Seoul python3.11 -m pytest`). 병합 전 필수다.
   - pyproject sha256 테스트도 그대로 통과해야 한다.
2. **배포 검사**
   - 기존 walk(`_deploy_helpers.py:83-87`, deploy_contract 398-425)가 새 `tradingagents/**` 모듈을 자동으로 포함한다. 3.11 문법, 오프라인 import(네트워크·차단 import), 선언된 의존성 검사가 그대로 적용된다.
   - 단, 기존 walk는 **파일 쓰기를 검사하지 않는다.** `writes == []` 단언은 `main.py` import 집합에만 있다(deploy_contract 359-393). 그래서 `tests/swing_contract`에서 `dh.run_probe`를 모든 `tradingagents.swing*`, `tradingagents.dataflows.swing_*` 모듈과 `swing_main`에 대해 돌리고, 쓰기·네트워크·프로세스 생성이 모두 0임을 단언한다.
   - 기존 walk 범위 밖인 `swing_main.py`는 3.10 호환 검사(§9 CI, 3.10 잡의 subprocess import 테스트)와 위 `run_probe`로 검사한다.
   - wheel 완전성 테스트(deploy_contract 340-341)는 `tradingagents/**.py`가 모두 wheel에 들어가야 한다고 요구한다. 그래서 swing의 모든 디렉터리에 `__init__.py`를 둔다(namespace package 금지). `.py`가 아닌 데이터 파일은 `tradingagents/swing` 아래에 두지 않는다. pyproject에 package-data가 없기 때문이다. 규칙·표·어휘는 `.py` 모듈로 두고, golden fixture는 `tests/` 아래에 둔다.
3. **`tests/swing/test_isolation.py`**
   - **import 폐쇄 (AST)**
     - swing 밖 파일(tradingagents/**, cli/**, main.py, scripts/**)에서 swing import가 0건이다. 예외는 I2의 `scripts/smoke_swing_vertex.py` 하나다.
     - `dh.main_py_fork_imports` 결과에 swing 모듈이 없다.
     - `router.py`가 `swing_*`를 참조하지 않는다.
     - swing 모듈 안의 `set_config` 호출이 0건이다.
     - swing 모듈 안에서 `os.environ`·`os.getenv`로 `TRADINGAGENTS_*`를 읽는 코드가 0건이다(설정은 스냅샷 `environ`으로만 들어온다, §7.3).
   - **fake 실행 1회 전후 비교**
     - `dataflows.config._config`가 실행 전과 같다.
     - 장기 메모리 로그는 바이트 단위로 같거나, 원래 없었다면 여전히 없다.
     - `<lt_results>/reports`, `<lt_results>/<T>/TradingAgentsStrategy_logs`, `<lt_cache>/checkpoints`, `*-YFin-data.csv`, `<lt_cache>/opendart_corpcode.zip`이 만들어지거나 바뀌지 않았다(경로와 해시로 비교).
     - HOME 아래에 생긴 파일이 0개다(`user_cache_dir()/py-yfinance` 포함).
   - **프롬프트 sentinel**: env에 장기 계좌 JSON을 넣은 채 swing을 실행해도 그 값이 어떤 swing 프롬프트에도 나타나지 않는다.
4. **PR과 승격 체크리스트**(swing 단계 승격 전용)
   - 기준 커밋은 `SWING_BASELINE = 1621a91`(swing 직전의 prod 커밋)이다.
   - 레포 밖 승격 스크립트에서 직전 prod와 HEAD 사이의 변경을 본다: `git diff --no-renames --diff-filter=MD --name-only <직전 prod>..HEAD`.
   - 그 목록 가운데 **`SWING_BASELINE`에 이미 있던 파일**(`git ls-tree -r --name-only 1621a91`에 있는 경로)이 하나라도 문서 허용 목록(CLAUDE.md, docs/INTEGRATION.md, CHANGELOG.md) 밖에 있으면 승격을 거부한다. 수정(M)뿐 아니라 삭제(D)도 기존 파일 변경으로 본다. 이름 변경은 `--no-renames` 때문에 옛 경로의 D로 잡힌다.
   - swing 단계가 새로 만든 파일(`tradingagents/swing/**`, `dataflows/swing_*.py`, `swing_main.py`, `tests/swing*`, `scripts/smoke_swing_vertex.py`, 이 설계서와 이후의 swing 계획 문서)은 이후 단계에서 자유롭게 바뀐다. 그래서 P1이 P0의 `runner.py`·`contract.py`를 고쳐도 승격이 막히지 않는다(§10 "각 단계 단독 배포 가능"). 판정은 경로 패턴이 아니라 기준 커밋에 파일이 있었는지로 한다. 예를 들어 `docs/superpowers/` 아래의 기존 vertex 설계·계획 문서는 기준 커밋에 있으므로 보호 대상이다.
   - upstream 동기화 승격(fetch + merge)은 기존 파일을 바꾸는 별도 절차이고 이 검사를 받지 않는다(fork 운영 메모의 기존 절차를 따른다).
   - swing 코드를 바꾼 승격이면 `contract.CODE_VERSION`이 올라갔는지 확인한다(§5.10).
   - CI 설정(`.github/workflows/ci.yml`)도 수정하지 않는다. 기존 매트릭스가 이미 3.10–3.13과 `3.11 + TZ=Asia/Seoul` 조합에서 `pytest -q`(testpaths=tests)를 돌린다(`ci.yml:19-27, 39-40`). 그래서 `tests/swing`과 `tests/swing_contract`가 자동으로 포함된다.

### 7.3 환경변수 처리

**스냅샷 시점**: `swing_main.py`는 `import tradingagents` 전에 `dict(os.environ)`을 찍는다. `.env` 로드(`tradingagents/__init__.py:8-9`) 전이므로 swing 설정은 이 스냅샷에서만 읽는다. 그 결과 다음 두 가지가 보장된다.
- `.env`에 `TRADINGAGENTS_SWING_LIVE=full`이 있어도 효과가 없다.
- 위험 상수에는 env 경로가 아예 없다.

**장기 설정 무력화**(§2.1 `_neutralize_long_term_settings`): 스냅샷 직후, import 전에 **모든** `TRADINGAGENTS_*`(swing 소유 변수 포함, 예외 목록 없음)를 os.environ과 `.env`/`.env.enterprise`에서 찾아 `""`로 덮는다.
- 이유: `import tradingagents.default_config`가 `_apply_env_overrides`를 돌리고, 타입이 틀린 값(`TRADINGAGENTS_MAX_DEBATE_ROUNDS=abc`, `_CHECKPOINT_ENABLED=treu`, `_TEMPERATURE=x`)에 `ValueError`를 던진다(`default_config.py:63-73, 76`). 그러면 swing이 자기 검증도 하기 전에 traceback과 rc 1로 죽는다.
- swing 소유 변수까지 비우는 이유: 남겨 두면 `.env`의 `TRADINGAGENTS_SWING_LIVE=full`이 `load_dotenv`로 `os.environ`에 들어온다. swing이 스냅샷만 읽는 한 효과는 없지만, 그 규율 하나에만 기대게 된다. 비워 두면 import 뒤의 `os.environ`에 swing 값이 아예 없다. swing 모듈이 `os.environ`에서 `TRADINGAGENTS_*`를 읽지 않음은 AST 테스트로 확인한다(§7.2(3)).
- 빈 값은 존재하는 변수라서 `load_dotenv`가 덮어쓰지 않고, 오버레이는 빈 값을 미설정으로 읽는다(`tests/conftest.py:9-27`과 같은 기법). 그래서 `DEFAULT_CONFIG`의 `results_dir`·`data_cache_dir`는 HOME 기본값이 되지만, `build_swing_config`가 둘 다 스냅샷에서 정한 swing 경로로 덮는다(§2.7, §6.1).
- import 자체가 실패하면 rc 3 `IMPORT_FAILED`다.
- **테스트는 subprocess로만 한다.** `load_dotenv`는 처음 `import tradingagents`할 때 한 번만 돌고, pytest 프로세스는 conftest에서 이미 import했다. 그래서 `.env`를 심은 임시 cwd에서 `swing_main.py`를 서브프로세스로 실행해 확인한다. 적대적 타입 값(`abc`, `treu`, `x`) 사례도 같은 방식으로 넣는다.

**값 규칙**: 모든 스냅샷 변수에서 미설정과 빈 문자열 `""`은 같다(LIVE → off, BOOK → 없음 → realtime이면 BOOK_MISSING, 디렉터리 → 미설정). alpha-pulse가 주입하지 않은 변수를 `""`로 남기는 관례와 맞는다.

| 분류 | 변수 | 처리 |
|---|---|---|
| swing 소유 | `TRADINGAGENTS_SWING_BOOK` | §5.8 JSON. realtime에서 필수(`--dev` 제외). 빈 값은 없음과 같다 |
| swing 소유 | `TRADINGAGENTS_SWING_LIVE` | `off`(기본, 빈 값 포함) / `entry` / `full`. 그 외 값은 rc 3 `LIVE_LEVEL_INVALID` |
| swing 소유 | `TRADINGAGENTS_SWING_RESULTS_DIR` | 선택. swing_root를 덮어쓴다 |
| swing 소유(시험 전용) | `TRADINGAGENTS_SWING_TEST_MODE`, `TRADINGAGENTS_SWING_TEST_NOW` | `TEST_MODE=1`이고 `live_level == off`일 때만 고정 시계(§2.8). LIVE ≠ off면 rc 3 `TEST_CLOCK_FORBIDDEN`. 운영은 설정하지 않는다 |
| 공유 인프라(스냅샷) | `TRADINGAGENTS_RESULTS_DIR`, `TRADINGAGENTS_CACHE_DIR`, `TRADINGAGENTS_LLM_MAX_RETRIES`, `TZ` | 경로의 기준(§6.1. `--dev` 밖에서 CACHE_DIR이 없으면 `CACHE_ROOT_UNSET`), 모든 swing LLM의 재시도 횟수(quick·deep 모두, §2.7. 정수 ≥ 0이 아니면 `CONFIG_INVALID`) |
| 라이브러리가 직접 읽음 | `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION`, `GOOGLE_APPLICATION_CREDENTIALS`, `DART_API_KEY`, `TYPESAFE_API_KEY` | 인프라 값이므로 `.env`에서 와도 허용 |
| 읽지 않음(무력화) | `TRADINGAGENTS_POSITION_CONTEXT`, `_MEMORY_LOG_PATH`, `_CHECKPOINT_ENABLED`, `_LLM_PROVIDER`, `_DEEP_THINK_LLM`, `_QUICK_THINK_LLM`, `_ANTHROPIC_*`, `_GOOGLE_THINKING_LEVEL`, `_OPENAI_REASONING_EFFORT`, `_OUTPUT_LANGUAGE`, `_TEMPERATURE`, `_MAX_TOKENS`, `_LLM_BACKEND_URL`, `_BENCHMARK_TICKER`, `_MAX_DEBATE_ROUNDS`, `_MAX_RISK_ROUNDS`, `_AV_PRICE_CROSSCHECK` 등 위에 없는 모든 `TRADINGAGENTS_*` | import 전에 `""`로 덮이므로 `DEFAULT_CONFIG`에 반영되지 않는다. 여기에 더해 `build_swing_config`가 파생 키를 전부 고정값으로 덮는다(이중 방어). 각 변수에 적대적 값(타입이 틀린 값 포함)을 넣어도 swing의 설정·프롬프트·LLM kwargs가 바뀌지 않고 rc도 바뀌지 않음을 subprocess 테스트로 확인한다 |

- `tests/conftest.py`는 `TRADINGAGENTS_*`를 비운다. 그래서 swing 테스트는 `environ`을 명시적으로 넘긴다.
- `DART_API_KEY`는 테스트에서 `"placeholder"`로 채워진다(`conftest.py:77-103`). 그러므로 DART 호출은 반드시 주입한 fetcher나 fake 경로로만 나가야 한다.

### 7.4 공유 자원과 스케줄

**Vertex 할당량**
- 위험: 장기 PM의 구조화 호출이 429를 받으면 free-text로 재시도하고, 이때 `TRADE_PLAN_JSON`을 잃는다(`structured.py:87-93`).
- 대책: KR swing 배치는 장기 배치가 끝난 뒤 순차로 실행한다(A1). 선택적으로 swing 전용 GCP 프로젝트를 쓴다. 장기 run의 계획 손실을 감시한다(A14).
- `--llm` 백테스트(§6.6)는 운영 시간 밖에 돌리거나 다른 GCP 프로젝트를 쓴다.

**Naver·KRX 요청률**
- 버킷 `_SHARED_BUCKET`은 프로세스마다 따로 있다(`rate_limit.py:53`).
- 순차 실행을 지키면 장기 배치와 겹치지 않는다. 프로세스 간 limiter는 병렬 실행이 필요해질 때만 만든다(P4).
- 백테스트(§6.6)는 운영 호스트에서 야간 배치 시간에 돌리지 않는다. 버킷이 프로세스마다 따로라서 두 프로세스의 요청이 함께 제한되지 않는다.

**OpenDART**
- 키를 공유하지만 KR 종목당 보통 2회, 최대 10회다(B·I 두 유형 × `dart_max_pages` 5쪽. corpCode는 7일마다 1회).
- 한 요청은 `source_timeout_s`(6초) × 2회 시도로 제한되고, Quant 60초 deadline을 넘으면 남은 소스는 UNAVAILABLE이다(§3.1).
- `020` 응답은 `DISCLOSURES_UNVERIFIED`로 처리한다. 실패하면 닫힌다.
- 백테스트(§6.6)는 운영과 다른 OpenDART 키(`DART_API_KEY`)로 돌린다. 할당량이 키마다라서, 운영 키로 돌린 백테스트는 그날 밤 KR 실행의 `dart` 소스를 OK가 아니게 만들 수 있다. ENTRY는 `DISCLOSURES_UNVERIFIED`로 막혀 실패하면 닫히지만, MANAGE는 경고만 남긴 degraded HOLD다(§3.14). 그 밤에는 새로 제출된 유상증자·분할 공시가 `LANDMINE`·`CORP_ACTION` 강제 EXIT를 내지 못한다(alpha-pulse는 degraded로 알림을 받는다, A14).
  - 운영 checkout에서 돌리면 `import tradingagents`가 `.env`를 읽어 운영 `DART_API_KEY`가 조용히 쓰인다. 백테스트는 환경 변수로 다른 키를 명시해 돌린다. 이 규칙들은 문서 규칙이다(critic R36). 강제하는 장치는 P4B에서 정한다(§12.5).

**파일**: swing 전용 캐시를 쓰고 원자적으로 쓴다(I4). 같은 종목이 두 파이프라인에서 동시에 돌아도 공유 파일이 없으므로 안전하다. 그래도 할당량 때문에 순차 실행은 유지한다.

**Alpha Vantage**: 사용하지 않는다.

### 7.5 롤아웃과 킬스위치

**`TRADINGAGENTS_SWING_LIVE` 단계와 시장**(`RULES.live_markets`: P3까지 `("KR",)`, P4에서 코드 변경으로 `("KR","US")`)

| 값 | 시장 | ENTER | Reviewer 재량 행동 | 강제 MANAGE 청산 |
|---|---|---|---|---|
| `off` (기본) | KR, US | `NO_TRADE(ENTRY_DISABLED[, MARKET_SHADOW_ONLY])` + `shadow` | HOLD + `shadow_action` | 실행 |
| `entry` | KR | 실행(executable) | shadow | 실행 |
| `entry` | US(P3까지) | `NO_TRADE(MARKET_SHADOW_ONLY)` + `shadow` | shadow | 실행(US 포지션은 P4 전에는 생기지 않는다) |
| `full` | KR | 실행 | 실행(P4, `manage_reviewer_enabled`) | 실행 |
| `full` | US(P3까지) | `NO_TRADE(MARKET_SHADOW_ONLY)` + `shadow` | 실행(P4) | 실행 |

- 강제 MANAGE 청산은 보호 장치이므로 단계·시장과 상관없이 항상 실행된다. 예외는 `--dev`뿐이다: `REVIEW(DEV_MODE)` + `shadow_action`(계산된 행동, 강제 EXIT 포함)이다(§5.6).
- `--quant-only`, `--historical`, `--dev`는 단계와 상관없이 항상 shadow다(executable이 아니다, §2.8).
- shadow 실행에서는 실행 능력 미선언(sub-ledger, watcher)이 차단 사유가 아니라 경고 `CAPABILITY_NOT_DECLARED`다(§3.10). 그래서 P1·P2의 shadow 기준선이 alpha-pulse의 P3 구현을 기다리지 않는다.

**배포**
- 운영 서버는 정해진 브랜치를 주기적으로 pull한다(alpha-pulse 의 TA 소스 갱신 작업). 운영이 따르는 브랜치가 main 이 아니므로 main push가 아니라 **그 브랜치의 승격**이 배포다.
- 배포돼도 swing 코드는 휴면 상태다. alpha-pulse가 `swing_main.py`를 부르기 전까지 실행되지 않고, 불러도 기본 단계가 `off`다.
- **배포 가드 공백**: 갱신 작업은 실행 중인 `main.py` 프로세스가 보일 때만 checkout을 미룬다. `swing_main.py`의 명령줄은 그 검사에 걸리지 않으므로, swing 실행 중에 `git checkout -f`가 소스를 바꿀 수 있다. 대응은 두 가지다.
  - alpha-pulse 요구사항 A17로 가드가 `swing_main.py`도 보게 넓힌다.
  - swing은 시작 시점에 모든 모듈을 import한다(§2.1). 교체가 일어나도 한 실행 안에서는 옛 코드만 쓴다.

**중단**
- alpha-pulse env에서 `LIVE=off`로 바꾸면 다음 실행부터 적용된다. alpha-pulse의 자체 enable 플래그와 이중으로 막는다.

### 7.6 upstream drift 대비

**swing이 의존하는 장기 내부 요소**
- 리졸버: 차용하는 4개(`_provider_kwargs_for`, `_base_url_for`, `_build_cached`, `_llm_for_tier`)와, swing이 차용하지 않고 자기 버전을 두는 `_llm_for`. 리졸버 메서드는 모두 5개이고(`trading_graph.py:216, 249, 257, 281, 292`), 5개 시그니처를 모두 고정한다. `build_llm_kwargs`를 쓰는 것은 `_llm_for_tier`뿐이므로, 아래 2번 `__globals__` 검사는 이 함수를 차용해야 성립한다.
- `main.build_config()`의 LLM 블록(§2.7 동기화 테스트)과 `main._iso_date`의 날짜 규칙(swing이 사본을 둔다, §2.8)
- `run_config`
- `create_sentiment_analyst`, `render_sentiment_report`
- `auto_tool_structured_output(include_raw)`
- `resolve_instrument_identity`, `build_instrument_context`, `get_language_instruction`
- `report_or_absent`, `opponent_argument_or_opening`, `NO_EXTERNAL_TOOLS`
- `resolve_benchmark`, `safe_ticker_component`, `safe_get`(시그니처: `timeout`, `max_retries`, `secret`)
- `get_api_key`, `is_kr_ticker`. `dart_get`은 실행 중에 부르지 않고 상태 의미만 고정한다
- `get_news`
- `yfinance.set_tz_cache_location`(설치본 1.6.0)
- `tradingagents.agents.rating`(P4A): `reporting.py`가 import하는 `RATINGS_5_TIER`, 그리고 `reporting.LABEL_ANYWHERE_RE`가 사본을 두는 `_RATING_LABEL_RE`의 패턴과 플래그(§6.1). 사본의 고정은 `tests/swing/test_report_reader_sweep.py::test_label_regex_is_the_long_term_one`이고, 실패 메시지는 아래 형식을 따른다

**`tests/swing/test_upstream_drift.py`**: Python 버전에 따라 달라지는 `ast.dump` 해시 고정은 쓰지 않는다.
1. 차용한 4개 함수가 읽는 `self.<attr>`가 {config, _llm_cache, callbacks, _provider_kwargs_for, _base_url_for, _build_cached, _llm_for_tier}의 부분집합인지 AST로 확인한다.
2. 차용 함수의 `__globals__`에서 `create_llm_client`와 `build_llm_kwargs`가 `trading_graph` 모듈로 풀리는지 확인한다.
3. 의존 함수마다 `inspect.signature`를 고정한다.
4. 행동을 고정한다.
   - fake `create_llm_client`로 tier 경로와 role 경로 각각의 (provider, model, location, kwargs)를 확인한다.
   - sentiment 헤더 정규식
   - `include_raw` 반환 dict의 키
   - `run_config`의 병합 의미
   - `dart_get`: `013` → `NoMarketDataError`, 그 밖의 상태 → `RuntimeError("OpenDART error {status}: ...")`. swing은 이 함수를 부르지 않지만, 자체 `_dart_get`이 같은 상태 의미(000/013/그 밖)를 따르는지 대조하는 기준으로 고정한다
   - `main._iso_date`: YYYYMMDD와 YYYY-MM-DD 표본의 결과가 swing 날짜 파서와 같다(사본이 어긋나지 않게)
   - 언어 지시 문자열의 형식
   - `yfinance.set_tz_cache_location`이 tz·cookie·isin 캐시를 모두 옮기는지(§3.1)
5. `not issubclass(SwingTradingGraph, TradingAgentsGraph)`.

실패 메시지는 "upstream changed X — review swing usage at <file>" 형식이다.

---

## 8. 오류 처리

| 계층 | 실패 | ENTRY 결과 | MANAGE 결과 | rc |
|---|---|---|---|---|
| 입력 | argv | — | — | 2 |
| 입력 | 플랫폼, 티커·시장, 날짜, book, 설정, rules, 경로, swing_root, swing_cache, 시험 시계, position, entry plan | — | — | 3 (`SWING_INPUT_ERROR`, §5.7) |
| 데이터 | 종목 봉·지수 봉 없음, stale, 마지막 봉 NaN | NO_TRADE(`DATA_UNAVAILABLE`·`DATA_STALE`·`BAR_NAN`, degraded) | REVIEW(같은 코드) | 0 |
| 데이터 | KR 가격 검증 실패(지연 교차검증, 최근 봉 호가 정렬, 신호 세션 봉 가격제한) | NO_TRADE(`PRICE_UNVERIFIED`, degraded) | REVIEW(`PRICE_UNVERIFIED`). 가격제한 검사만 실패한 밤에는 가격을 읽지 않는 강제 규칙이 EXIT를 낼 수 있다(§3.14) | 0 |
| 데이터 | KR status, notices, DART 소스 상태가 OK가 아님 | NO_TRADE(`*_UNVERIFIED`, degraded) | 경고 후 계속(가격 규칙은 검증됐을 때만). HOLD는 degraded | 0 |
| quant | builder 예외 | NO_TRADE(`QUANT_ERROR`, degraded) | REVIEW(`QUANT_ERROR`) | 0 |
| LLM | 게이팅 노드 miss (`LLM_ERROR`, `CUT_SHORT`, `NO_TOOL_CALL`, `SCHEMA_INVALID`) | REVIEW(`<ROLE>_MISS`, llm_log에 miss_code) | REVIEW(`REVIEWER_MISS`) | 0 |
| LLM | 근거 노드 miss·빈 응답 | 계속 진행, miss 경고, 티어 reduced, degraded(§5.5 2번). 이후 단계를 통과한 ENTER는 그대로 실행 가능하고 키를 점유한다. 실행 게이트가 그 ENTER를 shadow로 바꾼 결과도 같은 규칙으로 점유한다 | — | 0 |
| LLM | 요청 상한 초과 | REVIEW(`LLM_BUDGET_EXCEEDED`). 해당 역할의 `<ROLE>_MISS`보다 우선 | REVIEW(`LLM_BUDGET_EXCEEDED`) | 0 |
| 검증 | validator 내부 예외, 모델 검증 실패 | NO_TRADE(`VALIDATION_FAILED`, degraded) | REVIEW(`VALIDATION_FAILED`) | 0 |
| 검증 | 강제 청산 계획을 만들지 못함 | — | **rc 1**. HOLD로 강등하지 않는다 | 1 |
| 실행 | 타임아웃(`signal.alarm`) | stdout 없음, `SWING_TIMEOUT`, 감사 기록(lock 없이 `O_APPEND` 한 번, best-effort, §6.2), `os._exit(1)` | 동일 | 1 |
| 기록 | 리포트 또는 store 쓰기 실패 | stdout 없음 | 동일 | 1 |
| 기록 | 상태로그 실패 | 경고만 | 경고만 | 0 |
| 출력 | guard 위반 | stdout 없음 | 동일 | 1 |
| 기타 | 예상하지 못한 예외 | stderr에 traceback, stdout 없음 | 동일 | 1 |
| settle | 계획 1건 실패 | `errors`에 집계 | — | 0 |
| settle | 명령 전체 실패 | — | — | 1 |
| 백테스트 | 셀 밖 예외, 실행 잠금, LLM_ERROR 차단기, 타임아웃 | — | — | 1 |
| store | 찢어진 줄 | 건너뛰고 경고 | 동일 | — |

**원칙**
- `degraded`는 §5.5의 계획 수준 규칙 하나(`contract.plan_degraded`)로 정한다: degraded ✔ 사유 코드, ENTRY의 증거 노드 miss 경고, KR 소스 경고가 있는 MANAGE HOLD.
- 데이터 문제는 이 규칙으로 결과를 degraded로 낮춘다(degraded ✔ 사유 코드, 그리고 MANAGE HOLD의 KR 소스 경고). 경고로만 남는 그 밖의 결손(예: `EARNINGS_DATE_UNKNOWN`)은 degraded가 아니다.
- LLM 판단을 얻지 못하면 REVIEW다.
- 코드 버그는 degraded 결과가 되거나 rc 1이다.
- "부분 계획"은 존재하지 않는다.
- REVIEW, shadow 없는 degraded NO_TRADE, degraded HOLD는 키를 점유하지 않는다. 다시 실행하면 새로 계산한다.
- 모든 ENTER와 shadow NO_TRADE(와 MANAGE 실행 행동)는 degraded 여부와 상관없이 키를 점유한다. 다시 실행하면 같은 `plan_id`를 replay하므로 중복 주문이 나가지 않고, 정산 대상도 (key, variant)마다 하나다(§6.2, §6.3, A11).

---

## 9. 테스트 계획

모든 테스트는 오프라인으로 돈다.
- fetcher는 주입한다.
- LLM은 `tradingagents.graph.trading_graph.create_llm_client`를 monkeypatch한 fake로 대신한다. fake는 호출이 일어난 langgraph 노드 이름(`langgraph_node` 메타데이터)을 swing 노드까지 확장한 `NODE_ROLES`로 역할에 연결하고, 역할별 스크립트 응답을 낸다(`tests/alphapulse_contract/_runtime.py`의 방식).
- 운영 `role_models`는 테스트에서 덮어쓰지 않는다. quick 역할이 캐시된 클라이언트 하나를 함께 쓰므로(§2.7) `role_models`로는 역할을 구분할 수 없다.
- 시계는 주입한다. in-process 테스트는 `runner.main(..., clock=...)`·`SwingTradingGraph(..., clock=...)`에 고정 시계를 넘기고, subprocess 테스트는 아래 규칙을 따른다. 기준 시각은 `2026-09-17T23:00:00+09:00`(목)이다.
- 무작위 입력은 seed를 고정한 `numpy.random.default_rng`를 반복문으로 돌린다. hypothesis는 쓰지 않는다(선언된 의존성이 아니다).

### `tests/swing/` 단위·통합 테스트

| 영역 | 파일 | 고정하는 것 |
|---|---|---|
| 계약 | `test_contract_vocab.py` | 방출 가능한 모든 코드가 해당 네임스페이스(`ReasonCode`·`WarningCode`)의 원소. 모든 사유 코드가 (`allowed_stages`, `degraded`)와 ko·en 문구를 가짐. 모든 경고 코드에 발생 규칙 테스트가 있음. `plan_degraded` 표(§5.5): degraded ✔ 사유 코드 하나면 true, ENTRY의 증거 노드 miss 경고 3종이면 true, MANAGE는 HOLD + KR 소스 경고일 때만 true(같은 경고의 `REVIEW(DEV_MODE)`·EXIT는 false), 그 밖의 경고만 있으면 false. id 문법. 어휘 재정의 금지 규칙 1·2(§5.1, AST) |
| 계약 | `test_swing_main_sync.py` | `swing_main.py`의 `SWING_INPUT_ERROR:`·`IMPORT_FAILED`·rc 3이 contract 상수와 같음. `swing_main.py`가 `TRADINGAGENTS_*`를 하나도 남기지 않음 |
| 계약 | `test_plan_models.py` | golden fixture가 검증을 통과함. 불변식 9개(9번 `degraded == plan_degraded`, MANAGE 모델의 같은 불변식 포함). `decided_by ∈ allowed_stages`. bps 경계. NaN 거부. KRW는 int. `risk_per_share`는 `RiskAmount`(호가 검사 없음, KR 2,419와 US 3.78이 통과). 불변식 5는 정확히 일치. 불변식 3의 필드 목록. shadow는 실행 불가이고 최상위 정보 필드와 일치. `code_version`과 `plan_id` 해시 제외 필드. `canonical_json`과 book → `position_snapshot_sha` golden 쌍 |
| 계약 | `test_output.py` | firewall이 `print`와 `os.write(1, …)`를 stderr로 보냄. entry·manage 정확히 3줄, settle 1줄. guard의 각 거부 조건. ASCII. `contract_reader`가 (None, None)과 None을 반환함. `TRADE_PLAN_JSON`이 프롬프트와 렌더 결과에 없음(output.py의 가드 상수만 허용) |
| 계약 | `test_runner_rc.py`, `test_book.py` | rc 표의 모든 코드(`TICKER_INVALID`, `ASSET_UNSUPPORTED`, `CACHE_ROOT_UNSET`, `LIVE_LEVEL_INVALID`, `TEST_CLOCK_FORBIDDEN`, `PLATFORM_UNSUPPORTED`, `DATE_OUT_OF_REALTIME_RANGE` 포함). 시장 규칙 표본(`005930.KS`, `BRK.B`, 접미 없는 `005930`, `7203.T`, `0015G0.KS`). DATE 두 형식(YYYYMMDD, YYYY-MM-DD)을 3.10과 NY 레인에서, KST 기준 오늘·어제·미래. historical as_of 상한(§2.8 6단계, `--historical entry`와 `settle DATE` 각각): 시계 `2026-09-17T14:00+09:00`에 DATE 2026-09-17 → rc 3 `DATE_INVALID`이고 store·리포트에 아무것도 쓰지 않음, 시계 `2026-09-17T21:30+09:00`(as_of와 같은 시각, 경계 포함)과 `2026-09-17T23:00+09:00`에는 통과. US 세션 진행 중: 시계 `2026-09-18T03:00+09:00`(뉴욕 09-17 14:00, 정규장 중)에 US 티커 DATE 2026-09-18 → rc 3, DATE 2026-09-17 → 통과하고 확정 US 세션은 09-16까지(09-17 부분 봉을 쓰지 않음). `settle 2026-09-01` 같은 과거 DATE는 realtime 범위 검사를 받지 않음. 빈 env 값 = 미설정. book의 잔고 필드 거부, stale(30분), 중복 |
| 설정 | `test_config.py` | `role_models`를 deep 역할만 정확히 고정. quick 역할은 tier 경로, 두 티어 모두 `max_retries` 전달, `SWING_ROLE_KEYS` 밖은 KeyError. 검증된 effort 쌍만 허용. dict thinking 거부. `SwingConfigError` 코드별 사례. 적대적 env와 심어 둔 `.env`가 무시됨. rules 경계. PATH_COLLISION(`lt_results_dir`·`lt_cache_dir` 기준). swing_root·swing_cache가 절대 경로. `LLM_MAX_RETRIES` 정수 검사 |
| quant | `test_ticks.py`, `test_limits.py` | 경계 가격 1,999/2,000/4,995/5,000/19,990/20,000/49,950/50,000/199,900/200,000/499,500/500,000. `tick_up`/`tick_down`이 구간을 넘나드는 경우. 공표된 상·하한가 쌍(F1: 기준가보다 잘게 쪼개진 호가 구간에 하한이 드는 세 기준가 구간마다 하나 이상, §3.2)과 272,000→(190,500, 353,500), 55,500→(38,900, 72,100). 가격제한 검사의 허용 구간 경계와 허용 틱 수(t = 0, 1, 2), 하한의 기준가 1호가 여유(C-12: 기준가 20,150, 201,500, 2,015에서 두 식의 하한가가 모두 구간 안이고, 1,000–700,000의 6,001개 기준가에서 초안 식의 하한가가 구간 안), 가장 낮은 호가에서 멈추는 하한, 유한하지 않거나 0 이하인 가격 |
| 데이터 | `test_swing_dart.py`, `test_swing_naver.py`, `test_swing_bars.py` | `_dart_get`: 000·013(빈 목록 OK)·020·010/011·그 밖의 분류, `timeout`·`max_retries`가 RULES 값으로 `safe_get`에 전달, `crtfc_key` 마스킹. list.json 페이지: `total_page`까지 따라감, `dart_max_pages`에서 잘리면 PARTIAL → DISCLOSURES_UNVERIFIED, B·I만 질의. KR 함수가 US 심볼에 `safe_get`을 부르지 않음. 봉·corpCode 캐시의 원자적 쓰기(`<swing_cache>` 아래). `configure_yfinance_cache`가 tz·cookie·isin 위치를 모두 옮김 |
| quant | `test_sessions.py` | KST와 ET의 확정 cutoff. 부분 봉 제거. 휴장과 지연의 구분. US 휴장표 만료 경고. 봉이 없을 때 평일 규칙의 signal_date. historical KR의 기대 마지막 세션(지수 봉) |
| quant | `test_indicators.py` | look-ahead 불변성(미래 봉 30개 추가). 배당락 fixture에서 모든 가격 레벨이 불변. stockstats import 0. 계산 규약(Wilder 시드, 수정 프레임 factor, 실현변동성)을 짧은 합성 시계열의 리터럴 출력으로 고정. pivot의 같은 고가 처리 |
| quant | `test_regime_rs.py`, `test_setups.py` | BO와 PB의 양성·음성 fixture. 거절 봉. hh250 `min_periods`. 최상 조건 US 셋업이 OPEN과 RESTRICTED에서 통과. BO 구조 손절은 가장 최근 pivot low. PB 고점 봉이 D·D−1이면 미검출. PB 눌림 저점의 구간. PB E1 양성 fixture는 깊이 ≥ 2.7 ATR(KR). setup_score 가중치(§5.3 예시 70) |
| quant | `test_brackets.py`, `test_gates.py` | `rr_net` 정의. 저항 상한과 수평선 상한(hh15는 저항 아님). §3.9 예시 값을 그대로 리터럴로 고정(c_ceil 219, R 2,419, rr_net 2.43, ATR_1_5 후보 탈락, US c_ceil 0.13). ATR 손절의 기준점이 limit. 모든 Pre-Gate 코드와 RG 코드. executable이 아닐 때 CAPABILITY_NOT_DECLARED와 두 진입 종류. ENTRY에서 D의 O/H/L/C가 하나씩 가격제한 밖이면 `PRICE_UNVERIFIED`(degraded, 점유 안 함). 공지·DART 소스의 OK가 아닌 모든 상태 → `*_UNVERIFIED`. **성질 테스트**(seed 고정 반복): 메뉴에 오른 브래킷 ⊆ `check_bracket` 통과 ⊆ materialize 가능. **기본값 테스트**: `validate_rules(RULES)` 경계 통과 + 모든 `atr_stop_multiples`가 셋업별 실효 손절 상한 k·√ts/2 이하(§3.9) |
| quant | `test_events.py`, `test_kr_signals.py`, `test_manage_rules.py` | BMO, AMC, 시간 불명 매핑. KR 잠정실적: 대상 분기(이미 보고된 분기는 건너뜀, 10월 초의 9월 분기), 공시 없이 지난 창 → EARNINGS_DATE_UNKNOWN, 이미 시작된 창 → EVENT_TOO_CLOSE. 보유 창 밖 이벤트는 `exit_before`를 만들지 않음(§3.6 예시). 공지 해제. '철' 무시. 교차검증의 D행 있음·없음 fixture, 쌍 4개 미만, Yahoo 봉 없는 Naver 날짜. KR 미시구조 경고 3종. 강제 코드 6종. 검증 실패 → REVIEW와 코드(DATA_UNAVAILABLE, QUANT_ERROR, BAR_NAN 포함). MANAGE는 종가만 가격제한 검사. 구간 안의 하한가 고착은 여전히 `STOP_BREACHED`(C-12: 초안 식의 하한가 종가도). 가격제한 검사만 실패한 밤의 비가격 강제 규칙(EXIT, `[PRICE_UNVERIFIED, …]`, 점유와 replay)과 그 밖의 데이터 실패가 겹친 밤의 REVIEW. KR 소스 경고가 있는 HOLD는 degraded. `exit_before`는 앞당기기만. t+1 경고. TS 후보 제약, 고정 id와 빈 번호, 같은 가격이면 낮은 id. `open_r`·TS1이 c_ceil을 씀 |
| agents | `test_prompts.py` | swing이 작성한 모든 프롬프트가 `swing_system`과 NUMBERS_RULE을 포함(Reflector는 자체 System 메시지를 쓰고, 재사용 sentiment 노드는 수정하지 않으므로 둘은 제외). 구조화 노드는 `NO_EXTERNAL_TOOLS`. 프로세스 설정이 English이고 `run_config`가 Korean일 때 언어 지시가 붙음. ID_RULE이 마지막. `brief_slice` 이름 ⊆ BRIEF_SECTIONS이고 KR과 US 모두에서 렌더됨. 숫자 표를 요구하지 않음. 장기 투자 어휘는 HORIZON_RULE 안에만 |
| agents | `test_llm_helper.py`, `test_picks.py`, `test_miss_detail.py` | free-text fallback이 없음. `include_raw` 처리. miss 분류. 요청 상한과 `LLM_BUDGET_EXCEEDED` 기록. 실행별 Literal(contract 튜플로 만듦). 정규화 validator. tool description이 비어 있지 않음. 관대한 `concern_codes`. `no_setup`. sentiment 래퍼의 `swing_llm_log` 항목. historical 스텁은 miss가 아님. CIO 결정문 스키마(`reduced` ⇔ `reduced_for`, NO_TRADE의 이유 필수, 반론 `source`와 `reduced_for`의 철자 허용), 결정문 검사 훅(`check`)이 거부한 응답은 `SCHEMA_INVALID` miss(P4B-1). P4B-3: 단일 호출 어댑터의 `tool_choice`, 구조화 재질문(검증·결정문 검사, 노드당 요청 ≤ 2), enum 철자 접기, `detail`·`reasks`의 모양, 모델 문장 누출 없음(`test_miss_detail.py`는 `loc:type`, 교정문, 응답 사실을 고정) |
| 그래프 | `test_entry_graph.py`, `test_entry_run.py` | 경로별 역할 multiset(Pre-Gate 0, `no_setup` 8(권고, P4B-1), Trader NO_TRADE 8(권고, P4B-1), Risk Gate 거절 6, Critic reject 8(권고, P4B-1), 정상 8). 게이팅 역할마다 miss → REVIEW와 코드. `LLM_BUDGET_EXCEEDED`가 `<ROLE>_MISS`·PM_MISS보다 우선. 근거 노드 miss → miss 경고, degraded와 reduced이고 ENTER는 여전히 가능. 같은 입력의 LIVE=off는 `NO_TRADE(ENTRY_DISABLED)` + shadow이고 degraded true(ENTER 후보와 같은 값). Trader·Gate·Critic 단계의 Early Exit 결과도 앞선 증거 노드 miss 경고를 싣고 degraded. Setup·Trader·Critic의 거절 뒤에도 CIO를 부름. PM 스키마에 bracket_id 없음. 티어 강제 사유별 확인. 지명 없는 Trader pick → TRADER_MISS(SCHEMA_INVALID). LLM 경로의 비-degraded NO_TRADE마다 counterfactual(`swing_eval`), 증거 노드 miss로 degraded인 NO_TRADE는 `swing_eval` None. LIVE 3단계 × 시장(US + LIVE=entry → MARKET_SHADOW_ONLY + shadow). 실행 게이트 사유를 고정 순서로 모두 모음. TOO_LATE는 `as_of` 기준이고 historical에서 생략. quant-only는 LLM 0이고 `NO_TRADE(QUANT_ONLY, ENTRY_DISABLED, …)` + shadow(`pm_decision` None), `decided_by` QUANT_ONLY, **`degraded == false`이고 증거 노드 miss 경고가 없음**. CIO 결정문 검사: 빠뜨린 필수 반론(ENTER의 스켑틱·Critic 우려 코드·거절 권고, NO_TRADE의 어드보케이트·진입 권고)은 `REVIEW(PM_MISS)`, 철자 변형과 한쪽이 비어 있는 토론은 통과, 결정문은 `pm_memo`에, 앞 역할의 권고는 `recommendations`에 저장(P4B-1) |
| 그래프 | `test_manage_workflow.py`, `test_state_keys.py` | 초기 상태 키 ⊆ SWING_STATE_KEYS. stub LLM으로 각 노드가 반환하는 키 ⊆. 라우터와 validator가 읽는 키는 모두 앞선 노드가 씀(§2.6 readers 열). 워크플로마다 경로 맵의 모든 대상이 그 워크플로의 노드이고(entry, quant-only, manage 각각 `compile()` 성공), 라우터 반환값 ⊆ 맵. `manage_reviewer_enabled=False`면 Reviewer로 가지 않음. `--dev` manage → REVIEW(DEV_MODE) + `shadow_action` |
| 격리 | `test_account_isolation.py`, `test_isolation.py`, `test_upstream_drift.py` | 토큰 스캔. 슬리브 블록은 PM 프롬프트에만, 포지션 블록은 Reviewer 프롬프트에만. 장기 계좌 sentinel. `configure_yfinance_cache`가 `yf.Ticker`·`yf.download`보다 먼저 불림(spy). swing 모듈이 `os.environ`에서 `TRADINGAGENTS_*`를 읽지 않음. §7.2, §7.6 |
| 저장 | `test_store.py`, `test_evaluate.py`, `test_settle.py` | claim과 replay. 점유 규칙: degraded ENTER는 점유하고 재실행은 같은 `plan_id`를 replay. **degraded shadow**(증거 노드 miss + `ENTRY_DISABLED`, US + `MARKET_SHADOW_ONLY` 각각)도 점유하고, 재실행은 LLM 호출 0으로 같은 `plan_id`를 replay하며, 운영 store의 그 (key, variant) SHADOW 정산 대상은 정확히 하나이고 track_record에 한 번 들어감. 모든 경로에서 `bracket_for_eval ≠ null ⟹ claims_key`(어기는 기록은 `append_plan`이 거부). REVIEW, shadow 없는 degraded NO_TRADE, degraded HOLD는 점유하지 않음. variant 쌍(standard × quant_only)마다 서로 replay하지 않음. `--dev`·`--historical`은 `nonrealtime.jsonl`에만 씀. 저장된 trade_date가 다른 replay → ALREADY_DECIDED(점유 안 함). `append_plan` False → 점유 기록 replay. timeout 기록은 lock 없이 한 번의 append. 찢어진 줄. 두 프로세스 동시 flock. bar walk의 모든 분기(갭 상승·하락 취소, 상한가 고착 미체결, 하한가 고착 이월, ambiguous의 두 판정, 장중 체결 시 체결 전 경로 무시, 세션 안 판정 순서, 이 세션 종가 청산이 무효화보다 앞섬, 체결 세션 종가부터 무효화, 마지막 봉의 `exit_before` 미정 → pending, VOID, 날짜 정렬 벤치마크). MAE·MFE 구간. R의 c = c_ceil. settle DATE 의미(`DATE 21:30 KST > 시계`면 rc 3이고 outcome을 하나도 남기지 않음, 그 뒤 같은 DATE를 21:30 이후에 다시 돌린 결과는 처음부터 21:30 이후에 돌린 결과와 같음). track_record 집계 범위(standard, ENTER·SHADOW, degraded 포함, counterfactual 제외, quant-only 별도 블록) |
| P4A 검증 규칙 | `test_source_status_rules.py`, `test_band_check.py`, `test_band_only_manage.py` | 공지·DART 소스의 OK가 아닌 모든 상태(ENTRY 차단, MANAGE 경고, `_worst`의 동률 처리, builder 예외의 단일 QUANT_ERROR). §3.2 가격제한 검사의 ENTRY·MANAGE 표. 가격제한 검사만 실패한 MANAGE 밤의 표(§3.14) |
| P4A 리포트·소스 | `test_report_reader_sweep.py`, `test_historical_notice_cap.py`, `test_historical_news_coverage.py`, `test_us_historical_session.py`, `test_report_dirs.py` | 줄 어디든 있는 등급 라벨이 장기 리더의 세 판독에서 REVIEW(§6.1). historical 공지 10쪽, 뉴스 PARTIAL, US 기대 세션(§6.6). 백테스트 리포트 디렉터리와 기본 이름의 불변 |
| P4A 백테스트 | `test_backtest_engine.py`, `test_backtest_memo.py`, `test_backtest_dart_memo.py`, `test_backtest_llm.py`, `test_backtest_summary.py`, `test_backtest_random.py`, `test_runner_backtest.py` | 격자, 셀, 정산 주기, ALREADY_IN_SWING, 완료와 재개, 실행 잠금, 소스 memo와 DART 범위 memo, `--llm` 컷오프·차단기, `summarize_swing`의 지표 정의, 무작위 기준선, CLI와 rc(§6.6, §5.7) |
| 전체 | `test_import_all_swing_modules.py` | 모든 swing 모듈을 import하고 `swing_main.py`를 subprocess로 import한다. CI 3.10 잡에서 3.10 호환의 권위 있는 검사가 된다 |
| 전체 | `test_py310_compat.py` | 금지 이름 AST 검사(`enum.StrEnum`, `tomllib`, `datetime.UTC`, `typing.Self`, `except*`, `asyncio.TaskGroup` 등)와 `dh.pep701_offenses`. 3.11 이상 로컬에서도 빨리 잡기 위한 보조 검사다 |

### `tests/swing_contract/` 서브프로세스 계약 테스트

- **구성**
  - README에 "장기 계약 고정 범위 밖"이라고 적는다.
  - `_bootstrap_swing.py`는 `tests/alphapulse_contract`의 네트워크 가드와 fake LLM 메커니즘을 import로만 재사용한다. 그 디렉터리는 수정하지 않는다. swing 노드 → 역할 매핑은 이 부트스트랩에서 런타임에 확장한다.
  - 자체 fixture: `Adj Close`를 포함한 시나리오별 봉 CSV, Naver(basic, trend, disclosure, news)와 DART(corpCode, list.json, 여러 쪽) HTTP 경로, 역할별 스크립트 응답.
- **시계**(golden 숫자가 시각에 따라 바뀌지 않게)
  - `LIVE=off` 시나리오는 실제 `swing_main.py`를 runpy로 돌리고 `TRADINGAGENTS_SWING_TEST_MODE=1` + `TRADINGAGENTS_SWING_TEST_NOW=2026-09-17T23:00:00+09:00`으로 시계를 고정한다(§2.8).
  - `LIVE=entry` 시나리오는 env 시계가 금지되므로(`TEST_CLOCK_FORBIDDEN`) 부트스트랩이 subprocess 안에서 `swing_main`과 같은 스냅샷·무력화를 한 뒤 `runner.main(argv, environ=snapshot, clock=고정 시계)`를 직접 부른다. fd·stdout 계약은 subprocess 그대로 검사된다.
  - 시험 시계 변수와 `LIVE=entry`를 함께 주면 rc 3 `TEST_CLOCK_FORBIDDEN`인지 따로 확인한다.
- **시나리오**
  - KR ENTER(`LIVE=entry`, 고정 시계). golden 숫자를 리터럴로 고정하고, PM이 실제로 호출됐는지 단언한다.
  - 같은 입력의 KR `LIVE=off` → `NO_TRADE(ENTRY_DISABLED)` + shadow. shadow의 실행 필드가 위 golden ENTER와 같다.
  - KR Pre-Gate NO_TRADE
  - US + `LIVE=entry` → `NO_TRADE(MARKET_SHADOW_ONLY)` + shadow
  - quant-only → `NO_TRADE(QUANT_ONLY, ENTRY_DISABLED)` + shadow(`pm_decision` null), 같은 밤 standard 실행과 서로 replay하지 않음
  - PM miss → REVIEW JSON
  - Critic reject
  - MANAGE 강제 EXIT
  - MANAGE stale → REVIEW
  - settle 줄(1줄)
  - replay 시 같은 `plan_id`. trade_date만 다른 재실행 → `NO_TRADE(ALREADY_DECIDED)`
  - DATE를 YYYYMMDD와 YYYY-MM-DD로 각각 준 실행(JSON `trade_date`는 둘 다 ISO)
  - rc 3 각 사례
  - 백테스트(P4A, `tests/swing_contract/test_swing_contract_p4a.py`의 세 시나리오): runpy quant-only 두 종목 4일(8셀) 뒤 같은 argv의 재실행(새 plan 기록 0), library mode `--llm` 한 종목 2일(4셀), 셀 타임아웃(rc 1, `SWING_TIMEOUT backtest exceeded 1s`, `CELL_TIMEOUT` 원장 줄 1개) 뒤 재실행(rc 0, 타임아웃 셀은 세고 나머지는 돎)
- **단언**
  - rc, entry·manage 정확히 3줄(settle 1줄), 줄별 정규식, 엄격 JSON, golden 일치. backtest는 1줄, `BACKTEST_LINE_RE`, 엄격 JSON, `SwingBacktestSummary` 검증이고 golden은 없다(§12.5 BT-STDOUT)
  - 장기 리더 격리
  - HOME 쓰기 0. 새 HOME으로 돌린 뒤 `user_cache_dir()/py-yfinance`가 없다(I8)
  - `swing_main.py`의 import probe(`_deploy_helpers` 재사용). 3.10 호환은 CI 3.10 잡의 `test_import_all_swing_modules.py`가 확인한다
- **mutation 규칙**
  - 기존 README의 규칙을 따른다. 각 계약 테스트는 docstring에 적은 파손을 scratch 사본(rsync)에 가했을 때 반드시 실패해야 한다.

### CI

- **새 CI 레인은 만들지 않는다.** `ci.yml`을 고치면 I1을 어기고 §7.2(4) 승격 검사가 자기 PR을 거절하게 된다. 기존 매트릭스(3.10, 3.11, 3.12, 3.13 + `3.11/Asia/Seoul` + `3.12/America/New_York`)가 `pytest -q`로 `tests/swing*`를 자동으로 돌린다.
- **swing 코드는 Python 3.10 호환으로 쓴다.** `requires-python >= 3.10`, ruff `target-version = "py310"`이고 CI에 3.10 잡이 있다(`ci.yml:19`). 금지 목록: `enum.StrEnum`, `tomllib`, `datetime.UTC`, `typing.Self`, `except*`, 3.11 전용 `asyncio.TaskGroup` 등. `tests/alphapulse_contract`처럼 3.11 미만에서 skip하지 않는다.
  - 권위 있는 검사는 CI 3.10 잡에서 도는 `tests/swing/test_import_all_swing_modules.py`다. 모든 swing 모듈을 실제 3.10 인터프리터로 import하고 `swing_main.py`를 subprocess로 import한다.
  - `tests/swing/test_py310_compat.py`는 보조다. 금지 이름을 AST로 찾고 `dh.pep701_offenses`를 돌린다. 3.12 이상에서 `ast.parse(feature_version=(3, 10))`는 PEP 701 f-string을 거르지 못하므로(`_deploy_helpers.py:121`) 파서 하나만으로는 판정하지 않는다.
- 로컬 확인 명령(운영 런타임과 동일 조건): `TZ=Asia/Seoul python3.11 -m pytest tests/swing tests/swing_contract tests/alphapulse_contract`
- ruff: `swing_main.py`의 지연 import는 함수 안에 있으므로 E402에 걸리지 않는다(§2.1).

---

## 10. 단계별 구현 순서 (각 단계 단독 배포 가능)

| 단계 | 산출물 | 배포 게이트 |
|---|---|---|
| **P0 계약 동결**<br>LLM·네트워크 0 | `contract.py`, `rules.py`(+`validate_rules`), `schemas.py`와 golden fixture, `book.py`, `config.py`, `output.py`, `runner.py` 골격, `swing_main.py`, **최소 리포트**(P0판 `write_swing_report_tree`: 제목과 사유 표만), **store 골격**(append-only 기록. REVIEW만 쓰므로 점유는 없다).<br>골격 runner는 입력(플랫폼, 티커·시장, env, 설정, 시계, 날짜, book)을 검증한 뒤 계약에 맞는 결과를 낸다.<br>- entry: `REVIEW(PIPELINE_NOT_READY)`, `decided_by=RUNNER`, degraded true. signal_date는 평일 규칙(§3.2), `stale_after`는 그로부터, market은 시장 규칙, `sources`는 모두 `NOT_USED`. 실행 필드 없음, 키 점유 없음.<br>- manage: book 검증만 하고 store 조회(ENTRY_PLAN_*)를 건너뛴 뒤 `REVIEW(PIPELINE_NOT_READY)`. `previous_stop_price`·`entry_plan_id`·`exit_before`는 book 값, `position_snapshot_sha`는 §5.4 규칙. 이 동작은 P3의 manage workflow 전까지(P0–P2) 유지한다.<br>- settle: `SWING_SETTLE_JSON` 1줄, 모든 개수 0.<br>`PIPELINE_NOT_READY`는 §5.5 RUNNER 행에 있다(degraded ✔).<br>계약, 출력, rc, book, config, 격리, 배포 테스트. | 3.11과 KST에서 모든 suite 통과. alpha-pulse가 golden fixture로 파서와 book 빌더를 완성 |
| **P1 결정론 quant**<br>shadow, LLM 0 | `dataflows/swing_*`(+`configure_yfinance_cache`, 자체 `_dart_get`과 페이지), `quant/*`, Pre-Gate, brackets, gates, validator, `state.py`·`setup.py`·`graph.py`·`render.py`, quant-only workflow(Quant Pick 포함), store(claim, replay, variant, `nonrealtime.jsonl`), 완전한 `reporting.py`, evaluate와 `settle`. standard entry(플래그 없음)는 P2 전까지 계속 `REVIEW(PIPELINE_NOT_READY)`를 낸다.<br>probe 과제: 21:30 시점 Naver의 `basic.closePrice`, KRX 분봉으로 맞춘 D 정규장 봉(P4B-2가 `integration.totalInfos` 검사를 대신한다, §3.2), trend D행 의미와 Yahoo 당일 거래량. KRX 상·하한가 공표 쌍 수집. 지정 종목의 `iconInfos`. DART B·I 유형이 §3.5 분류 키워드를 모두 덮는지. | 10일 밤 동안 계약 위반 0. KR 교차검증 통과율 ≥ 95%. 매일 밤 settle 안정. alpha-pulse가 quant-only shadow를 기록 |
| **P2 LLM ENTRY**<br>shadow | `agents/*`, `picks`, `llm` 헬퍼, entry workflow, 요청 예산, 타임아웃. LLM 블록 동기화 테스트(§2.7). 선택: 신규 `scripts/smoke_swing_vertex.py` 1회 실행(swing이 고정한 (model, effort, thinking, max_tokens) 그대로) | KR 20일 밤 이상, 아래 조건 모두 충족(P3 진입 게이트):<br>계약 위반 0<br>REVIEW < LLM 경로 실행의 5%<br>게이팅 miss < 3%<br>ENTRY p95 wall < 12분<br>LLM ENTER 비율이 quant-only 후보 비율의 0.15–0.6배 안(초기 대역, 데이터로 조정)<br>역할별 권고율과 CIO 결정 보고<br>alpha-pulse replay 결과 이상 없음 |
| **P3 KR executable**<br>+ 결정론 MANAGE | KR에 `LIVE=entry`(`live_markets`는 `("KR",)` 그대로). P3형 manage workflow(강제 규칙과 `exit_before`, `PIPELINE_NOT_READY` 대체). alpha-pulse 쪽 A5–A13 구현: sub-ledger와 중복 fixture, watcher, OCO, 시간손절, `exit_before`. 그 뒤 book에 `sub_ledger_enforced=true`와 실제 capabilities를 선언한다. 소규모 슬리브(Q1) | 6주 또는 실주문 진입 20건 동안 집행 사고 0 |
| **P4A 백테스트 + P3 잔여** | §6.6 백테스트(quant-only, 컷오프 이후 LLM, 무작위 기준선, historical KOSCOM 공지 페이지 상한 10). F1(신호 세션 봉의 가격제한 검사, §3.2)과 가격제한 검사만 실패한 MANAGE 밤의 비가격 강제 규칙(§3.14). 리포트의 장기 등급 라벨 무력화(§6.1). M15(느린 env sweep 테스트의 병렬화). P3-06(OK가 아닌 공지·DART 소스 상태는 미검증, §3.10). 고른 P3 minor(K12–K14, K18, K20, K21, K23, K26, K40) | 3.13·3.10·3.11(KST) lane과 ruff, 승격 시 CI 매트릭스, 운영자 smoke 1회(quant-only, KR 2종목, 약 1개월, 별도 DART 키, 야간 시간 밖, summary.md 확인). F1과 `LIMIT_LOCKED`가 기대는 KRX 가격제한 식이 거래소 공표 쌍으로 확인될 것(P1 probe 점검표 5번 행, F1의 세 하한 구간 포함, §3.2. 하한 여유는 초안 식까지만 덮는다). shadow 밤 게이트는 두지 않는다(오프라인 도구이고, 잘못된 신호 세션 봉은 드물다) |
| **P4B 이후 확장** | Reviewer와 Catalyst 갱신(`manage_reviewer_enabled = True`, shadow 후 `full`). reflector(저장만, n ≥ 30이고 옵트인한 뒤에만 주입). MR/GAP/PEAD(거래량 의미가 확인된 뒤). KRX 공매도(정보용 `swing_krx_short.py`). 매크로·만기·MSCI 경고. VIX/FX/분배일. US 아침 배치 executable(`live_markets = ("KR","US")`, 코드 변경). 1시간봉 정산. 2단 목표. 병렬 분석가. 프로세스 간 limiter(필요할 때). CLI 서브커맨드(수정 금지 규칙이 풀린 경우에만) | 기능별 shadow 20일 밤 |

**문서 작업(단계마다)**
- CLAUDE.md
  - Common commands에 swing을 추가한다.
  - Architecture에 "Swing pipeline" 절을 추가한다: 진입점, 격리 규칙, 계약 위치, 금지 사항(비-swing 코드의 swing import 금지, 공유 캐시 쓰기 금지, 기존 파일 수정 금지).
- docs/INTEGRATION.md
  - §1c를 새로 쓴다: runner, stdout·plan·book 계약, rc, 시장 규칙, `canonical_json` 원문, A1–A18.
  - §2(레이아웃), §3(설정), §4(env와 파일시스템 표)를 갱신한다.
  - §1b에 "장기 전용"이라는 주석을 단다. 문서 끝(566-567)의 규칙에 따른 것이다.
- CHANGELOG `[Unreleased]`에 단계별 항목을 추가한다.
- `tests/swing_contract/README.md`

---

## 11. 확정된 결정 (브레인스토밍 중 열린 질문에 대한 사용자 답)

| # | 질문 | 결정 | 반영 |
|---|---|---|---|
| Q1 | 슬리브 규모와 위험 수치 | **권장 기본값**: 슬리브 NAV 5%, 위험 50/25 bps(슬리브 기준), 종목 상한 20%, ADV 1%, 최대 5종목, heat 300 bps, ADV20 ≥ 30억원 / $20M | §3.15 RULES, §5.9 A18 |
| Q2 | alpha-pulse 집행 능력 | **둘 다 구현 예정**: 장중 체결가 감시(buy-stop 트리거, market-on-touch 손절)와 종가 단일가 청산. TA는 `BUY_STOP_LIMIT`과 `LIMIT`을 모두 낸다. 실제 가능 여부는 book `capabilities`로 선언하고, 없으면 `EXECUTION_UNSUPPORTED`로 막힌다 | §3.10, §5.8, §5.9 A6–A7 |
| Q3 | US 실행 시각 | **P4까지 US는 shadow 전용**, P4에서 KST 07:00 별도 배치로 live | §1.2, §10 |
| Q4 | 장기 보유 종목과의 중복 | **허용, 티어 reduced**. A8 sub-ledger(`sub_ledger_enforced=true`)가 전제이고, 그날 장기 결과가 Sell/Underweight면 그 세션은 건너뛴다 | §3.12, §5.9 A8 |
| Q5 | 실적 이벤트 정책 | **넘겨 보유 금지**(확정·추정 실적 모두 `exit_before`), 날짜를 모르면 차단하지 않고 reduced와 경고 | §3.6 |
| Q6 | 비공식 KR 소스 | **fail-closed로 수용**: 소스가 안 되면 KR ENTRY는 NO_TRADE. 소스 건강을 alpha-pulse가 모니터링 | §3.1, §3.10, §5.9 A14 |
| — | LLM 구성 | **기존 심층분석과 동일**: Vertex `vertex_anthropic`, Opus 5.5/xhigh(deep), Sonnet 5.5/high(quick), adaptive thinking, max_tokens 32000, 같은 자격증명 | §2.7 |
| — | MANAGE 단계 배치 | MVP는 결정론 규칙, LLM Position Reviewer는 P4(shadow 후 `full`) | §2.4, §10 |

---

## 12. 리뷰 이슈 처리

### 12.1 초안 간 충돌과 선택

| 쟁점 | 초안들 | 선택 | 근거 |
|---|---|---|---|
| 리포트 줄 | `SWING_REPORT_SAVED:` (arch)<br>`Swing report saved:` (contract) | arch | 대소문자를 무시하고 찾아도 "report saved"가 나오지 않는다 |
| MANAGE JSON 줄 | 별도 `SWING_MANAGE_JSON:` (arch)<br>`SWING_PLAN_JSON` 공유 (contract) | arch | 관리 행동이 진입 계획으로 파싱될 수 없다 |
| 구조화 실패 시 출력 | JSON 없는 REVIEW (arch)<br>NO_TRADE JSON (contract) | REVIEW이되 JSON을 출력(사유만, 실행 필드 없음) | 체계적 실패를 기계가 판독할 수 있다. 결정과 혼동되는 문제는 스키마 불변식과 결정 줄로 막는다 |
| Critic 권한 | veto (agents)<br>advisory, 수량 축소 (contract) | veto | NO_TRADE가 1급 결과이고 실패는 닫혀야 한다 |
| 입력 오류 rc | 3 (arch)<br>2 (contract) | 3 | argparse의 2와 구분된다 |
| store 형식과 위치 | JSONL (contract)<br>RESULTS_DIR 파생 (arch) | JSONL을 RESULTS_DIR에서 파생한 경로에 둔다 | 운영 HOME은 영속되지 않는다 |
| OHLCV 캐시 | 공유 (arch)<br>분리 (quant) | 분리, 원자적 쓰기 | 장기 run을 오염시킬 유일한 경로를 제거한다 |
| R:R 정의 | 50/50 혼합 (quant)<br>T1 net (contract) | 단일 목표, net, 최악 체결가 기준 | 두 정의가 모순이었다. 구조 우선으로 바꿔 순환도 없앴다 |
| 진입 유효 기간 | 2세션 (quant)<br>1세션 (contract) | 1세션 | 중복 진입 위험을 구조적으로 없앤다 |
| 시간손절·exit style·partial 선택 | LLM이 선택 (agents) | 브래킷이 고정, partial은 50 | LLM 숫자를 0으로 만든다 |
| 사이징 | 수량 계산(quant)<br>% of NAV(agents)<br>% of sleeve(contract) | bps 파라미터 + 수량은 alpha-pulse | 단위·기준·소유자를 하나로 |
| PM 선택 범위 | 통과한 브래킷 중 자유 선택 (agents) | 검토된 1건 승인 또는 거절 | Critic 우회를 차단한다 |
| Trader 수정 루프 | 있음 (arch) | 없음 | 모든 메뉴 항목이 precheck를 통과하므로 루프의 실익이 없다 |
| 휴장일 표 | 있음 (quant)<br>없음 (contract) | alpha-pulse 달력을 권위로. TA는 US stale 판별용 소형 표만 | 만료돼도 조용히 틀리지 않고 실패한다 |
| drift 테스트 | `ast.dump` 해시 (arch) | 속성·시그니처·행동 테스트 | 해시가 Python 버전마다 다르다 |
| 지표 라이브러리 | stockstats (quant) | pandas | stockstats 함정 3가지를 확인했다 |
| env 이름 | `SWING_POSITION_CONTEXT` / `SWING_CONTEXT` / `SWING_STORE_DIR` | `SWING_BOOK`, `SWING_LIVE`, `SWING_RESULTS_DIR` | 계좌 스냅샷이 아니라 슬리브 book이다. `POSITION_CONTEXT` 부분 문자열을 피한다 |

### 12.2 이슈 처리표

ID 표기는 리뷰 JSON에 나온 순서를 따른다. S는 safety(1–20), D는 domain(1–25), L은 llm(1–20), C는 consistency(1–35)다.

이 표는 1차 리뷰의 처리 기록이다. 2차 리뷰에서 바뀐 내용은 §12.4가 우선한다. 예를 들어 #6의 "처음 나온 비-degraded 결정이 점유"는 §12.4 G1에서 "모든 ENTER와 shadow NO_TRADE, 그리고 처음 나온 비-degraded NO_TRADE가 점유"로 바뀌었다. 낱말 "live"는 realtime과 executable로 나뉘었다(G3).

| # | 이슈 (ID) | 해소 | 위치 |
|---|---|---|---|
| 1 | 단일 계약이 없고 접두사·어휘·CLI·rc·env·mode 표기가 충돌 (S1, C5, L10, C7-어휘, C20-키 이름) | `contract.py` 동결. SWING_* 접두사와 별도 MANAGE 접두사. 단계별 action enum. `*Pick`/`*Plan` 명명. 서브커맨드 CLI. rc 0/1/2/3. env 3종. mode는 소문자. `trade_date`와 `signal_date`를 함께 방출. 재정의 금지 AST 테스트 | §5.1, §5.7, §7.3 |
| 2 | Critic reject의 의미가 충돌하고 miss가 그대로 통과 (S1, D14, L4) | reject는 라우터 수준 veto. miss는 REVIEW. verdict별 ScriptedModel 테스트 | §2.5, §4.4.7 |
| 3 | 사이징 단위·기준·소유자 불일치 (S2, D1, L1, C1) | 수량은 alpha-pulse만 계산(A5). bps 정수와 pydantic 경계. 기준은 슬리브 equity. 티어 표 하나(50/25). golden 계산 테스트 | §3.12, §5.3 |
| 4 | 장기 계좌 채널, sub-ledger, 자기 체결 (S3, D13) | A8(a–e). `sub_ledger_enforced`가 없으면 `SUB_LEDGER_REQUIRED`. 중복 보유는 reduced. INTEGRATION.md에 명시 | §3.10, §5.9 |
| 5 | 컨텍스트가 없거나 깨지면 fail-open (S4, C2) | realtime에서 book 필수(rc 3). `--dev`만 예외이며 shadow로 강제. BOOK_STALE | §5.8 |
| 6 | 미체결 working entry와 중복 진입 (S4, D3, C3) | `valid_sessions=1`(첫 세션 마감에 취소). `working_entries`와 ENTRY_PENDING. 키는 `signal_date`. 처음 나온 비-degraded 결정이 점유(2차에서 모든 ENTER와 shadow NO_TRADE가 점유하도록 바뀜, §12.4 G1) | §3.10, §6.2 |
| 7 | 만료와 실행 시간 경계, 개장 후 도착하는 US 계획 (S5, D12, C23) | `stale_after`(+4일). 개장 후 수신분 폐기(A3). TOO_LATE. realtime 날짜 범위. US 아침 배치. MANAGE도 다음 세션 한정(2차에서 MANAGE `stale_after` = 다음 세션 개장으로 정의, §12.4) | §5.6, §5.9 |
| 8 | 계획 정체성, 멱등성, compare-and-set (S6) | `plan_id`는 payload 해시(`generated_at`, `run_id` 제외). `run_id`로 키 금지. `position_snapshot_sha`와 `previous_stop_price` | §5.3–§5.4, A11 |
| 9 | 가격 기준 혼합 (S7, D6, C15) | 레벨은 명목 프레임, 수정 프레임은 수익률·RSI·RS 전용. 배당락 fixture 테스트 | §3.3 |
| 10 | env override로 위험 상수 변경 가능 (S8, C20) | 상수는 코드(`rules.py`). env override 없음. 경계 위반은 rc 3. `rules_hash` 방출. `.env` 로드 전 스냅샷 | §3.15, §7.3 |
| 11 | 공유 운영 자원 (S9, C21) | 장기 배치 이후 순차 실행. 별도 GCP 프로젝트 선택지. 자체 캐시와 원자적 쓰기. 공유 파일 미접촉. AV 미사용. 감시 | §7.4 |
| 12 | 수치 코드 다중 사본, R:R 정의 모순, 순환 목표 (S10, C11, C12, D8) | 기능별 단일 소유 모듈. `rr_net` 단일 정의. 구조 우선 목표와 수평선 상한. 성질 테스트 | §2.1, §3.9 |
| 13 | id 형식 불일치 (S11, L2, C6) | 단일 문법. 실행별 Literal enum과 정규화 validator. 렌더된 id와 스키마 일치 테스트 | §5.1–§5.2 |
| 14 | MANAGE가 검증 안 된 데이터로 강제 청산 (S12, C17-sessions_held) | 검증을 먼저(신선도, NaN, KR 교차검증, `sessions_held` 대조). 실패하면 REVIEW | §3.14 |
| 15 | store의 HOME 기본값, 영속 루트, 정산 경합, replay (S13, C18) | swing_root는 필수이거나 파생. HOME 기본값 없음. 정산은 `settle` 명령만. flock 안에서 점유 확인 후 추가. replay | §6.1–§6.3 |
| 16 | 경로 충돌 가드 부족 (S14) | PATH_COLLISION 규칙 | §6.1 |
| 17 | drift 해시가 버전에 의존하고 과잉 고정 (S15, C35) | 해시 고정 제거. AST 속성 부분집합, 시그니처, 행동 테스트 | §7.6 |
| 18 | "정확히 3줄"의 근거와 인코딩 (S16) | fd 수준 firewall 필수, utf-8 fdopen. `print`와 `os.write` 테스트 | §5.7 |
| 19 | KRX 가격제한 공식과 fixture 오류 (S17, D4, C29) | 기준가 호가단위로 절사한 폭. 공표 쌍 fixture. 구간 경계 사례 | §3.8 |
| 20 | 달력 권위와 휴장표 (S18, D17, C16) | 달력 권위는 alpha-pulse(A13). TA는 세션 수와 절대 `exit_before`. US 휴장표는 stale 판별용이고 만료 시 JSON 경고. 특수 장시간은 alpha-pulse | §3.2, A13 |
| 21 | 테스트 1과 guard 리터럴 충돌 (S19) | 검사 범위를 프롬프트와 렌더 결과로 한정. output.py 가드 상수 허용 | §9 |
| 22 | harness 재사용 불가, fake 부족 (S20, C24) | `tests/swing_contract`에 자체 fake 레이어(Adj Close 봉, Naver·DART 경로). alphapulse_contract는 수정하지 않음. PM 도달 단언 | §9 |
| 23 | 절대 이벤트 청산일 부재, 추정 창 누락 (D2, C14) | `exit_before`(+reason). 추정 창 포함. MANAGE로 전달. 가장 이른 조건이 이김(A7) | §3.6, §5.3 |
| 24 | KR 피드 의미 변화(시간외 포함), 거래량 불일치 (D5) | 레벨은 Yahoo 정규장. 지연 기준가 교차검증. Naver `closePrice` 미사용. D 거래량은 잠정이고 게이트는 D−1까지. P1 probe | §3.2 |
| 25 | 돌파 트리거가 오늘 고점을 뺌 (D7) | `hh20_incl`. 거절 봉 제외 | §3.7 |
| 26 | 점수 구조가 US를 배제하고 MR을 감점 (D9) | 점수는 순위 전용. RESTRICTED는 RS STRONG과 reduced. US 최상 셋업 통과 테스트. MR(P4)은 60세션 RS | §3.4 |
| 27 | 보유 기간 내 corporate action, Yahoo 소급 조정 (D10) | CORP_ACTION_PENDING(60일). REF_PRICE. MANAGE 강제 CORP_ACTION. 최근 off-tick → PRICE_UNVERIFIED. 정산 시 VOID | §3.5, §3.10, §6.3 |
| 28 | bar walk 관례, LIMIT 시가 취소와 체결의 모순 (D11, D21) | arm-after-open 공통 모델. 경로 휴리스틱, ambiguous 표시, 보수 변형. 상한가 고착 미체결. 변수명(Lim/Lo) 정리. LIMIT 규칙을 alpha-pulse와 일치 | §6.3, A6 |
| 29 | MANAGE 이벤트 청산 시점 (D15) | 반응일 기준으로 `exit_before`를 앞당김. t+1은 경고만 | §3.14 |
| 30 | VI와 단기과열 (D16) | static VI 경고 정의(§3.5 "KR 미시구조 경고" 표, 2차에서 추가). 단기과열은 BLOCK과 ALERT_OR_HALT. 프롬프트 문구. A12 | §3.5, §4.3, §5.5 |
| 31 | 사이징이 갭 리스크를 무시 (D18) | `max_position_bps`에 갭 상한(`gap_p99`) | §3.12 |
| 32 | 구조 손절이 저점 1틱 아래, hh250 NaN (D19) | buffer = max(0.2·ATR, 2틱). 260세션 하한과 `min_periods` | §3.3, §3.7 |
| 33 | 실행 파라미터 불일치 (D20, C13, C7-범위) | `rules.py` 단일. 시간손절은 셋업 고정. partial은 50. tighten 규칙 하나. 비용 표 하나. 유효 1세션. 기본값 테스트(2차에서 `validate_rules` 경계 + 실효 손절 상한으로 정의, §12.4 G27) | §3.15 |
| 34 | 평가 지표 오정의 (D22) | planned R과 realized R. 계획당 기대값(NO_FILL = 0). 슬리브 가중 PnL. 체결 시점 기준 벤치마크. 무작위 진입 기준선 | §6.3, §6.6 |
| 35 | 백테스트 PIT 차이, 컷오프 이전 LLM (D23, L11) | PIT 라벨. 같은 날 공시 라벨. 추정 창과 상태 불명 차단은 realtime과 동일(2차에서 상태는 PIT 소스로만 판정, §12.4 G15). LLM 경로는 2026-07-01 이후만. sentiment 스텁 라벨 | §6.6 |
| 36 | 상품과 정지 판별 부족 (D24, C22-코드) | `stockEndType`, 스팩, 우선주, 6자리 코드. US `quote_type` EQUITY. 거래량 0 | §3.5, §3.10 |
| 37 | Skeptic의 일반 반전 기저율, Reviewer의 T1 문구 (D25) | `track_record`가 없으면 'not in brief'. partial은 목표 아래 저항 기준으로 표현 | §4.4.5, §4.4.10 |
| 38 | 엄격한 제약, free-text 비용, 예산 과소평가 (L3, C19) | `invoke_structured_or_none`(판단 노드는 fallback 없음). 숫자 필드 제거. 관대한 필드. docstring. 요청 상한 16/6. 타임아웃 | §4.2, §4.5 |
| 39 | PM이 검토되지 않은 브래킷으로 진입 가능 (L5, C10) | PM 스키마에 bracket_id 없음. 승인과 거절만 | §4.4.8 |
| 40 | LLM이 숫자·날짜 파라미터를 자유 선택 (L6) | `time_stop`, `exit_style`, `partial_pct` 제거. 브래킷이 고정 | §4.1, §5.2 |
| 41 | 프롬프트가 없는 데이터를 요구, brief 키 불일치 (L7, C27) | BRIEF_SECTIONS enum과 이름 테스트. breadth, weekly, 보호예수, US 야간 단서 삭제. 1/5/20 수급은 코드가 계산 | §3.13 |
| 42 | LLM이 옮겨 적은 숫자를 권위로 취급 (L8) | NUMBERS_RULE은 코드 블록만 권위로 인정. 분석가 숫자 표 요구 금지 테스트 | §4.3 |
| 43 | 구조화 실패가 조용히 묻힘 (L9) | 역할별 miss 코드, degraded, 게이팅 miss는 REVIEW(JSON 포함), `llm_log` | §5.5 |
| 44 | NO_TRADE 편향 누적 (L12) | `decided_by` 단계 태그. 대칭 문구. 단계별 거부율. quant-only 대비 ENTER 비율 대역(P3 게이트) | §4.1, §10 |
| 45 | Reflector의 None 포맷, reflection 오류 (L13) | 코드 렌더와 'n/a'. outcome을 먼저 기록. reflection은 best-effort | §6.5 |
| 46 | narrative 손실, ID_RULE 위치, 'none' 값 (L14) | `include_raw`. 단어 수 상한. ID_RULE을 마지막에. `no_setup` | §4.2, §5.2 |
| 47 | 토론과 Critic의 중복, 프롬프트 순서, 조기 종료 부재 (L15) | Critic은 실행 리스크로 한정. 공통 근거를 앞에. Setup 직후 라우팅 | §4.4.7, §2.3 |
| 48 | effort 설정 불일치와 미검증 (L16) | `config.py`에만 둔다. 검증된 쌍만(Sonnet high, Opus xhigh). smoke 실행 | §2.7 |
| 49 | 지연 예산 부재 (L17) | 실행 타임아웃. p50과 p95 측정. US 아침 배치. 병렬 분석가는 P4 | §8, §10 |
| 50 | 교훈을 통한 드리프트 (L18) | 코드 통계만 주입. n ≥ 30과 옵트인 전에는 LLM 교훈 금지. shadow 회고 제외 | §6.4 |
| 51 | Reviewer thesis의 출처 불명 (L19) | store에서 `entry_plan_id`로 조회, 없으면 rc 3. 의미는 하나 | §5.8 |
| 52 | 뉴스 이중 수집, 소유 모듈 부재 (L20, C26) | Quant 노드가 페이지 단위 뉴스(분 단위 cutoff)를 한 번 수집해 Catalyst에 전달. DUPLICATE_SOURCES_RULE. sentiment 재사용은 수용 | §3.1, §4.4.3 |
| 53 | 강제 MANAGE 청산을 표현할 수 없어 HOLD로 떨어짐 (C4) | `forced_by` 합집합. 강제 행동은 HOLD로 강등되지 않고 실패하면 rc 1. 코드별 테스트 | §5.4 |
| 54 | 상태 키 어휘가 4종 (C8) | SWING_STATE_KEYS 하나와 테스트 세 개 | §2.6 |
| 55 | 토폴로지, 노드 이름, 경로 맵 불일치 (C9) | 단일 토폴로지와 N_* 상수. 선형 1라운드 토론. 수정 루프 없음. 경로 맵 완전성 테스트 | §2.3–§2.5 |
| 56 | MANAGE 입력 스키마가 3종 (C17) | 체결 사실은 `SwingBookInput.positions`, 나머지는 store의 진입 계획. `sessions_held` 대조 | §5.8 |
| 57 | KR 지뢰·지정 검사가 fail-open (C22) | `DISCLOSURES`/`NOTICES`/`KR_STATUS_UNVERIFIED`가 ENTRY 차단. MANAGE는 경고. 6자리 유니버스 | §3.10 |
| 58 | 롤아웃, shadow, 킬스위치 부재 (C25) | `TRADINGAGENTS_SWING_LIVE` 3단계, 기본 off. 휴면 배포. 단계별 게이트 | §7.5, §10 |
| 59 | 계좌 격리 명명 규칙의 모순과 잘못된 전제 (C28) | `test_position_context`가 `agents/`만 스캔함을 확인(`:420-423`). swing 자체 토큰 스캔. 블록 빌더 위치 지정 | §2.6 |
| 60 | YAGNI (C30) | **삭제**: 체크포인트, 수정 루프, 토론 라우터와 라운드 설정, critic·trader 토글, no-trade note LLM, `__main__.py`, 일반 env override, 해시 고정, 3티어와 4개 상한(→ 2티어).<br>**P4로 연기**: 공매도, 매크로·만기·MSCI, VIX/FX/분배일, MR/GAP/PEAD, 2단 목표, shadow 회고, 백테스트 부가 기능 | §1.2, §10 |
| 61 | 관측성과 비용 가드 부재 (C31) | `SWING_STATS` stderr. JSON `sources`. A14 알림. 요청 상한. reflection 상한 | §5.7, §4.5, §6.5 |
| 62 | 문서 갱신 계획 부재 (C32) | 단계별 문서 작업 | §10 |
| 63 | 병렬 실행이 같은 스냅샷을 봄, 순위 필드 부재 (C33) | 최종 권한은 alpha-pulse(A9). `setup_score`, `rr_net`, `generated_at` 방출 | §5.3, A9 |
| 64 | 방출 가격 타입과 dataflows 반환 타입 미정 (C34) | KRW는 int, USD는 소수 둘째 자리, 호가 정렬 검증. dataflows 내부 dataclass | §3.1, §5.3 |

### 12.3 코드 사실 검증 이슈 처리

통합본을 실제 코드에 대조한 검증 단계의 이슈 15건(V1–V15)과 자체 리뷰 1건(V16), 모두 16행이다. 모두 이 문서에 반영했다. 2차 리뷰에서 바뀐 내용은 §12.4가 우선한다.

| # | 등급 | 이슈 | 해소 | 위치 |
|---|---|---|---|---|
| V1 | major | I8(HOME 쓰기 0)이 realtime에서 거짓: yfinance 자체 sqlite 캐시가 `~/.cache`에 쓰임 | swing 프로세스에서 `yfinance.set_tz_cache_location(<swing_cache>/yfinance)`. 2차에서 호출 위치(`configure_yfinance_cache`, runner 5단계)와 테스트(호출 순서 spy, 새 HOME subprocess)를 고정(§12.4 G25) | §3.1, I8 |
| V2 | major | 타입이 틀린 장기 env 값이 import 시점에 swing을 죽임 | `swing_main`이 화이트리스트 밖 `TRADINGAGENTS_*`를 import 전에 `""`로 덮음. import 실패는 rc 3. subprocess 테스트 (2차에서 예외 없이 모든 `TRADINGAGENTS_*`를 비우도록 바뀜, §12.4 m18) | §2.1, §7.3 |
| V3 | major | 새 CI 레인이 `ci.yml` 수정을 요구해 I1 위반 | 레인 삭제. 기존 3.11/KST 매트릭스가 자동 포함 | §7.2, §9 |
| V4 | major | alpha-pulse pull 가드가 `swing_main.py` 실행을 보지 못함, "main push = 배포" 문구 부정확 | A17 가드 확장, 시작 시 전 모듈 import, 배포는 운영 브랜치 승격 | §2.1, §5.9, §7.5 |
| V5 | major | OpenDART `013`(공시 없음)을 실패로 보면 조용한 종목이 막힘, `020` 구분 불가, corpCode가 장기 캐시를 씀 | `013` → 빈 목록, 상태 코드 파싱 분류, 자체 corpCode | §3.1 |
| V6 | minor | 재사용 sentiment 노드의 free-text 폴백과 요청 3회 | 유일한 폴백 노드로 명시, 헤더 정규식으로 miss 판정, 예산 3회 | §4.4.3 |
| V7 | minor | 기존 walk가 import 시점 파일 쓰기를 검사하지 않음 | swing 모듈 전체에 `run_probe`(쓰기·네트워크·프로세스 0) | §7.2 |
| V8 | minor | CI에 3.10 잡이 있음 | swing 코드를 3.10 호환으로, AST 금지 목록 테스트. 2차에서 권위 있는 검사를 3.10 잡의 import 테스트로 정함 | §2.1, §9 |
| V9 | minor | 모듈 최상단 스냅샷이 ruff E402에 걸림 | 스냅샷과 import를 `_main()` 안으로 | §2.1 |
| V10 | minor | 리졸버 메서드는 5개 | 차용 4개 + 자체 `_llm_for`, 5개 시그니처 고정 | §7.6 |
| V11 | minor | role 경로가 `llm_max_retries`를 전달하지 않음, 무력화 목록 누락 2개 | 자체 `_llm_for`가 `max_retries` 추가(2차에서 deep 역할의 role 경로에만, quick은 tier 경로가 이미 전달, §12.4 G14), 목록 보강 | §2.7, §7.3 |
| V12 | minor | 기존 smoke 스크립트는 Opus `max`를 시험함 | 운영 nightly를 근거로, 선택적 신규 `smoke_swing_vertex.py` | §2.7, §10 |
| V13 | minor | `.env` 무시 테스트는 in-process로 불가 | subprocess 테스트 | §7.3 |
| V14 | minor | `get_news`는 날짜 단위라 분 단위 cutoff 불가 | 분 단위는 KR `swing_naver`만, historical에서 US 뉴스 NOT_PIT 라벨(2차에서 historical sentiment는 스텁이고 경고 `SENTIMENT_NOT_PIT`만 남김). P4A: Catalyst가 그 뉴스를 읽으므로 realtime이 아닌 빌드의 창은 `as_of`의 ET 날짜 전날에서 끝남 | §3.1, §4.4.3, §6.6 |
| V15 | minor | wheel 완전성: namespace package와 비-.py 데이터 파일 | 모든 디렉터리에 `__init__.py`, 데이터는 `.py` 또는 `tests/` | §7.2 |
| V16 | (자체 리뷰) | `fcntl`은 POSIX 전용이라 Windows에서 import가 깨질 수 있음 | lock 함수 안에서 지연 import, 비-POSIX는 rc 3 `PLATFORM_UNSUPPORTED`(2차에서 검사를 runner 0단계로 옮김) | §2.8, §6.2 |

### 12.4 스펙 리뷰(2차) 이슈 처리

2차 리뷰는 4개 관점(consistency 33건, plan_ready 23건, edits 16건, numbers 13건, 모두 85건)이었고, 검증자가 판정과 수정안을 붙였다. 아래 G1–G27은 같은 문제를 묶은 그룹(blocker·major)이고, m1–m27은 minor 항목이다. 사용자 결정(§1.4, §11)은 다시 열지 않았다. 기존 파일 수정을 계획에 넣지 않았다(I1). 반영본을 검증자가 다시 본 뒤 나온 major 2건(G1·G4 상호작용, G23의 historical as_of)은 해당 행에 "검증 후속"으로 덧붙였다.

| # | 이슈 (ID) | 해소 | 위치 |
|---|---|---|---|
| G1 | degraded ENTER가 키를 점유하지 않아 재실행이 두 번째 ENTER를 낼 수 있음 (consistency-1).<br>검증 후속(G1·G4 상호작용): 실행 게이트가 degraded ENTER를 shadow NO_TRADE로 바꾸면 점유하지 않는데도 SHADOW 브래킷이 붙어 §6.3("(key, variant)마다 정산 대상 하나")·A11("shadow는 비-degraded")과 모순되고, 재실행마다 SHADOW 기록이 쌓이며 track_record가 degraded shadow만 빼서 shadow 통계와 executable 통계가 어긋남. 계획 수준 `degraded`의 정의가 없음 | `claims_key = ENTER or shadow or (NO_TRADE and not degraded)`. 모든 ENTER와 shadow NO_TRADE가 degraded 여부와 무관하게 점유하고, REVIEW·shadow 없는 degraded NO_TRADE는 점유하지 않는다. 계획 수준 degraded는 `contract.plan_degraded` 하나(degraded ✔ 사유 코드, ENTRY 증거 노드 miss 경고 3종, KR 소스 경고가 있는 MANAGE HOLD)이고 방출 모델 불변식(§5.3 9번, §5.4)으로 다시 검사한다. Early Exit와 validator가 증거 노드 miss 경고를 싣고, degraded PM NO_TRADE는 counterfactual이 없다. store 불변식 `bracket_for_eval ≠ null ⟹ claims_key`. A11은 첫 ENTER, 첫 shadow NO_TRADE(둘 다 degraded 무관) 또는 첫 비-degraded NO_TRADE가 키를 잠그고, 다른 `plan_id`는 거절·알림. MANAGE도 같은 원칙(실행 행동은 늘, HOLD는 비-degraded만). test_store 사례(degraded ENTER, degraded shadow 재실행 → 같은 `plan_id`, 정산 대상 하나), `plan_degraded` 표 테스트 | §0, §2.1, §2.2, §2.3, §4.4.2, §4.4.3, §5.1, §5.3, §5.4, §5.5, §5.6, §6.2, §6.3, §6.4, §8, A3, A11, §9, §12.2 |
| G2 | "US는 P4까지 shadow"(결정 10)를 TA가 강제하지 않음 (consistency-2, plan_ready-1) | `RULES.live_markets = ("KR",)`(rules_hash 포함, `validate_rules`가 {KR, US}의 부분집합 검사, P4 코드 변경으로만 US 추가). 실행 게이트에 `MARKET_SHADOW_ONLY` + shadow(VALIDATOR, degraded ✘). §7.5 표에 시장 열. "US + LIVE=entry → MARKET_SHADOW_ONLY" 시나리오 | §0, §1.2, §1.4, §3.15, §5.3, §5.5, §5.6, A1, §7.5, §9 |
| G3 | 낱말 "live"의 두 의미. 한쪽으로 읽으면 SUB_LEDGER_REQUIRED가 P1·P2 shadow를 모두 막음 (consistency-3, plan_ready-2, edits-3) | realtime과 executable을 contract.py 술어로 정의(§2.8). SUB_LEDGER_REQUIRED·EXECUTION_UNSUPPORTED는 executable에서만 차단하고, 그 밖에는 경고 `CAPABILITY_NOT_DECLARED`와 두 진입 종류 메뉴(실효 진입 종류)로 shadow 브래킷을 낸다. 맨 "live"를 모두 둘 중 하나로 바꿨다 | §0, §1.2, §2.8, §3.1, §3.2, §3.7, §3.10, §3.11, §5.5, §5.8, A8, §6.6, I8, §7.5, §10, §12.2–§12.3 |
| G4 | Quant Pick 미정의, quant-only가 언제나 REVIEW(PM_MISS) (consistency-4, plan_ready-6) | Quant Pick이 `swing_quant_pick = {bracket_id: "B1", tier}`를 쓴다(tier는 quant가 아는 강제 사유 4개). Validator 0단계. 실행 게이트 사유를 고정 순서로 모두 모은다(QUANT_ONLY, ENTRY_DISABLED, MARKET_SHADOW_ONLY, HISTORICAL, DEV_MODE, TOO_LATE). TOO_LATE는 `as_of` 기준이고 historical에서 생략. shadow NO_TRADE는 최상위 setup·setup_score·bracket_id·rr_net을 정보용으로 채운다(불변식 1·8). 검증 후속: shadow NO_TRADE의 `degraded`는 ENTER 후보의 값 그대로이고(실행 게이트 사유는 모두 ✘라 증거 노드 miss만 true), shadow는 ENTER처럼 언제나 점유한다(G1) | §2.3, §2.6, §3.12, §5.3, §5.5, §5.6, §6.2, §9 |
| G5 | 공유 `route_after_pregate` 경로 맵 때문에 두 워크플로 모두 compile 실패 (consistency-5) | entry `{N_SETUP, N_EARLY_EXIT}`, quant-only `route_after_pregate_quant` `{N_QUANT_PICK, N_EARLY_EXIT}`. 워크플로마다 "맵 대상 ⊆ 노드", "반환값 ⊆ 맵" 테스트. langgraph `state.py:1150-1155`(1.2.11)를 직접 확인 | §2.5, §9 |
| G6 | store 키에 variant가 없어 quant-only·dev·historical 실행이 운영 키를 점유 (consistency-6, plan_ready-3, edits-2) | `StoreKey`에 variant ∈ {standard, quant_only}, 같은 파일·같은 variant 안에서만 replay. `--dev`·`--historical`은 `<swing_root>/store/nonrealtime.jsonl`. 실행 가능은 운영 파일 standard뿐이고 A11 키는 그대로(플래그 실행 결과는 잠그지 않음). settle·track_record는 (key, variant)마다 하나. variant 쌍별 test_store 사례 | §0, §2.2, §2.8, §6.1, §6.2, §6.3, §6.4, A11, §9 |
| G7 | alpha-pulse의 YYYYMMDD가 `_validate_trade_date`에서 실패하고 미래 판정이 프로세스 TZ (consistency-7, plan_ready-9, edits-1, numbers-4) | swing 자체 파서(`main._iso_date` 규칙의 3.10 안전 사본, import 안 함)로 ISO 정규화. 미래·realtime 범위는 KST 시계로 판정, DATE 생략 = KST 오늘, `_validate_trade_date`는 쓰지 않는다. JSON `trade_date`는 ISO, 소비자는 정규화해 비교. 두 형식 rc 테스트(3.10, NY 레인). rc 3 코드 이름을 `DATE_OUT_OF_REALTIME_RANGE`로 | §2.1, §2.2, §2.8, §5.3, §5.7, A1, A2, §7.6, §9 |
| G8 | 코드 → (단계, degraded)가 한 값으로 정해지지 않음 (consistency-8) | `REASON_META`: 코드 → (`allowed_stages: frozenset[Stage]`, `degraded`). 방출 모델이 `decided_by ∈ allowed_stages` 검사. ReasonCode와 WarningCode는 별도 Literal 네임스페이스이고 사유 코드만 단계·degraded를 가진다 | §5.1, §5.3, §5.5, §9 |
| G9 | MANAGE REVIEW 경로에 사유 코드가 없음 (consistency-9) | DATA_UNAVAILABLE·QUANT_ERROR·BAR_NAN(DATA_STALE·PRICE_UNVERIFIED와 함께)을 {PRE_GATE, MANAGE_RULES}로. MANAGE 경고에 NOTICES_UNVERIFIED. 모든 MANAGE REVIEW 경로에 코드가 있다 | §3.10, §3.14, §5.5, §8 |
| G10 | `risk_per_share`가 호가 검사를 받는 Price이고 USD ceil이 1달러 단위 (consistency-10, plan_ready-7, numbers-1/2) | 새 타입 `RiskAmount`(KRW int ≥ 1, USD 소수 둘째 자리, 호가 검사 없음). brackets.py가 `c_ceil = ceil_to_unit(limit × cost_bps/1e4, 1원 또는 0.01달러)`(Decimal)와 `risk_per_share = limit − stop + c_ceil`(정확히)을 만든다. 같은 c_ceil을 rr_net, settle R, MANAGE `open_r`·TS1이 쓴다. 불변식 5는 정확히 일치, 불변식 3은 호가 필드를 이름으로 꼽음, A4도 같은 식. §3.9 예시 재계산: 73,000 × 30/1e4 = 219 → R 2,419, rr 2.43(값 유지). US 예 0.13, 3.78 | §0, §3.9, §3.12, §3.14, §5.3, §6.3, A4, §9 |
| G11 | `canonical_json` 미정의, `CODE_VERSION`을 실을 필드가 없음 (consistency-11, plan_ready-8) | contract.py `canonical_json(o) = json.dumps(o, sort_keys=True, separators=(",",":"), ensure_ascii=True, allow_nan=False)`를 A3(INTEGRATION §1c)에 그대로 옮긴다. `position_snapshot_sha`는 `json.loads`가 돌려준 position dict 그대로(pydantic 전). book → sha golden 쌍. `code_version` 필드를 SwingEntryPlan·SwingManagePlan·settle JSON에 추가하고 `plan_id` 해시에서 뺀다 | §2.1, §5.1, §5.3, §5.4, §5.7, §5.8, A3, §5.10, §9 |
| G12 | PATH_COLLISION이 이미 덮인 cfg 키와 비교하고 `<cache>`가 모호 (consistency-12, plan_ready-12, edits-4) | `validate_swing_config(cfg, *, lt_results_dir, lt_cache_dir)`. `swing_cache = <lt_cache>/swing = cfg["data_cache_dir"]`이고 swing 캐시 경로(bars/, dart_corpcode.zip, yfinance/)는 모두 그 기준. swing_root·swing_cache는 절대 경로. `--dev` 밖에서 CACHE_DIR이 없으면 rc 3 `CACHE_ROOT_UNSET`. 빈 swing env = 미설정. `<cache>` 표기를 `<swing_cache>`·`<lt_cache>`로 모두 바꿨다 | §0, §2.7, §3.1, §5.7, §6.1, I8, §7.3, §12.3 |
| G13 | `SwingConfigError` 하나가 rc 3 코드 셋으로 갈림 (consistency-13) | 예외가 자기 코드를 가진다(CONFIG_INVALID, LIVE_LEVEL_INVALID, PATH_COLLISION, SWING_ROOT_UNSET, CACHE_ROOT_UNSET, TEST_CLOCK_FORBIDDEN, PLATFORM_UNSUPPORTED). runner는 그 코드를 그대로 출력한다. ASSET_UNSUPPORTED의 발생 조건은 G17 | §2.7, §2.8, §5.7, §7.3 |
| G14 | `role_models` 범위와 재시도 문단이 서로 모순 (consistency-14, plan_ready-11, edits-5) | `role_models`는 deep 역할만. quick은 `_llm_for_tier("quick")`가 `build_llm_kwargs`로 이미 max_retries를 넘기고(`factory.py:141-143`), deep은 swing `_llm_for`가 role 경로에 더한다. 범위 밖 역할은 KeyError. §7.3은 "모든 swing LLM의 재시도 횟수". 테스트는 `create_llm_client` monkeypatch와 확장 `NODE_ROLES`로 역할을 가리고 `role_models`를 덮어쓰지 않는다. quick 역할은 클라이언트 하나를 공유 | §2.2, §2.7, §7.3, §9, §12.3 |
| G15 | historical KR 실행이 늘 KR_STATUS_UNVERIFIED로 막힘 (consistency-15) | historical에서 Naver basic의 시점 필드는 NOT_PIT로 버리고(차단 안 함, 경고 `KR_STATUS_NOT_PIT`) 정적 필드만 상품 판정에 쓴다. 지정·정지는 PIT 소스(`as_of` 이전 KOSCOM 공지, DART I, 거래량 0 봉)로만. 기대 마지막 세션은 지수 봉. historical은 executable이 될 수 없으므로 안전하다 | §3.1, §3.2, §3.5, §3.10, §5.5, §6.6 |
| G16 | P0 골격이 P1 모듈(리포트·store·봉)에 기대고 manage NO_TRADE는 불가 (plan_ready-4, consistency-22, edits-16) | P0 entry·manage 모두 `REVIEW(PIPELINE_NOT_READY)`, RUNNER, degraded ✔(점유 없음, 실행 필드 없음). signal_date는 평일 규칙, `sources`는 NOT_USED. 최소 리포트와 store 골격을 P0 산출물로 옮김. manage는 P3 전까지 store 조회 생략. settle은 0건 1줄. §5.5 RUNNER 행에 추가 | §0, §3.2, §5.5, §5.7, §5.8, §10 |
| G17 | 시장 규칙이 없고 도달할 수 없는 코드가 있음 (plan_ready-5, edits-14, consistency-26) | `contract.market_of`: `^[0-9]{6}\.(KS\|KQ)$` → KR, `^[A-Z]{1,5}([.-][A-Z])?$` → US, 그 밖(접미 없는 6자리, .T·.PA, 영숫자 KR 코드) → rc 3 ASSET_UNSUPPORTED. Pre-Gate의 UNSUPPORTED_MARKET 삭제, `safe_ticker_component` 실패는 rc 3 TICKER_INVALID, POSITION_NOT_OPEN 삭제. 봉이 없으면 signal_date = close(d) + buffer ≤ as_of인 최근 평일(degraded) | §2.2, §2.8, §3.1, §3.2, §3.10, §5.7, §9 |
| G18 | 시계 주입 지점이 없어 golden이 시각에 따라 바뀜 (plan_ready-10) | `runner.main(argv, *, environ, clock=None)`. graph·validator는 주입한 시계와 `as_of`만 쓴다. subprocess 시험 시계는 `TRADINGAGENTS_SWING_TEST_MODE=1` + `TEST_NOW`이고 `live_level == off`일 때만 받는다. LIVE ≠ off면 rc 3 `TEST_CLOCK_FORBIDDEN`. in-process 테스트는 clock을 직접 넘긴다. 기준 시각 2026-09-17T23:00:00+09:00 | §2.2, §2.8, §3.2, §5.9 A1, §5.10, §7.3, §9 |
| G19 | `dart_get`의 고정 timeout·재시도, list.json 페이지 처리 없음 (plan_ready-13, edits-7, edits-9) | swing_dart.py 자체 `_dart_get(path, params, *, timeout, max_retries)`(RULES 값, `safe_get(..., secret=key)`), `get_api_key`만 재사용, 013 → 빈 OK, 010/011/020을 직접 분류. `total_page`를 따라가고 `dart_max_pages`(5) 안에 창을 못 덮으면 PARTIAL → DISCLOSURES_UNVERIFIED. pblntf_ty는 B·I만. 요청 예산 2–10회. drift 테스트는 `dart_get` 의미만 고정하고 실행 중에는 부르지 않는다. §2.2 import 표와 §3.1 문구 수정 | §2.1, §2.2, §3.1, §3.10, §3.15, §7.4, §7.6, §9, §10 |
| G20 | KR 교차검증의 세는 기준과 D행 처리 모호 (plan_ready-14) | Yahoo 세션 기준 최근 5세션(≤ D) 중 Naver 행이 있는 날만 비교, 모두 1틱 이내 + 4쌍 이상. D행이 없으면 건너뛰고 `SIGNAL_DAY_FLOW_MISSING`(이 경고의 발생 조건). Yahoo 봉이 없는 Naver 날짜는 PRICE_UNVERIFIED | §3.2, §3.15, §5.5, §9 |
| G21 | golden 가격을 정하는 레벨 정의가 열려 있고 RULES 밖 숫자가 있음 (plan_ready-15, numbers-8, numbers-13, consistency-25) | pivot fractal(왼쪽 엄격·오른쪽 비엄격, i+2 ≤ t). BO 구조 손절 = 최근 15세션의 가장 최근 확정 pivot low와 ll10. PB 고점 봉 = 최근 15세션에서 H == hh60인 가장 최근 봉(D·D−1이면 미검출), 눌림 저점 = 고점 봉 다음부터 D까지 min(L). ret_15 정의, `vol20_prev`를 `adv20_shares`로 이름 통일, 압축 플래그 = range10_atr ≤ bo_range10_atr_max, 레짐 기울기 = 지수 sma50_slope10. ATR 손절 `S = floor_tick(E − m·ATR)`, E = limit. PB E1 limit = `max(trigger, floor_tick(trigger + 0.3·ATR))`. 점수 가중치·문턱, RS SMA 창, BO pivot 15·무효화 0.25, KR 실적 대체값 91 ± 10, refresh 3평일, LIMIT_LOCKED 1틱, dart_max_pages를 RULES로. validate_rules 키 이름을 `max_adv_participation_bps`로 | §3.3, §3.4, §3.5, §3.7, §3.9, §3.10, §3.15, §4.4.9, §5.3 |
| G22 | KR 실적 대상 분기와 `exit_before` 범위가 열려 있고 golden과 맞지 않음 (plan_ready-16) | 대상 = 잠정실적이 아직 공시되지 않은 가장 최근 분기말(공시는 rcept_dt 직전 분기말에 매핑, 보고된 분기는 건너뜀). `exit_before`와 REF_PRICE는 보유 창 [s1, s1 + time_stop(+ 연휴 slack 3)평일] 안의 차단 이벤트만, 창 밖이면 null. golden을 005930.KS signal 2026-09-17(목)로 옮기고 실적 창 10-03–10-12가 보유 창(09-18–09-30) 밖이라 `exit_before = null`임을 계산으로 적었다 | §3.5, §3.6, §3.15, §5.3, §5.8, §6.2 |
| G23 | bar walk 판정 순서, settle DATE, track_record 집계 범위가 열려 있음 (plan_ready-17, numbers-7) | 세션마다 (1) 시가 갭 손절·목표 (2) 장중 손절·목표 (3) 이 세션 종가 청산(EXIT_BEFORE_EVENT, TIME_STOP. 무효화보다 앞섬) (4) 무효화 종가 → 다음 시가. 무효화는 체결 세션 종가부터. 체결 봉 MAE·MFE는 체결 이후 구간만. 마지막 봉에서 exit_before를 판정할 수 없으면 pending. `settle DATE` = DATE 21:30 KST historical, 생략 = 시계. track_record는 standard·ENTER·SHADOW·점유 기록만, quant-only는 별도 블록, counterfactual은 기회비용 지표에만. R과 MANAGE `open_r`은 c_ceil.<br>검증 후속(`--historical`·`settle DATE`의 as_of가 시계보다 뒤일 수 있음: DATE = KST 오늘의 14:00 실행이나 US 세션이 거래 중인 03:00 실행이 부분 봉을 확정으로 읽고, settle은 그 값으로 append-only outcome을 영구히 남김): historical(`--historical`, DATE를 준 `settle`, 백테스트 격자)은 `DATE 21:30 KST ≤ clock()`일 때만 돌고 아니면 rc 3 `DATE_INVALID`. `settle DATE`는 realtime 범위 검사를 받지 않음. rc 테스트: KST 오늘 21:30 전·후(같은 시각 포함), US 세션 진행 중(시계 03:00 KST) | §0, §2.8, §3.2, §3.14, §5.7, §6.3, §6.4, §6.6, §9 |
| G24 | 어휘 재정의 금지 규칙이 정의되지 않음 (plan_ready-18, consistency-19) | 범위 `tradingagents/swing/**`, 예외(contract.py, output.py 가드 상수, `agents/prompts.py` 템플릿, docstring). 규칙 1: 모듈 최상위 문자열 상수가 contract 값과 정확히 같으면 안 됨. 규칙 2: contract 어휘의 Literal은 contract 튜플로. `swing_main.py`는 범위 밖이고 `test_swing_main_sync.py`가 IMPORT_FAILED·접두사·rc 3을 맞춘다. `_KEEP`은 없어졌다 | §2.1, §5.1, §9 |
| G25 | yfinance 캐시 이동 시점이 다른 yfinance 사용보다 늦을 수 있음 (plan_ready-19, edits-6) | `dataflows/swing_bars.py`의 `configure_yfinance_cache(dir)`(→ `set_tz_cache_location`)를 runner가 설정 검증 직후, `peek_signal_date`·종목 식별·replay·settle보다 먼저 한 번 부른다. 테스트: `yf.Ticker`·`yf.download` spy로 순서, 새 HOME subprocess 뒤 `user_cache_dir()/py-yfinance` 없음 | §2.1, §2.8, §3.1, §6.1, I8, §7.2, §7.6, §9, §12.3 |
| G26 | 승격 가드가 P0 이후 모든 swing 단계를 거절 (edits-8) | `SWING_BASELINE = 1621a91`(swing 직전 prod)에 있던 파일만 보호한다. 그 파일이 직전 prod 대비 M 또는 D(이름 변경은 `--no-renames`로 옛 경로의 D)이고 문서 셋 밖이면 거절. swing 단계가 만든 파일은 자유. 판정은 경로 패턴이 아니라 기준 커밋의 파일 존재로 한다(기존 `docs/superpowers` vertex 문서는 보호됨, `git ls-tree 1621a91`로 확인). upstream 동기화 승격은 별도 절차 | I1, §7.2(4) |
| G27 | ATR 2.0 손절 후보가 늘 탈락하고 §0의 "1–3 ATR" 요약이 틀림 (numbers-3) | `atr_stop_multiples = (1.0, 1.5)`, `ATR_2_0` basis 삭제. §3.9에 분석적 상한 `max_stop_atr = (k·√ts − 3κ)/2`(BO ≈ 1.68 − 1.5κ, PB ≈ 1.98 − 1.5κ)와 예시의 ATR_1_5 탈락 계산. §0 요약은 "1 ATR 이상, 실효 상한 약 1.5(BO)·1.8(PB)". 기본값 테스트 = `validate_rules` 경계 + 실효 상한 테스트 | §0, §3.9, §3.15, §5.3, §9, §12.2 |
| m1 | historical sentiment 스텁이 miss로 잡혀 티어가 강등됨 (consistency-16) | 스텁은 miss가 아니다. SENTIMENT_ANALYST_MISS·강등·degraded 없이 경고 `SENTIMENT_NOT_PIT`만. §3.1 NOT_PIT 문구 수정 | §3.1, §4.4.3, §5.5, §6.6, §12.3 |
| m2 | 경고 발생 규칙, `time_exit_execution`, `sources` 키가 정해지지 않음 (consistency-17, plan_ready-20) | STATIC_VI_NEAR(trigger 또는 limit ≥ Close(D)·1.08), AFTERMARKET_ABOVE_LIMIT(시간외 > limit), AFTERMARKET_BELOW_STOP(시간외 ≤ stop), SIGNAL_DAY_FLOW_MISSING(G20), DEBATE_INCOMPLETE(토론 텍스트 빈 문자열). 모든 경고에 발생 규칙(§5.5 표). `time_exit_execution` = exit_at_close면 CLOSING_AUCTION, 아니면 NEXT_OPEN, book 없으면 CLOSING_AUCTION. `sources` 키 8개 고정, NOT_USED를 SourceStatus에 추가. §12.2 #30 위치 수정 | §3.1, §3.5, §5.3, §5.5, §12.2 |
| m3 | §2.6 readers/writers 불일치, 예산 초과 판정 경로 없음 (consistency-18) | readers 열 수정(Early Exit, validator, Trader, Manage Catalyst). `swing_quant_pick`·`swing_eval` 키 추가. 재사용 sentiment는 얇은 swing 래퍼가 SwingCallCounter 증분으로 llm_log 항목을 남긴다. LLM_BUDGET_EXCEEDED는 llm_log의 miss_code로 판정하고 PM_MISS 등 `<ROLE>_MISS`보다 우선 | §2.3, §2.6, §4.2, §5.6 |
| m4 | §2.1의 "3.11 문법"과 §9의 3.10 호환 요구가 모순 (consistency-20, edits-15) | 규칙은 "Python 3.10 호환 소스". 권위 있는 검사는 기존 CI 3.10 잡의 `test_import_all_swing_modules.py`(swing_main.py는 subprocess import). 보조로 AST 금지 이름과 `dh.pep701_offenses`. "3.11 파서" 문구 삭제 | §2.1, §7.2, §9, §12.3 |
| m5 | smoke 스크립트가 격리 규칙에 걸림 (consistency-21) | `scripts/smoke_swing_vertex.py`를 I2와 test_isolation의 허용 목록에 넣음(`tradingagents.swing.config` import 가능) | I2, §7.2(3), §7.2(4) |
| m6 | INTEGRATION.md 복사 범위가 A1–A16 (consistency-23) | A1–A18(+ 시장 규칙, canonical_json 원문) | §10 |
| m7 | TS id의 고정 의미와 가격순 재번호가 충돌 (consistency-24) | 의미 고정(TS1 본전, TS2 샹들리에, TS3 pivot, TS4 EMA10), 통과 후보만 제시, 번호 재부여 없음, 같은 가격이면 낮은 id | §3.14, §9 |
| m8 | `--dev` manage의 강제 EXIT 결과 미정 (consistency-27) | `REVIEW(DEV_MODE)` + `shadow_action`(계산된 행동, 강제 포함). 실행 불가 | §5.4, §5.5, §5.6, §7.5 |
| m9 | replay의 trade_date가 요청과 달라 소비자에게 버려짐 (consistency-28) | 저장 trade_date ≠ 요청이면 `NO_TRADE(ALREADY_DECIDED)`(manage는 REVIEW), 요청 DATE, `claims_key=false`, RUNNER, degraded ✘. A11은 무시 | §2.8, §5.5, §6.2, A11 |
| m10 | MANAGE 계획에 시한이 없음 (consistency-29) | `SwingManagePlan.stale_after` = 다음 세션 공식 개장(KR 09:00 KST, US 09:30 ET). A3가 그 뒤 수신분을 버림 | §5.4, §5.6, A3, §12.2 |
| m11 | Reviewer 활성 스위치가 없음 (consistency-30) | `RULES.manage_reviewer_enabled = False`(P3), P4 코드 변경으로만 True, rules_hash 포함 | §2.4, §2.5, §3.15, §5.6, §10 |
| m12 | Trader NO_TRADE 사유 null의 코드가 없음 (consistency-31) | `TRADER_OTHER` | §4.4.6, §5.5 |
| m13 | counterfactual이 PM NO_TRADE에만 있음 (consistency-32) | LLM 경로의 비-degraded NO_TRADE 모두(Setup no_setup, Trader NO_TRADE, Critic reject, PM NO_TRADE)에 COUNTERFACTUAL 브래킷: Trader pick → Setup preferred → B1, 메뉴가 비면 없음 | §2.3, §5.6, §6.2, §6.6 |
| m14 | 깨진 참조와 작은 모순 (consistency-33) | §1.4 `valid_sessions` → §3.15·§5.3, §4.5 시간 상한 → §3.15, "30건을 넘고" → "n ≥ 30"(§6.6도 n < 30), §0·A2의 3줄에 settle 1줄 예외, `SwingBook` → `SwingBookInput`, §9의 swing_system 규칙에서 Reflector·재사용 sentiment 제외, §12.3 16행, NEXT_CLOSE 삭제 | §0, §1.4, §2.2, §4.5, §5.4, §5.7, A2, A10, §6.4, §6.6, §9, §12.3 |
| m15 | 순차 배치에서 120분 book이 뒤쪽 종목에서 만료 (plan_ready-21) | alpha-pulse가 호출마다 직전에 book을 만든다(A1). `book_max_age_min = 30`, runner 시작 때 한 번 검사 | §3.15, §5.8, A1 |
| m16 | 성질 테스트에 hypothesis가 필요해 보임 (plan_ready-22) | hypothesis 없음. seed 고정 `numpy.random.default_rng` 반복. "기본값 통과"는 G27 정의 | §3.11, §9 |
| m17 | 지표 계산 규약 미정 (plan_ready-23) | Wilder ATR·RSI는 첫 14개 SMA로 시작해 alpha 1/14 재귀, 수정 프레임 factor = AdjClose/Close를 O/H/L에, 실현변동성 = 20세션 일간 로그수익률 std(ddof=1) × √252. docstring과 리터럴 fixture로 고정 | §3.3, §3.4, §9 |
| m18 | 빈 env 값과 `_KEEP`의 `.env` 유입 (edits-10, edits-11) | 스냅샷 뒤 `TRADINGAGENTS_*` 전부 비움(`_KEEP` 없음). swing 값은 스냅샷에서만. `--dev` 캐시 루트는 스냅샷 CACHE_DIR, 없으면 명시 상수 `~/.tradingagents/cache`(.env 이후의 DEFAULT_CONFIG 아님). 빈 값 = 미설정. LLM_MAX_RETRIES 정수 검사(CONFIG_INVALID). swing 모듈의 `os.environ` 직접 읽기 금지 AST | §2.1, §2.7, §6.1, §7.2(3), §7.3, §9 |
| m19 | 플랫폼 검사가 늦고 timeout 처리기가 store lock에서 교착 (edits-12) | 플랫폼 검사를 runner 0단계(env·book 전)로. SIGALRM 처리기는 lock을 잡지 않고 stderr `SWING_TIMEOUT`, `O_APPEND` 단일 `os.write`(≤ 4 KiB, 앞에 `\n`), `os._exit(1)` | §2.8, §5.7, §6.2, §8 |
| m20 | `append_plan`이 False일 때의 동작 미정 (edits-13) | 점유 기록을 다시 읽어 replay하고 자기 결과는 상태로그에만 | §2.2, §2.8, §6.2 |
| m21 | PB E1 하한 깊이가 사실상 도달 불가, hh15 저항 중복 (numbers-5) | R:R 게이트로 E1의 실효 깊이 ≈ (2.4 + 3κ) ATR 이상(약 2.5–2.7), E2(LIMIT)는 얕은 눌림 허용을 문서화. 저항 집합에서 hh15 제거. `pb_depth_atr`는 유지(quant-only shadow 데이터로 판단) | §3.7, §3.9, §9 |
| m22 | 갭 상한 설명이 과장되고 stop_pct 미정의 (numbers-6) | "p99 불리 갭 손실을 계획 위험의 약 3배로 묶는다, 드물게 걸린다, 하한가 갭은 묶지 않는다(2000bps에서 600bps)". `stop_pct = (limit − stop)/limit` 정의. 예시 계산(4977 → 2000bps, q_risk 1,509bps) | §3.12, A18 |
| m23 | book 예시의 세션 수가 KRX 달력과 어긋남 (numbers-9) | fill 2026-09-14(월), signal 09-17(목), `sessions_held` 4. 사이에 휴장 없음 | §5.8 |
| m24 | track_record 예시 날짜가 토요일 (numbers-10) | 2026-09-11(금) | §6.4 |
| m25 | 예시 JSON에 자리표시 값 (numbers-11) | 설명용으로 표시, `run_id`는 32자 hex 예시. golden은 코드가 생성해 `tests/swing_contract/fixtures`에 동결 | §5.3, §5.10 |
| m26 | 토큰 예산 표의 입력 열과 max_tokens 설명 (numbers-12) | 입력 열은 노드당 1요청 기준이고 재질문 포함 상한은 약 2배(전체 ENTRY 약 80–90k). max_tokens 32000은 호출당 상한이며 실행 합계와 별개 | §4.5 |
| m27 | 목록에 없는 그 밖의 minor | 없다. 85건이 모두 G1–G27과 m1–m26 중 하나에 대응한다 | — |

**지시와 다르게 했거나 지시가 정하지 않아 정한 것**
1. **보유 창에 연휴 여유 3평일**(`RULES.event_window_holiday_slack_weekdays = 3`). G22의 창 [s1, s1 + time_stop]은 평일 투영이라 추석·설 연휴가 끼면 실제 마지막 보유 세션이 창 끝보다 늦어지고, 그 사이의 실적 반응이 `exit_before` 없이 남는다(결정 Q5 "넘겨 보유 금지" 위반 위험). 창 끝만 보수적으로 늘렸고 "창 밖이면 null" 원칙은 그대로다.
2. **MANAGE 점유 규칙**: G1은 ENTRY만 정했다. 같은 원칙(실행 행동은 언제나 점유, HOLD는 비-degraded만)을 MANAGE에 적용했고, KR 소스 경고가 있는 HOLD를 degraded로 정했다. 소스가 돌아온 재실행이 강제 EXIT를 다시 볼 수 있어야 하기 때문이다.
3. **A11에서 플래그 실행 결과 제외**: quant-only와 standard 실행은 A11 키 `(ticker, signal_date, entry)`를 공유한다. 기준선의 비-degraded NO_TRADE가 그날 밤 운영 ENTER를 "다른 plan_id"로 막지 않도록, `--quant-only`·`--dev`·`--historical` 결과는 잠금에 쓰지 않는다고 적었다.
4. **시험 시계와 LIVE=entry 계약 시나리오**: G18은 env 시계를 LIVE=off에서만 허용한다. 그러면 §9의 "KR ENTER(LIVE=entry)" subprocess golden을 env로 고정할 수 없다. 지시를 지키고, 그 시나리오는 subprocess 부트스트랩이 `runner.main(..., clock=)`을 직접 부르도록 했다. LIVE=off 시나리오만 env 시계를 쓴다.
5. **`nonrealtime.jsonl` 이름**: 지시대로 두었다. G3 정의상 `--dev`는 realtime이므로, 이름이 "운영 실시간 키 공간이 아님"을 뜻한다고 §6.2에 적었다.
6. **장기 루트 기본값**: G12의 "DEFAULT_CONFIG fallback only in --dev"와 edits-11의 ".env 이후의 DEFAULT_CONFIG를 쓰지 않음"을 함께 지키려고, DEFAULT_CONFIG와 같은 값의 명시 상수(`~/.tradingagents/logs`, `~/.tradingagents/cache`, `default_config.py:77-78`)를 썼다. 충돌 검사용 `lt_results_dir`는 `--dev` 밖에서도 이 기본값을 비교 대상으로만 쓴다. swing이 그 아래에 쓰는 것은 없다.
7. **I8 범위**: "realtime"이 아니라 "`--dev`가 아닌 모든 실행"(historical 포함)으로 넓혔다. 두 루트가 모두 env에서 오고 없으면 rc 3이므로 historical도 HOME에 쓰지 않는다.
8. **I 공시 조회 실패도 차단**: G19로 B·I만 묻게 되면서 최근 60일 I 공시가 LANDMINE·CORP_ACTION 판정 입력이 됐다. 그래서 `get_exchange_filings` 실패·PARTIAL을 경고가 아니라 DISCLOSURES_UNVERIFIED로 바꿨다(fail-closed).
9. **이름과 작은 정의**: rc 3 `DATE_OUT_OF_LIVE_RANGE` → `DATE_OUT_OF_REALTIME_RANGE`(P0 동결 전, G3 용어). TS1 = `tick_up(avg_fill + c_ceil)`(G10의 단일 c). rr_net 방출 값은 소수 둘째 자리 내림(게이트는 반올림 전 Decimal). Price는 시장 타입만 검사하고 호가 정렬은 불변식 3의 필드 목록에만(`after_market_price` 제외). `BAR_NAN`은 Pre-Gate에도 같은 코드로 둔다(G9). G8의 `decided_by ∈ allowed_stages` 검사에 맞추려고, quant-only 경로의 검증 실패는 `decided_by = VALIDATOR`로, `--dev` manage의 강제 코드는 `reason_codes`가 아니라 `forced_by`에만 두었다.
10. **degraded shadow는 점유한다**(G1·G4 검증 후속): 검증자는 두 안을 냈다. (가) shadow도 ENTER처럼 degraded와 무관하게 점유한다. (나) degraded shadow는 점유하지 않고 `bracket_for_eval = null`로 둔다. (가)를 골랐다. shadow는 실행 게이트가 ENTER 후보를 바꾼 결과이므로, 같은 점유 규칙이어야 P2 shadow 통계와 P3 executable 통계의 표본이 같다. (나)는 degraded 후보를 shadow 정산에서만 빼므로 같은 편향이 남고, 재실행마다 LLM을 다시 부른다. `plan_degraded`의 MANAGE 조건은 지금까지의 본문(§3.14, §5.6, §8, §9)대로 HOLD에만 적용했다. 그래서 `--dev` manage의 `REVIEW(DEV_MODE)`는 KR 소스 경고가 있어도 degraded false로 남는다.
11. **historical as_of 상한**(G23 검증 후속): 검증자의 두 안 가운데 `as_of = min(DATE 21:30 KST, clock())` 대신 rc 3 `DATE_INVALID`를 골랐다. historical의 `as_of = DATE 21:30 KST`라는 정의를 하나로 유지하고, 같은 DATE의 결과가 실행 시각에 따라 달라지지 않게 하기 위해서다. 같은 규칙을 백테스트 `--end`에도 적용했다.

**미룬 것**
- historical에서 KOSCOM 공지 30일 창이 `notice_max_pages`(3)쪽에 닿지 않는 먼 과거 셀은 막힌다. historical 전용 페이지 상한과 비용은 P4 백테스트에서 정한다(§3.5, §6.6). → P4A에서 정했다(§12.5 NOTICE-CAP).
- DART B·I 두 유형이 §3.5 분류 키워드를 모두 덮는지는 리뷰 판단이다. P1 probe 과제로 확인한다(§3.1, §10).

**이번 개정에서 직접 확인한 코드 사실**: `main.py:20-35`(`_iso_date`), `trading_graph.py:43-54`(`_validate_trade_date`)·`:216-299`(리졸버 5개)·`:269`, `date_window.py:33-35`(`date.today()`), `factory.py:71-86`·`:141-143`, `opendart_common.py:43-50`·`:53-59`·`:103-120`, `rate_limit.py:75-119`(`max_retries`는 시도 횟수, backoff), `yfinance/cache.py:54`·`:625-638`(1.6.0), `yfinance/utils.py:687-711`(1.6.0, 장이 열린 날 live 행을 마지막 일봉으로 남김), `langgraph/graph/state.py:1150-1155`(1.2.11), `tests/test_layering.py:26-35`, `kr_utils.py:20-28`, `settlement.py:13-35`, `default_config.py:77-78`·`:247-258`, `context.py:59-79`, `fundamentals.py:266-270`, `sentiment_analyst.py:69`, `_deploy_helpers.py:121`·`:184-196`, `tests/alphapulse_contract/_runtime.py:33-47`(NODE_ROLES)·README의 `''` = 미주입 관례, `ci.yml:19-27`, `git ls-tree 1621a91`.

**3차 정리(직접 반영한 minor 7건)**: `build_quant`의 `executable` 인자(§2.2), `swing_position.snapshot_sha`(§2.6, §5.8), §2.6 readers 열(Early Exit·Quant Pick·runner), quant-only의 증거 노드 검사 생략과 `degraded = false`(§5.6 0단계), `PIPELINE_NOT_READY`가 P0–P1 standard entry를 덮음(§5.5, §10 P1), A11은 호출 플래그로 판별(§5.9), §12.3 V2 행 주석.

### 12.5 P4A 개정

P4A는 §6.6 백테스트와 P3 잔여 작업(F1, 리포트 라벨, M15, P3-06, 고른 minor)이다. 2026-10-13 사용자 결정(P4를 하위 계획으로 나눔, F1 승인, ENTRY는 O/H/L/C·MANAGE는 종가만 검사)과 controller 판정 C-1 … C-12를 반영했다. 내용이 겹치면 이 절이 §12.4와 앞선 표보다 우선한다.

| # | 이슈 | 해소 | 위치 |
|---|---|---|---|
| F1 | 신호 세션 D 봉은 구조 검사만 받아, 호가에 맞는 잘못된 봉 하나가 점유된 MANAGE `STOP_BREACHED`·`INVALIDATION_CLOSE` EXIT나 조용한 HOLD, 점유된 ENTRY `NO_TRADE(LIMIT_LOCKED)`를 내고 replay됨 | KR 가격제한 검사: 기준가 `Close(prev(D))`, `krx_daily_limits`의 상한은 `kr_crosscheck_tol_ticks`(1)틱 위, 하한은 그 t틱과 기준가 1호가 중 넓은 쪽 아래(C-12). ENTRY는 O/H/L/C, MANAGE는 종가. 직전 종목 봉이 없으면 통과, 직전 종가가 유한하지 않으면 검사하지 않음. 실패하면 `PRICE_UNVERIFIED`(새 어휘 없음), 교차검증 detail `OUT_OF_BAND` | §3.2, §3.8, §3.10, §3.14, §8, §9 |
| C-3 | 가격제한 검사만 실패한 MANAGE 밤이 REVIEW면 첫 정리매매 밤의 EXIT가 사라짐 | 그 밤에는 `STOP_BREACHED`·`INVALIDATION_CLOSE`를 평가하지 않고 `ALERT_OR_HALT`·`LANDMINE`·`CORP_ACTION`·`TIME_STOP`을 평가한다. 처음 참인 것이 EXIT(`forced_by`, `reason_codes`는 참인 비가격 코드와 `PRICE_UNVERIFIED`, degraded, 점유). 없으면 `REVIEW [PRICE_UNVERIFIED]`. 다른 데이터 실패가 끼면 검증 우선 REVIEW | §3.14, §8 |
| C-12 | 하한가 식이 아직 공표 쌍으로 고정되지 않았는데, 초안 식(`ceil_tick(0.7 × base)`)이 맞다면 세 기준가 구간(6,001개 중 306개)의 실제 하한가 종가가 t틱 여유 밖이라 `STOP_BREACHED` EXIT 대신 REVIEW가 됨(안전 리뷰 saf-1) | 하한 끝을 `min(lower를 t틱 내린 값, lower − tick_size(base))`로 넓힌다(ENTRY·MANAGE 모두, 상한은 그대로). 두 식의 하한가 종가가 모두 구간 안이다. 공표 쌍 게이트(§10)는 그대로다 | §3.2, §3.14, §9, §10 |
| P3-06 | `UNAVAILABLE`·`PARTIAL`만 미검증으로 보는 거부 목록이라 `OUT_OF_SCOPE`·`NOT_PIT`·`DISABLED`·`NOT_USED`가 통과할 수 있음 | OK가 아닌 모든 상태가 미검증이다(builder 예외로 `NOT_USED`가 된 소스는 `QUANT_ERROR`가 대신). `_worst`는 같은 심각도에서 OK가 아닌 쪽을 고른다 | §3.10, §3.14, §5.5 |
| LABEL | 장기 리더의 "줄 어디든 있는 라벨" 판독이 swing 리포트 파일을 등급으로 읽을 수 있음 | 줄 어디든 등급 단어 라벨의 값을 백틱으로 감싼다. 장기 리더의 세 판독이 모든 swing 리포트 파일에서 REVIEW를 읽는다. 장기 정규식은 import하지 않고 복사해 drift 테스트로 고정한다 | §6.1 |
| U1 | P4A 숫자를 `SwingRules`에 넣으면 `rules_hash`와 golden plan id가 모두 움직임 | `SwingRules` 변경 없음(`rules_hash` `0dca08ac3a8a`, 필드 104개). historical·백테스트 전용 숫자는 `rules.py` 모듈 상수이고 `rules.backtest_constants()`로 기록한다 | §3.15 |
| NOTICE-CAP | 먼 과거 셀은 공지 3쪽 안에 30일 창이 닿지 않아 막힘(§12.4 미룬 것) | realtime이 아닌 ENTRY는 `HISTORICAL_NOTICE_MAX_PAGES`(10)쪽. realtime·MANAGE는 3쪽, `PAGE_SIZE` 20 그대로 | §3.5, §6.6 |
| NEWS-COVERAGE | historical 뉴스가 5쪽 안에 창 시작에 닿지 못해도 OK라서 "뉴스 없음"으로 읽힘 | realtime이 아닌 빌드에서 완전하지 않은 OK 조회는 `sources.news = PARTIAL` | §6.6 |
| US-SESSION | NYSE 휴장표가 2026–2027만 덮어 그 이전 US 휴장 다음 날이 거짓 `DATA_STALE` | historical US ENTRY는 `as_of`에서 확정된 지수 프레임의 마지막 세션을 기대한다. US MANAGE와 realtime은 그대로 | §3.2, §6.6 |
| BT-ID | 실행 디렉터리를 `run_id`로 이름 지으면 재개할 수 없음 | `backtest_id = "bt-" + sha256(canonical_json(identity))[:16]`, identity에 `rules.backtest_constants()` 포함. `run_id`는 프로세스마다의 uuid | §6.1, §6.2, §6.6 |
| BT-GRID | `iter_grid`가 프로세스 TZ의 `date.today()`를 읽고, 지수 세션 필터가 정의되지 않음 | 달력 순회를 복사하고 평일만, 종목마다 벤치마크 프레임 한 번, 새 확정 세션이 있는 날짜만. 날짜 우선, 종목 정렬 | §6.6 |
| BT-BOOK | "시뮬레이션 book"의 규칙이 없음 | book 없음. 열린(정산 전) ENTER·SHADOW plan이 있는 (종목, variant)는 `ALREADY_IN_SWING`으로 건너뛴다. 슬리브 한도는 라벨 `SLEEVE_CAPS_NOT_SIMULATED` | §3.10, §6.6 |
| BT-RESUME | 완료한 셀의 정의와 재개 규칙이 없음 | plan 기록 또는 원장 줄이 있으면 완료, 앞으로만 재개, 날짜마다 먼저 정산, 실행 잠금, 원장 `cells.jsonl` | §6.6 |
| BT-LLM | 컷오프 이전 셀, 클라이언트 생성 시점, Vertex 장애 처리가 없음 | 컷오프 이전 standard 셀은 `CONTAMINATED_PRE_CUTOFF`, 첫 날짜 전에 워크플로 생성, 연속 3셀 `LLM_ERROR` 차단기 | §6.6 |
| BT-REPORTS | 기본 리포트 이름의 60회 상한이 빠른 셀을 막고, 고아 디렉터리가 재개를 막음 | `<run_dir>/reports/<SAFE_TICKER>_<trade_date>_<variant>[-n]/`, `-2` … `-1000` | §6.6 |
| BT-SOURCES | 셀마다 같은 Naver·DART 요청을 반복하고 운영 할당량을 나눠 씀 | 실행마다 memo(응답 그대로, 실패는 저장하지 않음), DART B·I 범위 memo와 실시간 상한 흉내, 별도 DART 키·야간 시간 밖 | §6.6, §7.4 |
| BT-PIT | 비-PIT 입력의 라벨 위치와 이름이 없음 | `C.BACKTEST_PIT_LABELS` 열한 개를 요약에 싣는다. plan마다의 `sources`는 지금과 같다(KR 뉴스 PARTIAL만 추가) | §6.6 |
| BT-METRICS | 지표의 정의(분모, 반올림, 백분위수, 슬리브 PnL)가 없음 | `summarize_swing`의 정의를 고정하고 `summary.json`·`summary.md`로 쓴다 | §6.6 |
| BT-RANDOM | 무작위 기준선의 추출과 브래킷 규칙이 없음 | (종목, 종류)마다 3 × 정산된 quant-only SHADOW 수, sha256 순위, pullback-E1 B1, `simulate_plan` | §6.6 |
| BT-STDOUT | 백테스트의 stdout·rc 계약이 없음 | `SWING_BACKTEST_JSON:` 1줄, rc 0/1/2/3, rc 3은 기존 코드만. 새 어휘는 contract가 소유한다 | §5.1, §5.7, §2.8 |
| K18 | §9가 없는 파일 `test_manage_graph.py`를 가리킴 | `test_manage_workflow.py` | §9 |
| P4A-PHASE | P4 한 단계에 백테스트와 운영 기능이 섞임 | P4A(백테스트 + P3 잔여, lane·CI·운영자 smoke 게이트)와 P4B 이후(기능별 shadow 20일 밤)로 나눔 | §10 |

**지시와 다르게 했거나 지시가 정하지 않아 정한 것**
1. **C-3의 사유 코드 순서**: 예시는 `[TIME_STOP, PRICE_UNVERIFIED]`(contract order)였지만, 모든 방출 `reason_codes`는 `REASON_CODES` 순서를 따르고 그 순서에서 `PRICE_UNVERIFIED`(Pre-Gate 묶음)가 모든 강제 코드보다 앞선다. 그래서 `[PRICE_UNVERIFIED, TIME_STOP]`이다. alpha-pulse는 강제 청산을 `forced_by`로 판별한다.
2. **F1 키워드 예외 대체**: critic의 "정리매매" 키워드 예외(R3)는 두지 않았다. C-3의 비가격 강제 규칙이 정리매매 밤의 EXIT를 낸다(완전한 공지 목록이든 PARTIAL이든 `ALERT_OR_HALT`).
3. **실행 식별자**: 실행 디렉터리와 재개 키는 `run_id`가 아니라 `backtest_id`다. `run_id`는 기록마다 남는 프로세스 uuid로 그대로 둔다.
4. **`iter_grid` 복사**: 장기 `tradingagents/backtest.py`는 기준 커밋 파일이라 바꾸지 않고(I1), 달력 순회만 swing에 복사했다. import하지 않는다.
5. **사용법 문구**: `backtest`가 하위 명령에 더해지므로 entry·manage·settle의 rc 2 사용법·오류 문구(stderr)가 `{entry,manage,settle,backtest}`를 나열한다. stdout, rc, argv 해석은 그대로다(C-9의 바이트 동일성은 stdout·rc·argv 표에 대한 것이다).

**P4B로 넘긴 것**(P4A는 고치지 않고 기록만 한다)
- F1은 MANAGE에서 D의 종가만 검사한다(사용자 답). 구간 밖의 고가·저가는 검증된 HOLD의 MFE·MAE(`4_manage/precheck.md`)로 들어간다. P4B Reviewer가 MFE를 쓰면(TS·P50 옵션) 결정 입력이 된다.
- F1은 ENTRY에서 D만 검사한다. D−1 … D−19의 호가에 맞고 구간 밖인 봉(Yahoo 이력 수정)은 hh20과 ATR, 그래서 실행 가능한 ENTER의 trigger와 손절을 움직일 수 있다. 싼 해법은 최근 `kr_recent_on_tick_sessions` 봉마다 자기 직전 종가로 `in_daily_band`를 보는 것이다.
- 0 이하인 D봉 가격은 `QUANT_ERROR`라서 정리매매 밤의 `ALERT_OR_HALT` EXIT도 막는다(§3.2, P4A 이전과 같다). 호가 검사가 0 이하를 off-tick으로 보면 가격제한 검사만 실패한 밤의 규칙(§3.14)이 적용된다.
- 백테스트 운영 규칙(별도 DART 키, 야간 시간 밖, `--llm`은 운영 시간 밖)은 문서 규칙이다(critic R36, §7.4). `.env`의 운영 키 사용이나 야간 창의 실행을 막는 강제는 정하지 않았다.

### 12.6 첫 실모델 실행 개정 (P4B-0)

2026-10-16에 처음으로 실제 Claude(Sonnet 5.5 high, Opus 5.5 xhigh)와 실데이터로 스윙 ENTRY를 돌렸다(KR 대형주 30개의 2026-07-01 … 10-15 quant-only 백테스트에서 나온 셋업 3건, `entry --historical`). 세 건 모두 Setup 분석가·토론·Trader·Risk Critic은 진입을 지지했는데 PM이 `PM_DATA_DOUBT`로 거절했다. 가짜 LLM 테스트로는 드러날 수 없는 결함이다. 내용이 겹치면 이 절이 §12.5와 앞선 표보다 우선한다. `CODE_VERSION`은 `swing-0.5.1`이다(`rules_hash` `0dca08ac3a8a`, golden 그대로).

| # | 이슈 | 해소 | 위치 |
|---|---|---|---|
| PM-BRIEF | PM은 header·regime·track_record와 선택 브래킷 행만 받으면서 "셋업과 손절 구조를 먼저, 그다음 창 안의 촉매와 수급을 따져라"와 "브리프 밖의 숫자는 권위가 없다"는 지시를 함께 받는다. 분석가와 토론이 인용한 수치를 대조할 수 없어 실모델은 세 번 모두 "내 브리프에 없어 검증할 수 없다"며 거절했다 | PM 브리프는 header, regime, trend_rs, setups, events, kr_flow, kr_status, disclosures, track_record(+ 선택 브래킷 행)이다. data_status, 전체 브래킷 메뉴, manage는 여전히 주지 않는다. 같은 세 건을 PM 섹션만 넓혀 다시 돌린 실험(스크래치 사본, `swing-0.5.0`, 셋업 줄은 예전 문구)에서 PM은 스켑틱과 critic의 반론을 수치로 따진 뒤 ENTER(tier reduced)를 냈다 | §3.13, §4.4.8 |
| INVALIDATION-WORDING | 셋업 줄 `invalidation (close below): X`가 체결 후 규칙(§3.7 "무효화(체결 후)")이라는 것을 말하지 않아, 돌파 셋업의 무효화 가격이 신호 종가보다 위에 있을 때 스켑틱과 PM이 브리프 내부의 불일치로 읽고 거절 근거로 썼다 | 줄을 `invalidation after the fill (close below): X`로 쓴다. 값과 규칙은 그대로다 | §3.13 |

**남은 것**
- 세 건 실험에서 PM은 셋 다 승인했다. 승인한 B2 셋은 모두 체결 다음 날 시가의 무효화 청산(`INVALIDATION_EXIT`, 계획 R +0.07, −0.46, −0.58)으로 끝났고, 같은 날짜에 quant-only가 고른 B1 둘은 손절(−1.03R, −1.02R)이었다.
- `swing-0.5.1`의 `backtest --llm`(055550·086790, 2026-08-25 … 09-30, `bt-2fa84d153f40e22a`, 모델 호출 84회, miss 0)에서 LLM 단계에 닿은 셋업 14건 가운데 Trader가 7건을 거절했고(`TRADER_SKEPTIC_STRONGER` 6, `TRADER_WEAK_SETUP` 1) Risk Critic과 PM은 하나도 거절하지 않았다. 승인 7건 가운데 체결 2건은 모두 무효화 청산(체결당 −0.52R, reduced)이고, 거절 7건 가운데 체결 1건은 +0.07R이다. 표본이 너무 작아 선별 능력은 아직 말할 수 없다. PM이 한 번도 거절하지 않은 것은 승인 쪽으로 기운 판단일 수 있다. P2 shadow 밤이 잰다.
- 같은 날의 리뷰가 역할마다 "따지라고 하면서 보여 주지 않는" 정보 차단을 더 찾았다. 무효화가 집행되는 청산이라는 설명이 어디에도 없고(돌파의 무효화는 두 ATR 손절보다 늘 위다), 상한 100인 셋업 점수와 스캐너 통과 조건이 후보를 가르지 못하며, Skeptic·Trader는 PM이 보는 trend_rs·kr_flow·kr_status를 보지 못하고, Risk Critic은 보지 못하는 데이터로 우려 코드를 내며(reduce_risk는 tier를 낮춘다), Setup 등급 A는 브리프에 없는 신호 전 거래량을 요구한다. 다음 개정에서 다룬다.
- 같은 셋업이 미체결·갭 하락 취소로 닫히면 다음 밤 다시 나온다(055550은 09-03 … 09-22에 거의 같은 trigger로 7번). 그때마다 같은 판단에 LLM 비용이 든다.
- 위 항목의 처리는 §12.7에 있다.

### 12.7 CIO와 역할별 정보 개정 (P4B-1)

§12.6의 "남은 것"을 다룬다. 설계 `docs/superpowers/specs/2026-10-16-swing-cio-information-design.md`(2026-10-16 승인)를 채택하고, 겹치는 내용은 그 문서가 우선한다. 요지는 넷이다.
- **PM = CIO.** 코드 게이트(Pre-Gate, Risk Gate)와 miss만 실행을 끝낸다. Setup `no_setup`, Trader NO_TRADE, Critic reject는 권고이고, 코드 게이트를 통과한 후보는 모두 CIO가 결정한다. 그래서 LLM 경로에서 모델이 정한 NO_TRADE는 모두 `decided_by: PM`이다(Risk Gate 거절은 `RISK_GATE`, 실행 게이트의 shadow는 `VALIDATOR`).
- **결정문.** CIO는 결정, tier, `reduced_for`, 증거, 반론 응답, 틀릴 조건을 쓰고 코드가 그 완결성을 검사한다. 빠뜨린 필수 반론은 `SCHEMA_INVALID` miss, 곧 `REVIEW(PM_MISS)`다.
- **역할별 정보 식단.** 각 역할은 지시가 따지라고 한 섹션을 받는다. CIO는 브리프 전체, 분석가 원문, 코드가 렌더한 결정 사실 블록을 받는다.
- **집행 사실.** 모든 프롬프트가 실제 집행 규칙을 말한다. 체결 세션 종가부터 집행되는 무효화 청산이 그 첫째다.

이 절은 계획서(`docs/superpowers/plans/2026-10-16-swing-p4b1-cio-information.md`) 부록의 판정 R1–R13(controller)과 P-1 … P-14(planner)를 코드와 사양의 자리에 연결한다.

| # | 판정 | 위치 |
|---|---|---|
| R1 | Catalyst는 `trend_rs` 섹션의 수익률 줄만 받는다 | §4.4.2, §3.13 |
| R2 | Setup `no_setup`은 권고다. 실행은 계속되고 tier 강제에서는 등급 C와 같다(`TIER_REDUCED_SETUP_C`). Setup miss는 그대로 REVIEW | §2.3, §3.12, §4.4.1 |
| R3 | Trader는 PROPOSE와 NO_TRADE 모두 브래킷을 지명한다(`bracket_id` 필수). Risk Gate는 그 브래킷을 검사하고, 거절이면 `NO_TRADE(RISK_GATE)`로 끝나 CIO는 돌지 않는다 | §2.3, §4.4.6, §5.2 |
| R4 | Critic reject는 권고이고 늘 CIO로 간다. CIO가 ENTER하면 reduced가 강제된다(`TIER_REDUCED_CRITIC`). Critic miss는 그대로 REVIEW | §3.12, §4.4.7 |
| R5 | LLM 경로에서 모델이 정한 NO_TRADE는 모두 `decided_by: PM`, `PM_<reason>`. 새 사유 코드는 없고 `TRADER_*`, `CRITIC_REJECT`, `SETUP_NONE`은 어휘로만 남는다. PM NO_TRADE의 counterfactual은 Trader가 지명한 브래킷으로 채점한다 | §5.5, §5.6, §6.2 |
| R6 | 결정문 검사는 PM 노드의 파싱 뒤에 돌고, 실패는 `SCHEMA_INVALID` miss(`REVIEW(PM_MISS)`)다. 이유 없는 NO_TRADE도 miss다 | §4.2, §4.4.8 |
| R7 | CIO의 결정 사실 블록은 상태에서 코드가 렌더한다: 강제 tier 사유, 결과 tier, 선택 브래킷의 위험 예산과 최대 포지션, 실행 상태, 노드 miss, 역할별 권고와 입력 섹션 | §4.4.8 |
| R8 | 같은 수준 재시도 이력은 `track_record` 안에서 같은 variant·종목·셋업 종류, 트리거 ±0.25 ATR, 지난 20세션, 진입(ENTER/SHADOW) 결과만으로 렌더한다. 기준값 둘은 `rules.py` 모듈 상수다 | §6.4, §3.13, §3.15 |
| R9 | 채점 도구는 저장소에 없다. 마지막 작업은 controller/operator 작업이고 구현 작업은 모델을 부르지 않는다 | 이 절, `tests/swing_contract/README.md` |
| R10 | `CODE_VERSION`은 마지막 코드 작업에서 `swing-0.5.2`로 오른다. 바뀐 템플릿은 같은 커밋에서 사양 블록과 맞춘다 | §4.3, §4.4, §5.10 |
| R11 | 단계 퍼널과 단계별 반사실은 역할별 권고 대 CIO 결정으로 다시 정의한다. `SWING_BACKTEST_JSON`과 `SwingBacktestSummary` 필드는 그대로다 | §6.6 |
| R12 | golden fixture 19개는 바이트 동일. `tests/swing/_llm_states.py`는 덧붙이기만 한다. 스크립트 답이 결정문 필드를 얻어 golden 출력이 움직이지 않는다 | §9 |
| R13 | `rules_hash` `0dca08ac3a8a`(104 필드), `REASON_CODES` 94, `WARNING_CODES` 29, `STDERR_PREFIXES`, `RC3_CODES`, rc 표, stdout payload 필드는 그대로. 새 어휘는 `contract.py`에만. Critic 스키마는 부분집합 튜플을 쓰고 `CONCERN_CODES`는 옛 값을 모두 유지. LLM 요청 상한 16 | §5.1, §3.15 |
| P-1 | 20세션 창은 평일 수로 센다(`sessions.weekdays_between`, 휴장표 없음) | §6.4 |
| P-2 | "트리거 ±0.25 ATR"은 같은 진입 종류끼리 비교한다(`BUY_STOP_LIMIT`은 트리거, `LIMIT`은 지정가). `bracket_for_eval`이 없는 행은 뺀다. 점유된 기록만 센다 | §6.4 |
| P-3 | 이전 계획은 새 상태 키 `swing_prior_plans`(41개 키)로 브리프에 닿는다. 재시도 블록은 브리프가 덧붙인다 | §2.6, §6.4 |
| P-4 | 구조적 공백 문구는 두 곳에만 둔다: 비-realtime 브리프의 data status 한 줄(`STRUCTURAL (historical run)`)과 Critic·CIO 템플릿의 코드 렌더 문장 | §3.13, §4.3 |
| P-5 | 거래량 창(직전 5세션, 20세션 기준, 상승일 대 하락일 비율)은 표시용 상수다. 규칙 입력이 아니다 | §3.3, §3.13 |
| P-6 | 재시도 기준값 둘은 `rules.backtest_constants()`에 든다(standard 셀 입력이므로 백테스트 identity) | §3.15, §6.6 |
| P-7 | 스캐너 보장 줄은 그 셋업 종류의 스캐너 조건만 나열한다(Pre-Gate 조건 제외) | §3.13 |
| P-8 | Critic은 Trader의 권고를 근거 옆에서 본다(NO_TRADE 권고도 검토). 토론은 받지 않는다 | §4.4.7 |
| P-9 | 가짜 LLM의 `PM_ENTER`는 일곱 출처마다 반론 하나와 `gap_risk` Critic 반론을 담아, 파생된 모든 결정문이 검사를 통과한다 | §9 |
| P-10 | 필수 반론: ENTER는 스켑틱(그 쪽이 비어 있지 않으면), Critic 우려 코드마다, 거절 권고마다. NO_TRADE는 어드보케이트(그 쪽이 비어 있지 않으면), Trader PROPOSE, Critic `acceptable`. 추가 반론은 허용 | §4.4.8 |
| P-11 | 우려 코드는 `critic` 반론이 issue나 response에 이름을 대면 답한 것이다(대소문자, 공백, 하이픈 무시) | §4.4.8 |
| P-12 | `reduced_for`는 `other` 없는 enum이고 철자만 관대하게 읽는다. ENTER는 `reduced` ⇔ `reduced_for` 비어 있지 않음. NO_TRADE의 tier와 `reduced_for`는 정규화한다. 반론 `source`는 문자 토큰 중 처음 맞는 출처 | §5.2 |
| P-13 | 이유 없는 `decided_by PM` NO_TRADE는 `validator.pm_reason_code`에서 `PM_OTHER`로 남는다(노드에서는 도달 불가). `trader_reason_code`는 지웠다 | §5.6 |
| P-14 | 요약 퍼널은 코드 게이트와 CIO(`PRE_GATE`, `RISK_GATE`, `PM`)다. 역할 노드의 REVIEW는 그 앞 게이트에서 멈춘 것으로 센다. 반사실은 CIO의 NO_TRADE만. `recommendations` 블록이 역할별 값을 키로 둔다. `SUMMARY_VERSION` 2 | §6.6 |

**결과.** `CODE_VERSION`은 `swing-0.5.2`, `rules_hash`는 `0dca08ac3a8a`, golden 19개는 그대로다. stdout 형식은 바뀌지 않고, 달라지는 것은 `code_version`과 LLM 경로의 NO_TRADE가 `decided_by: PM`으로 모이는 분포다. CIO에 닿는 후보가 늘어 한 밤의 모델 요청과 실행 시간이 늘지만 상한 16과 `run_timeout_s`는 그대로다. alpha-pulse 쪽 문서는 `docs/INTEGRATION.md` §1c에 이 분포 변화를 적었다.

**실모델 재실행 (P4B1-13, 2026-10-19).** 측정 기록이며 병합 관문이 아니다. 요청은 0.5.1과 같다(055550·086790, 2026-08-25 … 09-30, `--llm`, 캐시 `~/.tradingagents/swing-live-2026-10-16/cache`). 정찰에서 판정이 흔들린 세 셀(055550 09-01·09-07, 086790 09-07)은 각 3회 반복했다. 증거는 `~/.tradingagents/swing-p4b1-2026-10-19/`, 표는 `tests/swing_contract/README.md` "P4B-1 operator measurement"에 있다.
- 라이브 smoke는 통과했다. 결정문 모양의 `SwingPMPick`(중첩 `objections`)도 auto-tool로 답한다.
- 1회차(`1a4cf05`)는 `bt-177c81f036d594fc`다.
  - 표준 계획 47개: Pre-Gate 33, CIO 13(ENTER 5는 shadow, NO_TRADE 8), `REVIEW [CRITIC_MISS]` 1.
  - 반복 9회는 모두 ENTER(1회 `reduced`)다.
  - 행동 지표: PM miss 0, 결정문 응답률 100%, 거짓 "브리프에 없다" 0, "edge 불분명" ENTER 0, B1·B2 무효화 비교 22/22.
  - 무효화 오독은 3/22로 목표 0을 놓쳤다. 신호 종가, 250세션 고점, 돌파선 아래 종가를 청산 조건으로 썼다.
- 조정은 한 번 했다(`c6555cd`, `6ab7794`, `CODE_VERSION` 그대로).
  - CIO 규칙: 청산은 그 숫자로 말한다. 손절도 무효화도 갭을 막지 않는다. 같은 수준 재시도 목록에 없는 계획은 같은 수준 재시도가 아니다.
  - 재시도 블록: 셋업 줄이 오늘 밤 수준(`tonight:`)임을 밝히고, 각 행은 자기 진입 수준을 적는다.
- 2회차(`6ab7794`, 같은 `backtest_id`): CIO 14(ENTER 6, NO_TRADE 8), 요청 99회 miss 0, 반복 9회 모두 ENTER.
  - 무효화 오독은 2/23으로 줄었지만 0은 아니다. 남은 둘은 "박스 안으로 되돌아오는 종가"라는 서술이고, 같은 결정문의 다른 곳에서는 숫자를 맞게 썼다.
  - 재시도 오독은 약 7에서 3으로, "손절이 갭을 막는다"는 7에서 5로 줄었다.
  - 두 번째로 놓친 목표는 기록하고 P2 shadow 밤에 넘긴다.
- CIO 거절률은 백테스트에서 62%(1회차)와 57%(2회차)다. 0.5.0은 3/3 `PM_DATA_DOUBT`, 0.5.1은 0/7이었다. 두 회차 모두 CIO가 거절한 NO_TRADE의 counterfactual은 한 번도 체결되지 않았다. CIO는 Trader NO_TRADE 6건을 모두 따랐고, Trader PROPOSE는 7건 중 2건, 8건 중 2건을 거절했다.
- 실행 시간과 비용
  - 반복 entry의 `wall_s` p95는 143초와 145초다. `run_timeout_s` 1200초와 P2 3번 게이트(p95 12분 미만) 안이다.
  - CIO 노드가 CIO 셀 시간의 46%(p50 53·58초)를 쓴다. `CELL_TIMEOUT`과 `SWING_TIMEOUT`은 0이다.
  - entry 1회의 토큰은 입력 약 50k·출력 약 13.7k로, 0.5.0(약 35.6k·9.8k)보다 약 40% 많다.
- 남은 것
  - (1) BREAKOUT 체결은 두 회차 모두 전부 `INVALIDATION_EXIT`로 끝났다(§12.6의 구조 문제). CIO는 이를 알고도 진입한다.
  - (2) Critic의 `SCHEMA_INVALID` 1건은 같은 상태로 4번 다시 물으면 재현되지 않는다. 검증 오류 miss는 `[swing error]` 줄을 남기지 않아 원인이 기록되지 않는다. **정정(P4B-3, §12.9):** 그 네 번의 재질의는 `run_config` 밖에서 돌아 운영의 한국어 지시 없이 호출됐다(`scratchpad/p4b1run/diag_critic.py`, critique 네 개가 모두 영어). 그래서 운영 조건의 재현이 아니었고 "재현되지 않는다"는 원인에 대한 증거가 못 된다.
  - (3) Trader는 Skeptic이 근거로 쓰는 `kr_status`를 받지 않는다(설계 §5.3대로). **해소(P4B-4, §12.10):** Trader가 `data_status`와 `kr_status`를 받는다.
  - (4) 거래량의 "증가/감소"나 스캐너 보장 조건을 잘못 말하는 서술이 남아 있다.
  - 모두 다음 설계 대상이다.

### 12.8 KR 봉 검증·교정 개정 (P4B-2)

§12.7 뒤의 측정과 P4A smoke backtest에서 `PRICE_UNVERIFIED`가 KR 밤을 크게 막았다(smoke 75셀 중 43셀, 로컬 캐시 30종목 10,220밤 중 27.6%). 원인은 셋이었다. 막힌 밤의 대부분은 Yahoo 오류가 아니라 2025-03-04 이후 진짜 체결된 중간가 고가·저가이고, Yahoo에는 날짜 묶음 종가 오류·세션 누락·거래량 붕괴·틀린 배율 봉이 따로 있으며, 그 배율 봉이 지표를 흔든다. 설계 `docs/superpowers/specs/2026-10-20-kr-bar-verification-design.md`(2026-10-20 승인, 부록 C는 21:30 관측)를 채택하고, 겹치는 내용은 그 문서가 우선한다. 요지는 다섯이다.
- **Yahoo가 1차이고 Naver가 검증한다.** 일봉 목록(원주가 KRX 행), KRX 분봉(D의 정규장 봉), 수정주가 차트(기업행사 날짜와 계수)로 Yahoo 프레임의 모든 행을 대조하고 틀린 값을 고친다. 소비자(ENTRY, MANAGE, settle, backtest)는 같은 교정 봉을 본다.
- **틱 규칙을 고친다.** 2025-03-04 이후 세션의 고가·저가는 호가 위이거나 KRX 중간가이면 정상이다. Naver가 그 값을 확인해야 한다. 시가·종가는 지금처럼 반드시 호가 위다.
- **프레임이 둘이다.** 검증한 원주가 `raw`가 KR 검증 사실(호가 이력, 교차검증, 가격제한)을 계산하고, 신호 세션 기준 수정 계열 `adj`가 지표·레벨·MANAGE·settle walk를 먹인다. 가격제한 기준가는 Naver `basePrice(D)`다.
- **D는 KRX 분봉으로 맞추고, 오래된 정규장 봉은 swing 캐시에 쌓는다.** 2026-09-14부터 일봉 목록의 H/L/C에는 시간외 체결이 섞인다.
- **Naver를 쓸 수 없으면 지금 규칙(Yahoo 그대로, 막는 쪽)이다.** 그런 밤의 settle은 결과를 쓰지 않는다. 운영 settle은 Naver가 신호 세션 봉을 확인하지 못한 밤에도 그 계획의 결과를 쓰지 않는다(C12). stdout 어휘는 바뀌지 않는다.

이 절은 설계의 U1–U6과 C1–C18, 계획서(`docs/superpowers/plans/2026-10-20-swing-p4b2-kr-bar-verification.md`) 부록의 판정 P-1 … P-30을 코드와 사양의 자리에 연결한다.

**사용자가 정한 것 (2026-10-20)**

| # | 판정 | 위치 |
|---|---|---|
| U1 | Yahoo를 1차로 두고 Naver 일봉으로 검증하며 틀린 봉은 교정한다 | §3.2 |
| U2 | 레벨에 들어가는 모든 봉을 검증한다(최근 20세션만이 아니다). off-tick, 호가 위 불일치, 거래량을 고친다. Naver를 쓸 수 없으면 지금 규칙으로 돌아간다. DART·KOSCOM `CORP_ACTION` 검사는 그대로. 교정은 리포트와 store에 기록한다. backtest도 같은 교정을 쓴다. 성공 기준은 P1 게이트(KR 교차검증 통과율 ≥ 95%) | §3.2, §6.2, §6.6 |
| U3 | 2025-03-04 이후 Naver와 값이 같은 정확한 중간가 고가·저가는 정상이다. 그 밖의 Naver off-tick 값은 Naver 행 오류로 본다 | §3.2 |
| U4 | Daum은 쓰지 않는다. Naver 일봉·분봉과 Yahoo만 쓰고 밤마다 만든 정규장 봉을 swing 캐시에 저장한다 | §6.1 |
| U5 | Naver 실패 시 동작, 저장과 캐시, 교정 기록과 stdout 무변경, backtest는 가장 정확한 교정 이력, 엄격한 측정 정의, 범위 밖 목록 | §3.2, §6.1, §6.6 |
| U6 | 범위 칸(Naver가 정규장 고가·저가를 범위로만 아는 칸)의 중간가 고가·저가는 Yahoo 값이 범위 안이면 통과한다(정찰 17,990쌍에서 Yahoo 고가·저가는 배율 봉이 아니면 한 번도 틀리지 않았다) | §3.2 |

**설계가 빌더에 맡긴 것과 내린 판단**

| # | 판정 | 위치 |
|---|---|---|
| C1 | `rules_hash` `0dca08ac3a8a`(104 필드)를 지킨다. 중간가 판정·2025-03-04·차트 계수 문턱은 `quant/ticks.py`, 15:40 정규장 경계는 `quant/sessions.py`(시장 구조). 정책 숫자 셋은 `rules.py` 모듈 상수(`SwingRules` 밖)다 | §3.15, §6.6 |
| C2 | 중간가 정의: 호가 위가 아닌 값 v에서 `a = floor_tick(v)`, `v == (a + tick_up(a)) // 2`. 5원 호가대 절사형과 호가대 경계를 포함하고 1원 호가대(2,000원 미만)에는 중간가가 없다(P-2) | §3.2 |
| C3 | 검증 깊이는 Yahoo 프레임 전체다(약 540세션). `hh250`, `gap_p99_adverse`, 피벗, ATR이 모두 들어간다 | §3.3 |
| C4 | 재상장형 기업행사도 Naver 차트 계수로 수정한다(`adj` 종가(e−1) = `basePrice(e)`) | §3.3 |
| C5 | 범위 칸: 배율 행은 되돌린 뒤 검사하고, 범위 밖은 경계로 자르고(확인 불가 칸), NaN과 넣은 세션은 정확 값 또는 경계로 채운다. 확인 불가 칸은 최근 20행 안에서만 막는다 | §3.2 |
| C6 | 배선: `QuantFetchers.bars`·`live_bars`는 Yahoo 로더로 남고, 소비자(`_Build._verify_kr`, `settle.frame()`와 `live_bars` 재조회, `random_baseline`)가 `kr_bars.verify_with`를 부른다(P-4) | §3.1, §6.3, §6.6 |
| C7 | PIT 라벨 `SPLIT_BACK_ADJUSTED`는 그대로 두고 뜻만 넓힌다(P-16) | §6.6 |
| C8 | `crosscheck_detail` 새 토큰 `BARS_UNVERIFIED`, `SIGNAL_BAR_UNVERIFIED`(계약 어휘가 아니다), 리포트 `kr_bars.md`, store 키 `kr_bars`, `RECORD_VERSION` 1 그대로 | §3.2, §6.2 |
| C9 | 차트 안정 대조 N = `rules.KR_BARS_CHART_STABLE_ROWS` 5, 저장 파일은 `<swing_cache>/kr_bars/<SAFE_TICKER>.json`, D 거래량 교체는 20:30 KST 이후(`kr_bars.D_VOLUME_FROM_LIST_AFTER`) | §6.1 |
| C10 | 테스트 가짜: 같은 합성 프레임에서 Naver 응답(목록·분봉·차트)을 만들어 기존 시나리오가 "일치, 교정 없음"이 되게 한다. 계약 하네스 `route()`와 backtest `NaverRouter`에 새 주소를 더했다 | §9 |
| C11 | 장 시간이 다른 날은 경계 검증(15:40–16:00에 종가와 다른 체결이 있으면 확인 불가)으로 처리한다. 특수일 표는 두지 않는다 | §3.2 |
| C12 | 분봉 실패 밤의 D는 확인 불가로 막는다(날짜 묶음 종가 오류의 대부분이 그날 범위 안이다) | §3.2 |
| C13 | `adj`의 기준 시점은 그 호출의 신호 세션이다. 비실시간 셀에서 `raw` 가격제한과 `adj` bracket의 단위가 같고, backtest settle의 VOID 뜻이 실시간과 같다 | §3.3, §6.3 |
| C14 | 가격제한 기준가는 검증된 경로에서 Naver `basePrice(D)`다. 대체 경로는 Yahoo `Close(D−1)` 그대로다 | §3.2, §3.8 |
| C15 | 대체 경로 밤의 settle은 그 종목 계획의 결과를 쓰지 않는다(pending, errors+1) | §6.3 |
| C16 | backtest와 `--historical`은 저장 봉을 읽지도 쓰지도 않는다 | §6.1, §6.6 |
| C17 | LLM 브리프에는 한 줄 요약만 넣고 칸별 목록은 `kr_bars.md`와 store에 둔다 | §3.13, §6.2 |
| C18 | D는 Yahoo 종목 봉에 있을 때만 신호 세션이다. Naver는 D를 만들지 않는다 | §3.2 |

**계획서 판정 (planner, 구현을 묶는다)**

| # | 판정 | 위치 |
|---|---|---|
| P-1 | 시장 구조는 `ticks.py`·`sessions.py`, 피드 사실은 `swing_naver.py`(`DAILY_LIST_PAGE_SIZE` 100, `MINUTE_RETENTION_SESSIONS` 7), 정책 숫자 셋은 `rules.py` 모듈 상수(`KR_BARS_CHART_STABLE_ROWS` 5, `KR_BARS_SCALED_RATIO_TOL` 0.0005, `KR_DAILY_LIST_MAX_PAGES` 8)이고 `_BACKTEST_CONSTANT_NAMES`에 든다. `kr_bars`와 `builder`는 `rules`에서 가져오고 반대는 없다. `backtest_id`가 바뀐다 | §6.6 |
| P-2 | 중간가는 `v == (a + tick_up(a)) // 2`다. 설계의 밴드 경계 예 50,025는 틀렸고 49,975가 맞다(설계 §5.5를 고쳤다) | §3.2 |
| P-3 | `kr_daily=None`은 "설정되지 않음"이다: 오늘의 Yahoo 규칙, `bars_*` 사실 없음. 기존 가짜(`kr_breakout_fetchers`, `us_breakout_fetchers`, `offline_fetchers`)가 이렇게 돈다. "설정됐지만 실패"는 대체 경로다 | §3.2 |
| P-4 | 검증은 `bars`가 아니라 소비자를 감싼다. `peek_signal_date`는 그대로다(D는 Yahoo에서만 나온다, C18) | §6.3 |
| P-5 | Yahoo 프레임의 첫 세션보다 뒤이고 D보다 앞인 세션만 넣는다. D가 없는 Yahoo 프레임은 `DATA_STALE`이다 | §3.2 |
| P-6 | 자체 검사는 목록 행(저장 행 포함)과 합친 분봉 정규장 봉에 적용한다. 개별 분봉은 양수·유한·시각 순서만 본다 | §3.2 |
| P-7 | 범위 칸은 U6을 따른다. 범위 밖은 경계로 자르고 확인 불가, NaN과 넣은 칸은 정확 값 또는 경계로 채운다. 엄격 창만 확인 불가 칸에서 막는다 | §3.2 |
| P-8 | `default_fetchers().kr_daily`의 memo(묶음 또는 예외, 실행당 인자 조합마다 한 번)는 `use_store=True`일 때만 쓴다. `BacktestSources` 감싸개는 종목 키로 완전한 묶음만 남긴다 | §6.6 |
| P-9 | `verify`는 던지지 않는다. 내부 오류는 `kr_bars_error <Type>` 대체 경로다 | §3.2 |
| P-10 | 판정 우선순위(검증된 경로): `cross.detail`(통과 못 함), `SIGNAL_BAR_UNVERIFIED`, `BARS_UNVERIFIED`, `RECENT_OFF_TICK`, `OUT_OF_BAND`, 나머지 `cross.detail`. 대체 경로의 `crosscheck_detail`은 오늘 값이고 Naver 실패는 `bars_path`/`bars_detail`과 `kr_bars` 요약에 있다 | §3.2 |
| P-11 | settle의 Naver 장애는 소스 장애다. 계획은 pending(errors+1)으로 남고 만료 계획도 void하지 않는다 | §6.3 |
| P-12 | plan 레코드에 `kr_bars`(요약, 검증이 설정되지 않으면 null)가 더해진다. `RECORD_VERSION` 1 | §6.2 |
| P-13 | 저장은 ENTRY가 실시간이고 `--dev`가 아닐 때, MANAGE가 `--dev`가 아닐 때, `settle`이 DATE 없음 또는 오늘일 때만 한다. 이 경우만 `use_store`다. 모든 `kr_daily_store` 호출은 `is not None`으로 막는다 | §6.1 |
| P-14 | `random_baseline`은 종목마다 자기 as_of로 한 번 검증하고 그 `adj`로 추첨한다. 검증된 경로의 `Volume == 0` 세션(정규화된 거래정지)은 모집단에서 빠진다 | §6.6 |
| P-15 | D 거래량: 부록 C 1번에서 20:00 뒤 목록 D행 거래량이 하루 전체 최종값임이 확인되어, `as_of`가 20:30 KST 이후이면 `kr_bars`가 V(D)를 목록 값으로 바꾼다 | §3.2 |
| P-16 | `SPLIT_BACK_ADJUSTED`는 남고(라벨 수 그대로) 문서상 뜻이 넓어진다: KR 봉은 나중에 공개된 Naver 자료로 고치고 각 셀의 신호 세션 기준으로 수정한 값이다 | §6.6 |
| P-17 | LLM 브리프에는 `data_status`에 한 줄만 더한다(`data warnings` 앞). 신호가 아니라는 문장이 그 줄 안에 있어 Risk Critic과 CIO가 `data_status`로 읽는다. 템플릿·§4.3 블록은 바뀌지 않는다 | §3.13 |
| P-18 | 리포트 파일 `1_quant/kr_bars.md`, `4_manage/kr_bars.md`는 `bars_path`가 있을 때만 쓴다 | §6.1 |
| P-19 | 마이그레이션은 없다(운영 store가 아직 없다). 지역 store의 0.5.2 pending 계획은 Yahoo 신호 봉이 교정되면 `VOID_CORP_ACTION`이 될 수 있다. 대체 경로 밤에 claim한 0.5.3 계획은 Yahoo `brief_digest`를 저장하므로, 나중에 검증된 settle이 1틱 넘게 다른 교정 신호 봉을 보면 `VOID_CORP_ACTION`이다(채점 안 함, 틀린 손익이 아니다) | §6.3 |
| P-20 | `kr_daily` 클로저는 첫 목록 요청 실패에서 멈춘다(부분 목록 없음). 분봉 실패는 `minute_bars=None`, 차트 실패는 `chart_rows=None`이고 묶음은 계속된다. Naver 장애는 ENTRY·MANAGE 실행당 `safe_get` 소진 한 번으로 묶인다. settle은 pending KR 종목마다 한 번 묻고(종목당 소진 한 번), 연속 전송 실패(HTTP 응답이 없거나 5xx인 `OSError`; 한 종목 코드에 대한 4xx 응답은 Naver가 답한 것이라 횟수를 0으로 되돌린다) `rules.SETTLE_KR_DAILY_BREAKER` 2번 뒤에는 묻지 않으며 남은 KR 계획은 `KrBarsUnavailableError: naver_down`으로 pending이다(최종 리뷰 F4) | §3.1, §6.3 |
| P-21 | 독립 종가는 `list`(2026-09-14 이전과 정지 행), `minute`, `stored`만이다. `basePrice`·`derived`는 Yahoo 종가 칸을 맞추는 데는 정확하지만 독립이 아니다. 행사 확인 규칙 1은 독립 `R.C(e−1)`만 쓴다 | §3.3 |
| P-22 | `verify`가 묶음을 스스로 자른다(`cut_bundle`): 실시간은 목록·차트 ≤ D, 비실시간은 목록을 D 다음 첫 세션(`basePrice`만 읽음)까지, 차트는 ≤ D | §3.3 |
| P-23 | 비실시간 D는 시대별이다: D < 2026-09-14는 어느 모드에서도 목록이 정확하다. 그 이후만 분봉(실시간) 또는 목록 시가 + 분봉·`basePrice(D+1)` 종가 + H/L 범위(비실시간)다. 뒤 세션이 없는 비실시간 D는 확인 불가다 | §3.2 |
| P-24 | 저장 스키마는 `swing_naver`가 소유한다(`v` 1, 모양이 다르면 거절). 저장 행과 새 행의 가격 열이 다르면 `STORED_MISMATCH`로 그 세션이 확인 불가이고, 거래량 차이는 새 값을 쓰고 기록만 한다 | §6.1 |
| P-25 | 목록이 `since`에 닿으면 완전하다. 목록 시작보다 오래된 Yahoo 세션과 목록이 빠뜨린 구간 세션은 값을 유지하고 확인 불가(`UNCOVERED`)다. 다만 목록이 `since`에 닿지 못하는 것(`KR_DAILY_LIST_MAX_PAGES` 포함)은 `UNCOVERED`가 아니라 대체 경로 `list_incomplete`다(설계 §5.8; 이 판정은 계획의 원래 P-25를 뒤집었다) | §3.2 |
| P-26 | 검증된 경로의 D는 목록 행이 필요하다(시가 대조, `basePrice(D)`). 없으면 `signal_bar_unverified`이고 `base_price`는 None이며, 가격제한은 "첫 상장 세션"으로 평가하지 않고 `SIGNAL_BAR_UNVERIFIED`로 막는다 | §3.2 |
| P-27 | 예산 순서: Yahoo 종목·지수 봉, 소스, 그다음 `kr_daily`와 `verify`(`_verify_kr`, `_data_facts` 앞). 느린 Naver는 자기 몫만 쓴다 | §3.1 |
| P-28 | 감사 항목은 쓴 값이 Yahoo와 다를 때만 만든다. `dividend_ratio`는 행의 Yahoo `Adj Close / Close`이고, 넣은 행·NaN·비정상 행은 앞 행의 비율(첫 행 1)을 쓴다 | §3.3 |
| P-29 | `verify_with(fetchers, ticker, frame, *, as_of, market, realtime, use_store)`는 Yahoo 프레임을 as_of로 확정하고 D를 마지막 세션으로 잡는다. `KrBarsResult`는 `@dataclass(frozen=True, eq=False)` | §6.3 |
| P-30 | `kr_bars.MINUTE_WINDOW_SESSIONS` 7이 `swing_naver.MINUTE_RETENTION_SESSIONS`를 비춘다(`kr_bars`는 런타임에 dataflows를 import하지 않는다). drift 테스트가 둘을 묶는다 | §3.1 |

**설계에서 벗어난 것.** P-4, P-10, P-11, P-17은 실행 전에 사용자에게 알렸고, 사용자는 계획대로의 subagent 실행을 택했다. 마지막 항목은 실행 중 판정이다.
- **P-4.** 설계 §0·§5.10은 `peek_signal_date`를 소비자로 적었지만, 그 함수는 확정된 Yahoo 세션만 읽고 검증은 세션을 더하거나 빼지 않으므로(C18) 바뀌지 않는다. 설계 §5.8의 peek/quant memo 근거도 사라진다.
- **P-10.** 설계 §5.7의 새 토큰 목록에서 자체 검사 토큰은 `BARS_UNVERIFIED`에 합쳤고, 확인할 수 없는 기업행사는 대체 경로로 보내 `bars_detail`에 이름을 남기며, 대체 경로 토큰은 `bars_path`로 바꿨다. P4A의 밴드 단독 EXIT(`_band_only`)가 Naver 장애 밤에도 살아남게 하려는 것이다.
- **P-11.** 설계 §5.8은 만료가 기존 `SETTLE_EXPIRY_GRACE_WEEKDAYS` 규칙을 따른다고 적었다. 영원한 Naver 장애가 만료 void를 쓰면 영구 결과가 일시 장애로 정해지므로("an outage decides nothing permanent", `settle.py`) 만료 계획도 pending으로 둔다. 장애가 끝나지 않으면 KR 정산이 stderr와 errors 카운터로 눈에 띄게 멈춘다. hand-off에서 사용자에게 알린다.
- **P-17.** 설계 §5.12는 `structural_gaps_note` 식의 템플릿 문장을 말했다. §4.3·§4.4 템플릿을 바꾸지 않으려고 `data_status` 한 줄에 같은 뜻(신호가 아님, 신뢰도나 tier를 낮출 이유가 아님)을 넣었다.
- **list_incomplete (P-25 정정).** 목록이 `since`에 닿지 못하는 경우(`KR_DAILY_LIST_MAX_PAGES` 도달 포함)는 계획 P-25의 `UNCOVERED`가 아니라 설계 §5.8의 대체 경로(`list_incomplete`)다. `UNCOVERED`는 목록 시작보다 오래된 행과 구간 안에서 목록이 빠뜨린 세션에만 남는다.

**구현 사실**
- stdout 필드, 어휘, prefix, rc, `rules_hash` `0dca08ac3a8a`(104 필드), `REASON_CODES` 94, `WARNING_CODES` 29, golden 19개는 그대로다. `CODE_VERSION`은 `swing-0.5.3`이다. 달라지는 것은 KR `PRICE_UNVERIFIED` 빈도, `HISTORY_ADJUSTED` 대상(경고가 payload에 있어 그 종목의 `plan_id`도 바뀐다), 교정 때문에 바뀌는 `market_ref`와 bracket 숫자, 행사일의 `OUT_OF_BAND`·`LIMIT_LOCKED` 판정이다.
- `HISTORY_ADJUSTED` 문구는 "기업행사로 수정된 이력(Naver 없이는 호가 외 오래된 봉)"으로 바뀌었다(`reason_text.py`). `PRICE_UNVERIFIED` 문구는 Naver가 확인하지 못한 최근 봉과 Naver가 확인하지 못한 신호 세션 봉(KRX 분봉이나 신호 세션 목록 행 없음, 또는 검사 실패)을 이름 붙인다. 브리프의 `KR bars:` 줄은 두 경로 모두 신호가 아니라는 문장을 담고, 검증된 줄의 확인 못 한 수는 세션 수다(`N cells corrected, M sessions unconfirmed`).
- Naver 주소는 셋이 새로 생겼다: `m.stock.naver.com/front-api/stock/domestic/price/list`(일봉 목록), `m.stock.naver.com/front-api/chart/domesticPriceByTime/marketInfo`(KRX 분봉), `api.stock.naver.com/chart/domestic/item/{code}/day`(수정주가 차트). 모두 비공개 API라 형식이 바뀔 수 있고, 실패는 대체 경로가 받는다.
- 교정 뒤 `kr_crosscheck`는 Naver trend 대 Naver로 교정한 종가를 비교하므로 독립 출처 검증이 아니다(설계 §5.14 14번). `kr_bars.md`가 이 점을 밝힌다.
- 설정되지 않은 가짜와 US는 이 경로를 지나지 않는다. `--dev` 실시간 ENTRY·MANAGE는 저장소를 읽기만 한다.
- 대체 경로의 원인(`bars_detail`)과 실시간 실행의 분봉 요청 실패(`minute_unavailable`)는 `SWING_STATS` `source_detail.kr_daily`(stderr)에도 남는다(설계 §5.8, 최종 리뷰 F3). 저장 실패는 실행을 실패시키지 않는다: `entry`·`manage`는 `source_detail.kr_bars_store`에 남기고, `settle`은 stderr 한 줄 `swing settle: kr_bars_store <ExceptionType>`을 쓴다(종목·계획 id 없음, 계획 오류가 아니다).
- 검증은 `as_of` 앞 800일(`kr_bars.FRAME_LOOKBACK_DAYS`, `swing_bars.DEFAULT_LOOKBACK_DAYS`를 비춘다)의 행만 읽는다. 같은 날 이른 시작의 봉 캐시가 무엇을 들고 있든 `since`는 그 안이다(최종 리뷰 F2). random baseline도 자기 `as_of` 앞 800일로 검증한다.
- 실시간 D의 분봉 집계는 시가가 목록 시가이고 고가·저가가 D 목록 행의 고가·저가 안에 있어야 정확 값이다(D 앞 세션과 같은 조건, 최종 리뷰 F5). 목록 행은 그날의 모든 체결을 담으므로 진짜 정규장 봉을 버리지 않는다.
- 모든 runner `settle`(DATE 없음, 오늘, 이른 DATE)은 Naver가 신호 세션 봉을 확인하지 못하면(KRX 분봉 요청 실패, D 목록 행 없음, 늦은 마감일을 포함한 검사 실패, 뒤 목록 세션 없음) 그 KR 계획을 `KrBarsUnavailableError: SIGNAL_BAR_UNVERIFIED`로 pending에 둔다(C12, 설계 §2, 최종 리뷰 F1). 뒤 밤이 봉을 확인하고 채점한다. backtest 엔진의 settle은 그렇게 하지 않는다: 최종 settle에는 마지막 D 뒤 목록 세션이 없어 늦은 KR 계획이 모두 정산되지 않기 때문이고, 그래서 backtest settle은 그런 D를 잘린 값이나 Yahoo 값으로 걷는다(알려진 한계).
- `BacktestSources`는 `kr_daily`를 감쌀 때 분봉 범위도 저장소도 쓰지 않는다(`kr_daily_store` None). random baseline은 종목마다 한 번 검증하고 `adj`로 추첨한다.
- 테스트는 모델도 네트워크도 부르지 않는다. 계약 하네스는 `005930` 한 종목의 Naver 일봉 목록·분봉·차트를 Yahoo 가짜와 같은 CSV에서 만든다(`tests/swing_contract/_fake_swing_data.py:route()`).

**후속 과제 (이번 범위 밖, 기록만)**
- 기업행사 직후 교차검증 막힘: 행사일에는 trend 기준가가 `basePrice`라 `BASE_MISMATCH`가 최대 5밤 이어진다. 계수를 알면 풀 수 있다.
- 교정 뒤 `kr_crosscheck`의 독립성: 세 번째 출처(Daum 등)는 사용자가 이번에 뺐다.
- 실행하지 않은 종목의 정규장 봉 수집: 밤마다 universe 전체의 분봉을 받아 저장하면 범위 칸이 사라진다.
- 5원 호가대 중간가의 절사·반올림 규칙: 표본이 1건(4,202)이다.
- KRX 중간가호가 규정 문서 확인: 정찰 중 규정 문서로 확인하지 못했다.
- 036930 2024-10-21..29 Yahoo 7봉 조정의 원인(Naver에는 행사가 없다).
- 일봉 목록은 오늘부터 `KR_DAILY_LIST_MAX_PAGES` 8쪽(약 800 KRX 세션)까지만 받는다. 검증은 `as_of` 앞 800일을 읽으므로, 실행일보다 대략 1년 넘게 앞선 KR backtest 셀만 `list_incomplete` 대체 경로로 돌고, 셀마다 Naver를 다시 묻고, backtest 안에서 그 종목 계획을 정산하는 settle은 `KrBarsUnavailableError`로 pending이다. 최종 settle이 지나야 풀려서 같은 종목의 뒤 셀이 `ALREADY_IN_SWING`이 된다. backtest 전용 쪽 수 상한이나 cursor 시작 범위 조회(설계 §5.11)는 계획에 없었다. 실행일에서 1년 안의 격자를 고른다.
- (해결됨, 최종 리뷰 F2) 같은 날 이른 시작의 봉 캐시(`swing_bars._read_cache`가 요청보다 이른 시작을 받는다)가 `since`를 800일 밖으로 밀던 문제는 `kr_bars.lookback_frame`이 검증 프레임을 `as_of` 앞 800일로 잘라 없앴다.
- 장 시간이 다른 날(수능일 16:30 마감 등)의 특수일 표: [15:40, 16:00)에 체결이 없는 얇은 종목은 15:40 전 마지막 체결을 실시간 D 종가로 한 밤 쓴다. 다음 밤이 `basePrice(D+1)`로 그 봉을 다시 대조한다.
- 목록이 덮지 않는 세션의 Yahoo NaN 칸은 NaN으로 남는다(atr14가 NaN이면 Yahoo 전용 경로처럼 `DATA_UNAVAILABLE`). 확인 불가 채움이나 이력 NaN 표시를 검토한다. Review Focus의 "프레임 안에 NaN이 없다"는 만들어진 것보다 넓게 말한다.
- `kr_daily` 클로저는 시작 전에만 quant 예산을 본다. 흔들리는 밤에는 약 10개 요청이 `quant_budget_s`를 넘겨 돌 수 있다(실행 alarm 안).

**측정 (P4B2-12, controller/operator; 병합 관문이 아니다).** 설계 §7: 오프라인 틱 규칙 모의(정찰 30 + 소형주 10종목, 막힘 0.2–0.3% / 0.5%), P4A smoke 요청의 `swing-0.5.3` 재실행(75셀 43 `PRICE_UNVERIFIED`와 비교, 2026-09-14 이후 날짜를 넣은 30종목 격자, KR ENTRY 밤의 `PRICE_UNVERIFIED` 없는 비율 ≥ 95%), 21:30 KST 실시간 `entry --quant-only`(저장·D봉·다음 밤 `basePrice` 대조). 마지막이 `default_fetchers()`의 요청 모양을 실제 Naver가 받아들이는지 확인하는 유일한 측정이다. 계약 스위트는 P4B2-07 경로가 그 모양을 받는다는 것만 보인다.

**측정 결과 (2026-10-21, controller; `tests/swing_contract/README.md` "P4B-2 operator measurement").**
- 오프라인 모의(`d348603`, 9,800밤): 막힌 밤은 43(0.44%)이고 Yahoo 단독 규칙은 2,370(24.18%)이다. 정찰 30종목은 0.34%, 소형주는 0.73%이고, 새 규칙만으로 막힌 밤은 없다. 43밤은 모두 설명된다: 거래정지 28밤(D행 시가·고가·저가 0, 거래량 0), 사건 전날 7밤(비실시간 자르기가 D+1 목록 행을 남겨 D 뒤의 차트 단계가 `event_unconfirmed`), 2026-09-14 이후 사건의 `chart_stable` 대기 8밤(오프라인에는 독립 전일 종가가 없다). 실시간 밤에 닿는 것은 거래정지뿐이다(0.29%; 30종목 0.22%, 소형주 0.49%).
- P4A smoke 요청을 같은 날 같은 캐시로 다시 돌렸다(`swing-0.5.2` `17d07dc` 대 `swing-0.5.3` `318c2fe`). `PRICE_UNVERIFIED`는 43/75에서 0/69가 됐다. 전에 막힌 4셀이 BREAKOUT shadow가 됐고, 그 claim 때문에 `ALREADY_IN_SWING`이 5에서 11로 늘었다. 0.5.2의 shadow는 진입·손절·목표가가 같다.
- 30종목 격자(2026-07-01 … 10-20, 74세션 중 23세션이 09-14 이후): `PRICE_UNVERIFIED`가 460/2,219(20.73%)에서 18(0.81%)이 됐다. `PRICE_UNVERIFIED` 없는 셀은 99.19%로 목표 95%를 넘는다. 새로 막힌 셀은 없다. 남은 18셀은 모두 기업행사이고, 하나하나 다른 차단 코드도 함께 가진다. 사건 전날 3셀, `chart_stable` 대기 4셀, 그리고 사건 세션이 교차검증의 최근 5세션 안에 있는 동안의 `BASE_MISMATCH` 11셀이다. 교차검증은 `raw` 종가로 돌고 `basePrice(e)`는 `C(e-1) x f`다.
- `last_close`가 달라진 34셀은 모두 Yahoo가 뒤의 기업행사로 과거를 미리 조정한 값이었다. 196170은 0.769배여서 0.5.2 레벨이 시장보다 23% 낮았고, 207940은 0.993배, 247540은 0.986배였다. 0.5.3은 D에 실제 거래된 가격을 쓴다(`SCALED`, `1_quant/kr_bars.md`로 대조). 30종목의 shadow 14개는 같다. 실행 시간은 417초에서 529초로 늘었다.
- 21:30 실시간 두 밤은 병합 결정 뒤 운영자가 한다(README 5번 행, pending).

### 12.9 구조화 응답 miss 진단·예방 개정 (P4B-3)

설계 `docs/superpowers/specs/2026-10-22-swing-structured-miss-design.md`(승인 2026-10-22), 구현 계획 P4B3-01…08. 버전은 `swing-0.5.4`다. `SwingRules`와 `rules_hash` `0dca08ac3a8a`(104 필드), 요청 상한(ENTRY 16, MANAGE 6), stdout 세 줄, 코드 목록(94/29/8), `SWING_STATE_KEYS` 41, 골든 픽스처 19개는 바뀌지 않는다. 진단과 예방만 바뀌고 봉쇄 규칙은 그대로다. Setup, Trader, Risk Critic, CIO의 miss는 `REVIEW(<ROLE>_MISS)`이고 주문이 없으며, Catalyst miss는 경고와 reduced 티어다.

**동기.** P4B-1 실모델 실행(086790.KS 2026-09-11)에서 Risk Critic의 `SCHEMA_INVALID` 한 건이 그 밤을 `REVIEW [CRITIC_MISS]`로 끝냈고, 남은 기록은 `{role, requests: 1, miss_code}` 한 줄뿐이었다. 실모델 증거 66밤·노드 요청 448회에서 판단 노드의 첫 응답 실패는 315회 중 2회였다(밤 단위 1.5%, 95% 구간 0.3–8.1%). 사용자 의도는 (1) 실패한 밤의 이유를 나중에 알 수 있어야 하고, (2) 그런 밤이 생기지 않아야 하며, (3) Critic이 검토하지 못한 밤은 거래하지 않는다는 것이다.

**결정.**
1. **응답당 스키마 호출 1회.** 판단 노드(Setup, Catalyst, Trader, Risk Critic, CIO)는 공통 헬퍼 `auto_tool_structured_output`을 swing 어댑터 `SingleCallTools`(`agents/llm.py`) 위에서 부른다. 어댑터는 `bind_tools`의 `"auto"`를 `{"type": "auto", "disable_parallel_tool_use": true}`로 바꾼다. 기준선 파일(`llm_clients/*`, `agents/structured.py`)은 바꾸지 않는다. 강제 `tool_choice`와 판단 노드의 free-text 재호출은 여전히 없다. 거부하는 모델을 위해 `PARALLEL_OFF_REJECTED_MODELS`(모델 이름 키, 지금은 비어 있음)가 그 모델에는 plain `"auto"`를 둔다. 재사용 sentiment 노드는 대상이 아니다. `OneAnswerModel.with_structured_output(schema, include_raw=True)`와 plain `"auto"` 그대로다. 한 응답에 호출이 둘이면 첫 호출을 쓰지 않고 `SCHEMA_INVALID`이며 다시 묻지 않는다(F1).
2. **구조화 재질문 1회.** 헬퍼가 요청 1회로 끝났고 스키마 호출이 정확히 1개이며 pydantic 검증이 실패했고 요청 상한이 남았을 때, 또는 CIO 결정문 검사(`memo_coverage_gaps`)가 거부했을 때 같은 조건으로 한 번 다시 묻는다. 메시지는 `[*원래 메시지, ANSWER_THROUGH_TOOL, 교정문]`이고 이전 답은 되돌려 보내지 않는다. 교정문은 코드가 쓴 영어이며(`agents/miss_detail.py`) 필드 경로와 요구사항(허용값, 필수, 기대 타입)이나 빠진 반론의 출처 코드만 담는다. 모델의 값·오류 메시지·결정은 담지 않는다. 두 번째 답은 같은 검증을 통과해야 하고, 결정문 재질문의 결정이 첫 결정문과 달라도 받는다(사용자 결정 2026-10-22, 첫 결정문은 무효였으므로 코드가 고르는 것이 아니다). 바뀐 결정은 `first_decision`에 남는다. `CUT_SHORT`, `LLM_ERROR`, `LLM_BUDGET_EXCEEDED`, 헬퍼가 이미 산문 재질문을 한 경우, 호출 2개 이상, 상한 소진은 다시 묻지 않는다(상한 소진은 `reask_skipped: budget`). 재질문 응답이 산문이거나 잘리거나 호출이 둘이면 첫 응답과 같은 코드로 분류하고 더 묻지 않는다. 그래서 어느 경로도 노드당 요청은 최대 2회다(§4.2).
3. **enum 철자 접기.** pick의 enum 값은 앞뒤 공백 제거, 공백·하이픈의 `_` 치환, `casefold` 뒤에 그 필드 자신의 `Literal` 값과 같을 때만 받는다(`picks.fold_token`). 번역, 유사어, 부분 일치는 받지 않는다. 접는 필드는 `overall_grade`, `decision`, `verdict`, `risk_tier`, `catalyst_bias`, `flow_bias` 여섯 개다(실행별 스키마의 등급과 CIO 결정문의 결정·tier 포함). `no_trade_reason`과 `concern_codes`는 lenient 그대로(모르는 값은 `other`), `reduced_for`는 기존 `enum_token`이고, 브래킷 id는 접지 않고 id 정규화(strip·upper)가 `b1`→`B1`로 만든다.
4. **원인 기록(코드가 만든 요약, 모델 문장 없음).** miss나 재질문이 있었던 구조화 노드의 `swing_llm_log` 항목에 선택 키 `detail`(`schema_calls`, `stop_reason`, `output_tokens`, `errors`의 `loc:type` 최대 8개, `memo_gaps`, `reask`, `reask_skipped`)을 더한다. 재질문의 모양은 검증 `{"kind": "validation", "first": {...}}`, 결정문 `{"kind": "memo", "first": {"memo_gaps": [...]}[, "first_decision": X]}`, 헬퍼의 산문 재질문 `{"kind": "no_call"[, "stop_reason", "output_tokens"]}`다. 이것은 설계 §4.4의 약식 `{"kind": "memo", "memo_gaps": [...]}`보다 `first`로 한 겹 더 감싼다(구현 계획 R6). `detail`은 store 레코드의 `llm.misses`(`{role, miss_code[, detail]}`)와 `SWING_STATS.llm`에 가고, 재질문으로 살아난 노드는 `llm.reasks`(`{role, detail}`, 있을 때만)에 간다. 정상 노드, replay, `ALREADY_DECIDED`, MANAGE의 기록 모양은 그대로이고, 예외로 끝난 `LLM_ERROR`와 예산 중지에는 `detail`이 없다(재질문 중 예외는 `{"reask": ...}`를 남긴다). stderr는 예외 없는 모델 miss마다 trace 0에서도 `[swing error] <role>: <miss_code> <요약>` 한 줄을 쓴다(예외가 있으면 기존 `<code> <ExceptionType>` 줄이고, miss당 `[swing error]` 줄은 최대 하나다). 노드 줄(`--trace 1`)은 재질문 뒤에 `reask=<kind>`(`validation`, `memo`, `no_call`)를 붙인다. 설계 §4.4의 `reask=<첫 miss 코드>`를 고친 것이다. 검증 재질문과 결정문 재질문이 모두 `SCHEMA_INVALID`에서 시작하므로 miss 코드로는 둘을 가를 수 없고, kind가 같은 사실을 더 정확히 말한다(검증·결정문 → `SCHEMA_INVALID`, `no_call` → `NO_TOOL_CALL`). `--trace 2`는 `[swing raw] <role>` 아래에 스키마 호출 인자를 정렬된 JSON 줄로 찍는다. 모델 문장이 stderr에 닿는 곳은 이 블록뿐이다.

**바로잡는 기록.** §12.7 "남은 것 (2)"와 `tests/swing_contract/README.md`의 P4B-1 측정 13행에 정정을 달았다. "같은 상태로 4번 다시 물으면 재현되지 않는다"의 재질의는 `run_config` 밖에서 돌아 한국어 지시가 빠졌고(`scratchpad/p4b1run/diag_critic.py`), 운영 조건이 아니었다. 그 Critic miss의 원인은 알 수 없는 채로 남고, 그래서 원인 기록이 이 개정의 첫 항목이다.

**측정 (P4B3-04, controller; 병합 관문이 아니다).** smoke(2026-10-22 14:41 KST, `b3ce3cd`, swing smoke 스크립트의 단일 호출 바인딩)는 두 모델에서 모두 통과했다. `swing_trader`(`SwingCatalystPick`, `claude-sonnet-5-5`): requests 1, miss 없음, 입력 664·출력 112 토큰. `swing_portfolio_manager`(`SwingPMPick`, `claude-opus-5-5`): requests 1, miss 없음, 입력 1,118·출력 243 토큰. 두 모델이 `disable_parallel_tool_use`를 받아들이므로 `PARALLEL_OFF_REJECTED_MODELS`는 비어 있다. Critic 반복 호출의 전후 비교(P4B3-08, 운영과 같은 한국어 프롬프트, 고치기 전 30d8448 경로 대 고친 뒤 경로)의 결과는 아래와 `tests/swing_contract/README.md`의 "P4B-3 operator measurement" 2행에 있다.

**측정 (P4B3-08, controller; 병합 관문이 아니다).** 2026-10-22 16:46-16:50 KST, `claude-sonnet-5-5`(effort high, adaptive thinking, `max_tokens` 32000), 스크립트는 저장소 밖 scratchpad다. P4B-1 round 1·2의 Critic이 돈 standard 상태 28개와 086790.KS 2026-09-11(기록된 `SCHEMA_INVALID`)을 한 쪽에 22회씩, 모두 `run_config` 안에서 한국어 지시를 넣어 돌렸다. 고치기 전(30d8448, 옛 `with_structured_output`)은 22/22 파싱, 요청과 스키마 호출 각 1회, 검증 오류 0, `acceptable` 20·`reduce_risk` 2이고, 고친 뒤(`swing-0.5.4`)는 22/22, 요청 1회씩(재질문 불필요, `detail` 없음), 카운터 증가분이 기록된 요청과 22건 모두 같고, `acceptable` 18·`reduce_risk` 4, 최종 miss 0이다. 086790.KS 09-11은 양쪽 3/3이었다. 읽는 법: P4B-1의 miss는 운영 조건 44회(그 상태에서 6회)에서 재현되지 않아 드문 일시 현상으로 보이고, 새 경로는 단일 호출 바인딩과 카운터가 연결된 채 실모델에서 동작한다.

### 12.10 Trader 정보 개정 (P4B-4)

버전은 `swing-0.5.5`다. 바뀌는 것은 Trader의 프롬프트와, 섹션 튜플을 그대로 적는 CIO 결정 사실 블록의 "What each role saw" Trader 줄이다. `SwingRules`와 `rules_hash` `0dca08ac3a8a`, 요청 상한, stdout 세 줄, 코드 목록, 골든 픽스처, Critic·토론자 프롬프트와 CIO 지시문은 그대로다. 이 절은 §12.7이 채택한 CIO 정보 설계(`2026-10-16-swing-cio-information-design.md`)의 §5.3 Trader 행과 §5.7의 "구조적 공백 문장은 Critic·CIO 프롬프트에" 범위보다 우선한다.

**동기.** P4B-1 최종 검토(M3)가 짚은 틈이다. Trader는 "Skeptic의 가장 강한 반대가 증거로 답해졌을 때" PROPOSE하는데, Skeptic이 논거로 쓰는 `kr_status`(시간외 가격, 첫날 가격제한, 지정, 거래소 공지)를 받지 못했다. `data_doubt` 사유가 판단할 `data_status`도 받지 못했다. 시스템 메시지(`KR_MECHANICS`)는 "brief에 시간외 가격이 있으면 다음 시가의 최선 지표"라고 Trader에게 말하지만, Trader의 brief에는 실시간 실행에서도 그 줄이 없었다.

**정찰 (2026-10-26, P4B-1 실모델 46밤).** 대상은 Trader가 돈 밤이다. 모두 historical이고, 두 종목(055550.KS, 086790.KS)의 서로 다른 후보 상태 14개다. 밤마다 Trader 프롬프트를 저장된 상태에서 그대로 다시 만들고, 분류 7·반박 검증 7·종합 1 에이전트가 읽었다.
- Skeptic이 Trader가 못 보는 정보로 한 주장은 108개였다. 출처는 `kr_status` 75, Catalyst 보고서 30, Setup 보고서 3이고, 106개는 정확했다.
- Skeptic의 가장 강한 반대가 숨은 정보에 기댄 밤은 0개였다. 숨은 정보가 Trader 결정을 좌우한 밤도 0개였고, 보였다면 결정이 달라졌을 밤도 0개였다.
- `kr_status`의 비구조적 사실 52개(상태 줄 32, 정례 공지 20)는 모두 무해했고, Trader는 하나도 쓰지 않았다. 공지 3건(n09, n23, n46)은 Skeptic이 "내용이 brief에 없다"며 확신을 낮추는 데 썼다.
- Trader는 46밤 모두 historical 실행의 구조적 공백으로 확신을 낮췄다. 근거에 시간외 가격이 45밤, 센티먼트("심리 자료" 포함)가 41밤, 뉴스 PARTIAL이 12밤 나온다. 공통 `MISSING_DATA_RULE`이 "이름을 대고 확신을 낮춰라"인데, STRUCTURAL 문장은 Critic과 CIO만 받았기 때문이다.
- CIO는 대부분 이 감점을 걸렀다. 그러나 4밤은 그대로 두었고, n21(086790.KS 09-14 round 1)에서는 Trader의 "확신은 낮추되 제안"을 우위에 대한 의문으로 읽어 PROPOSE를 뒤집는 논거 중 하나로 썼다. 결정이 바뀐 밤은 없었다.
- Skeptic의 마지막 문장과 Trader 결정은 46/46 같았다.

**변경.**
1. `TRADER_SECTIONS`에 `data_status`와 `kr_status`를 CIO 순서로 넣는다: header, data_status, regime, trend_rs, setups, brackets, events, kr_flow, kr_status, track_record. `disclosures`와 분석가 보고서 전문은 넣지 않는다. Setup 보고서 전문에는 오류도 있었다(정찰 n26, n32).
2. historical 실행에서는 rationale 줄 끝에 `STRUCTURAL_GAPS_NOTE`와 Trader 전용 `TRADER_STRUCTURAL_RULE`(§4.4.6 둘째 블록)을 붙인다. 공통 부재 규칙이 그 소스와 그것이 비운 값에는 적용되지 않으니, 확신을 깎지 말고 약점으로 꼽지 말고 근거에서 빼라는 문장이다. `kr_quote` 소스가 `NOT_PIT`인 빌드(KR historical)에서만 "kr_quote NOT_PIT가 시간외 가격이 빈 이유"라는 괄호(`TRADER_KR_QUOTE_CLAUSE`)가 들어간다. US historical 빌드의 `kr_quote`는 `OUT_OF_SCOPE`라 괄호가 없고, US 문장은 실모델로 재지 않았다. 실시간 실행에서는 빈 문자열이다.

**바꾸지 않은 것.**
- 토론자의 섹션: 정찰에서 Skeptic의 구조적 언급이 결론을 좌우한 밤이 없었다.
- 공통 `MISSING_DATA_RULE`과 공통 문장: 모든 역할에 걸리므로 바꾸려면 전 역할을 다시 재야 한다.
- Skeptic과 Trader의 결론 일치: 비용이 생긴다는 증거가 없고, "다르게 판단하라"는 지시는 반대를 위한 반대를 부를 수 있다. P2 shadow 밤의 관찰 항목으로 넘긴다.

**측정 (사전 등록, controller; `tests/swing_contract/README.md` "P4B-4 operator measurement").** 같은 46개 상태로 Trader 노드만 돌렸다. before는 메인 체크아웃 `9c014aa`, after는 이 브랜치다. 모델은 운영 블록 그대로이고(`claude-sonnet-5-5` effort high, adaptive thinking, `max_tokens` 32000, Korean), 프롬프트는 `run_config` 안에서 만들었다. 판정은 출처를 가린 근거 문장을 판정자 4·반박 검증 4가 읽었다. 기준은 M1(구조적 공백 감점) before ≥ 30/46·after ≤ 5/46, M2(miss) 0, M3(`kr_status`·`data_status` 사실 오류) 0이고, 실패하면 문장 위치·문구를 한 번만 고친다.
- 1차(2026-10-26 12:08 KST, after `298d077`, 공통 문장만, no_trade_reason 줄 끝): M1 before 45/46, after 41/46로 **실패**했다. 모델은 "구조적 결손이라 확신만 소폭 낮춘다"로 두 규칙을 절충했고, STRUCTURAL 줄의 kr_quote NOT_PIT를 시간외 가격 공백과 잇지 못했다. M2는 0/0이었다. M3는 after 1건(n36이 뉴스 PARTIAL을 "부재"라고 씀)으로 같은 원인이었다. 결정 뒤집힘은 0/46이었다.
- 2차(12:18 KST, after `4c56a6b`의 프롬프트, 버전 문자열만 커밋 전 `swing-0.5.5`; 공통 문장을 rationale 줄 끝으로 옮기고 `TRADER_STRUCTURAL_RULE`을 붙임, 두 변경을 함께 잰 것이다): M1 **3/46**(남은 셋은 모두 뉴스 PARTIAL: n20, n25, n41), M2 **0**, M3 **0**(근거가 말한 `kr_status` 사실 20건과 `data_status` 사실 3건이 모두 정확)이다. 채택한다. 46개 상태 모두 2차 프롬프트는 1차보다 310자(규칙 문장 길이) 길다.
- 결정 뒤집힘은 2/46이다(사전 등록 M4, 뒤집힌 상태마다 원인 판정). n21은 PROPOSE → NO_TRADE(weak_setup)로, 거래량 부진·무효화 0.04 ATR·같은 레벨 직전 실패를 근거로 들었다. before도 보던 근거이고 당시 CIO가 PROPOSE를 뒤집은 근거와 같으니 새 정보가 아니다. n20은 NO_TRADE → PROPOSE로, "표본 n=5, 직전 건은 shadow"와 새로 보이는 `kr_status`(지정·기준가 이벤트 없음)를 이진 위험 판단에 썼으니 일부는 새 정보다. 잡음 기준선(before 대 기록, 1차 대 before)은 둘 다 0/46이지만 상태당 한 번 호출이라, 두 뒤집힘을 2차 프롬프트의 효과와 잡음으로 가를 수는 없다.
- Skeptic 결론과의 일치는 46 → 44/46이다. 입력 토큰 중앙값은 6,958 → 8,118(+17%)이다.

**남은 것.**
1. 실시간 효과는 이 측정으로 볼 수 없다. 실제 시간외 가격이 있는 밤은 없었다. P2 shadow 첫 실시간 밤에, Skeptic이 시간외 가격을 들면 Trader 근거가 `kr_status`로 직접 대조하는지 본다.
2. Skeptic 결론과 Trader 결정의 일치율을 P2 shadow 밤에서 계속 기록한다.

### 12.11 brief 표기 개정 (P4B-5)

버전은 `swing-0.5.6`이다. 바뀌는 것은 brief의 `trend_rs`·`setups` 문구와, 그 줄을 읽는 Setup·Advocate·CIO 지시문이다. `SwingRules`와 `rules_hash` `0dca08ac3a8a`, 요청 상한, stdout 세 줄, 코드 목록, 저장 기록의 `brief_digest`(신호봉·ATR·게이트·셋업 종류만 담는다), 골든 픽스처는 그대로다.

**동기.** P4B-1에서 남은 항목 "CIO 결정문이 거래량 추세와 스캐너 조건을 잘못 적는다"다. 사용자 결정(2026-10-16): CIO는 모은 정보를 모두 꼼꼼히 보고 결정에 책임지는 최종 결정권자다.

**정찰 (2026-10-26, P4B-1 실모델 CIO 결정문 45개).** 대상은 14개 후보 상태에서 나온 CIO 결정문 45개다. 결정문마다 Setup 보고서, 토론 양측, Trader 근거와 함께 분류 7·반박 검증 7·종합 1 에이전트가 읽었다.
- CIO 결정문의 사실 오기는 29건이다. 한 건 이상 있는 결정문이 19개이고, 오기가 결정을 떠받친 결정문은 5개다(그 안의 오기 13건): n13, n18, n41, n39, n40. 5개 모두 오기가 결정과 같은 방향을 가리켰다.
- **거래량.** 오기 15건이 6밤에서 나왔다. `pre-signal volume vs ADV20 shares: D−1 … | D−2 … | D−3 …`은 최신 순인데 순서 표시가 없었다. 오류가 시작된 5건은 모두 이 목록을 왼쪽부터 시간 순서로 읽었다(086790.KS 09-03의 1.83 > 1.54 > 1.28을 "늘었다"). CIO의 추세 오기 9건 중 8건은 앞 역할, 주로 Setup 보고서를 옮긴 것이다. n18·n41(같은 상태)의 CIO는 숫자를 직접 시간 순서로 적고도 "늘었다"고 썼고, 이를 ENTER(reduced)의 근거로 삼았다. 실제로 거래량이 늘어난 5밤에서는 CIO가 한 번도 그 증가를 말하지 않았다. n13은 "돌파 직전 거래량 확대가 없다"며 NO_TRADE했다.
- **스캐너·점수.** CIO 오기 16건 중 13건이 과소였다. gate OPEN, RS STRONG, 250세션 고점 근접을 "모든 후보가 통과하는 스캐너 조건"이라 했다(n39·n40 NO_TRADE의 결정 근거). 점수 줄과 스캐너 줄이 같은 낱말을 쓰고(`range10 at most 4 ATR`, STRONG), 어느 점수 항목이 스캐너가 보장하는 것인지가 brief에 없었다. Setup 지시문은 스캐너가 보장하는 정렬·압축·이격을 "스캐너 너머의 증거"라고 불렀다.
- CIO가 앞 역할의 거래량·스캐너 오기를 명시적으로 바로잡은 적은 없다.

**변경.**
1. 거래량 줄은 D−5부터 D−1까지 오래된 순으로 찍고 순서를 밝힌다. 그 아래 `pre-signal volume trend (code): …` 줄이 D−3→D−1 rising/falling/mixed와 ADV20을 넘은 세션 수를 보이는 정밀도로 적는다(§3.13).
2. 셋업 점수 항목을 세 줄로 나눈다: 모든 후보가 받는 항목(증거가 아님), 이 종목 고유의 항목(증거), 그 밤의 시장 레짐 항목(그 밤 같은 지수의 모든 후보에 같음, 스캐너 조건은 아님; 줄에 지수 이름을 적는다). 스캐너 줄은 "통과는 증거가 아니지만 한도 안쪽 여유는 증거일 수 있다"고 말하고, 그 뒤 `how far inside the scanner limits (evidence): …` 줄이 여유를 `RULES` 한도와 함께 적는다. 값 줄의 이름은 `values the scanner and the score read:`다(§3.13).
3. Setup 지시문은 스캐너 너머를 "이 종목 고유의 점수 항목과 한도 안쪽 여유(종류별 한도 줄), 트리거 거리, 거래량 줄"로 채점한다. 목록에서 "추세 정렬"을 뺐다(BREAKOUT 스캐너는 SMA50 > SMA200과 상승하는 SMA50을 보장한다; SMA20 정렬은 보장되지 않는다). Advocate는 거래량 줄과 코드 추세를 읽는다. CIO는 보장 항목을 근거로 쓰지 않고, 레짐 항목이 이 종목이 아니라 오늘 밤 그 지수에 관한 것임을 알며, 거래량 추세를 코드 줄의 표현대로 적고, 역할의 숫자·세션 순서·추세 낱말이 brief와 다르면 brief가 맞다고 적되 숫자가 받치는 수준 서술은 다름으로 보지 않는다(§4.4.x 블록; 마지막 범위는 검토 뒤 `acb86a2`).
4. CIO 결정문을 코드로 검사하지 않는다. 결정문은 자유 서술이라 오탐이 많고, 오기의 출처(Setup 보고서)에 닿지 않는다.

**측정 (사전 등록, controller; `tests/swing_contract/README.md` "P4B-5 operator measurement").** P4B-1 round1·round2 백테스트 상태 28개(n20 포함)로 ENTRY 워크플로 전체를 다시 돌렸다. quant 노드만 저장된 `swing_quant`와 그 쪽 코드가 다시 렌더한 brief를 돌려주게 바꿨다. 모델은 운영 블록 그대로다(Sonnet 5.5 quick, Opus 5.5 CIO). before는 메인 체크아웃 `ca23588`(swing-0.5.5)이다. 판정은 출처를 가린 Setup 보고서와 CIO 결정문을 판정자·반박 검증자가 코드 계산 사실표로 대조했다. 기준은 다음과 같다: C1 CIO 거래량 추세 오기 ≤ 1, C2 CIO 스캐너·점수 오기 ≤ 2, C3 결정을 떠받친 오기 0, C4 Setup 거래량 추세 오기 ≤ 1, C5 miss·예외 0. 실패하면 문구를 한 번만 고친다.

| | before | 1차 after (`e71e33b`) | 2차 after (`f80eff0`) | 검토 뒤 확인 (`acb86a2`, 채택) |
|---|---|---|---|---|
| C1 CIO 거래량 추세 오기 | 11 | 1 | 0 | 2 |
| C2 CIO 스캐너·점수 오기 | 10 | 2 | 2 | 0 |
| C3 CIO 결정을 떠받친 오기 | 18 | 2 | 1 | 2 |
| C4 Setup 거래량 추세 오기 | 7 | 1 | 0 | 0 |
| C5 miss·예외 | 0 | 0 | 0 | 0 |

- 1차(2026-10-26 17:27–17:42 KST)는 처음 판정 규칙으로 C2 3건·C3 3건이 실패했다. 다듬은 규칙으로는 C2 2건(통과), C3 2건(실패)이다. n16에서 CIO가 "gate OPEN은 이 종목 고유의 증거가 아니다"라고 했는데, 게이트는 그 밤의 모든 후보에 같은 시장 사실이라 CIO가 맞았다. brief가 그 항목을 "evidence for this one"으로 붙인 것이 틀렸다. 판정 규칙의 게이트 부분을 이에 맞게 다듬어 세 쪽에 같이 적용했다(위 1차 수치는 다듬은 규칙의 값이다). n14는 range10 여유를 스캐너 조건으로 지웠다.
- 한 번의 조정(`f80eff0`): 시장 레짐 항목을 따로 적고, 한도 안쪽 여유 줄을 더하고, CIO 지시문을 보완하고, Setup 지시문 2번 항목을 "이 종목 고유의 점수 항목, 스캐너 한도 안쪽 여유"로 고쳤다(상대강도는 여유 목록에서 뺐다).
- 2차(18:12–18:27 KST)는 C3만 실패했다(1건). n46에서 CIO가 새 문장 "역할의 서술이 brief와 다르면 brief가 맞다"를 지나치게 적용했다. Advocate의 맞는 수준 서술 "D−2·D−1이 조용히 눌렸다"(0.77×, 0.77×)를 코드 추세 "mixed"로 부정했다. 사전 등록 규칙대로 결과를 그대로 기록했고, 사용자가 측정된 그대로 채택하기로 했다(2026-10-26).
- 결정 변화는 before↔2차 after 5개다. 비교 기준인 before↔P4B-1 기록은 3개다(CIO 결정이 기록된 27개 상태 중; n20 기록은 Critic miss; 기록은 swing-0.5.2라 그 뒤의 프롬프트 변경도 섞여 순수한 잡음은 아니다). 상태별 원인(사전 등록 C6): n43(실제 증가) NO_TRADE → ENTER(reduced), 증가를 바로 읽었다. n44·n46(섞임) ENTER(reduced) → NO_TRADE, 섞인 추세와 같은 레벨 재시도를 들었다. 이 셋은 두 after에서 같은 방향이다. n36(실제 증가) ENTER → NO_TRADE, 코드의 rising을 인용하고도 ADV20 초과 1/5와 같은 레벨 실패로 "공급 흡수 증거가 없다"고 했다(수준 기준 해석). n45 NO_TRADE → ENTER(reduced), 거래량 추세는 코드 표현(mixed)대로 약점으로 적었고 결정은 종목 고유 항목, 한도 여유, 상승/하락일 거래량 비율 1.62에 기댔다. 티어만 바뀐 상태는 n18·n20(reduced → standard)이다. Setup 등급은 세 쪽 모두 B 27·C 1이지만 C인 상태가 다르다(before n39, 2차 after n23).
- CIO 결정문의 결정을 떠받친 모호 주장(사실표와 수준으로는 맞지만 추세와 엇갈리는 "거래량 확인이 없다")이 n13·n16에 남았다.
- 입력 토큰 중앙값은 52,836 → 54,608이다.
- **검토 뒤 확인 측정.** 브랜치 검토가 Important 1건을 확인했다. mixed 설명 "neither rising nor falling"이 D−3 0.96 → 0.77 → 0.77 같은 모양에서 거짓이었고, CIO의 "brief가 맞다" 문장과 겹쳐 n46을 만들었다. `acb86a2`가 mixed를 참인 정의 "not each session above, nor each below, the one before"로 바꾸고, CIO 문장을 "역할의 숫자·세션 순서·추세 낱말이 다를 때"로 좁혔다(숫자가 받치는 수준 서술은 다름이 아니다). 레짐 줄에 지수 이름을 넣고 Setup의 한도 예시를 종류별로 고쳤다. 실행 전에 확인 기준을 정했다(C1 ≤ 1, C2 ≤ 2, C3 ≤ 1, C4 ≤ 1, C5 0; 나빠지면 되돌림; 사전 등록 문서 머리의 19:40은 잘못 적은 시각이고 실제로는 19:36 실행 시작 전에 썼다). 확인 재실행(19:36–19:51 KST, 입력 토큰 중앙값 55,321) 결과는 C1 2, C2 0, C3 2, C4 0, C5 0이었다. 남은 2건(n16, n39)은 같은 후보 상태 055550.KS 09-21(D−3 0.72 → 0.76 → 1.49, ADV20 초과 1/5)의 "거래량이 붙지 않았다/개선되지 않았다"다. 이 상태는 before(모호), 1차(n39 틀림), 2차(n16 결정 근거 모호 4건), 확인(틀림 2건) 모두에서 같은 서술을 보였고 mixed 수정과 무관하다(rising 상태다). n46의 과잉 교정은 틀림에서 모호로 낮아졌다. 규칙은 되돌림이었으나 결과와 원인을 사용자에게 가져갔고, 사용자가 검토 수정을 유지하기로 했다(2026-10-26). 채택 코드는 `acb86a2`다. 채택 코드의 C6(before 대비): 결정 변화 4개(n36 ENTER → NO_TRADE, n43 NO_TRADE → ENTER, n44·n46 ENTER(reduced) → NO_TRADE; n43·n44·n46은 세 after 실행 모두 같은 방향), 티어만 바뀐 n41(standard → reduced, regime), Setup 등급 B 28.

**남은 것.**
1. n46 유형의 과잉 교정(역할의 맞는 서술을 brief와 다르다며 부정)을 P2 shadow 밤에서 지켜본다.
2. "거래량 확인이 없다" 같은 수준·추세 혼동 표현이 결정 근거에 남는지 본다.
3. 바뀐 결정(n43 ENTER, n44·n46 NO_TRADE)이 더 나은지는 결과 가격으로만 알 수 있다. 이 측정은 사실 서술의 정확성을 쟀고, 결정의 질은 재지 않았다.
4. 2차 after의 스캐너 오기 2건(n14, n23)은 모두 CIO가 SMA20 정렬까지 스캐너 조건이라 한 것이다. BREAKOUT 스캐너는 종가 > SMA50 > SMA200과 상승하는 SMA50을 보장하고, SMA20의 위치는 보장하지 않는다.
5. 증가 추세이지만 ADV20 초과가 D−1 하나뿐인 상태(055550 09-21)에서 CIO가 "거래량이 붙지 않았다"고 쓰는 일이 모든 실행에서 반복됐다. 수준과 추세를 섞는 서술이다. P2 shadow 밤에서 지켜본다.
