# Swing CIO와 역할별 정보 설계 (P4B-1)

- 날짜: 2026-10-16
- 상태: 승인 (2026-10-16)
- 기준: 로컬 `main` = `ea6025c` (`CODE_VERSION` `swing-0.5.1`, `rules_hash` `0dca08ac3a8a`)
- 상위 설계: `docs/superpowers/specs/2026-10-06-swing-pipeline-design.md`(이하 "스윙 사양"). 채택되면 스윙 사양 §12.7로 반영하고, 겹치는 내용은 이 문서가 우선한다.

## 0. 요약

- **PM = CIO.** 스윙 ENTRY의 마지막 판단자인 Swing Portfolio Manager(이하 PM)를 CIO로 정의한다.
  - CIO는 최종 투자 결정권자이고, 그 결정으로 주문이 나간다.
  - 앞 역할들이 모은 정보를 모두 면밀히 검토하고, 자기 결정에 책임이 있음을 알며, 대충 결정하지 않는다.
  - 권한은 지금과 같다. 검토를 마친 bracket 한 건을 승인하거나 거절하고 사이즈 tier를 정한다. bracket을 바꾸거나 숫자를 쓰지 않는다.
- **LLM 역할의 거절은 권고다.** Setup, Trader, Risk Critic의 거절은 더 이상 실행을 끝내지 않는다.
  - 코드 게이트(Pre-Gate, Risk Gate)만 거부권을 가진다.
  - 코드 게이트를 통과한 후보는 모두 CIO에게 간다. CIO는 앞 역할들의 권고를 모두 취합해 종합적으로 판단한다.
- **앞 역할들은 자기 역할에 필요한 만큼만 본다.** 다만 따지라고 한 것은 빠짐없이 본다. 지금 있는 "따지라고 하면서 보여 주지 않는" 지점을 모두 없앤다.
- **모든 프롬프트는 실제로 집행되는 규칙을 사실대로 말한다.** 특히 체결 세션부터 적용되는 무효화 청산을 알린다.

## 1. 왜 지금인가 (증거)

2026-10-16에 스윙 ENTRY를 처음으로 실제 Claude와 실데이터로 돌렸다. 그 전까지 LLM 역할들은 가짜 LLM 테스트로만 검증됐다.

| 실행 | 결과 |
|---|---|
| `swing-0.5.0`, `entry --historical` 3건 (신한지주 09-01·09-07, 하나금융 09-07) | PM이 3/3 `NO_TRADE [PM_DATA_DOUBT]`. "분석가가 인용한 수치가 내 브리프(header·regime·track_record)에 없어 검증할 수 없다" |
| 스크래치 사본, PM 섹션만 확장, 같은 3건 | PM 3/3 ENTER(reduced). 승인한 B2 셋은 모두 다음 날 무효화 청산(계획 R +0.07, −0.46, −0.58) |
| `swing-0.5.1` `backtest --llm` (055550·086790, 2026-08-25 … 09-30, `bt-2fa84d153f40e22a`) | LLM 단계에 14건이 닿았다. Trader가 7건을 거절해 그 7건은 PM에게 가지 못했다. Risk Critic 거절 0, **PM 거절 0/7**. 승인 7건이 모두 reduced였고, 그중 6건은 이미 코드가 reduced를 강제한 상태였다. 체결 2건은 모두 무효화 청산(체결당 −0.52R) |

리뷰(wf_b21abf96-411)와 정찰(wf_8aaf2380-f7a)이 찾은 구조적 원인은 다음과 같다. 프롬프트와 실제 집행이 어긋나는 25곳은 부록 A에 옮겼다.

1. **무효화 청산을 아무 역할도 모른다.**
   - BREAKOUT의 무효화선은 `hh20 − 0.25 ATR`이고, 메뉴의 두 손절(B1 1.0 ATR, B2 1.5 ATR)보다 늘 위에 있다.
   - 14셀 중 12셀에서 신호일 종가가 이미 무효화선 아래였다.
   - 코드는 체결 세션 종가부터 무효화를 집행하고, 실제 체결 3/3이 이 규칙으로 끝났다.
   - 그런데 공통 프레임과 Trader 템플릿은 "진입, 손절, 목표, 시간 손절"만 기계 집행된다고 말한다. bracket 표에는 무효화 열도 없다.
   - 그래서 역할들은 손절 폭으로 B1과 B2를 비교했다. PM은 무효화가 "bracket에 없다"고 두 번 오독했다.
2. **PM이 기본적으로 승인한다.**
   - 넓힌 브리프의 수치 대부분은 스캐너의 통과 조건이다. 셋업 점수(상한 100)도 14/14가 100이었다.
   - PM 결정문 10/10이 "셋업 나열 → 약점 나열 → 확신이 높지 않아 reduced로 진입"이라는 같은 골격이었다.
3. **역할마다 보는 섹션이 고르지 않다.**
   - Skeptic과 Trader는 추세·수급·종목 상태를 보지 못하는데 PM은 본다.
   - Trader는 Skeptic의 결론을 14/14 그대로 따랐다. Trader의 브리프에는 그 근거를 대조할 섹션이 없다.
4. **Risk Critic이 받지 못한 데이터로 우려를 낸다.**
   - `weak_regime`·`flow_against`의 근거가 되는 섹션을 받지 않는다. 그런데 `reduce_risk`(10/13)는 위험 예산을 절반으로 줄인다.
   - `concern_codes`는 PM에게 전달되지 않는다.
5. **지시에 필요한 데이터가 없다.**
   - Setup 등급 A는 신호일 이전 거래량을 요구하는데, 브리프에 그 데이터가 없다(A 0/20).
   - Catalyst는 가격 흐름과 수급을 비교하라는데, 가격 섹션이 없다.
6. **"최종 결정권자"가 실제로는 절반만 결정한다.**
   - Trader의 NO_TRADE와 Critic의 reject는 그 자리에서 실행을 끝낸다. 그래서 PM은 14건 중 7건만 봤다.
   - 같은 셀을 다시 돌리면 Trader의 판정이 뒤집히기도 했다. 판정의 갈림이 증거보다 표본 잡음에 가깝다.

## 2. 목표, 비목표, 반목표

**목표**
- G1. PM을 CIO로 만든다(§4 U1, U6). CIO의 결정문은 감사할 수 있어야 한다. 담을 것은 셋이다.
  - 무엇을 확인했는지
  - 각 반론과 권고를 왜 받아들이거나 기각했는지
  - 이 결정이 틀렸다면 무엇이 틀린 것인지
- G2. 어느 역할도 볼 수 없는 것을 따지라는 지시를 받지 않는다(§4 U3).
- G3. 모든 프롬프트가 실제 집행 규칙을 사실대로 말한다.
- G4. 브리프에서 "스캐너가 보장하는 사실"과 "후보를 가르는 사실"을 구분해 보여 준다. 후보를 가르는 증거 몇 가지는 코드가 새로 계산해 넣는다. 이 증거는 판단 재료일 뿐 게이트가 아니다.
- G5. 변경 전후를 행동 지표로 잴 수 있다(§7).

**비목표** (이번에는 하지 않는다. §8에 후속 과제로 기록한다)
- 매매 규칙이나 게이트를 바꾸지 않는다. `SwingRules`와 `rules_hash`는 그대로다.
- 같은 밤의 후보를 한꺼번에 보는 포트폴리오 단위 CIO는 만들지 않는다.
- Reflector, MANAGE Reviewer는 다루지 않는다.
- 장기 파이프라인의 파일은 하나도 바꾸지 않는다.

**반목표** (기술적으로 돌아가도 실패로 본다)
- CIO가 기본적으로 승인하거나 기본적으로 거절한다.
- LLM 스키마에 숫자 필드가 생기거나, LLM이 쓴 숫자가 주문에 닿는다.
- CIO가 검토되지 않은 bracket을 고를 수 있다.
- alpha-pulse가 읽는 stdout의 형식이 바뀐다. 형식은 필드, 어휘, prefix, rc를 말한다.
- 프롬프트가 집행에 대해 사실과 다른 말을 한다.
- 호출 상한(`RULES.llm_request_cap["entry"]` = 16)이나 실행 시간 상한을 넘는다.

## 3. 제약

- **권한**: PM 스키마에는 `bracket_id`가 없다. 실행 수치는 Trader가 고른 id와 코드가 정한다(스윙 사양 §4.4.8).
- **숫자 규칙**: LLM 스키마에는 숫자 필드가 없다. 권위 있는 숫자는 브리프의 숫자뿐이고, 다른 역할 글의 숫자는 인용으로 취급한다.
- **구조화 호출**:
  - `llm.with_structured_output(schema, include_raw=True)`만 쓴다.
  - 강제 `tool_choice`를 쓰지 않고, 판단 노드에서 자유문으로 재시도하지 않는다.
  - miss는 지금처럼 `REVIEW[<ROLE>_MISS]`다. 판단 재료가 빠진 것이므로 권고 구조에서도 같다.
- **동결**: 다음은 바꾸지 않는다.
  - `rules_hash` `0dca08ac3a8a`, `SwingRules` 필드 104개
  - golden fixture 19개(다시 생성하지 않는다)
  - stdout payload 필드, `REASON_CODES`, `WARNING_CODES`, `STDERR_PREFIXES`, rc 표
  - 새 어휘(스키마 enum 값)는 `contract.py`에만 둔다.
- **격리**: 스윙 사양 §7을 그대로 지킨다. memory log는 읽지도 쓰지도 않는다. 장기 파일은 바꾸지 않는다. 스윙 소스는 Python 3.10과 호환돼야 한다.
- **버전**: `CODE_VERSION`을 `swing-0.5.2`로 올린다. `backtest_id`가 바뀌므로 새 실행은 새 디렉터리에 쓴다.

## 4. 사용자가 정한 것 (2026-10-16)

- **U1. PM은 CIO다.**
  - 최종 투자 결정권자이고, 그 결정으로 투자가 이뤄진다.
  - 취합된 정보를 모두 면밀히 살피고 검토해야 한다.
  - 자기 결정에 책임이 있음을 알아야 하고, 대충 결정하면 안 된다.
- **U2. 권한은 그대로다.** 검토를 마친 한 건을 승인하거나 거절하고, tier를 정한다. bracket이나 숫자는 바꾸지 않는다.
- **U3. 앞 역할들은 역할에 맞는 만큼만 본다.**
  - 따지라고 한 것은 빠짐없이 보되, 그 이상은 보지 않는다. Skeptic 같은 독립적인 시각을 지키기 위해서다.
  - 최종 판단은 앞 역할들이 정리한 정보를 모두 취합해 CIO가 종합적으로 내린다.
- **U4. CIO의 호출 비용이 늘어도 괜찮다.** 책임은 나중에 결정 당시의 근거와 실제 결과를 맞대 보는 일로 이어진다(Reflector 단계).
- **U5. 이번에 정한 처리 방향.**
  - Setup의 거래량 요구는 지시를 지우지 않고, 코드가 계산한 거래량을 준다.
  - Risk Critic의 범위 밖 우려 코드는 지우고, 그 판단은 CIO에게 넘긴다.
  - CIO는 각 역할이 무엇을 보고 판단했는지 안다.
- **U6. LLM 역할의 거절은 모두 권고다.**
  - Setup의 `no_setup`, Trader의 NO_TRADE, Critic의 reject는 실행을 끝내지 않는다.
  - 코드 게이트(Pre-Gate, Risk Gate)만 거부권을 가진다.
  - 코드 게이트를 통과한 후보는 모두 CIO에게 간다. CIO는 모든 거절 권고에 답하며 최종 결정한다.

## 5. 설계

### 5.1 공통 프레임: 집행 사실

**`SWING_FRAME`(스윙 사양 §4.3)이 실제 청산 수단을 전부 말하게 고친다**
- 진입 주문
  - 1세션만 유효하다.
  - BUY_STOP_LIMIT(돌파)는 갭업과 갭다운 때 취소된다. LIMIT(눌림목)는 진입 종류마다 코드가 정한 취소 규칙을 그대로 적는다.
  - 상한가에 고착되면 미체결이다.
- 청산
  - 장중 손절, 목표
  - 2일차부터의 갭 손절·갭 목표
  - 시간 손절
  - `exit_before` 전날 종가 청산
  - **체결 세션 종가부터 적용되는 무효화**: 종가가 무효화선 아래면 다음 시가에 청산한다.
- "실패한 거래는 최소 1R을 잃는다"는 문장을 고친다. 무효화가 1R 전에 끊을 수 있고, 갭은 손절을 건너뛰어 1R을 넘길 수 있다.

**운영에서 누가 무엇을 집행하는지 한 줄로 말한다**
- 손절·목표·시간 손절·`exit_before`는 alpha-pulse가 집행한다.
- 무효화는 야간 MANAGE의 강제 EXIT로 집행된다.

**브리프 표기**
- bracket 표와 선택된 bracket 행에 **무효화 열**을 넣는다.
- setups 블록의 줄은 "after the fill, a close below X exits at the next open"처럼 쓴다.

**`KR_MECHANICS`와 지수 표기**
- 수급 단위 설명을 "ADV20 주식 수 대비 순매수 비율"로 고친다.
- 지수 낙폭은 부호 없이 "250세션 고점보다 25.47% 아래"처럼 쓴다.

### 5.2 결정 흐름: 권고와 거부권 (U6)

```
Quant → Pre-Gate(거부권) → Setup(권고) → Catalyst → Sentiment → Advocate / Skeptic
      → Trader(권고 + bracket 지명) → Risk Gate(거부권) → Risk Critic(권고) → CIO(결정) → Validator
```

- **Setup**: `no_setup`이나 등급 C를 내도 실행이 계속된다. 등급 C가 reduced를 강제하는 코드 규칙은 그대로 둔다.
- **Trader**
  - 권고(PROPOSE 또는 NO_TRADE)와 상관없이 **bracket을 반드시 하나 지명한다**. 거래를 한다면 고를 bracket이다. `SwingTraderPick.bracket_id`가 필수 항목이 된다.
  - Risk Gate는 그 bracket을 검사한다. Risk Gate에서 떨어지면 지금처럼 `NO_TRADE` (`decided_by: RISK_GATE`)이고, CIO는 돌지 않는다.
- **Risk Critic**: verdict가 reject여도 실행이 계속된다. `reduce_risk`가 tier를 강제하는 코드 규칙은 그대로 둔다. 다만 근거가 §5.3의 좁혀진 범위 안에 있어야 한다.
- **CIO**: 코드 게이트를 통과한 모든 후보를 결정한다. LLM 경로의 최종 NO_TRADE는 `decided_by: PM`, `PM_<reason>`이 된다.
  - `TRADER_*`, `CRITIC_REJECT`, `SETUP_NONE`은 어휘로는 남지만 LLM 경로에서는 더 이상 나오지 않는다.
  - 앞 역할들의 권고는 store와 리포트에 기록한다.
- **miss**: Setup·Trader·Critic·CIO의 miss는 지금처럼 `REVIEW[<ROLE>_MISS]`다.
- **호출 수**: 셀당 최대 8회로 지금과 같다. 다만 이제 모든 후보가 최대치까지 간다(상한 16).

### 5.3 역할별 정보 식단 (U3, U5)

원칙: 지시마다 필요한 데이터가 그 역할의 입력에 있어야 한다. 그 판단이 그 역할의 책임이면 데이터를 주고, 다른 역할의 책임이면 지시를 지운다.

| 역할 | 지금 받는 브리프 섹션 | 바꾼 뒤 | 지시 정리 |
|---|---|---|---|
| Setup | header, data_status, regime, trend_rs, setups, brackets | 같음 + 새 증거(§5.5) | 등급 A의 거래량 조건은 새 거래량 줄로 판단한다. 답이 이미 정해진 질문(구조 손절이 메뉴에 남는지, 1세션 도달성)은 "코드가 확인한 사실"로 바꾼다. 실패 신호 질문은 무효화가 이미 집행 규칙이라는 것을 알린 다음 그 밖의 신호를 묻는다 |
| Catalyst | header, data_status, events, kr_flow, kr_status, disclosures | + trend_rs의 수익률 줄 | 개인 수급 비교는 지운다(데이터 없음) |
| Sentiment | 장기 노드 그대로(브리프 없음) | 같음 | 하류 지시는 "상승 후 과열" 판단을 Sentiment에게 기대하지 않는다 |
| Advocate, Skeptic | header, regime, setups, brackets, events, track_record | + trend_rs, kr_flow, kr_status | "전일 거래량"은 새 거래량 줄로 판단한다. "손절이 노이즈를 견딘다"는 무효화 기준으로 고쳐 쓴다. 목표가 HORIZON_CAP이면 "목표 근처 저항" 질문은 뺀다 |
| Trader | header, brackets, events | + regime, trend_rs, setups, kr_flow, track_record | "Skeptic의 가장 강한 반론에 증거로 답했나"를 실제로 대조할 수 있다. 실행 요소 목록에 무효화를 넣는다. NO_TRADE를 권고할 때도 bracket을 지명한다 |
| Risk Critic | header, events, kr_status (+ 선택 bracket 행), Trader rationale, catalyst 원문, 토론 양측 | header, data_status, events, kr_status (+ 선택 bracket 행), Trader rationale, catalyst 원문. **토론 양측은 빼서** 레짐·수급 논쟁에 끌려가지 않게 한다 | 범위를 집행 위험으로 좁힌다: 갭, 이벤트, 가격제한·VI, 데이터 공백. Critic이 고를 수 있는 우려 코드에서 `weak_regime`, `flow_against`, `extended_entry`, `crowding`, `incoherent_setup`, `liquidity`를 뺀다. 유동성은 코드(Risk Gate)가 이미 검사한다. 정합성 점검 지시도 지운다. 그 판단은 CIO가 한다. 계약의 `CONCERN_CODES` 어휘는 과거 기록을 읽기 위해 그대로 두고, Critic의 스키마가 쓰는 목록만 줄인다 |
| PM = CIO | §5.4 | §5.4 | §5.6 |

### 5.4 CIO의 입력 (U1, U3)

CIO는 앞에서 모은 것을 모두 받는다.

- **브리프 전체 섹션.** `manage`는 ENTRY에서 고정 문구이므로 뺀다. `data_status`와 전체 bracket 메뉴(제외된 후보와 그 이유 포함)는 들어간다.
- **분석가 원문.** Setup, Catalyst, Sentiment 분석가의 원문을 준다. 지금은 한 줄 헤더만 받는다. 헤더도 함께 둔다.
- **나머지 역할의 출력.**
  - 토론 양측 전문
  - Trader의 권고·지명 bracket·rationale
  - Risk Critic의 verdict·`concern_codes`·critique
- **결정 사실 블록**(코드가 새로 렌더한다)
  - 각 역할의 권고 요약
  - 이미 코드가 강제한 tier 사유와 그 결과 tier
  - 결과 위험 예산과 최대 포지션 크기
  - 실행 상태(executable / shadow / historical / dev)
  - 어느 노드가 miss했는지
  - **각 역할이 받은 섹션 목록**
- **비교 기준.** 같은 수준 재시도 이력(§5.5)과 quant-only 기준선을 준다.

### 5.5 새로 계산하는 증거 (게이트 아님)

코드가 계산해 브리프에 넣는다. 판단 재료로만 쓰고 어떤 게이트나 규칙에도 쓰지 않으므로 `rules_hash`는 그대로다.

- **신호일 이전 거래량** (trend_rs 섹션)
  - D−1 … D−5 거래량을 각각 ADV20과 비교해 보인다.
  - 베이스 구간의 상승일 거래량 대 하락일 거래량 비율도 보인다.
  - 신호일 거래량은 지금처럼 잠정치로 표시하고 쓰지 않는다.
- **무효화선과의 관계** (setups 섹션): 신호일 종가가 무효화선보다 몇 ATR 위 또는 아래인지 보인다.
- **250세션 고점까지의 거리(ATR)** (trend_rs 섹션)
- **같은 수준 재시도 이력** (track_record 섹션)
  - 대상: 같은 실행 변형(standard 또는 quant_only)이고, 같은 종목·같은 셋업 종류이며, trigger가 ±0.25 ATR 안인 이전 계획. 기간은 지난 20세션이다.
  - 보여 줄 것: 날짜, 최종 결정(ENTER/SHADOW/NO_TRADE와 결정 단계).
  - 결과는 실제로 진입했거나 shadow된 bracket의 정산 결과만 보인다. 미정산은 pending으로 표시하고, 반사실 채점은 섞지 않는다.
  - 출처는 그 실행의 store다. 운영이면 운영 store, 백테스트면 run store다.
  - track_record 섹션을 받는 역할은 Advocate, Skeptic, Trader, CIO다.
- **스캐너가 보장하는 사실 표시** (setups 섹션)
  - 그 셋업 종류의 통과 조건 옆에 "이 셋업 종류의 모든 후보가 통과한 조건"이라고 적는다. BREAKOUT과 PULLBACK은 조건이 다르므로 코드의 실제 조건을 쓴다.
  - 셋업 점수 옆에 점수 구성을 함께 보인다.

### 5.6 CIO의 판단 규칙과 결정문

**템플릿이 말하는 원칙**
- **결정의 무게.** 너의 ENTER는 주문이 된다. 운영 플래그가 off이면 같은 기준으로 채점되는 shadow 기록이 된다. 결정문은 저장되고 결과와 함께 평가된다.
- **스캐너 통과 조건은 근거가 아니다.** 결정은 그 위의 증거로만 정당화한다.
- **ENTER에는 증명할 책임이 있다.**
  - edge가 불분명하면 NO_TRADE다.
  - reduced는 edge에 대한 의심을 대신하는 출구가 아니다. 이름 붙일 수 있는 남은 위험이 있을 때만 쓴다.
- **양쪽 모두 오류인 경우.** 브리프에 있는 데이터를 "없다"며 거절하는 것도, 스캐너를 통과했다는 이유로 승인하는 것도 오류다.
- **발언 순서와 무관한 평가.** 각 역할을 그 근거로 평가한다(장기 PM의 원칙).
- **각 역할의 정보 범위를 존중한다.** 앞 역할이 "브리프에 없다"고 한 것이 그 역할에게는 사실이었는지를 결정 사실 블록의 섹션 목록으로 확인한다.
- **반드시 다룰 것.** 같은 수준 재시도 이력, track_record, quant-only 기준선이다. 표본이 작다는 지적만으로 넘기지 않는다.
- **bracket 평가.** 선택된 bracket은 그 자체로 평가한다. 메뉴의 다른 bracket과 무효화 기준으로 비교한 내용은 결정문에 적는다. 선택된 bracket이 그 비교에서 받아들일 수 없을 만큼 나쁘면 NO_TRADE의 근거가 된다.

**결정문 스키마** (`SwingPMPick`, 숫자 필드 없음)
- `decision`: ENTER | NO_TRADE
- `risk_tier`: standard | reduced
- `reduced_for`
  - reduced일 때는 반드시 남은 위험을 enum 목록으로 고른다. 예: gap_risk, event_proximity, data_gap, regime, flow, setup_quality.
  - standard이면 비어 있어야 한다.
- `no_trade_reason`: NO_TRADE일 때 반드시 쓴다. 지금과 같은 목록이다.
- `decisive_evidence`: 결정을 가른 증거. 스캐너 통과 조건이 아니어야 한다. 산문으로 쓰고 브리프 id를 인용한다.
- `objections`: 다룬 반론과 권고의 목록.
  - 각 항목은 출처, 쟁점, 응답(산문)으로 이뤄진다.
  - 출처: advocate | skeptic | setup | catalyst | sentiment | trader | critic
- `would_be_wrong_if`: 이 결정이 틀렸다면 무엇이 틀린 것인지, 그 신호가 무엇인지.
- `thesis`: 지금과 같은 2–4문장 요약.

**`objections`가 반드시 담아야 하는 것**
- ENTER일 때: Skeptic의 가장 강한 반론, Critic의 `concern_codes` 각각, 그리고 앞 역할의 모든 거절 권고(Setup `no_setup`, Trader NO_TRADE, Critic reject).
- NO_TRADE일 때: Advocate의 가장 강한 논거, 그리고 앞 역할의 모든 진입 권고(Trader PROPOSE, Critic acceptable).

**코드 검사**
- 필수 항목이 비었거나 형식이 틀리면 스키마 검증이 실패한다. 결과는 지금처럼 miss → `REVIEW[PM_MISS]`다.
- 위의 "반드시 담아야 하는 것" 가운데 빠진 항목이 있어도 miss다.
- 어느 쪽이든 주문은 나가지 않으므로 실패하면 닫히는 쪽이다.
- NO_TRADE에 `no_trade_reason`이 없을 때 지금은 조용히 `PM_OTHER`로 바뀐다. 이제는 miss다.

**저장과 리포트**
- 결정문 전체는 store 레코드의 새 필드(예: `pm_memo`)에 `pm_thesis`와 나란히 저장한다. stdout에는 넣지 않는다.
- 앞 역할들의 권고도 store에 남긴다(예: `recommendations`).
- `5_decision/portfolio_manager.md`는 결정문을 항목별로 렌더한다.

### 5.7 historical 실행의 구조적 공백

- historical과 백테스트에서는 다음 셋이 늘 비어 있다. 신호가 아니라 그 실행 방식이 만드는 구조적 공백이다.
  - 시간외 가격(NOT_PIT)
  - 감성(스텁)
  - 뉴스(PARTIAL)
- realtime이 아닌 빌드에서는 브리프의 data_status와 Critic·CIO 프롬프트에 이 사실을 적는다. 그래야 그 공백만으로 confidence나 tier를 낮추지 않는다.
- realtime 동작은 바뀌지 않는다.

### 5.8 계약·저장·보고서·백테스트 영향

- **stdout 형식**: 바뀌지 않는다. 필드, 어휘, prefix, rc가 모두 그대로다. 달라지는 것은 둘이다.
  - `code_version`이 `swing-0.5.2`가 된다.
  - LLM 경로의 최종 NO_TRADE가 `decided_by: PM`, `PM_*`로 모인다.
- **alpha-pulse 문서**: `docs/INTEGRATION.md` §1c에 이 분포 변화를 적는다. P2 live smoke 7번 행(단계별 거절률)은 "역할별 권고율과 CIO 결정"으로 다시 정의한다.
- **새 어휘**: `reduced_for`와 `objections` 출처의 enum 값, Critic이 쓰는 우려 코드 부분집합을 `contract.py`에 둔다.
- **store**: 계획 레코드에 `pm_memo`와 `recommendations`를 더한다. 내부 형식이고 하위 호환이다.
- **백테스트 요약**
  - 단계별 퍼널은 "역할별 권고"와 "CIO 결정"으로 나눠 보인다.
  - 단계별 반사실 블록은 "권고와 CIO 결정이 엇갈린 계획"을 기준으로 다시 정의한다.
  - 그래서 `summary.json`과 `summary.md`의 블록 구성이 바뀐다. 백테스트 요약은 운영자 전용이고 alpha-pulse는 읽지 않는다. stdout의 `SWING_BACKTEST_JSON` 줄(`schemas.SwingBacktestSummary`)의 필드는 그대로 둔다.
- **리포트**: PM 섹션 형식이 바뀐다. 다른 섹션의 브리프 줄(무효화 열, 새 증거)이 늘어난다.
- **비용**: CIO 호출이 후보마다 생기고, CIO 입력 토큰이 2–3배로 는다(U4).

## 6. 빌더에게 맡기는 것 (사용자가 확인할 판단)

- C1. ENTER에 증명 책임을 지운다. U1의 "대충 결정하지 않는다"와 실제 주문이라는 점에 근거한 판단이다.
- C2. 결정문의 필수 항목이 빠지면 miss(REVIEW)로 처리한다. ENTER와 NO_TRADE 모두에 적용한다(§5.6).
- C3. historical 실행에서는 구조적 공백이 신호가 아님을 적는다(§5.7).
- C4. Risk Critic의 범위와 입력을 정했다. 우려 코드 부분집합을 쓰고, 토론 양측을 주지 않으며, 유동성 코드를 뺀다(§5.3).
- C5. 같은 수준 재시도 이력의 대상과 표시 위치를 정했다(§5.5). 기준값(±0.25 ATR, 20세션)과 거래량 줄의 정확한 모양은 구현에서 정한다.
- C6. CIO는 선택된 bracket을 평가하고, 다른 bracket과의 비교는 근거로만 쓴다(§5.6).
- C7. 각 프롬프트의 정확한 문장과 리포트 렌더 형식.
- C8. 스윙 사양에 반영하는 범위: §3.13 표, §4.3·§4.4 템플릿, 1405행의 거부권 사슬, §12.7. 템플릿과 사양 블록이 일치하는지는 기존 테스트 방식(`tests/swing/_spec_text.py`)으로 확인한다.

## 7. 검증

**레인과 동결 확인**
- 레인: 3.13 전체, 3.10 swing, KST 3.11(swing·contract·alphapulse), ruff
- golden 19개는 바뀌지 않아야 한다.

**실모델 재실행**
- 같은 요청(055550·086790, 2026-08-25 … 09-30, `--llm`)을 `swing-0.5.2`로 다시 돌린다.
- 정찰에서 판정이 흔들린 같은 셀 셋(055550 09-01·09-07, 086790 09-07)은 각 3회 반복해, 판정이 얼마나 흩어지는지 본다.
- 체결이 몇 건뿐이라 R로는 판단하지 않는다.

**성격과 채점 방법**
- 이 목표들은 병합을 막는 관문이 아니라 **측정 기록**이다.
- 채점
  - 결정문(`pm_memo`)과 리포트를 읽는 스크립트가 셀 수 있는 지표를 센다.
  - 나머지는 리뷰 에이전트가 판정한다.
  - `swing-0.5.1` 결과(`bt-2fa84d153f40e22a`)도 같은 방식으로 다시 채점해 "이전" 기준으로 쓴다.
- 반복 규칙
  - 목표를 놓치면 프롬프트를 한 번까지 조정하고 다시 잰다.
  - 그래도 놓치면 결과를 기록하고 넘어간다. 실제 판정은 P2 shadow 밤이 한다.
- PM miss 허용치: 기존 P2 게이트 기준과 같은 3% 미만이다.

**행동 지표**

| 지표 | 목표값 |
|---|---|
| 무효화 오독 | 0건 |
| 브리프에 있는 데이터를 "없다"고 한 진술 | 0건 |
| Critic 우려 코드마다 CIO 응답이 있는 비율 | 100% |
| 앞 역할의 거절·진입 권고마다 CIO 응답이 있는 비율 | 100% |
| "edge 불분명"이라 쓰고 ENTER한 건수 | 0건 |
| B1·B2의 실제 차이(무효화 기준)를 따진 결정문 비율 | 기록 |
| 같은 수준 재시도·track_record·기준선을 다룬 결정문 비율 | 기록 |
| CIO가 앞 역할의 권고와 다르게 결정한 비율 | 기록 |
| CIO 거절률 | 기록. 0%나 100%에 붙으면 조정한다 |

## 8. 후속 과제 (이번 범위 밖, 기록만)

- **규칙 개정 후보**
  - 무효화선 위치: 14셀 중 12셀에서 신호 종가가 이미 무효화선 아래였다.
  - 레짐 게이트: RANGE이면서 SMA50이 하락하는데도 OPEN이다.
  - 같은 셋업의 매일 반복과 그에 따른 LLM 비용.
- **포트폴리오 단위 CIO**: 같은 밤의 후보 전체, 상관, 업종 집중.
- **CIO 자기 이력**: 자신의 과거 ENTER와 결과를 다음 결정에 넣는다. Reflector와 함께 다룬다.
- **Yahoo KR 봉 문제**: 호가 단위 밖 값과 반복 종가. `RECENT_OFF_TICK`이 최근 1년 밤의 26–31%를 막는다.

## 부록 A. 프롬프트와 실제 집행이 어긋나는 곳 (정찰 M1–M25, 기준 `ea6025c`)

| # | 프롬프트 | 실제 | 이 문서의 처리 |
|---|---|---|---|
| M1 | `SWING_FRAME`: 진입·손절·목표·시간 손절만 기계 집행 | 청산 수단은 손절, 목표, 갭 손절·갭 목표, `exit_before`, 시간 손절, 무효화다. 진입은 1세션 유효이고, 갭에 따라 취소되며, 상한가 고착 시 미체결이다(`evaluate.py`) | §5.1 |
| M2 | "실패하면 최소 1R" | 무효화가 1R 전에 끊는다(실현 −0.55R, −0.69R). 갭이 손절을 건너뛸 수 있다 | §5.1 |
| M3 | "software executes mechanically" | 운영에서 alpha-pulse는 손절·목표·시간 손절·`exit_before`를 집행하고, 무효화는 야간 MANAGE가 집행한다. LIVE off에서는 ENTER가 shadow가 된다 | §5.1, §5.4 실행 상태 |
| M4 | Trader: id가 실행 요소 전부를 고정한다(무효화 언급 없음) | 무효화도 id에 고정된다. Trader는 setups를 받지 않는다 | §5.1, §5.3 |
| M5 | bracket 표와 선택 행에 무효화 열 없음 | 무효화는 setups 블록의 한 줄에만 있다 | §5.1 |
| M6 | 수급은 "signed share counts" | 실제 값은 ADV20 주식 수 대비 비율이다 | §5.1 |
| M7 | 시간외 가격이 다음 시가를 가장 잘 알려 준다 | historical에서는 늘 "—"(NOT_PIT)다 | §5.7 |
| M8 | 지정·정지·과열 설명 | Pre-Gate가 이미 걸러서 LLM에 닿는 후보는 늘 "none"이다 | §5.3 지시 정리 |
| M9 | Setup 등급 A에 신호 전 거래량 필요 | 브리프에 그 데이터가 없다 | §5.5 |
| M10 | Setup: 구조 손절, 목표 저항, 1세션 도달성 | 구조 손절은 늘 탈락한다. 목표는 늘 HORIZON_CAP이고, 도달성은 Risk Gate가 보장한다 | §5.3 |
| M11 | Setup: 실패 신호를 이름 붙여라 | 무효화가 이미 집행 규칙이다 | §5.3 |
| M12 | Advocate: 전일 거래량, 손절이 노이즈를 견딘다 | 거래량 데이터가 없다. 노이즈에 걸리는 것은 무효화다 | §5.3, §5.5 |
| M13 | Skeptic: 목표 근처 저항, 시간외 움직임 | 목표는 HORIZON_CAP이다. Skeptic은 kr_status를 받지 않는다 | §5.3 |
| M14 | Trader: Skeptic의 반론에 증거로 답했나 | 근거 섹션(regime, track_record, kr_flow)이 Trader에게 없다 | §5.3 |
| M15 | Critic: 유동성·레짐 우려 코드, 정합성, 과열 점검 | 거래량, trend_rs, kr_flow, regime, 감성을 받지 않는다 | §5.3 |
| M16 | PM: 셋업과 손절 구조 먼저 | 실제 손실 경로는 무효화다 | §5.1, §5.6 |
| M17 | PM: Critic의 모든 우려에 답하라 | `concern_codes`가 PM에게 가지 않는다 | §5.4, §5.6 |
| M18 | PM: 코드가 reduced를 강제하는 여섯 경우 | 실제로는 더 많다. 실제로 걸린 사유도 렌더되지 않는다 | §5.4 결정 사실 블록 |
| M19 | PM: 확신이 높지 않으면 reduced | 승인하면서 크기만 줄이는 출구가 된다(10/10) | §5.6 `reduced_for` |
| M20 | PM: 검토된 셋업을 신중해 보이려고 거절하지 마라 | PM은 이미 걸러진 후보만 본다. 승인 쪽으로 치우친다 | §5.2, §5.6 |
| M21 | PM thesis 2–4문장 | 강제하지 않아 8–13문장이 됐다 | §5.6 결정문 항목 분리 |
| M22 | Catalyst: 큰 움직임에 흡수된 뉴스, 개인 수급 | 가격 섹션이 없고 개인 수급 수치도 없다 | §5.3 |
| M23 | UNVERIFIED면 confidence를 낮춰라 | historical에서는 모든 셀에 같은 구조적 공백이 있다 | §5.7 |
| M24 | 지수 낙폭 "+25.47%" | 값은 고점보다 25% 아래라는 뜻이다 | §5.1 |
| M25 | Sentiment는 장기 지시 그대로 | 스윙 기간과 가격 맥락이 없다. historical에서는 스텁이다 | §5.3 Sentiment 행 |
