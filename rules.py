"""은퇴 전환 매니저 계산 규칙 (결정론적, 2026년 기준).

LLM은 숫자를 만들지 않는다. 모든 금액·기한·판정은 여기서 나온다.
각 함수는 dict를 돌려준다: value(핵심 값), status(확정/보류/경과/추정), basis(근거), inputs_used, rules_version.
"""
from __future__ import annotations

import calendar
from datetime import date, timedelta

RULES_VERSION = "2026.12-r1"

# ---------- 공식 상수 (출처는 BASIS 참고) ----------
A_VALUE_2026 = 3_193_511  # 국민연금 A값(2026)
NHIS_RATE = 0.0719  # 2026 건강보험료율
LTC_RATE = 0.009448  # 2026 장기요양보험료율(소득 대비)
VOLUNTARY_DISCOUNT = 0.5  # 임의계속가입자 보수월액보험료 50% 경감(보건복지부고시 제2025-221호 §9)
UI_DAILY_CAP = 68_100  # 구직급여 1일 상한(2026)
UI_DAILY_FLOOR = 66_048  # 구직급여 1일 하한(2026, 최저임금 10,320원×8h×80%)
UI_RATE = 0.6  # 구직급여 지급률(기초일액의 60%)

BASIS = {
    "retirement_tax": "소득세법 §48·§55, 국세청 퇴직소득세 계산 https://www.nts.go.kr/nts/cm/cntnts/cntntsView.do?cntntsId=7880&mi=2227",
    "deferral": "소득세법 시행령 §42의2(과세이연), 국세청 https://www.nts.go.kr/nts/cm/cntnts/cntntsView.do?cntntsId=7882&mi=6602",
    "pension_limit": "소득세법 시행령 §40의2(연금수령한도), 국세청 https://www.nts.go.kr/nts/cm/cntnts/cntntsView.do?cntntsId=7885&mi=6605",
    "pension_rate": "소득세법 §129(이연퇴직소득 연금수령 70/60/50%), 국세청 https://www.nts.go.kr/nts/cm/cntnts/cntntsView.do?cntntsId=7888",
    "nhis_voluntary": "국민건강보험법 §110(임의계속가입), 보건복지부고시 제2025-221호 §9(50% 경감), https://www.easylaw.go.kr/CSP/CnpClsMain.laf?ccfNo=2&cciNo=1&cnpClsNo=3&csmSeq=1063",
    "nhis_rate": "국민건강보험공단 2026 달라지는 제도(보험료율 7.19%, 장기요양 0.9448%) https://www.nhis.or.kr/renewal_popup/poster/20260204_poster_longdesc_1.html",
    "early_pension": "국민연금법 §66, 시행령 §45(월평균소득금액이 A값 초과 시 조기노령연금 지급정지), https://www.nps.or.kr/pnsinfo/ntpsklg/getOHAF0056M0.do",
    "earned_income_deduction": "소득세법 §47(근로소득공제)",
    "ui_period": "고용보험법 §48(수급기간: 이직일 다음 날부터 12개월)",
    "ui_amount": "고용보험법 §45·§46(기초일액 60%, 상·하한)",
}


def _out(value, status, basis_keys, inputs, **extra):
    d = {
        "value": value,
        "status": status,
        "basis": [BASIS[k] for k in basis_keys],
        "inputs_used": inputs,
        "rules_version": RULES_VERSION,
    }
    d.update(extra)
    return d


def _d(s: str | None) -> date | None:
    return date.fromisoformat(s) if s else None


def add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    y, m = d.year + y, m + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


# ---------- 1. 퇴직소득세 ----------
def service_years(start: date, end: date, excluded_months: int = 0) -> int:
    """근속연수: 근속월수(1개월 미만 끝수는 1개월)를 12로 나눠 올림."""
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


def basic_tax(base: int) -> int:
    brackets = [
        (14_000_000, 0.06, 0),
        (50_000_000, 0.15, 840_000),
        (88_000_000, 0.24, 6_240_000),
        (150_000_000, 0.35, 15_360_000),
        (300_000_000, 0.38, 37_060_000),
        (500_000_000, 0.40, 94_060_000),
        (1_000_000_000, 0.42, 174_060_000),
    ]
    lower = 0
    for upper, rate, acc in brackets:
        if base <= upper:
            return int(acc + (base - lower) * rate)
        lower = upper
    return int(384_060_000 + (base - 1_000_000_000) * 0.45)


def retirement_tax(retirement_pay: int, years: int) -> dict:
    sd = service_deduction(years)
    after = max(retirement_pay - sd, 0)
    converted = after * 12 // years
    cd = converted_salary_deduction(converted)
    base = max(converted - cd, 0)
    converted_tax = basic_tax(base)
    national = converted_tax * years // 12
    local = national // 10
    steps = {
        "근속연수": years,
        "근속연수공제": sd,
        "환산급여": converted,
        "환산급여공제": cd,
        "과세표준": base,
        "환산산출세액": converted_tax,
        "산출세액_국세": national,
        "지방소득세": local,
        "합계": national + local,
    }
    return _out(national + local, "확정", ["retirement_tax"],
                {"퇴직급여": retirement_pay, "근속연수": years}, steps=steps)


def deferral(national_tax: int, retirement_pay: int, transferred: int) -> dict:
    """연금계좌 이체분에 대한 이연퇴직소득세(국세)와 확정분."""
    transferred = min(transferred, retirement_pay)
    deferred = national_tax * transferred // retirement_pay
    return _out(deferred, "확정", ["deferral"],
                {"산출세액_국세": national_tax, "퇴직급여": retirement_pay, "이체액": transferred},
                steps={"이연퇴직소득세": deferred, "이연지방세": deferred // 10,
                       "확정_국세": national_tax - deferred})


# ---------- 2. 연금 인출 세금 ----------
def pension_withdrawal_tax(deferred_tax: int, deferred_income: int, account_value: int,
                           receipt_year: int, withdrawal: int) -> dict:
    """receipt_year: 연금수령연차(1부터). 2013.3.1 전 가입 특례는 호출 측이 연차에 반영."""
    if receipt_year < 1:
        return _out(None, "보류", ["pension_limit"], {"연금수령연차": receipt_year},
                    reason="연금수령연차가 없습니다")
    limit = account_value * 12 // (10 * (11 - receipt_year)) if receipt_year <= 10 else None
    rate_factor = 0.7 if receipt_year <= 10 else (0.6 if receipt_year <= 20 else 0.5)
    within = withdrawal if limit is None else min(withdrawal, limit)
    over = withdrawal - within
    eff = deferred_tax / deferred_income
    tax_within = int(within * eff * rate_factor)
    tax_over = int(over * eff)
    return _out(tax_within + tax_over, "확정", ["pension_limit", "pension_rate"],
                {"이연퇴직소득세": deferred_tax, "이연퇴직소득": deferred_income,
                 "평가액": account_value, "연금수령연차": receipt_year, "인출액": withdrawal},
                steps={"연금수령한도": limit, "한도내_인출": within, "한도초과_인출": over,
                       "감면비율": rate_factor, "한도내_세액": tax_within, "한도초과_세액": tax_over})


# ---------- 3. 기한 ----------
def _row(item, due: date | None, base: date, start_label, basis_key, reason=None, exclusive=False):
    if due is None:
        return {"항목": item, "기한": None, "D-day": None, "상태": "보류",
                "기산점": start_label, "근거": BASIS[basis_key], "사유": reason}
    days = (due - base).days
    status = "기한 경과" if (days < 0 or (exclusive and days == 0)) else "진행 중"
    return {"항목": item, "기한": due.isoformat() + (" 전" if exclusive else ""),
            "D-day": f"D-{days}" if days >= 0 else f"D+{-days}", "상태": status,
            "기산점": start_label, "근거": BASIS[basis_key]}


def deadlines(base_date: str, separation_date: str | None, payment_date: str | None,
              first_regional_due: str | None) -> dict:
    base = _d(base_date)
    sep, pay, due = _d(separation_date), _d(payment_date), _d(first_regional_due)
    rows = [
        _row("퇴직금 IRP 이체(과세이연)", pay + timedelta(days=60) if pay else None, base,
             f"퇴직금 지급일 {payment_date}" if pay else "퇴직금 지급일(미입력)", "deferral",
             reason="퇴직금 실제 지급일이 없어 계산하지 않음"),
        _row("건보 임의계속가입 신청", add_months(due, 2) if due else None, base,
             f"첫 지역보험료 납부기한 {first_regional_due}" if due else "첫 지역보험료 납부기한(미입력)",
             "nhis_voluntary", reason="첫 지역보험료 고지서 납부기한이 없어 계산하지 않음", exclusive=True),
        _row("구직급여 수급기간 만료", add_months(sep, 12) if sep else None, base,
             f"이직일 {separation_date} 다음 날" if sep else "이직일(미입력)", "ui_period",
             reason="이직일이 없어 계산하지 않음"),
    ]
    held = [r["항목"] for r in rows if r["상태"] == "보류"]
    return _out(rows, "보류" if held else "확정", ["deferral", "nhis_voluntary", "ui_period"],
                {"기준일": base_date, "이직일": separation_date, "지급일": payment_date,
                 "첫지역보험료납기": first_regional_due}, held_items=held)


# ---------- 4. 건강보험 비교 ----------
def nhis_voluntary(months_insured_in_18: int, avg_monthly_salary: int | None,
                   regional_premium: int | None, voluntary_notice: int | None = None) -> dict:
    eligible = months_insured_in_18 >= 12
    inputs = {"18개월중_직장가입개월": months_insured_in_18, "보수월액평균": avg_monthly_salary,
              "지역보험료_고지액": regional_premium, "임의계속_안내액": voluntary_notice}
    if not eligible:
        return _out(None, "확정", ["nhis_voluntary"], inputs, eligible=False,
                    reason="퇴직 전 18개월 중 직장가입 기간이 1년 미만이라 임의계속가입 불가")
    est = None
    if voluntary_notice is not None:
        vol, vol_status = voluntary_notice, "확정(공단 안내액)"
    elif avg_monthly_salary:
        health = int(avg_monthly_salary * NHIS_RATE * VOLUNTARY_DISCOUNT) // 10 * 10
        ltc = int(health * LTC_RATE / NHIS_RATE) // 10 * 10
        est = {"건강보험료(50%경감)": health, "장기요양보험료(추정)": ltc}
        vol, vol_status = health + ltc, "추정(장기요양 절사 규칙 미확인)"
    else:
        return _out(None, "보류", ["nhis_voluntary"], inputs, eligible=True,
                    reason="보수월액 평균이나 공단 안내액이 필요합니다")
    diff = None if regional_premium is None else regional_premium - vol
    rec = None
    if diff is not None:
        rec = "임의계속가입 신청이 유리" if diff > 0 else "지역가입 유지가 유리"
    return _out(diff, vol_status if regional_premium is not None else "보류",
                ["nhis_voluntary", "nhis_rate"], inputs, eligible=True,
                voluntary_monthly=vol, voluntary_detail=est, regional_monthly=regional_premium,
                monthly_difference=diff, recommendation=rec, max_period_months=36)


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


def pension_income_check(annual_gross_salary: int, months_worked: int,
                         business_income: int = 0, pension_type: str = "조기") -> dict:
    ded = earned_income_deduction(annual_gross_salary)
    earned = annual_gross_salary - ded
    monthly = (earned + business_income) // months_worked
    inputs = {"총급여": annual_gross_salary, "종사개월": months_worked,
              "사업소득금액": business_income, "연금종류": pension_type}
    steps = {"근로소득공제": ded, "근로소득금액": earned, "월평균소득금액": monthly, "A값": A_VALUE_2026}
    if pension_type == "조기":
        stop = monthly > A_VALUE_2026
        return _out("지급정지 대상" if stop else "지급정지 아님", "확정", ["early_pension", "earned_income_deduction"],
                    inputs, steps=steps)
    excess = monthly - A_VALUE_2026
    if excess <= 2_000_000:  # 2026 개정: 초과소득월액 200만 원 이하 구간은 감액 면제(NPS 감액표)
        cut = 0
    elif excess <= 3_000_000:
        cut = 150_000 + (excess - 2_000_000) * 15 // 100
    elif excess <= 4_000_000:
        cut = 300_000 + (excess - 3_000_000) * 20 // 100
    else:
        cut = 500_000 + (excess - 4_000_000) * 25 // 100
    steps["초과소득월액"] = max(excess, 0)
    return _out(cut, "확정", ["early_pension", "earned_income_deduction"], inputs, steps=steps,
                note="감액은 해당 연금액의 1/2을 넘지 않음")


# ---------- 6. 구직급여 ----------
def ui_daily_amount(avg_daily_wage: int) -> dict:
    raw = int(avg_daily_wage * UI_RATE)
    amt = min(max(raw, UI_DAILY_FLOOR), UI_DAILY_CAP)
    applied = "상한" if raw > UI_DAILY_CAP else ("하한" if raw < UI_DAILY_FLOOR else "산식")
    return _out(amt, "확정", ["ui_amount"], {"1일평균임금": avg_daily_wage},
                steps={"기초일액x60%": raw, "적용": applied})


# ---------- 7. 월 현금흐름 ----------
def cashflow_month(month: str, expenses: list[dict], incomes: list[dict]) -> dict:
    """month: 'YYYY-MM'. incomes 항목: {name, amount, date(YYYY-MM-DD, 선택), status('정지'면 제외)}."""
    included, excluded = [], []
    for inc in incomes:
        d = inc.get("date")
        if inc.get("status") in ("정지", "지급정지", "취소"):
            excluded.append({**inc, "제외사유": "지급정지·취소"})
        elif d and not d.startswith(month):
            excluded.append({**inc, "제외사유": f"입금일 {d}이 {month} 밖"})
        else:
            included.append(inc)
    exp_total = sum(int(e["amount"]) for e in expenses)
    inc_total = sum(int(i["amount"]) for i in included)
    gap = exp_total - inc_total
    return _out(gap, "확정", [], {"월": month, "지출": expenses, "수입": incomes},
                summary={"지출합계": exp_total, "수입합계": inc_total,
                         "부족액" if gap > 0 else "여유액": abs(gap)},
                included_incomes=included, excluded_incomes=excluded)


# ---------- 8. 달력 파일 ----------
def export_ics(rows: list[dict], remind_days: int = 7) -> str:
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//retire-transition-manager//KO", "CALSCALE:GREGORIAN"]
    for i, r in enumerate(rows):
        due = r.get("기한") or r.get("due")
        if not due:
            continue
        d = date.fromisoformat(due.split()[0])
        if due.endswith("전"):
            d -= timedelta(days=1)  # '전'이면 하루 앞을 마감으로
        for tag, dd, title in (("due", d, r["항목"] + " 마감"),
                               ("pre", d - timedelta(days=remind_days), r["항목"] + f" 확인(마감 {remind_days}일 전)")):
            lines += ["BEGIN:VEVENT", f"UID:rtm-{i}-{tag}@retire-manager",
                      f"DTSTAMP:20261201T000000Z",
                      f"DTSTART;VALUE=DATE:{dd:%Y%m%d}", f"DTEND;VALUE=DATE:{dd + timedelta(days=1):%Y%m%d}",
                      f"SUMMARY:{title}", f"DESCRIPTION:{r.get('근거', '')}", "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines)
