"""Korean and English sentences for every swing reason and warning code (§5.5).

``REASON_TEXT["en"]`` and ``REASON_TEXT["ko"]`` each hold one sentence per code
in ``REASON_CODES ∪ WARNING_CODES``. The three ``*_UNVERIFIED`` strings live in
both namespaces and share one sentence. Reports render the reason table from
here with ``reason_table_markdown``.
"""

from __future__ import annotations

from collections.abc import Sequence

from tradingagents.swing import contract as C

# reason word -> (en phrase, ko phrase); TRADER_/PM_ codes prefix the role, §5.5
_PASS_TEXT = {
    "weak_setup": ("the setup is too weak.", "셋업이 약하다."),
    "skeptic_stronger": ("the skeptic's case is stronger.", "회의론자의 논거가 더 강하다."),
    "catalyst_risk": ("catalyst risk inside the window.", "보유 창 안의 촉매 위험."),
    "extended_or_crowded": ("extended or crowded.", "과열되었거나 쏠려 있다."),
    "flow_against": ("investor flows are against the trade.", "수급이 불리하다."),
    "regime": ("the market regime is unfavourable.", "시장 레짐이 불리하다."),
    "data_doubt": ("doubts about the data.", "데이터에 의문이 있다."),
    "other": ("other or unspecified reason.", "기타 또는 미기재 사유."),
}
_MANAGE_TEXT = {
    "thesis_intact": ("thesis intact.", "논지 유지."),
    "protect_gain": ("protect gain.", "이익 보호."),
    "event_ahead": ("event ahead.", "이벤트 임박."),
    "stalling_below_resistance": ("stalling below resistance.", "저항 아래 정체."),
    "momentum_fading": ("momentum fading.", "모멘텀 약화."),
    "setup_failed": ("setup failed.", "셋업 실패."),
    "landmine": ("landmine.", "지뢰."),
    "flow_reversal": ("flow reversal.", "수급 반전."),
    "other": ("other.", "기타."),
}

_FIXED_TEXT: dict[str, tuple[str, str]] = {
    C.DATA_UNAVAILABLE: ("Stock or index bars could not be retrieved.",
                         "종목 또는 지수 일봉을 받지 못했다."),
    C.DATA_STALE: ("The expected last session is missing from the stock or index bars.",
                   "기대한 마지막 세션이 종목 또는 지수 일봉에 없다."),
    C.BAR_NAN: ("The last confirmed stock or index bar has a missing O/H/L/C/V value.",
                "마지막 확정 봉(종목 또는 지수)에 O/H/L/C/V 결측이 있다."),
    C.DATA_INSUFFICIENT: ("Fewer than 260 confirmed sessions of history.",
                          "확정 세션 이력이 260개 미만이다."),
    C.PRICE_UNVERIFIED: (
        "The KR price check failed: the delayed cross-check, a recent bar off the tick grid or "
        "not confirmed against Naver, the signal-day bar not confirmed by Naver (no KRX minute "
        "bar or signal-day list row, or a failed check), or a signal-day bar outside the KRX "
        "daily price band.",
        "KR 가격 검증에 실패했다(지연 교차검증, 호가단위 밖이거나 Naver로 확인하지 못한 최근 봉, "
        "Naver로 확인하지 못한 신호 세션 봉(KRX 분봉이나 신호 세션 목록 행 없음, 또는 검사 "
        "실패), 또는 신호 세션 봉의 KRX 가격제한 밖)."),
    C.KR_STATUS_UNVERIFIED: (
        "The KR quote status cannot be verified for the signal session (source unavailable, no "
        "localTradedAt, a quote older than the signal session, or in manage a missing or "
        "unrecognised status value).",
        "KR 종목 상태 소스를 확인할 수 없다."),
    C.NOTICES_UNVERIFIED: ("Exchange notices are unavailable or do not cover 30 days.",
                           "거래소 공지를 받지 못했거나 30일을 덮지 못했다."),
    C.DISCLOSURES_UNVERIFIED: (
        "DART disclosures are unavailable, rate-limited, unmapped or truncated.",
        "DART 공시를 확인할 수 없다(키 없음, 020, 오류, corp_code 없음, 페이지 잘림)."),
    C.INSTRUMENT_UNVERIFIED: ("The US quote type could not be resolved.",
                              "US 종목 유형(quote type)을 확인할 수 없다."),
    C.QUANT_ERROR: ("The quant builder raised an internal error.",
                    "quant 빌더 내부 예외가 발생했다."),
    C.UNSUPPORTED_INSTRUMENT: (
        "ETF, ETN, SPAC, preferred share, or a US listing whose quote type is not EQUITY.",
        "ETF·ETN·스팩·우선주이거나 US quote type이 EQUITY가 아니다."),
    C.TRADING_HALTED: ("Trading is halted (status, halt notice, or zero volume on the last bar).",
                       "거래정지 상태다(상태, 정지 공지, 마지막 봉 거래량 0)."),
    C.ALERT_DESIGNATED: ("An exchange designation is active or the surge proxy fired.",
                         "거래소 지정이 해제되지 않았거나 급등 프록시에 걸렸다."),
    C.LANDMINE_DISCLOSURE: ("A landmine disclosure was filed within 30 days.",
                            "30일 안에 지뢰 공시가 있었다."),
    C.CORP_ACTION_PENDING: ("A corporate-action decision was filed within 60 days.",
                            "60일 안에 기업행위 결정 공시가 있었다."),
    C.REF_PRICE_EVENT: ("A reference-price event falls inside the holding window.",
                        "보유 창 안에 기준가 변경 이벤트가 있다."),
    C.LIMIT_LOCKED: ("The KR close is within 1 tick of the daily price limit.",
                     "KR 종가가 상·하한가 1틱 이내다."),
    C.ILLIQUID: ("ADV20 is below the liquidity floor or a zero-volume day occurred in 20 sessions.",
                 "ADV20이 유동성 하한 미만이거나 최근 20세션에 거래량 0인 날이 있다."),
    C.PRICE_FLOOR: ("The close is below the price floor (1,000 KRW / 5 USD).",
                    "종가가 가격 하한(1,000원/5달러) 미만이다."),
    C.REGIME_OFF: ("The index regime gate is CLOSED.", "지수 레짐 게이트가 CLOSED다."),
    C.EVENT_TOO_CLOSE: ("A blocking event leaves fewer than 2 sessions before exit_before.",
                        "차단 이벤트 때문에 exit_before 전 보유 가능 세션이 2개 미만이다."),
    C.NO_SETUP: ("No breakout or pullback setup was detected.",
                 "돌파·눌림 셋업이 검출되지 않았다."),
    C.NO_VALID_BRACKET: ("No candidate bracket passed the risk gate.",
                         "리스크 게이트를 통과한 브래킷 후보가 없다."),
    C.ALREADY_IN_SWING: ("The swing sleeve already holds this ticker.",
                         "스윙 슬리브가 이미 이 종목을 보유하고 있다."),
    C.ENTRY_PENDING: ("A working swing entry for this ticker is pending.",
                      "이 종목의 미체결 스윙 진입 주문이 있다."),
    C.SLEEVE_FULL: ("Open positions plus working entries reach max_positions.",
                    "보유 포지션과 미체결 진입이 max_positions에 닿았다."),
    C.HEAT_FULL: ("Open risk plus a standard risk budget exceeds max_heat_bps.",
                  "오픈 위험과 표준 위험 예산의 합이 max_heat_bps를 넘는다."),
    C.SUB_LEDGER_REQUIRED: ("An executable entry requires sleeve.sub_ledger_enforced = true.",
                            "실행 가능한 진입에는 sleeve.sub_ledger_enforced = true가 필요하다."),
    C.EXECUTION_UNSUPPORTED: ("The book declares no intraday stop or no supported entry kind.",
                              "book이 장중 손절 집행이나 지원 진입 종류를 선언하지 않았다."),
    C.SETUP_NONE: ("The setup analyst found no tradeable setup.",
                   "셋업 분석가가 거래할 셋업이 없다고 판단했다."),
    C.SETUP_ANALYST_MISS: ("The setup analyst returned no valid structured answer.",
                           "셋업 분석가가 유효한 구조화 응답을 내지 못했다."),
    C.TRADER_INCOMPLETE: ("The trader proposed without a bracket id.",
                          "트레이더가 브래킷 id 없이 제안했다."),
    C.TRADER_MISS: ("The trader returned no valid structured answer.",
                    "트레이더가 유효한 구조화 응답을 내지 못했다."),
    C.RG_UNKNOWN_ID: ("The bracket id is not in this run's menu.",
                      "브래킷 id가 이번 실행 메뉴에 없다."),
    C.RG_TICK: ("A price is off the tick grid.", "가격이 호가단위에 맞지 않는다."),
    C.RG_ORDER: ("Prices are out of order.", "가격 순서가 맞지 않는다."),
    C.RG_STOP_ATR: ("The stop distance is outside 1–3 ATR from the limit.",
                    "손절 거리가 limit 기준 1–3 ATR 밖이다."),
    C.RG_STOP_TICKS: ("The stop is fewer than 3 ticks below the limit.",
                      "손절이 limit보다 3틱 미만 아래에 있다."),
    C.RG_STOP_PCT: ("The stop distance exceeds 15% of the limit.",
                    "손절 거리가 limit의 15%를 넘는다."),
    C.RG_TRIGGER_FAR: ("The entry is more than 1.5 ATR from the close.",
                       "진입가가 종가에서 1.5 ATR보다 멀다."),
    C.RG_RR: ("Net reward-to-risk is below 2.0.", "순 R:R이 2.0 미만이다."),
    C.RG_HORIZON: ("The target exceeds the horizon cap 1.5·ATR·√time_stop.",
                   "목표가가 수평선 상한 1.5·ATR·√time_stop을 넘는다."),
    C.RG_LIMIT: ("A KR price breaches the day-1 price limit.",
                 "KR 가격이 첫 세션 가격제한을 벗어난다."),
    C.RG_EVENT: ("Fewer than 2 weekdays remain before exit_before.",
                 "exit_before 전 평일이 2개 미만이다."),
    C.RG_TIME_STOP: ("The time stop is outside [2, 10] or differs from the setup constant.",
                     "시간손절이 [2, 10] 밖이거나 셋업 상수와 다르다."),
    C.RG_ENTRY_KIND: ("The entry kind is not an effective entry kind.",
                      "진입 종류가 실효 진입 종류가 아니다."),
    C.CRITIC_REJECT: ("The risk critic rejected the bracket.", "리스크 비평가가 브래킷을 거부했다."),
    C.CRITIC_MISS: ("The risk critic returned no valid structured answer.",
                    "리스크 비평가가 유효한 구조화 응답을 내지 못했다."),
    C.PM_MISS: ("The portfolio manager returned no valid structured answer.",
                "포트폴리오 매니저가 유효한 구조화 응답을 내지 못했다."),
    C.VALIDATION_FAILED: ("Plan validation failed; nothing is executable.",
                          "계획 검증에 실패했다. 실행할 것이 없다."),
    C.QUANT_ONLY: ("Quant-only baseline run; the bracket is a non-executable shadow.",
                   "quant-only 기준선 실행이다. 브래킷은 실행 불가 사본이다."),
    C.ENTRY_DISABLED: ("TRADINGAGENTS_SWING_LIVE does not enable entries.",
                       "TRADINGAGENTS_SWING_LIVE가 진입을 허용하지 않는다."),
    C.MARKET_SHADOW_ONLY: ("This market is shadow-only (RULES.live_markets).",
                           "이 시장은 shadow 전용이다(RULES.live_markets)."),
    C.HISTORICAL: ("Historical run; never executable.", "historical 실행이라 실행할 수 없다."),
    C.DEV_MODE: ("--dev run; never executable.", "--dev 실행이라 실행할 수 없다."),
    C.TOO_LATE: ("as_of is past the first session's open minus the arm margin.",
                 "as_of가 첫 세션 개장 15분 전을 지났다."),
    C.LLM_BUDGET_EXCEEDED: ("The per-run LLM request cap was reached.",
                            "실행당 LLM 요청 상한에 닿았다."),
    C.PIPELINE_NOT_READY: ("This pipeline stage is not implemented yet; nothing is executable.",
                           "이 단계는 아직 구현되지 않았다. 실행할 것이 없다."),
    C.ALREADY_DECIDED: ("This signal session was already decided under another trade date.",
                        "이 신호 세션은 다른 trade_date로 이미 결정되었다."),
    C.NO_CHANGE: ("No forced rule applies; hold.", "강제 규칙에 해당이 없다. 보유한다."),
    C.STOP_BREACHED: ("The close is at or below the current stop.", "종가가 현재 손절가 이하다."),
    C.INVALIDATION_CLOSE: ("The close is below the invalidation level.", "종가가 무효화 기준 아래다."),
    C.ALERT_OR_HALT: (
        "A warning, risk, overheating, halt, liquidation or administrative designation.",
        "투자경고·위험·단기과열·정지·정리매매·관리종목 지정."),
    C.LANDMINE: ("A landmine disclosure was filed after the fill.", "체결 이후 지뢰 공시가 있었다."),
    C.CORP_ACTION: ("A corporate-action decision was filed after the fill.",
                    "체결 이후 기업행위 결정 공시가 있었다."),
    C.TIME_STOP: ("Sessions held reached the time stop.", "보유 세션이 시간손절에 닿았다."),
    C.SESSIONS_MISMATCH: ("sessions_held in the book differs from the index-bar count.",
                          "book의 sessions_held가 지수 봉으로 센 값과 다르다."),
    C.REVIEWER_MISS: ("The position reviewer returned no valid structured answer.",
                      "포지션 리뷰어가 유효한 구조화 응답을 내지 못했다."),
    C.DISCRETIONARY_DISABLED: ("Discretionary manage actions are disabled at this live level.",
                               "이 live 단계에서는 재량 관리 행동이 꺼져 있다."),
    C.EARNINGS_DATE_UNKNOWN: ("The next earnings date could not be estimated; tier reduced.",
                              "다음 실적일을 추정할 수 없다. 티어를 낮췄다."),
    C.SIGNAL_DAY_FLOW_MISSING: ("Naver trend has no signal-day row; the cross-check skipped D.",
                                "Naver 수급에 신호일 행이 없어 교차검증에서 D를 건너뛰었다."),
    C.FLOW_DATA_MISSING: ("The investor-flow source failed.", "수급 소스를 받지 못했다."),
    C.HISTORY_ADJUSTED: (
        "A corporate-action-adjusted history (or, without Naver, an off-tick older bar).",
        "기업행사로 수정된 이력이다(Naver 없이는 20세션보다 오래된 호가 외 봉)."),
    C.KR_STATUS_NOT_PIT: ("Historical KR run: time-dependent quote fields were not used.",
                          "historical KR 실행이라 시점 의존 상태 필드를 쓰지 않았다."),
    C.AFTERMARKET_ABOVE_LIMIT: (
        "The after-market price is above the limit; the entry may be cancelled at the open.",
        "시간외 가격이 limit 위다. 개장 시 진입이 취소될 수 있다."),
    C.AFTERMARKET_BELOW_STOP: (
        "The after-market price is at or below the stop; the entry may not arm.",
        "시간외 가격이 손절가 이하다. 진입이 arm되지 않을 수 있다."),
    C.STATIC_VI_NEAR: (
        "The trigger or limit is at least 8% above the close; a static VI may interrupt.",
        "trigger 또는 limit이 종가보다 8% 이상 높다. 정적 VI가 걸릴 수 있다."),
    C.WARN_DESIGNATION: (
        "An investment-caution designation or designation notice is active; tier reduced.",
        "투자주의 또는 지정예고 중이다. 티어를 낮췄다."),
    C.CAPABILITY_NOT_DECLARED: (
        "Shadow run: the book does not declare sub-ledger or execution capabilities.",
        "shadow 실행: book이 sub-ledger나 실행 능력을 선언하지 않았다."),
    C.CATALYST_ANALYST_MISS: ("The catalyst analyst returned no valid structured answer.",
                              "촉매 분석가가 유효한 구조화 응답을 내지 못했다."),
    C.SENTIMENT_ANALYST_MISS: ("The sentiment report header could not be parsed.",
                               "심리 리포트 헤더를 해석하지 못했다."),
    C.DEBATE_INCOMPLETE: ("An advocate or skeptic argument is empty.",
                          "옹호론 또는 회의론 발언이 비어 있다."),
    C.TIER_REDUCED_REGIME: ("Tier reduced: restricted regime.", "티어 하향: 제한 레짐."),
    C.TIER_REDUCED_LONG_TERM: ("Tier reduced: a long-term holding of this ticker exists.",
                               "티어 하향: 이 종목의 장기 보유가 있다."),
    C.TIER_REDUCED_CRITIC: ("Tier reduced: the critic asked to reduce risk.",
                            "티어 하향: 비평가가 위험 축소를 요구했다."),
    C.TIER_REDUCED_SETUP_C: ("Tier reduced: setup grade C.", "티어 하향: 셋업 등급 C."),
    C.TIER_REDUCED_CATALYST: ("Tier reduced: adverse or binary-risk catalyst.",
                              "티어 하향: 불리하거나 이진 위험인 촉매."),
    C.TIER_REDUCED_EVIDENCE_MISS: ("Tier reduced: an evidence node missed.",
                                   "티어 하향: 근거 노드 실패."),
    C.TIER_REDUCED_EARNINGS_UNKNOWN: ("Tier reduced: earnings date unknown.",
                                      "티어 하향: 실적일 미상."),
    C.TIER_REDUCED_WARN_DESIGNATION: ("Tier reduced: caution designation.",
                                      "티어 하향: 주의 지정."),
    C.TIER_REDUCED_PM: ("Tier reduced: the portfolio manager chose reduced.",
                        "티어 하향: 포트폴리오 매니저가 reduced를 골랐다."),
    C.EVENT_UNAVOIDABLE: ("A new blocking event lands on the next session and cannot be avoided.",
                          "새 차단 이벤트가 다음 세션이라 피할 수 없다."),
    C.CALENDAR_TABLE_EXPIRING: ("The NYSE holiday table expires within 60 days.",
                                "NYSE 휴장 표가 60일 안에 만료된다."),
    C.CALENDAR_TABLE_EXPIRED: (
        "The NYSE holiday table has expired; missing weekdays count as stale.",
        "NYSE 휴장 표가 만료되었다. 빠진 평일은 stale로 본다."),
    C.SENTIMENT_NOT_PIT: (
        "Historical run: sentiment sources are not point-in-time; the analyst was stubbed.",
        "historical 실행: 심리 소스가 point-in-time이 아니라 스텁을 썼다."),
}


def _build_reason_text() -> dict[str, dict[str, str]]:
    en: dict[str, str] = {}
    ko: dict[str, str] = {}
    for code, (en_text, ko_text) in _FIXED_TEXT.items():
        en[code] = en_text
        ko[code] = ko_text
    for reason, code in zip(C.PASS_REASONS, C.TRADER_PASS_CODES, strict=True):
        en[code] = "Trader: " + _PASS_TEXT[reason][0]
        ko[code] = "트레이더: " + _PASS_TEXT[reason][1]
    for reason, code in zip(C.PASS_REASONS, C.PM_PASS_CODES, strict=True):
        en[code] = "PM: " + _PASS_TEXT[reason][0]
        ko[code] = "포트폴리오 매니저: " + _PASS_TEXT[reason][1]
    for reason, code in zip(C.MANAGE_REASONS, C.REVIEW_REASON_CODES, strict=True):
        en[code] = "Reviewer: " + _MANAGE_TEXT[reason][0]
        ko[code] = "리뷰어: " + _MANAGE_TEXT[reason][1]
    return {"en": en, "ko": ko}


REASON_TEXT: dict[str, dict[str, str]] = _build_reason_text()

_TABLE_HEADER = "| code | 설명 | description |\n|---|---|---|\n"


def reason_text(code: str, lang: str) -> str:
    """The sentence for ``code`` in ``lang`` ("en" or "ko"); KeyError when either is unknown."""
    return REASON_TEXT[lang][code]


def reason_table_markdown(codes: Sequence[str]) -> str:
    """Return "(none)" for no codes, else a markdown table with one row per code in order."""
    if not codes:
        return "(none)"
    rows = [f"| {code} | {reason_text(code, 'ko')} | {reason_text(code, 'en')} |" for code in codes]
    return _TABLE_HEADER + "\n".join(rows)
