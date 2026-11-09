# Swing 구조화 응답 miss: 진단과 예방 (P4B-3)

- 날짜: 2026-10-22
- 상태: 승인 (2026-10-22 12:23, 사용자)
- 대상: 로컬 `main` = `30d8448` (`swing-0.5.3`), 작업 브랜치 `swing-pipeline`
- 근거 조사: 저장소 밖의 읽기 전용 조사(`critic-recon/recon.json`, 네트워크 없음)
- 상위 사양: `docs/superpowers/specs/2026-10-06-swing-pipeline-design.md` (이 문서가 정하는 것은 그 사양의 새 절 §12.9로 들어간다)

## 1. 왜 하는가

P4B-1 실모델 실행에서 일이 하나 있었다(`~/.tradingagents/swing-p4b1-2026-10-19/round1`, 086790.KS 2026-09-11).
- Swing Risk Critic이 `SCHEMA_INVALID` miss를 냈고, 그 밤은 `REVIEW [CRITIC_MISS]`로 끝났다. 주문은 없었다.
- 남은 기록은 `{"role": "swing_risk_critic", "requests": 1, "miss_code": "SCHEMA_INVALID"}` 한 줄뿐이다.
- 모델의 원 응답, 검증 오류, 도구 호출 수가 어디에도 없어서 원인을 확정할 수 없다.

코드로는 범위를 둘로 좁힐 수 있다.
- (A) 첫 응답의 스키마 호출 인자가 `SwingCriticPick.model_validate`에서 실패했다. `verdict`가 세 값 밖이었거나, `critique`가 문자열이 아니었다.
- (C) 한 응답에 스키마 호출이 두 번 이상 있었다.

측정(실모델 증거 전체): LLM 경로 66밤, 노드 요청 448회 가운데 miss는 1건(Critic 1/59)이다. 판단 노드의 첫 응답 실패는 315회 중 2회다. 나머지 1회는 CIO가 산문으로 답한 경우로, 기존 재질문 1회로 살아났다. 밤 단위로는 1.5%이고 95% 구간은 0.3–8.1%다. 운영 게이트(LLM 경로 실행의 gating miss < 3%)를 통과하는지는 아직 판정할 수 없다.

사용자 의도(2026-10-22):
1. 실패한 밤을 나중에 보면 **왜 실패했는지 알 수 있어야** 한다.
2. 더 중요하게, **그런 밤이 생기지 않아야** 한다. 안정적인 거래가 이어지는 것이 목적이다.
3. **Critic이 검토하지 못한 밤은 거래하지 않는다.** 미검토 브래킷이 주문까지 가는 길은 열지 않는다.

## 2. 목표, 비목표, 반목표

목표
- G1. 구조화 miss마다 원인 요약이 trace 0에서도 영구 기록에 남는다. 이 요약은 모델 산문 없이 코드가 만든다.
- G2. miss를 드물게 한다. 방법은 셋이다: 응답당 스키마 호출 1회 제한, 검증 실패 뒤 코드가 쓴 교정문으로 한 번 더 묻는 구조화 재질문, enum 철자 허용.
- G3. Critic만이 아니라 공통 헬퍼(`invoke_structured_or_none`)를 쓰는 모든 구조화 노드에 똑같이 적용한다. 대상은 Setup, Catalyst, Trader, Risk Critic, CIO다.
- G4. 고친 효과를 운영과 같은 한국어 프롬프트의 실모델 호출로 확인한다.

비목표
- 봉쇄 규칙은 바꾸지 않는다. gating 노드(Setup, Trader, Critic, CIO)의 miss는 지금처럼 `REVIEW(<ROLE>_MISS)`이고 주문이 없다. Catalyst, Sentiment, 토론자의 miss는 지금처럼 경고와 reduced 티어다.
- 뜻을 해석해 옮기지 않는다(한국어 단어나 `n/a`를 판정값으로 바꾸는 일 등).
- `SwingRules`, `rules_hash` `0dca08ac3a8a`, 요청 상한(ENTRY 16, MANAGE 6), stdout 세 줄, 코드 목록(REASON_CODES 94, WARNING_CODES 29, SOURCE_KEYS 8), `SWING_STATE_KEYS` 41, 골든 픽스처는 바꾸지 않는다.
- 재사용하는 sentiment 노드(장기 노드와 그 free-text 폴백, `OneAnswerModel`)는 대상이 아니다.

반목표 (기술적으로 돌아가도 실패로 본다)
- Critic이 보지 않은 브래킷이 주문 경로에 닿는 것.
- 모델 산문이 리포트, state, store, stdout에 들어가는 것(판정 R-34). `--trace 2`의 stderr 원문 출력은 예외인데, 이것은 지금도 그렇다.
- 통과할 때까지 묻는 것. 재질문은 노드당 최대 1회이고, 노드당 요청은 사양 §4.2대로 최대 2회다.
- 서로 다른 두 답 가운데 하나를 코드가 고르는 것(최종 리뷰 F1).

## 3. 사용자가 정한 것

- Critic이 검토하지 못한 밤은 거래하지 않는다(위 3번).
- 원인 기록은 코드가 만든 요약만 남긴다: 필드와 오류 종류, 스키마 호출 수, stop_reason, 토큰 수.
- 예방 세 가지와 적용 범위(판단 노드 전체)를 승인했다.
- 실모델 검증: 운영과 같은 한국어 프롬프트로 Critic을 수십 회 호출해 전후를 비교한다.
- P4B-1 기록 가운데 "같은 상태로 4번 다시 물으면 재현되지 않는다"를 바로잡는다. 그 재질의는 `run_config` 밖에서 돌아 한국어 지시가 빠져 있었다. `scratchpad/p4b1run/diag_critic.py`, `score/diag-critic.txt`의 critique 4개가 모두 영어다.

## 4. 설계

### 4.1 응답당 스키마 호출 1회

지금 경로:
- `invoke_structured_or_none`이 `llm.with_structured_output(schema, include_raw=True)`를 부른다.
- 그러면 Vertex Claude 모델의 `with_structured_output`이 `llm_clients/claude_structured.py:auto_tool_structured_output`을 부르고, 그 함수가 `llm.bind_tools([schema], tool_choice="auto")`로 묶는다(`claude_structured.py:71`).
- 이때 API 기본값으로 한 응답에 여러 tool_use가 허용된다.

바꾸는 것:
- swing이 공통 헬퍼 `auto_tool_structured_output`을 직접 부르고, 모델 대신 **swing 쪽 얇은 어댑터**를 넘긴다.
- 어댑터의 `bind_tools(tools, tool_choice=...)`는 `"auto"`를 `{"type": "auto", "disable_parallel_tool_use": True}`로 바꿔 원래 모델의 `bind_tools`에 넘긴다.
- 설치된 `langchain-google-vertexai` 3.2.3의 `ChatAnthropicVertex.bind_tools`는 dict `tool_choice`를 그대로 요청에 싣는다.
- 그 밖의 요청 모양(도구 정의, 답하라는 지시, 산문 재질문, 파싱)은 공통 헬퍼 그대로다.
- 기존 파일 `claude_structured.py`, `vertex_clients.py`, `base_client.py`는 바꾸지 않는다(1621a91 기준선 규칙).

남기는 것:
- "한 응답에 스키마 호출 두 번 이상이면 `SCHEMA_INVALID`, 첫 호출도 쓰지 않는다"(F1, `llm.py:227-228`)는 방어선으로 그대로 둔다.
- 이 경우에는 다시 묻지 않는다(4.2).

라이브 확인:
- Sonnet 5.5와 Opus 5.5가 이 `tool_choice`를 받는지 각각 작은 호출 1회로 확인한다(§6.2).
- 어느 쪽이든 400 등으로 거부하면, 거부한 모델에는 어댑터의 이 변경을 싣지 않는다. 나머지 설계는 그대로 진행하고 그 사실을 사양에 적는다.

CLAUDE.md의 "구조화 호출은 `llm.with_structured_output(schema, include_raw=True)`로만" 문장은 "공통 헬퍼 `auto_tool_structured_output`을 swing 단일 호출 어댑터 위에서만"으로 바뀐다. 강제 `tool_choice`를 쓰지 않는다는 원칙은 그대로다.

### 4.2 검증 실패 뒤 한 번 더 묻기 (구조화 재질문)

다시 묻는 경우는 아래 조건을 모두 채울 때뿐이다.
- 공통 헬퍼가 요청 1회로 끝났다. 즉 산문 재질문이 없었다.
- 그 응답에 스키마 호출이 **정확히 1개** 있었다.
- 그 인자가 pydantic `ValidationError`로 실패했다.
- 요청 상한이 남았다.

CIO의 결정문 검사(`portfolio_manager.memo_coverage_gaps`)가 응답을 거부한 경우도 같은 조건(요청 1회, 호출 1개)이면 다시 묻는다. 이것은 제 판단이다. 결정문 검사도 코드가 찾아낸 형식상 빠짐이기 때문이다.
- 이 재질문은 검사 훅(`check`)이 있는 곳에서 해야 한다. `run_structured_node` 수준이다.
- **두 번째 결정문의 결정이 첫 결정문과 달라도 받는다**(ENTER↔NO_TRADE, 사용자 결정 2026-10-22). 조건은 두 번째 결정문이 모든 검사를 통과하는 것이다.
  - 이유: 결정문 검사는 CIO가 빠뜨린 반론까지 따져 보게 하려고 있다. 따져 본 뒤의 결정이 원래 의도한 판단이다.
  - 첫 결정문은 무효였으므로, 코드가 두 판단 가운데 하나를 고르는 것도 아니다(F1에 걸리지 않음).
  - 교정문은 빠진 반론의 출처 코드만 알린다. "결정을 유지하라"거나 "바꾸라"고 말하지 않는다.
  - 결정이 바뀐 경우 `reask` 기록에 첫 결정을 남긴다(`first_decision`). 그 밤의 판단 경위를 나중에 볼 수 있게 하기 위해서다.

다시 묻지 않는 경우:
- `CUT_SHORT`(max_tokens, refusal), `LLM_ERROR`, `LLM_BUDGET_EXCEEDED`.
- 공통 헬퍼가 이미 산문 재질문을 해서 요청을 2회 쓴 경우. 그 두 번째 응답이 검증에 실패해도 다시 묻지 않는다.
- 스키마 호출이 2개 이상인 경우(F1).

재질문의 모양:
- 원래 메시지에 사람 메시지 하나를 덧붙인다. 모델의 이전 답은 되돌려 보내지 않는다. thinking 블록이 이미 정규화로 사라져 tool_use 재생도 할 수 없다.
- 덧붙이는 문장은 코드가 쓴다. 담는 것은 필드 경로와 요구사항뿐이다: Literal이면 허용값 목록, 누락이면 "필수", 타입 오류면 기대 타입, 결정문 검사면 빠진 반론의 출처 코드.
- **모델이 쓴 값(`input`)이나 오류 메시지 원문은 넣지 않는다.** 문장은 기존 `ANSWER_THROUGH_TOOL`처럼 영어로 쓴다.
- 재질문 요청은 같은 단일 호출 바인딩으로 **딱 한 번** 보낸다. 공통 헬퍼의 산문 재질문을 다시 타면 노드당 요청이 3회가 되므로, 재질문 응답이 산문이어도 더 묻지 않는다(miss).
- 그래서 어느 경로로 가도 노드당 요청은 최대 2회다(사양 §4.2:1462).

재질문의 결과:
- 두 번째 답도 같은 검증(스키마, 호출 수 규칙, CIO 결정문 검사)을 통과해야 채택한다.
- 실패하면 miss 코드는 오늘과 같다. 검증 실패는 `SCHEMA_INVALID`, 산문은 `NO_TOOL_CALL`, 잘림은 `CUT_SHORT`다.
- gating 노드면 그 밤은 오늘처럼 REVIEW로 끝나고 주문이 없다.
- 상한이 재질문 직전에 찼으면 원래 miss(`SCHEMA_INVALID`)를 그대로 둔다. 진단에 "budget 때문에 다시 묻지 않음"을 적는다.
- 사양 §0 92행 "판단 노드는 free-text로 다시 호출하지 않는다"는 지켜진다. 이것은 구조화 재질문이기 때문이다.

### 4.3 enum 철자 허용

`agents/picks.py`의 `_strip_enums`(지금은 공백 제거만 한다)를 토큰 정규화로 바꾼다.
- 앞뒤 공백을 지운다.
- 공백과 하이픈을 밑줄로 바꾼다.
- 그 vocabulary의 대소문자로 접는다. 소문자 vocabulary(`acceptable`, `reduce_risk`, `reject`, `no_setup` 등)는 소문자로, 대문자 vocabulary(`PROPOSE`, `NO_TRADE`, `ENTER`, 등급 `A/B/C`, 브래킷 id `B1`…)는 대문자로 접는다.
- 접은 결과가 허용값과 **정확히 같을 때만** 받는다. 번역, 유사어, 부분 일치는 없다.
- 모든 pick 스키마의 enum 필드에 같은 규칙을 쓴다. CIO 결정문은 이미 `enum_token`을 쓰므로 그 함수를 공유해도 된다. 기존의 관대한 필드(`concern_codes` 등)는 지금 동작을 그대로 둔다.

### 4.4 원인 기록 (코드가 만든 요약)

구조화 노드의 `swing_llm_log` 항목은 지금 정확히 `{role, requests, miss_code}`다(`llm.py:267-269`). 여기에 선택 키 `detail`을 더한다. miss가 있거나 재질문이 있었던 항목에만 넣는다. 정상 항목의 모양은 오늘과 같으므로 골든과 기존 정상 기록은 그대로다.

`detail`에 담는 것(이름은 구현이 정해도 된다):
- `errors`: `ValidationError.errors()`의 `loc:type` 문자열 목록. 예: `verdict:literal_error`, `critique:missing`. loc는 점으로 잇고, 최대 8개까지 담는다. `input`, `msg`, `ctx`는 담지 않는다.
- `schema_calls`: 결정한 응답의 스키마 호출 수.
- `stop_reason`, `output_tokens`: 결정한 응답의 `response_metadata`와 `usage_metadata`에서 가져온다.
- `memo_gaps`: CIO 결정문 검사가 찾은 빠진 반론의 출처 코드.
- `reask`: 재질문 여부와 결과. 재질문으로 살아난 경우에는 `miss_code`가 None이고, 첫 실패의 요약(`errors` 등)을 `reask` 안에 남긴다. 그래야 "첫 응답 실패율"을 나중에 잴 수 있다.
  - **공통 헬퍼의 산문 재질문도 재질문으로 센다.** 첫 응답에 스키마 호출이 없어 헬퍼가 다시 물은 경우가 여기에 든다. 이 경우 `detail`과 `llm.reasks`에 남긴다.
  - 그때 남길 수 있는 것은 `{"kind": "no_call"}`과 마지막 응답의 `stop_reason`, 토큰 수뿐이다. 헬퍼가 마지막 응답만 돌려주기 때문이다.
  - swing의 검증 재질문은 `{"kind": "validation", "errors": [...]}`로 남긴다. CIO 결정문 검사의 재질문은 `{"kind": "memo", "memo_gaps": [...]}`로 남긴다.
  - 이 때문에 `["fail", GOOD]`를 쓰는 기존 테스트(`test_llm_helper.py`, `test_entry_graph.py`)의 기대 기록 모양이 바뀐다. 제 판단이다.

기록하는 곳:
- `swing_llm_log` 항목(state 로그). 새 state 키는 만들지 않는다.
- store 레코드의 `llm.misses` 항목(`{role, miss_code, detail}`). 재질문으로 살아난 노드는 `llm.reasks`(`{role, detail}`)에 둔다.
- `SWING_STATS.llm`에도 같은 것을 둔다.
- `INTEGRATION.md`의 `misses` 형태 설명을 고친다. 이 값은 진단용이라 `schema_version`을 바꾸지 않고 바꿀 수 있다(INTEGRATION.md 857-870행의 기존 서술).
- stderr: miss가 나면 **trace 0에서도** `[swing error] <role>: <miss_code> <요약>` 한 줄을 쓴다. 예: `[swing error] swing_risk_critic: SCHEMA_INVALID verdict:literal_error calls=1 stop=tool_use`. 요약은 코드가 만든 토큰뿐이다.
  - 재질문으로 살아난 노드는 노드 줄에 `reask=<첫 miss 코드>`를 덧붙인다.
  - 기존 `[swing error]` 접두사를 쓰고, 새 접두사는 만들지 않는다.
  - `tests/swing/test_llm_helper.py:374`의 "검증 miss는 줄을 남기지 않는다" 고정은 이 설계로 바뀐다.
- `--trace 2`: 지금은 텍스트만 찍어 도구 응답이 비어 보인다(`llm.py:306-320`). 앞으로는 `[swing raw]` 아래에 스키마 호출 인자(JSON)도 찍는다. 운영자용 stderr 원문 단계라서 반목표에 걸리지 않는다. 이것은 제 판단이다.

수집 지점:
- 정보는 `invoke_structured_or_none` 안에서 `out["raw"]`(AIMessage; 정규화 뒤에도 `tool_calls`, `response_metadata`, `usage_metadata`가 남는다)와 `out["parsing_error"]`로 모은다.
- 콜백(`SwingCallCounter.on_llm_end`)은 바꾸지 않아도 된다.

### 4.5 바로잡는 기록

- 사양 §12.7 3473행 "(2) Critic의 `SCHEMA_INVALID` 1건은 같은 상태로 4번 다시 물으면 재현되지 않는다…"에 정정 문장을 단다.
- `tests/swing_contract/README.md`의 같은 서술(P4B-1 측정, 365행 부근)에도 단다.
- 정정 내용: 그 재질의는 `run_config` 밖에서 돌아 한국어 지시가 빠졌고, 운영 조건이 아니었다.

## 5. 제약

- 1621a91 기준선에 있던 파일은 바꾸지 않는다. 예외는 `CLAUDE.md`, `docs/INTEGRATION.md`, `CHANGELOG.md`다. 그래서 `llm_clients/*`와 `agents/structured.py`는 그대로다.
- swing 격리 규칙을 지킨다(swing 모듈은 swing 쪽에서만 import한다, `set_config` 금지). 소스는 Python 3.10 호환이다.
- 바꾸지 않는 것: `SwingRules`, `rules_hash` `0dca08ac3a8a`(104 필드), 코드 목록 크기, `SWING_STATE_KEYS` 41, stdout 계약, 골든 픽스처(바이트 동일).
- `CODE_VERSION`은 `swing-0.5.4`로 올린다. 골든은 `code_version`을 `swing-0.1.0`으로 고정한 수작업 픽스처라 영향이 없다.
- 커밋 트레일러: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. push 금지.
- 테스트 lane: 3.13, 3.10, `TZ=Asia/Seoul` 3.11, ruff.
  - KOSDAQ 백테스트(2026-10-22 20:05부터 다음 날 아침까지)가 `~/.tradingagents` 아래에 쓰는 동안에는 alpha-pulse 하네스 테스트 `test_a_run_writes_only_under_its_tmp_directory`가 실패한다.
  - 그 시간에 lane을 돌려야 하면 이 테스트를 빼고 돌리고, 백테스트가 끝난 뒤 그 테스트만 다시 돌린다.
- 실모델 검증 스크립트는 swing을 import하므로 저장소 밖(scratchpad)에 둔다.

## 6. 검증

### 6.1 오프라인 테스트 (가짜 모델 스크립트)

- 정상 응답: 요청 1회, `detail` 없음, 기록 모양은 오늘과 같다.
- 검증 실패 → 재질문 → 정상: 요청 2회, `miss_code` None, `reask`에 첫 실패 요약이 있다. store `llm.reasks`와 stderr 노드 줄의 `reask=`도 확인한다.
- 검증 실패 → 재질문 → 다시 실패: `SCHEMA_INVALID`와 `detail`. gating 노드면 REVIEW이고 주문이 없다.
- 스키마 호출 2개: 재질문 없이 `SCHEMA_INVALID`, `detail.schema_calls` 2.
- 산문 → 공통 헬퍼 재질문 → 검증 실패: swing은 재질문하지 않고 요청은 2회다.
- 재질문 응답이 산문: 더 묻지 않고 `NO_TOOL_CALL`, 요청 2회.
- `CUT_SHORT`, `LLM_ERROR`: 재질문하지 않는다.
- 재질문 직전 상한 소진: 원래 `SCHEMA_INVALID`를 두고 `detail`에 budget을 적는다.
- CIO 결정문 검사 거부 → 재질문 → 통과/실패. 교정문에 빠진 출처 코드만 들어가는지 본다. 두 번째 결정이 ENTER↔NO_TRADE로 바뀐 경우에도 채택되고 `first_decision`이 남는지 본다.
- **모든 경로에서 노드당 요청 ≤ 2**를 속성 테스트로 확인한다.
- **누출 금지**:
  - 잘못된 값에 표식 문자열을 넣는다. 그 문자열은 `detail`, 교정문, store, state, 리포트, trace 0과 1의 stderr 어디에도 나오지 않아야 한다.
  - trace 2의 `[swing raw]`에만 나와야 한다.
- 어댑터: `bind_tools`가 `{"type": "auto", "disable_parallel_tool_use": True}`를 넘기고, 나머지 요청 모양(도구, 지시문)은 공통 헬퍼와 같다.
- enum 정규화: `Reduce_Risk`, ` reduce risk `, `reduce-risk`, `no-trade`→`NO_TRADE`, `b1`→`B1`은 받고, `감축`, `n/a`, `reduce`는 거부한다.
- 기존 테스트 가운데 이 설계로 뜻이 바뀌는 고정은 고친다(`test_llm_helper.py:374`, R-38 기록 모양 테스트). 나머지는 그대로 통과해야 한다.

### 6.2 실모델 확인 (운영자)

1. **Smoke**: `claude-sonnet-5-5`와 `claude-opus-5-5`에 각각 단일 호출 바인딩으로 작은 구조화 호출을 1회씩 한다. 받아들여지는지, 응답에 호출이 1개인지 본다. 기존 `scripts/smoke_swing_vertex.py`를 고치거나, 저장소 밖 스크립트로 한다.
2. **Critic 반복 호출**:
   - 대상은 P4B-1 round1/round2의 저장된 state다. 086790.KS 2026-09-11을 반드시 넣고, Trader NO_TRADE 밤을 섞는다.
   - 프롬프트는 운영과 같이 만든다(`with run_config(cfg):` 안에서, 한국어 지시 포함).
   - Critic을 고치기 전 경로(30d8448 헬퍼)와 고친 뒤 경로로 각각 약 20–25회, 합계 약 40–50회 호출한다.
   - 기록: 첫 응답 실패 수와 그 `detail`, 재질문 회복 수, 최종 miss 수, `verdict` 분포.
   - 기대: 고친 뒤 최종 miss 0. `verdict` 분포가 크게 달라지지 않을 것.
   - 이 표본으로 실패율을 정밀하게 잴 수는 없다. 목적은 "새 경로가 운영 조건에서 동작하고 원인을 남긴다"를 확인하는 것이다.
3. 결과는 `tests/swing_contract/README.md`의 운영자 측정 절과 사양 §12.9에 적는다.

순서와 성격(제 판단):
- 1번 smoke는 **구현 초기에** 돌린다. 어댑터에 넣을 옵션을 모델별로 그 결과에 따라 정한다.
- 2번의 "고치기 전"은 30d8448 경로 **전체**다. 옛 헬퍼 경로와 옛 `_strip_enums`를 함께 쓴다. "고친 뒤"는 이 설계 전체다.
- "고친 뒤 최종 miss 0"은 기대치이지 병합 조건이 아니다. 고친 경로에서 miss가 나오면 그 `detail`을 기록한다. 병합을 묻기 전에 사용자에게 그 원인을 보고한다.

## 7. 구현에 맡기는 것

- 어댑터 클래스의 모양. 속성 위임 방식과, 가짜 모델(`tests/swing/_fake_llm.py`)이 dict `tool_choice`를 받게 하는 방법.
- 재질문 요청을 같은 바인딩으로 보내는 방법. 공통 헬퍼의 파싱 규칙(`_call_to`, `_cut_short`, `model_validate`)과 같은 판정을 쓰되, 헬퍼의 산문 재질문은 타지 않게 한다.
- `detail` 키 이름, 교정문 문구, `errors` 최대 개수(8 권장).
- 사양 §12.9의 문장, `CLAUDE.md` 상태 단락, `INTEGRATION.md`, `CHANGELOG.md` 갱신.

## 8. 제 판단으로 정한 것 (사용자가 읽으며 확인할 것)

1. CIO 결정문 검사 거부도 같은 조건에서 한 번 다시 묻는다. 결정이 바뀌어도 받는 것은 사용자 결정이다(2026-10-22, 4.2).
2. `--trace 2`는 스키마 호출 인자 원문도 stderr에 찍는다.
3. 재질문 직전에 상한이 차면 원래 miss를 그대로 둔다(새 코드 없음).
4. Vertex가 `disable_parallel_tool_use`를 거부하는 모델에는 그 옵션을 싣지 않고, 나머지는 진행한다.
5. 버전은 `swing-0.5.4`다. 규칙 변경(`rules_hash`)이 없으므로 0.6.0이 아니다. 0.6.0은 BREAKOUT 규칙 변경을 위해 남겨 둔다.
