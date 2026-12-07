"""은퇴 전환 매니저 계산 규칙 (결정론적, 2026년 기준).

LLM은 숫자를 만들지 않는다. 모든 금액·기한·판정은 여기서 나온다.
각 함수는 dict를 돌려준다: value(핵심 값), status(확정/보류/추정), basis(근거), inputs_used, rules_version.
금액 계산은 모두 정수 연산이다(원 미만 절사).
"""
from __future__ import annotations

from fractions import Fraction

import calendar
import json
from datetime import date, timedelta

RULES_VERSION = "2026.12-r3"

# ---------- 공식 상수 ----------
A_VALUE_2026 = 3_193_511  # 국민연금 A값(2026)
NHIS_RATE_BP = 719  # 건강보험료율 7.19% (만분율)
LTC_RATE_PPM = 9_448  # 장기요양보험료율 0.9448% (백만분율)
UI_DAILY_CAP = 68_100  # 구직급여 1일 상한(2026.1.1 이후 이직자)
UI_DAILY_FLOOR = 66_048  # 구직급여 1일 하한(2026, 10,320원×8h×80%)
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
    "normal_pension": "국민연금법 §63의2(재직자 노령연금 감액, 2026 개정: 초과소득월액 200만 원 이하 면제)",
    "earned_income_deduction": "소득세법 §47(근로소득공제, 한도 2,000만 원)",
    "ui_period": "고용보험법 §48(이직일 다음 날부터 12개월 내 수급)",
    "ui_amount": "고용보험법 §45·§46, 시행령 §68(기초일액 60%, 상한 68,100원·하한 66,048원)",
    "ui_days": "고용보험법 §50·별표1(소정급여일수)",
}


class InputError(ValueError):
    """사용자 입력이 잘못됐을 때. 도구는 이를 '보류'로 돌려준다."""


def _out(value, status, basis_keys, inputs, **extra) -> dict:
    d = {"value": value, "status": status, "basis": [BASIS[k] for k in basis_keys],
         "inputs_used": inputs, "rules_version": RULES_VERSION}
    d.update(extra)
    return d


def held(reason: str, inputs: dict | None = None) -> dict:
    return {"value": None, "status": "보류", "reason": reason, "inputs_used": inputs or {},
            "rules_version": RULES_VERSION}


def parse_date(s: str | None, label: str) -> date | None:
    if s in (None, ""):
        return None
    try:
        return date.fromisoformat(str(s).strip()[:10])
    except ValueError as e:
        raise InputError(f"{label} 날짜 형식이 잘못됐습니다(YYYY-MM-DD): {s}") from e


def positive(v, label: str, allow_zero: bool = False) -> int:
    """정수 금액. 모델이 "1,800,000원"·1800000.0처럼 보내도 받아들인다."""
    try:
        if isinstance(v, str):
            v = v.replace(",", "").replace("원", "").strip()
        n = int(float(v)) if isinstance(v, (str, float)) else int(v)
    except (TypeError, ValueError) as e:
        raise InputError(f"{label}은(는) 정수여야 합니다: {v}") from e
    if n < 0 or (n == 0 and not allow_zero):
        raise InputError(f"{label}은(는) {'0 이상' if allow_zero else '1 이상'}이어야 합니다: {v}")
    return n


def add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    y, m = d.year + y, m + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def weekday_ko(d: date) -> str:
    return WEEKDAY_KO[d.weekday()]


def prev_weekday(d: date) -> date:
    while d.weekday() >= 5:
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
    years = positive(years, "근속연수")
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


def deferral(national_tax: int, retirement_pay: int, transferred: int) -> dict:
    """연금계좌 이체분에 대한 이연퇴직소득세(국세)와 이체하지 않은 몫의 세액."""
    transferred = positive(transferred, "이체액", allow_zero=True)
    if transferred > retirement_pay:
        raise InputError(f"IRP 이체액({transferred:,}원)이 퇴직급여({retirement_pay:,}원)보다 큽니다. 두 금액을 다시 확인해 주세요")
    deferred = national_tax * transferred // retirement_pay
    return _out(deferred, "확정", ["deferral"],
                {"산출세액_국세": national_tax, "퇴직급여": retirement_pay, "이체액": transferred},
                steps={"이연퇴직소득세": deferred, "이연지방세": deferred // 10,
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
        row["주의"] = (f"기한이 {weekday_ko(due)}요일입니다. 민법 §161에 따라 다음 평일로 연장될 수 있으나 "
                     f"기관 확인 전에는 직전 평일 {safe.isoformat()}({weekday_ko(safe)})까지 처리하세요.")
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
                held_items=held_items, note="공휴일 여부는 반영하지 않았습니다. 권장처리일이 공휴일이면 그 전 평일에 처리하세요.")


# ---------- 4. 건강보험 비교 ----------
def nhis_voluntary(months_insured_in_18: int, avg_monthly_salary: int | None,
                   regional_premium: int | None, voluntary_notice: int | None = None) -> dict:
    months = positive(months_insured_in_18, "18개월 중 직장가입 개월 수", allow_zero=True)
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
def earned_income_deduction(gross: int) -> int:
    if gross <= 5_000_000:
        d = gross * 70 // 100
    elif gross <= 15_000_000:
        d = 3_500_000 + (gross - 5_000_000) * 40 // 100
    elif gross <= 45_000_000:
        d = 7_500_000 + (gross - 15_000_000) * 15 // 100
    elif gross <= 100_000_000:
        d = 12_000_000 + (gross - 45_000_000) * 5 // 100
    else:
        d = 14_750_000 + (gross - 100_000_000) * 2 // 100
    return min(d, 20_000_000)


def normal_pension_cut(excess) -> int:
    """excess는 Fraction도 받는다: 구간은 원 미만까지 비교하고(공단 환산값과 일치) 금액은 원 미만 절사."""
    if excess <= 2_000_000:  # 2026 개정: 200만 원 이하 구간 면제
        return 0
    if excess <= 3_000_000:
        return int(150_000 + (excess - 2_000_000) * 15 / Fraction(100))
    if excess <= 4_000_000:
        return int(300_000 + (excess - 3_000_000) * 20 / Fraction(100))
    return int(500_000 + (excess - 4_000_000) * 25 / Fraction(100))


def pension_income_check(annual_gross_salary: int, months_worked: int,
                         business_income: int = 0, pension_type: str = "조기") -> dict:
    gross = positive(annual_gross_salary, "총급여", allow_zero=True)
    months = positive(months_worked, "종사 개월 수")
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
    exact = max(Fraction(earned + biz, months) - A_VALUE_2026, Fraction(0))
    steps["초과소득월액"] = int(exact)
    return _out(normal_pension_cut(exact), "확정", ["normal_pension", "earned_income_deduction"],
                inputs, steps=steps, note="감액액은 월 기준이며 노령연금액의 1/2을 넘지 않습니다.")


# ---------- 6. 구직급여 ----------
_UI_DAYS = {  # 피보험기간 하한(년): (50세 미만, 50세 이상·장애인)
    0: (120, 120), 1: (150, 180), 3: (180, 210), 5: (210, 240), 10: (240, 270),
}


def ui_benefit(avg_daily_wage: int | None = None, age_at_separation: int | None = None,
               insured_years: float | None = None, disabled: bool = False) -> dict:
    inputs = {"1일평균임금": avg_daily_wage, "이직일_나이": age_at_separation,
              "피보험기간(년)": insured_years, "장애인": disabled}
    out = {}
    if avg_daily_wage is not None:
        wage = positive(avg_daily_wage, "1일 평균임금")
        raw = wage * 60 // 100
        amt = min(max(raw, UI_DAILY_FLOOR), UI_DAILY_CAP)
        out["1일_구직급여"] = amt
        out["산식"] = {"기초일액x60%": raw,
                     "적용": "상한" if raw > UI_DAILY_CAP else ("하한" if raw < UI_DAILY_FLOOR else "산식")}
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
    return _out(out, "확정", ["ui_amount", "ui_days"], inputs,
                note="수급자격 인정(비자발적 이직 등)은 고용센터가 판정합니다.")


# ---------- 7. 월 현금흐름 ----------
_STOPPED = ("정지", "취소", "중단")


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
        out.append(norm)
    return out


def cashflow_month(month: str, expenses, incomes) -> dict:
    """month: 'YYYY-MM'. incomes 항목: {name, amount, date(YYYY-MM-DD, 선택), status('정지'면 제외)}."""
    month = str(month).strip()[:7]
    expenses, incomes = records(expenses, "지출"), records(incomes, "수입")
    if len(month) != 7 or month[4] != "-":
        raise InputError(f"월 형식이 잘못됐습니다(YYYY-MM): {month}")
    included, excluded = [], []
    for inc in incomes:
        d = str(inc.get("date") or "")
        if any(s in str(inc.get("status") or "") for s in _STOPPED):
            excluded.append({**inc, "제외사유": "지급정지·중단"})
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
            lines += ["BEGIN:VEVENT", f"UID:rtm-{i}-{tag}@retire-manager", "DTSTAMP:20261201T000000Z",
                      f"DTSTART;VALUE=DATE:{dd:%Y%m%d}", f"DTEND;VALUE=DATE:{dd + timedelta(days=1):%Y%m%d}",
                      f"SUMMARY:{title}", f"DESCRIPTION:법정 기한 {r.get('기한')}. {r.get('근거', '')}"[:900],
                      "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines)
