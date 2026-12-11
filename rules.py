"""은퇴 전환 매니저 계산 규칙 (결정론적, 2026년 기준).

LLM은 숫자를 만들지 않는다. 모든 금액·기한·판정은 여기서 나온다.
각 함수는 dict를 돌려준다: value(핵심 값), status(확정/보류/추정), basis(근거), inputs_used, rules_version.
금액 계산은 모두 정수 연산이다(원 미만 절사).
"""
from __future__ import annotations

from fractions import Fraction

import calendar
import hashlib
import math
import re
import json
from datetime import date, timedelta

RULES_VERSION = "2026.12-r8"

# ---------- 공식 상수 ----------
A_VALUE_2026 = 3_193_511  # 국민연금 A값(2026)
NHIS_RATE_BP = 719  # 건강보험료율 7.19% (만분율)
LTC_RATE_PPM = 9_448  # 장기요양보험료율 0.9448% (백만분율)
UI_DAILY_CAP = 68_100  # 구직급여 1일 상한(2026.1.1 이후 이직자)
UI_DAILY_FLOOR = 66_048  # 구직급여 1일 하한(2026, 10,320원×8h×80%)
UI_DAILY_FLOOR_2027 = 68_480  # 2027.1.1 이후 이직자(최저임금 10,700원×8h×80%, 2026-08-05 고시)
MIN_WAGE = {2026: 10_320, 2027: 10_700}  # 단시간 근로자 하한: 최저임금×1일 소정근로시간×80%
WEEKDAY_KO = "월화수목금토일"

BASIS = {
    "retirement_tax": "소득세법 §48·§55, 국세청 퇴직소득세 계산사례(1억 원·20년 → 1,120,000원) https://www.nts.go.kr/nts/cm/cntnts/cntntsView.do?cntntsId=7880",
    "deferral": "소득세법 §146②, 시행령 §202의2·§202의3(지급받은 날부터 60일 이내 연금계좌 입금 시 환급) https://www.nts.go.kr/nts/cm/cntnts/cntntsView.do?cntntsId=7882&mi=6602",
    "period": "국세기본법 §4, 민법 §157·§161(초일 불산입, 말일이 토·공휴일이면 익일 만료)",
    "pension_limit": "소득세법 시행령 §40의2(연금수령한도 = 평가액÷(11−연차)×120%, 11년차부터 미적용)",
    "pension_rate": "소득세법 §129①5의3(이연퇴직소득 연금수령 70%·60%·50%, 50%는 2026.1.1 시행)",
    "nhis_voluntary": "국민건강보험법 §110(임의계속가입: 18개월 중 1년 이상, 첫 지역보험료 납부기한부터 2개월 내 신청, 36개월), 보험료 경감고시 §9(50% 경감)",
    "nhis_due": "국민건강보험법 §78①(그 달 보험료를 다음 달 10일까지 납부)",
    "nhis_rate": "국민건강보험공단 2026년 보험료율(건강 7.19%, 장기요양 0.9448%), 국민건강보험법 §107(10원 미만 절사)",
    "early_pension": "국민연금법 §66·시행령 §45(월평균소득금액이 A값 3,193,511원 초과 시 조기노령연금 지급정지) https://www.nps.or.kr/pnsinfo/ntpsklg/getOHAF0056M0.do",
    "normal_pension": "국민연금법 §63의2(재직자 노령연금 감액, 2025.12.16 개정: 초과소득월액 200만 원 미만 면제, 감액은 노령연금액의 1/2 한도)",
    "earned_income_deduction": "소득세법 §47(근로소득공제, 한도 2,000만 원)",
    "ui_period": "고용보험법 §48(이직일 다음 날부터 12개월 내 수급)",
    "ui_amount": "고용보험법 §45·§46, 시행령 §68(기초일액 60%, 상한 68,100원·하한 최저임금×1일 소정근로시간×80%, 8시간이면 66,048원)",
    "ui_days": "고용보험법 §50·별표1(소정급여일수)",
    "severance": "근로자퇴직급여 보장법 §4①(계속근로 1년 미만·4주 평균 1주 소정근로시간 15시간 미만 제외)·§8①(계속근로 1년에 30일분 이상 평균임금)·§9①(지급사유 발생일부터 14일 이내, 특별한 사정이 있으면 합의로 연장), 근로기준법 §2①6·②(평균임금, 통상임금보다 적으면 통상임금), 시행령 §2(수습·휴업·출산휴가·육아휴직 등 제외기간), 고용노동부 퇴직금 계산기(퇴직일=마지막 근무일 다음 날, 상여금·연차수당 ×3/12) https://www.moel.go.kr/retirementpayCal.do",
    "pension_timing": "국민연금법 §61②(조기노령연금 요건: 가입 10년 이상·소득 있는 업무 미종사)·§63②(조기 지급률: 5년 앞당김 1천분의 700~1년 1천분의 940, 늦게 청구하면 1개월당 1천분의 5 가산)·§62②(연기: 1개월당 1천분의 6 가산, 최대 5년)·법률 제8541호 부칙 제8조(지급개시연령 1953~56년생 61세 … 1969년생 이후 65세) https://www.law.go.kr/LSW/lsInfoR.do?lsiSeq=291347&efYd=20261020",
}


class InputError(ValueError):
    """사용자 입력이 잘못됐을 때. 도구는 이를 '보류'로 돌려준다."""


# 사용자·모델이 준 글자는 결과에 되돌려 줄 때 정제한다(지시문·역할 표기가 도구 결과로 섞여 들어가지 않게).
_SUSPECT = re.compile(r"(?i)system|assistant|user\s*:|ignore|instruction|prompt|지시|무시|역할|명령|<|>|\[|\]|\{|\}|`")
_ALLOWED = re.compile(r"[^0-9A-Za-z가-힣ㄱ-ㅎ .,:/()%·~_\-]")


def clean_text(v, limit: int = 40):
    """자유 텍스트를 짧은 항목명으로만 돌려준다. 지시처럼 보이면 '(입력 항목)'으로 바꾼다."""
    if not isinstance(v, str):
        return v
    if _SUSPECT.search(v):
        return "(입력 항목)"
    return _ALLOWED.sub("", v)[:limit]


def clean(obj):
    if isinstance(obj, dict):
        return {clean_text(k): clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean(v) for v in obj]
    return clean_text(obj)


def _out(value, status, basis_keys, inputs, **extra) -> dict:
    d = {"value": value, "status": status, "basis": [BASIS[k] for k in basis_keys],
         "inputs_used": clean(inputs), "rules_version": RULES_VERSION}
    d.update(extra)
    return d


def held(reason: str, inputs: dict | None = None) -> dict:
    return {"value": None, "status": "보류", "reason": reason, "inputs_used": clean(inputs or {}),
            "rules_version": RULES_VERSION}


def parse_date(s: str | None, label: str) -> date | None:
    if s in (None, ""):
        return None
    try:
        text = str(s).strip()
        if len(text) > 10:
            raise ValueError("extra text")
        return date.fromisoformat(text)
    except ValueError as e:
        raise InputError(f"{label} 날짜 형식이 잘못됐습니다(YYYY-MM-DD)") from e


def positive(v, label: str, allow_zero: bool = False) -> int:
    """정수 금액. 모델이 "1,800,000원"·1800000.0처럼 보내도 받아들인다."""
    try:
        if isinstance(v, str):
            v = v.replace(",", "").replace("원", "").strip()
        n = int(float(v)) if isinstance(v, (str, float)) else int(v)
    except (TypeError, ValueError) as e:
        raise InputError(f"{label}은(는) 정수여야 합니다") from e
    if n < 0 or (n == 0 and not allow_zero):
        raise InputError(f"{label}은(는) {'0 이상' if allow_zero else '1 이상'}이어야 합니다")
    return n


def number(v, label: str) -> Fraction:
    """시간·연수·개월 수. "4.5"·4.5·"4시간 30분"은 받아 정확한 분수로 바꾼다."""
    try:
        if isinstance(v, str):
            s = v.replace(",", "").strip()
            m = re.fullmatch(r"(\d+)\s*시간(?:\s*(\d+)\s*분)?", s)
            return Fraction(int(m[1])) + Fraction(int(m[2] or 0), 60) if m else Fraction(s.rstrip("년개월시간 "))
        return Fraction(str(v)) if isinstance(v, float) else Fraction(int(v))
    except (TypeError, ValueError, ZeroDivisionError) as e:
        raise InputError(f"{label}은(는) 숫자여야 합니다") from e


def count(v, label: str, allow_zero: bool = False, round_up: bool = False) -> int:
    """개월·연수 정수. 끝수는 round_up이면 올리고(근속연수: 1년 미만은 1년), 아니면 판정을 지어내지 않고 되묻는다."""
    x = number(v, label)
    if x.denominator != 1:
        if not round_up:
            raise InputError(f"{label}은(는) 정수로 넣어 주세요(끝수 처리는 기관 기준을 확인해야 합니다)")
        x = Fraction(-(-x.numerator // x.denominator))
    n = int(x)
    if n < 0 or (n == 0 and not allow_zero):
        raise InputError(f"{label}은(는) {'0 이상' if allow_zero else '1 이상'}이어야 합니다")
    return n


def add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    y, m = d.year + y, m + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def weekday_ko(d: date) -> str:
    return WEEKDAY_KO[d.weekday()]


# 관공서 공휴일(대체·선거일 포함). 출처: 한국천문연구원 월력요항 2026·2027, 인사혁신처 2026-04-29(노동절·제헌절).
HOLIDAYS = {date.fromisoformat(x): n for x, n in (
    ("2026-01-01", "1월1일"), ("2026-02-16", "설 연휴"), ("2026-02-17", "설날"), ("2026-02-18", "설 연휴"),
    ("2026-03-01", "3·1절"), ("2026-03-02", "대체공휴일"), ("2026-05-01", "노동절"), ("2026-05-05", "어린이날"),
    ("2026-05-24", "부처님오신날"), ("2026-05-25", "대체공휴일"), ("2026-06-03", "지방선거일"), ("2026-06-06", "현충일"),
    ("2026-07-17", "제헌절"), ("2026-08-15", "광복절"), ("2026-08-17", "대체공휴일"), ("2026-09-24", "추석 연휴"),
    ("2026-09-25", "추석"), ("2026-09-26", "추석 연휴"), ("2026-10-03", "개천절"), ("2026-10-05", "대체공휴일"),
    ("2026-10-09", "한글날"), ("2026-12-25", "기독탄신일"),
    ("2027-01-01", "1월1일"), ("2027-02-06", "설 연휴"), ("2027-02-07", "설날"), ("2027-02-08", "설 연휴"),
    ("2027-02-09", "대체공휴일"), ("2027-03-01", "3·1절"), ("2027-05-01", "노동절"), ("2027-05-03", "대체공휴일"),
    ("2027-05-05", "어린이날"), ("2027-05-13", "부처님오신날"), ("2027-06-06", "현충일"), ("2027-07-17", "제헌절"),
    ("2027-07-19", "대체공휴일"), ("2027-08-15", "광복절"), ("2027-08-16", "대체공휴일"), ("2027-09-14", "추석 연휴"),
    ("2027-09-15", "추석"), ("2027-09-16", "추석 연휴"), ("2027-10-03", "개천절"), ("2027-10-04", "대체공휴일"),
    ("2027-10-09", "한글날"), ("2027-10-11", "대체공휴일"), ("2027-12-25", "기독탄신일"), ("2027-12-27", "대체공휴일"),
)}
HOLIDAY_YEARS = {d.year for d in HOLIDAYS}


def is_off(d: date) -> bool:
    return d.weekday() >= 5 or d in HOLIDAYS


def day_label(d: date) -> str:
    return f"{weekday_ko(d)}, {HOLIDAYS[d]}" if d in HOLIDAYS else weekday_ko(d)


def prev_weekday(d: date) -> date:
    """직전 영업일(주말·공휴일 제외)."""
    while is_off(d):
        d -= timedelta(days=1)
    return d


# ---------- 1. 퇴직소득세 ----------
def service_years(start: date, end: date, excluded_months: int = 0) -> int:
    """근속연수: 근속월수(1개월 미만 끝수는 1개월)를 12로 나눠 올림."""
    if end < start:
        raise InputError("퇴사일이 입사일보다 앞섭니다")
    stop = end + timedelta(days=1)
    months = (stop.year - start.year) * 12 + (stop.month - start.month)
    if add_months(start, months) > stop:
        months -= 1
    if add_months(start, months) < stop:
        months += 1
    months = max(months - excluded_months, 1)
    return -(-months // 12)


def service_deduction(years: int) -> int:
    if years <= 5:
        return 1_000_000 * years
    if years <= 10:
        return 5_000_000 + 2_000_000 * (years - 5)
    if years <= 20:
        return 15_000_000 + 2_500_000 * (years - 10)
    return 40_000_000 + 3_000_000 * (years - 20)


def converted_salary_deduction(x: int) -> int:
    if x <= 8_000_000:
        return x
    if x <= 70_000_000:
        return 8_000_000 + (x - 8_000_000) * 60 // 100
    if x <= 100_000_000:
        return 45_200_000 + (x - 70_000_000) * 55 // 100
    if x <= 300_000_000:
        return 61_700_000 + (x - 100_000_000) * 45 // 100
    return 151_700_000 + (x - 300_000_000) * 35 // 100


# (상한, 세율 %, 하한까지 누적세액)
_TAX_BRACKETS = [
    (14_000_000, 6, 0),
    (50_000_000, 15, 840_000),
    (88_000_000, 24, 6_240_000),
    (150_000_000, 35, 15_360_000),
    (300_000_000, 38, 37_060_000),
    (500_000_000, 40, 94_060_000),
    (1_000_000_000, 42, 174_060_000),
    (None, 45, 384_060_000),
]


def basic_tax(base: int) -> int:
    lower = 0
    for upper, pct, acc in _TAX_BRACKETS:
        if upper is None or base <= upper:
            return acc + (base - lower) * pct // 100
        lower = upper
    raise AssertionError("unreachable")


def retirement_tax(retirement_pay: int, years: int) -> dict:
    retirement_pay = positive(retirement_pay, "퇴직급여")
    years = count(years, "근속연수", round_up=True)  # 근속연수 1년 미만 끝수는 1년(service_years와 같은 올림)
    sd = service_deduction(years)
    after = max(retirement_pay - sd, 0)
    converted = after * 12 // years
    cd = converted_salary_deduction(converted)
    base = max(converted - cd, 0)
    converted_tax = basic_tax(base)
    national = converted_tax * years // 12
    local = national // 10
    steps = {"근속연수": years, "근속연수공제": sd, "환산급여": converted, "환산급여공제": cd,
             "과세표준": base, "환산산출세액": converted_tax, "산출세액_국세": national,
             "지방소득세": local, "합계": national + local}
    return _out(national + local, "확정", ["retirement_tax"],
                {"퇴직급여": retirement_pay, "근속연수": years}, steps=steps,
                성격="입력 기준 시산액(원천징수 모의계산). 실제 세액은 원천징수영수증과 국세청 결정에 따릅니다")


def deferral(national_tax: int, retirement_pay: int, transferred: int, withheld: bool = False,
             payment_date: str | None = None, transfer_date: str | None = None) -> dict:
    """연금계좌 이체분에 대한 이연퇴직소득세(국세).
    withheld=True(일반 계좌로 세금을 떼고 받은 뒤 옮김, 환급): 분모는 퇴직급여에서 이미 원천징수한 국세를 뺀 금액
    (소득세법 시행령 §202의2①, 퇴직소득 원천징수영수증 작성방법: 국세+지방소득세). 비율은 1을 넘지 않는다. 지급일·입금일이 있으면 60일 안인지 먼저 본다."""
    transferred = positive(transferred, "이체액", allow_zero=True)
    if transferred > retirement_pay:
        raise InputError(f"IRP 이체액({transferred:,}원)이 퇴직급여({retirement_pay:,}원)보다 큽니다. 두 금액을 다시 확인해 주세요")
    inputs = {"산출세액_국세": national_tax, "퇴직급여": retirement_pay, "이체액": transferred,
              "원천징수_후_이체": withheld, "지급일": payment_date, "IRP_입금일": transfer_date}
    pay, moved = parse_date(payment_date, "퇴직금 지급일"), parse_date(transfer_date, "IRP 입금일")
    if pay and moved and moved < pay:
        return held(f"IRP 입금일({moved})이 퇴직금 지급일({pay})보다 앞섭니다. 두 날짜를 다시 확인해 주세요", inputs)
    if pay and moved and (moved - pay).days > 60:
        return held(f"IRP 입금일({moved})이 지급일({pay})부터 60일을 넘어 과세이연(환급) 대상이 아닙니다", inputs)
    # 원천징수영수증 작성방법: 환급 시 분모는 퇴직소득에서 처음 원천징수한 "소득세 등"(국세+지방소득세)을 뺀 금액
    base = retirement_pay - national_tax - national_tax // 10 if withheld else retirement_pay
    deferred = national_tax if transferred >= base else national_tax * transferred // base
    status, note = "확정", {}
    if withheld and not (pay and moved):
        status = "추정"
        note = {"주의": "퇴직금 지급일과 IRP 입금일을 모두 알아야 60일 안 이체(환급 대상)인지 확정할 수 있습니다"}
    return _out(deferred, status, ["deferral"], inputs, **note,
                steps={"이연퇴직소득세": deferred, "이연지방세": deferred // 10, "분모": base,
                       "이체하지_않은_몫_국세": national_tax - deferred})


# ---------- 2. 연금 인출 세금 ----------
def pension_withdrawal_tax(deferred_tax: int, deferred_income: int, account_value: int,
                           receipt_year: int, withdrawal: int, actual_receipt_years: int | None = None) -> dict:
    """receipt_year: 연금수령연차(한도용). actual_receipt_years: 실제 수령연차(세율용, 없으면 receipt_year)."""
    deferred_tax = positive(deferred_tax, "이연퇴직소득세", allow_zero=True)
    deferred_income = positive(deferred_income, "이연퇴직소득")
    account_value = positive(account_value, "평가액")
    receipt_year = positive(receipt_year, "연금수령연차")
    withdrawal = positive(withdrawal, "인출액", allow_zero=True)
    actual = positive(actual_receipt_years or receipt_year, "실제 수령연차")
    limit = account_value * 12 // (10 * (11 - receipt_year)) if receipt_year <= 10 else None
    rate_pct = 70 if actual <= 10 else (60 if actual <= 20 else 50)
    within = withdrawal if limit is None else min(withdrawal, limit)
    over = withdrawal - within
    tax_within = within * deferred_tax * rate_pct // (deferred_income * 100)
    tax_over = over * deferred_tax // deferred_income
    return _out(tax_within + tax_over, "확정", ["pension_limit", "pension_rate"],
                {"이연퇴직소득세": deferred_tax, "이연퇴직소득": deferred_income, "평가액": account_value,
                 "연금수령연차": receipt_year, "실제수령연차": actual, "인출액": withdrawal},
                steps={"연금수령한도": limit, "한도내_인출": within, "한도초과_인출": over,
                       "연금수령_세율비율(%)": rate_pct, "한도내_세액": tax_within, "한도초과_세액": tax_over})


# ---------- 3. 기한 ----------
def _row(item: str, due: date | None, base: date, start_label: str, basis_keys: list[str],
         reason: str) -> dict:
    basis = " / ".join(BASIS[k] for k in basis_keys)
    if due is None:
        return {"항목": item, "기한": None, "요일": None, "D-day": None, "상태": "보류",
                "기산점": start_label, "근거": basis, "사유": reason, "권장처리일": None}
    days = (due - base).days
    safe = prev_weekday(due)
    row = {"항목": item, "기한": due.isoformat(), "요일": weekday_ko(due),
           "D-day": f"D-{days}" if days >= 0 else f"D+{-days}",
           "상태": "기한 경과" if days < 0 else "진행 중",
           "기산점": start_label, "근거": basis, "권장처리일": safe.isoformat()}
    if safe != due:
        what = f"{HOLIDAYS[due]}(공휴일)" if due in HOLIDAYS else f"{weekday_ko(due)}요일"
        row["주의"] = (f"기한이 {what}입니다. 민법 §161에 따라 다음 영업일로 연장될 수 있으나 "
                     f"기관 확인 전에는 직전 영업일 {safe.isoformat()}({day_label(safe)})까지 처리하세요.")
    if due.year not in HOLIDAY_YEARS:
        row["공휴일_미반영"] = f"{due.year}년 공휴일 표가 없어 주말만 반영했습니다"
    return row


def deadlines(base_date: str, separation_date: str | None, payment_date: str | None,
              first_regional_due: str | None) -> dict:
    base = parse_date(base_date, "기준일")
    if base is None:
        raise InputError("기준일이 필요합니다")
    sep = parse_date(separation_date, "이직일")
    pay = parse_date(payment_date, "퇴직금 지급일")
    due = parse_date(first_regional_due, "첫 지역보험료 납부기한")
    rows = [
        _row("퇴직금 IRP 이체(과세이연)", pay + timedelta(days=60) if pay else None, base,
             f"퇴직금 지급일 {payment_date}" if pay else "퇴직금 지급일(미입력)", ["deferral", "period"],
             "퇴직금 실제 지급일이 없어 계산하지 않음"),
        _row("건보 임의계속가입 신청", add_months(due, 2) if due else None, base,
             f"첫 지역보험료 납부기한 {first_regional_due}" if due else "첫 지역보험료 납부기한(미입력)",
             ["nhis_voluntary", "period"], "첫 지역보험료 고지서의 납부기한이 없어 계산하지 않음"),
        _row("구직급여 수급기간 만료", add_months(sep, 12) if sep else None, base,
             f"이직일 {separation_date} 다음 날" if sep else "이직일(미입력)", ["ui_period"],
             "이직일이 없어 계산하지 않음"),
    ]
    held_items = [r["항목"] for r in rows if r["상태"] == "보류"]
    return _out(rows, "일부 보류" if held_items else "확정", ["deferral", "nhis_voluntary", "ui_period"],
                {"기준일": base_date, "이직일": separation_date, "퇴직금지급일": payment_date,
                 "첫지역보험료납부기한": first_regional_due},
                held_items=held_items, note="권장처리일은 주말과 관공서 공휴일(2026·2027 월력요항)을 피한 직전 영업일입니다.")


# ---------- 4. 건강보험 비교 ----------
def nhis_voluntary(months_insured_in_18: int, avg_monthly_salary: int | None,
                   regional_premium: int | None, voluntary_notice: int | None = None) -> dict:
    months = count(months_insured_in_18, "18개월 중 직장가입 개월 수", allow_zero=True)
    if months > 18:
        raise InputError("18개월 중 직장가입 개월 수는 18 이하여야 합니다")
    inputs = {"18개월중_직장가입개월": months, "보수월액평균": avg_monthly_salary,
              "지역보험료_고지액": regional_premium, "임의계속_안내액": voluntary_notice}
    if months < 12:
        return _out(None, "확정", ["nhis_voluntary"], inputs, eligible=False,
                    reason="퇴직 전 18개월 중 직장가입 기간이 1년 미만이라 임의계속가입을 할 수 없습니다")
    detail = None
    if voluntary_notice is not None:
        vol, vol_status = positive(voluntary_notice, "임의계속 안내액"), "확정(공단 안내액)"
    elif avg_monthly_salary:
        salary = positive(avg_monthly_salary, "보수월액 평균")
        full = salary * NHIS_RATE_BP // 10_000
        health = full // 2 // 10 * 10
        ltc = full * LTC_RATE_PPM // (NHIS_RATE_BP * 100) // 10 * 10
        detail = {"건강보험료(경감 전)": full, "건강보험료(50% 경감)": health,
                  "장기요양보험료(추정)": ltc,
                  "장기요양 해석": "노인장기요양보험법 §9는 §74·§75 경감만 공제하므로 경감 전 건보료에 13.14%를 곱했습니다. 공단 고지 사례로는 확인하지 못했습니다."}
        vol, vol_status = health + ltc, "추정(공단 안내액으로 확인 필요)"
    else:
        return _out(None, "보류", ["nhis_voluntary"], inputs, eligible=True,
                    reason="보수월액 평균이나 공단의 임의계속 안내액이 필요합니다")
    if regional_premium is None:
        return _out(None, "보류", ["nhis_voluntary", "nhis_rate"], inputs, eligible=True,
                    voluntary_monthly=vol, voluntary_detail=detail,
                    reason="지역보험료 고지액이 있어야 비교할 수 있습니다")
    regional = positive(regional_premium, "지역보험료 고지액")
    diff = regional - vol
    rec = "임의계속가입 신청이 유리" if diff > 0 else "지역가입 유지가 유리"
    return _out(diff, vol_status, ["nhis_voluntary", "nhis_rate"], inputs, eligible=True,
                voluntary_monthly=vol, voluntary_detail=detail, regional_monthly=regional,
                monthly_difference=diff, recommendation=rec, max_period_months=36,
                caution="가족 중 사업소득이 있거나 주소지가 다른 피부양자가 있으면 지역보험료와 임의계속보험료가 각각 고지될 수 있습니다.")


# ---------- 5. 국민연금 소득 판정 ----------
def earned_income_deduction(gross: int, exact: bool = False):
    """소득세법 §47 근로소득공제. exact=True면 원 미만을 버리지 않은 Fraction(국민연금 구간 비교용)."""
    pct = (lambda x, p: Fraction(x * p, 100)) if exact else (lambda x, p: x * p // 100)
    if gross <= 5_000_000:
        d = pct(gross, 70)
    elif gross <= 15_000_000:
        d = 3_500_000 + pct(gross - 5_000_000, 40)
    elif gross <= 45_000_000:
        d = 7_500_000 + pct(gross - 15_000_000, 15)
    elif gross <= 100_000_000:
        d = 12_000_000 + pct(gross - 45_000_000, 5)
    else:
        d = 14_750_000 + pct(gross - 100_000_000, 2)
    return min(d, 20_000_000)


def normal_pension_cut(excess) -> int:
    """국민연금법 §63의2(2025.12.16 개정): 초과소득월액 200만 원 미만 면제, 구간은 "이상~미만".
    excess는 원 미만까지 정확한 Fraction으로 받는다(근로소득공제도 절사 전 값). 이렇게 하면 조문과
    공단 공표 경계(근로소득만 12개월이면 총급여 75,865,403원부터 감액)가 함께 맞는다. 금액은 원 미만 절사."""
    if excess < 2_000_000:
        return 0
    if excess < 3_000_000:
        return int(150_000 + (excess - 2_000_000) * 15 / Fraction(100))
    if excess < 4_000_000:
        return int(300_000 + (excess - 3_000_000) * 20 / Fraction(100))
    return int(500_000 + (excess - 4_000_000) * 25 / Fraction(100))


def pension_income_check(annual_gross_salary: int, months_worked: int,
                         business_income: int = 0, pension_type: str = "조기",
                         monthly_pension: int | None = None) -> dict:
    gross = positive(annual_gross_salary, "총급여", allow_zero=True)
    months = count(months_worked, "종사 개월 수")
    if months > 12:
        raise InputError("종사 개월 수는 12 이하여야 합니다")
    biz = positive(business_income, "사업소득금액", allow_zero=True)
    ded = earned_income_deduction(gross)
    earned = gross - ded
    monthly = (earned + biz) // months
    inputs = {"총급여": gross, "종사개월": months, "사업소득금액": biz, "연금종류": pension_type}
    steps = {"근로소득공제": ded, "근로소득금액": earned, "월평균소득금액": monthly, "A값": A_VALUE_2026}
    if pension_type == "조기":
        stop = earned + biz > A_VALUE_2026 * months
        return _out("지급정지 대상" if stop else "지급정지 아님", "확정",
                    ["early_pension", "earned_income_deduction"], inputs, steps=steps,
                    note="월급이 아니라 근로소득금액(총급여−근로소득공제)을 종사 개월 수로 나눈 값으로 판정합니다. 연말 인센티브도 포함됩니다.")
    exact = max((gross - earned_income_deduction(gross, exact=True) + biz) / Fraction(months) - A_VALUE_2026, Fraction(0))
    steps["초과소득월액"] = int(exact)
    cut = normal_pension_cut(exact)
    steps["산식_감액액"] = cut
    if monthly_pension is None:
        return _out(cut, "확정" if cut == 0 else "추정", ["normal_pension", "earned_income_deduction"], inputs,
                    steps=steps, note="월 감액액입니다. 노령연금액의 1/2을 넘을 수 없으므로 월 연금액을 알려 주면 한도를 적용합니다.")
    pension = positive(monthly_pension, "월 노령연금액")
    inputs["월_노령연금액"] = pension
    capped = min(cut, pension // 2)
    steps["감액_한도(연금액의_1/2)"] = pension // 2
    steps["감액_후_연금"] = pension - capped
    return _out(capped, "확정", ["normal_pension", "earned_income_deduction"], inputs, steps=steps,
                note="월 감액액입니다(노령연금액의 1/2 한도 적용).")


# ---------- 6. 구직급여 ----------
_UI_DAYS = {  # 피보험기간 하한(년): (50세 미만, 50세 이상·장애인)
    0: (120, 120), 1: (150, 180), 3: (180, 210), 5: (210, 240), 10: (240, 270),
}


def ui_benefit(avg_daily_wage: int | None = None, age_at_separation: int | None = None,
               insured_years: float | None = None, disabled: bool = False,
               separation_date: str | None = None, daily_hours: int | None = None) -> dict:
    inputs = {"1일평균임금": avg_daily_wage, "1일_소정근로시간": daily_hours, "이직일_나이": age_at_separation,
              "피보험기간(년)": insured_years, "장애인": disabled, "이직일": separation_date}
    sep = parse_date(separation_date, "이직일")
    new_year = bool(sep and sep >= date(2027, 1, 1))
    floor = UI_DAILY_FLOOR_2027 if new_year else UI_DAILY_FLOOR
    extra = {}
    if daily_hours is not None:
        hours = number(daily_hours, "1일 소정근로시간")
        if not 0 < hours <= 8:
            raise InputError("1일 소정근로시간은 0보다 크고 8시간 이하로 넣어 주세요")
        # 이직확인서 1일 소정근로시간은 정수(1시간 이하~8시간 이상). 고용노동부 안내(1350, 2026.9.1):
        # 소수 첫째 자리에서 올림(예: 3.05→3, 4.5→5)
        whole = max(1, math.ceil(Fraction(math.floor(hours * 10), 10)))
        if whole != hours:
            extra["소정근로시간"] = f"{float(hours):g}시간은 이직확인서 기준 {whole}시간으로 계산했습니다(소수 첫째 자리에서 올림)"
        floor = int(MIN_WAGE[2027 if new_year else 2026] * whole * 80 / 100)  # 원 미만 버림
    cap = max(UI_DAILY_CAP, floor)  # 고용보험법 §46②: 최저구직급여일액이 상한보다 크면 최저액
    out = {}
    if new_year:
        extra["기준값_변경"] = (f"2027.1.1 이후 이직이라 2027 최저임금 기준 하한 {floor:,}원을 적용했습니다. "
                             "상한 개정 시행령이 공포되면 상한이 달라질 수 있습니다")
    if sep and sep.year >= 2028:
        extra["기준값_변경"] = (f"{sep.year}년 이직의 최저임금·상한은 기준표에 없어 2027 값(하한 {floor:,}원)으로 추정했습니다. "
                             "고용센터에서 그해 기준값을 확인해야 합니다")
    if avg_daily_wage is not None:
        wage = positive(avg_daily_wage, "1일 평균임금")
        raw = wage * 60 // 100
        amt = min(max(raw, floor), cap)
        out["1일_구직급여"] = amt
        out["산식"] = {"기초일액x60%": raw,
                     "적용": "상한" if raw > cap else ("하한" if raw < floor else "산식")}
    if age_at_separation is not None and insured_years is not None:
        if insured_years < 0:
            raise InputError("피보험기간은 0 이상이어야 합니다")
        key = max(k for k in _UI_DAYS if insured_years >= k)
        days = _UI_DAYS[key][1 if (age_at_separation >= 50 or disabled) else 0]
        out["소정급여일수"] = days
        if "1일_구직급여" in out:
            out["총액_최대"] = out["1일_구직급여"] * days
    if not out:
        return held("1일 평균임금, 또는 이직일 나이와 피보험기간이 필요합니다", inputs)
    status = "추정" if sep and sep.year >= 2028 else ("확인 필요" if new_year else "확정")
    return _out(out, status, ["ui_amount", "ui_days"], inputs,
                note="수급자격 인정(비자발적 이직 등)은 고용센터가 판정합니다.", **extra)


# ---------- 7. 월 현금흐름 ----------
_STOPPED = ("정지", "취소", "중단")
_UNDECIDED = ("미정", "불확실")


_ALIASES = {"name": ("name", "항목", "이름", "내용"), "amount": ("amount", "금액", "액수"),
            "date": ("date", "날짜", "입금일", "입금예정일"), "status": ("status", "상태")}


def records(v, label: str) -> list[dict]:
    """목록 인자를 정규화한다. JSON 문자열, 단일 객체, 한글 키도 받는다."""
    if v is None or v == "":
        return []
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError as e:
            raise InputError(f"{label}은(는) [{{name, amount}}] 형식의 목록이어야 합니다") from e
    if isinstance(v, dict):
        v = [v]
    if not isinstance(v, list):
        raise InputError(f"{label}은(는) 목록이어야 합니다")
    out = []
    for item in v:
        if isinstance(item, str):
            item = json.loads(item)
        if not isinstance(item, dict):
            raise InputError(f"{label}의 각 항목은 {{name, amount}} 객체여야 합니다")
        norm = dict(item)
        for key, names in _ALIASES.items():
            if key not in norm:
                for n in names:
                    if n in item:
                        norm[key] = item[n]
                        break
        out.append({k: clean_text(v, 200) for k, v in norm.items()})
    return out


def cashflow_month(month: str, expenses, incomes) -> dict:
    """month: 'YYYY-MM'. incomes 항목: {name, amount, date(YYYY-MM-DD, 선택), status('정지'면 제외)}."""
    month = str(month).strip()[:7]
    expenses, incomes = records(expenses, "지출"), records(incomes, "수입")
    if len(month) != 7 or month[4] != "-":
        raise InputError("월 형식이 잘못됐습니다(YYYY-MM)")
    included, excluded = [], []
    for inc in incomes:
        d = str(inc.get("date") or "")
        if any(s in str(inc.get("status") or "") for s in _STOPPED):
            excluded.append({**inc, "제외사유": "지급정지·중단"})
        elif any(s in str(inc.get("status") or "") for s in _UNDECIDED):
            excluded.append({**inc, "제외사유": "입금 시기 미정(들어오는 달이 정해지면 다시 계산)"})
        elif d and not d.startswith(month):
            excluded.append({**inc, "제외사유": f"입금일 {d}이(가) {month} 밖"})
        else:
            included.append(inc)
    exp_total = sum(positive(e.get("amount"), f"지출 {e.get('name')}", allow_zero=True) for e in expenses)
    inc_total = sum(positive(i.get("amount"), f"수입 {i.get('name')}", allow_zero=True) for i in included)
    gap = exp_total - inc_total
    return _out(gap, "확정", [], {"월": month, "지출": expenses, "수입": incomes},
                summary={"지출합계": exp_total, "수입합계": inc_total,
                         "판정": f"부족 {gap:,}원" if gap > 0 else f"여유 {-gap:,}원"},
                included_incomes=included, excluded_incomes=excluded)


# ---------- 9. 기준값 점검(법·고시 변경 확인) ----------
# 각 기준값이 언제부터 언제까지 맞는 값인지, 이미 공표된 다음 값은 무엇인지. 2026-12-08 공식 출처로 확인.
# until=None 은 개정 전까지 계속. next_from/next 는 이미 공표·의결된 다음 값(없으면 None).
RULE_TABLE = [
    {"항목": "구직급여 1일 하한", "값": "66,048원(최저임금 10,320원×8×80%)", "from": "2026-01-01", "until": "2026-12-31",
     "next_from": "2027-01-01", "next_until": "2027-12-31", "next": "68,480원(2027 최저임금 10,700원 고시, 2026-08-05)", "keys": ["unemployment_benefit"],
     "출처": "https://www.minimumwage.go.kr/minWage/policy/decisionMain.do"},
    {"항목": "구직급여 1일 상한", "값": "68,100원", "from": "2026-01-01", "until": None,
     "pending": "상한 산식을 최저임금 연동으로 바꾸는 시행령 개정안 입법예고(고용노동부공고 제2026-446호, 2027-01-01 시행 예정, 공포 전)",
     "keys": ["unemployment_benefit"], "출처": "https://www.moel.go.kr/info/lawinfo/lawmaking/view.do?bbs_seq=20260900700"},
    {"항목": "건강보험료율", "값": "7.19%", "from": "2026-01-01", "until": "2026-12-31",
     "next_from": "2027-01-01", "next_until": "2027-12-31", "next": "7.19%(동결, 2026-09-08 건정심)", "keys": ["nhis_compare"],
     "출처": "https://www.korea.kr/policy/civilView.do?newsId=156780681"},
    {"항목": "장기요양보험료율", "값": "소득 대비 0.9448%", "from": "2026-01-01", "until": "2026-12-31",
     "next_from": "2027-01-01", "next_until": "2027-12-31", "next": "소득 대비 0.9994%(2026-10-30 장기요양위원회 의결)", "keys": ["nhis_compare"],
     "출처": "https://www.korea.kr/news/policyNewsView.do?newsId=148974757"},
    {"항목": "국민연금 A값(소득활동 판단)", "값": "3,193,511원", "from": "2026-01-01", "until": "2026-12-31",
     "next_from": "2027-01-01", "next": None, "keys": ["pension_income_check"],
     "출처": "https://www.nps.or.kr/pnsinfo/ntpsklg/getOHAF0095M0.do"},
    {"항목": "재직자 노령연금 감액(A값+200만 원 미만 면제)", "값": "2026-06-17 시행", "from": "2026-06-17", "until": None,
     "keys": ["pension_income_check"], "출처": "https://mohw.go.kr/board.es?act=view&bid=0027&list_no=1490872&mid=a10503010100"},
    {"항목": "퇴직소득 근속연수공제·환산급여공제", "값": "소득세법 §48 현행 표", "from": "2023-01-01", "until": None,
     "keys": ["retirement_tax"], "출처": "https://law.go.kr/LSW/lsRvsDocListP.do?lsId=001565"},
    {"항목": "이연퇴직소득 연금수령 세율 70·60·50%", "값": "50%(20년 초과)는 2026-01-01 시행", "from": "2026-01-01", "until": None,
     "keys": ["pension_withdrawal_tax"], "출처": "https://www.law.go.kr/LSW/lsRvsDocInfoR.do?lsiSeq=280405"},
    {"항목": "임의계속가입 보험료 50% 경감", "값": "보험료 경감고시 §9", "from": "2026-01-01", "until": None,
     "review": "2027-06-30", "keys": ["nhis_compare"], "출처": "https://www.nhis.or.kr/lm/lmxsrv/law/lawFullContent.do?SEQ=1400"},
    {"항목": "관공서 공휴일 표", "값": "2026·2027 월력요항", "from": "2026-01-01", "until": "2027-12-31",
     "keys": ["deadlines"], "출처": "https://astro.kasi.re.kr/life/post/calendarData?search_year=2027"},
]
CHECKED_ON = "2026-12-08"


def rules_check(base_date: str, event_dates: list[str] | None = None) -> dict:
    """기준일(그리고 퇴직일·이직일 같은 사건 날짜)에 이 도구의 기준값이 그대로 맞는지 점검한다.
    상태: 적용 중 / 다음 값 공표됨(기준일 또는 사건일이 새 값 구간) / 개정 예정(공포 전) / 갱신 확인 필요(유효기간 지남, 새 값 미공표)."""
    base = parse_date(base_date, "기준일")
    if base is None:
        raise InputError("기준일이 필요합니다")
    days = [base] + [d for d in (parse_date(x, "사건 날짜") for x in (event_dates or [])) if d]
    rows = []
    for r in RULE_TABLE:
        until = date.fromisoformat(r["until"]) if r.get("until") else None
        late = [d for d in days if until and d > until]
        row = {"항목": r["항목"], "현재값": r["값"], "적용기간": f"{r['from']}~{r.get('until') or '개정 전까지'}",
               "관련도구": r["keys"], "출처": r["출처"]}
        next_until = date.fromisoformat(r["next_until"]) if r.get("next_until") else None
        if late and r.get("next") and not (next_until and max(late) > next_until):
            row["상태"] = "다음 값 공표됨"
            row["다음값"] = f"{r['next_from']}부터 {r['next']}"
        elif late:
            row["상태"] = "갱신 확인 필요"
            row["사유"] = f"{max(late).isoformat()}은 적용기간 밖이고 새 값이 아직 공표되지 않았습니다"
        elif r.get("pending"):
            row["상태"] = "개정 예정"
            row["사유"] = r["pending"]
        elif r.get("review") and base >= date.fromisoformat(r["review"]):
            row["상태"] = "갱신 확인 필요"
            row["사유"] = f"재검토 기한 {r['review']} 지남"
        else:
            row["상태"] = "적용 중"
        rows.append(row)
    flagged = [r for r in rows if r["상태"] != "적용 중"]
    return _out(rows, "확인 필요" if any(r["상태"] == "갱신 확인 필요" for r in rows) else "확정", [],
                {"기준일": base_date, "사건날짜": event_dates or []},
                flagged=[f"{r['항목']}: {r['상태']}" for r in flagged], checked_on=CHECKED_ON)


# ---------- 8. 달력 파일 ----------
def export_ics(rows, remind_days: int = 7) -> str:
    if isinstance(rows, dict) and isinstance(rows.get("value"), list):
        rows = rows["value"]
    rows = records(rows, "기한표")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//retire-transition-manager//KO", "CALSCALE:GREGORIAN"]
    for i, r in enumerate(rows):
        when = r.get("권장처리일") or r.get("기한")
        if not when:
            continue
        d = parse_date(when, "기한")
        for tag, dd, title in (("due", d, f"{r.get('항목', '마감')} 마감(권장처리일)"),
                               ("pre", d - timedelta(days=remind_days),
                                f"{r.get('항목', '마감')} 준비({remind_days}일 전)")):
            lines += ["BEGIN:VEVENT", f"UID:rtm-{dd:%Y%m%d}-{tag}-{hashlib.sha1(f"{r.get('항목', i)}|{r.get('기한')}|{r.get('기산점')}".encode()).hexdigest()[:8]}@retire-manager", "DTSTAMP:20261201T000000Z",
                      f"DTSTART;VALUE=DATE:{dd:%Y%m%d}", f"DTEND;VALUE=DATE:{dd + timedelta(days=1):%Y%m%d}",
                      f"SUMMARY:{title}", f"DESCRIPTION:법정 기한 {r.get('기한')}. {r.get('근거', '')}"[:900],
                      "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines)


# ---------- 10. 법정 퇴직금 ----------
def severance_pay(hire_date: str, last_work_date: str, wages_3m: int, annual_bonus: int = 0,
                  annual_leave_pay: int = 0, ordinary_daily_wage: int | None = None,
                  weekly_hours=None, plan: str = "퇴직금", excluded_period: bool = False) -> dict:
    """법정 퇴직금 추정. 퇴직일 = 근로관계 마지막 날의 다음 날(지급 사유 발생일)."""
    hire = parse_date(hire_date, "입사일")
    last = parse_date(last_work_date, "마지막 근무일")
    if not (hire and last):
        raise InputError("입사일과 마지막 근무일이 필요합니다")
    if last < hire:
        raise InputError("마지막 근무일이 입사일보다 앞섭니다")
    leave = last + timedelta(days=1)
    inputs = {"hire_date": hire_date, "last_work_date": last_work_date, "wages_3m": wages_3m,
              "annual_bonus": annual_bonus, "annual_leave_pay": annual_leave_pay,
              "ordinary_daily_wage": ordinary_daily_wage, "weekly_hours": weekly_hours, "plan": plan,
              "excluded_period": excluded_period}
    days_served = (leave - hire).days
    due = leave + timedelta(days=14)
    while due.year in HOLIDAY_YEARS and is_off(due):  # 민법 §161: 말일이 토·공휴일이면 다음 날 만료
        due += timedelta(days=1)
    due_text = f"{due.isoformat()}({day_label(due)}) — 특별한 사정이 있으면 당사자 합의로 연장 가능"
    if due.year not in HOLIDAY_YEARS:
        due_text += " · 공휴일 표 밖이라 말일 이월은 확인 필요"
    extra = {"퇴직일": leave.isoformat(), "재직일수": days_served}
    plan = clean_text(plan or "퇴직금", 10) or "퇴직금"
    if "DC" in plan.upper() or "확정기여" in plan:
        return _out(None, "해당 없음", ["severance"], inputs,
                    reason="DC형은 회사가 넣은 적립금과 운용수익이 퇴직급여입니다. 금액은 퇴직연금사업자 계좌에서 확인합니다",
                    DC_미납부담금_납입기한=due_text, **extra)
    if weekly_hours not in (None, "") and number(weekly_hours, "1주 소정근로시간") < 15:
        return _out(0, "해당 없음", ["severance"], inputs,
                    reason="4주 평균 1주 소정근로시간이 15시간 미만이면 지급 의무가 없습니다", **extra)
    if leave < add_months(hire, 12):
        return _out(0, "해당 없음", ["severance"], inputs,
                    reason=f"계속근로 {days_served}일로 1년 미만이라 법정 지급 의무가 없습니다(회사 규정이 더 유리하면 그에 따름)", **extra)
    if excluded_period:
        return held("퇴직 전 3개월에 육아휴직·출산휴가·휴업·수습 등 제외기간이 있으면 그 기간과 임금을 빼고 다시 계산해야 합니다. "
                    "회사 급여 담당자나 고용노동부 1350에 산정기간을 확인해 주세요", inputs)
    start3 = add_months(leave, -3)
    days3 = (leave - start3).days
    total = (Fraction(positive(wages_3m, "3개월 임금총액"))
             + Fraction(positive(annual_bonus, "연간 상여금", True) * 3, 12)
             + Fraction(positive(annual_leave_pay, "연차수당", True) * 3, 12))
    avg, used = total / days3, "평균임금"
    ordinary_known = ordinary_daily_wage not in (None, 0, "")
    if ordinary_known and positive(ordinary_daily_wage, "1일 통상임금") > avg:
        avg, used = Fraction(positive(ordinary_daily_wage, "1일 통상임금")), "통상임금(평균임금보다 커서 대체)"
    pay = int(avg * 30 * days_served / 365)
    steps = {"평균임금_산정기간": f"{start3.isoformat()}~{last.isoformat()} ({days3}일)",
             "3개월_임금총액(가산 포함)": int(total), "1일_평균임금": int(avg), "적용": used,
             "산식": f"1일 {used.split('(')[0]} × 30일 × 재직 {days_served}일 ÷ 365"}
    db = "DB" in plan.upper() or "확정급여" in plan
    note = ("DB형은 법정 하한이 이 수준이며, 실제 급여는 퇴직연금 규약과 지급명세서로 확인합니다" if db else
            "법정 기준 추정액입니다. 회사 규정이 더 유리하면 그 금액을 받습니다")
    if not ordinary_known:
        note += ". 1일 통상임금을 넣지 않아 통상임금 하한은 확인하지 않았습니다"
    note += ". 퇴직으로 새로 생긴 미사용 연차수당은 annual_leave_pay에 넣지 않습니다"
    return _out(pay, "확인 필요" if db else "추정", ["severance"], inputs, steps=steps, note=note,
                지급기한=due_text, **extra)


# ---------- 11. 국민연금 받는 시기 비교 ----------
def _normal_age(birth_year: int) -> int:
    if birth_year <= 1952:
        return 60
    return 61 if birth_year <= 1956 else 62 if birth_year <= 1960 else 63 if birth_year <= 1964 else 64 if birth_year <= 1968 else 65


def pension_timing(normal_monthly: int, shift_months, birth_year: int | None = None) -> dict:
    """정상 노령연금 월액 기준으로 앞당김(음수)·늦춤(양수) 월액과 누적액이 역전되는 시점."""
    base = positive(normal_monthly, "정상 노령연금 월액")
    x = number(shift_months, "조정 개월 수")
    if x.denominator != 1 or not -60 <= x <= 60 or x == 0:
        raise InputError("앞당김·늦춤 개월 수는 1~60 사이 정수로 넣어 주세요(앞당김은 음수)")
    m = int(x)
    inputs = {"normal_monthly": normal_monthly, "shift_months": shift_months, "birth_year": birth_year}
    early = m < 0
    rate = Fraction(5 if early else 6, 1000) * abs(m)
    adj = int(base * (1 - rate if early else 1 + rate))
    # 둘 다 정상 개시월을 기준(0)으로 센다. 조기: E*(m+t) = N*t → t = E*m/(N-E)
    # 연기: N*t = D*(t-m) → t = D*m/(D-N) (정상 개시 후). 절사 전 월액으로 계산한다.
    adj_exact = base * (1 - rate if early else 1 + rate)
    adj = int(adj_exact)
    t = adj_exact * abs(m) / (base - adj_exact) if early else adj_exact * m / (adj_exact - base)
    after = -(-t.numerator // t.denominator)
    exact = t.denominator == 1
    label = "조기" if early else "연기"
    when = f"정상 개시 후 {after}개월({after // 12}년 {after % 12}개월)" + ("에 누적 수령액이 같아지고" if exact else "째에 누적 수령액이 처음 역전되고")
    extra = {"월액_비교": {"정상": base, label: adj, "월_차이": adj - base,
                         "조정률": f"{'-' if early else '+'}{rate * 100:g}%".replace("/", "÷")},
             "손익분기": when + (", 그보다 오래 받으면 정상 수령이 유리합니다" if early else ", 그보다 오래 받으면 연기가 유리합니다")}
    if birth_year not in (None, "", 0):
        y = count(birth_year, "출생연도")
        if not 1950 <= y <= 2010:
            raise InputError("출생연도를 확인해 주세요")
        na = _normal_age(y) * 12
        start = na + m
        be = na + after
        extra["개시_나이"] = {"정상": f"만 {na // 12}세", label: f"만 {start // 12}세" + (f" {start % 12}개월" if start % 12 else "")}
        extra["손익분기_나이"] = f"만 {be // 12}세 {be % 12}개월"
    extra["주의"] = ("부양가족연금액을 뺀 기본 노령연금 월액을 고정해 비교했고, 물가 연동·세금·건강보험료는 반영하지 않았습니다. "
                   + ("조기노령연금은 감액률이 평생 유지되고, 정상 지급개시연령 전에 월평균소득금액이 A값을 넘으면 지급이 정지됩니다(시행령 §45)." if early else
                      "전액 연기 기준이며(일부 연기는 계산하지 않음), 부양가족연금액·지급정지 기간은 가산되지 않고, 연금이 늘면 건강보험 피부양자 소득요건에 걸릴 수 있습니다."))
    return _out(adj, "추정", ["pension_timing"], inputs, **extra)
