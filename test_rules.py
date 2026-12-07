"""정답표 검증. 배포 전에 `python test_rules.py`가 통과해야 한다."""
from datetime import date

import rules as r


def test_nts_official_example():
    # 국세청 공식 예시: 2004-01-01~2023-12-31(20년), 1억 원 -> 산출세액 1,120,000원
    yrs = r.service_years(date(2004, 1, 1), date(2023, 12, 31))
    assert yrs == 20
    t = r.retirement_tax(100_000_000, yrs)["steps"]
    assert t["근속연수공제"] == 40_000_000
    assert t["환산급여"] == 36_000_000
    assert t["환산급여공제"] == 24_800_000
    assert t["과세표준"] == 11_200_000
    assert t["환산산출세액"] == 672_000
    assert t["산출세액_국세"] == 1_120_000


def test_service_years_rounding():
    assert r.service_years(date(1996, 10, 1), date(2026, 9, 30)) == 30
    assert r.service_years(date(1996, 10, 1), date(2026, 10, 1)) == 31  # 하루 넘으면 올림


def test_main_turn1_tax_and_deferral():
    t = r.retirement_tax(200_000_000, 30)["steps"]
    assert (t["근속연수공제"], t["환산급여"], t["환산급여공제"], t["과세표준"]) == (70_000_000, 52_000_000, 34_400_000, 17_600_000)
    assert t["산출세액_국세"] == 3_450_000
    assert t["합계"] == 3_795_000
    d = r.deadlines("2026-11-25", "2026-09-30", "2026-10-01", None)["value"]
    assert d[0]["기한"] == "2026-11-30" and d[0]["D-day"] == "D-5" and d[0]["상태"] == "진행 중"


def test_irp_deferral_and_pension_tax():
    d = r.deferral(1_120_000, 100_000_000, 60_000_000)["steps"]
    assert d["이연퇴직소득세"] == 672_000 and d["확정_국세"] == 448_000
    p = r.pension_withdrawal_tax(672_000, 60_000_000, 60_000_000, 1, 10_000_000)["steps"]
    assert p["연금수령한도"] == 7_200_000
    assert p["한도내_세액"] == 56_448 and p["한도초과_세액"] == 31_360


def test_main_turn2_nhis():
    d = r.deadlines("2026-11-25", "2026-09-30", "2026-10-01", "2026-11-10")["value"]
    assert d[1]["기한"] == "2027-01-10 전" and d[1]["D-day"] == "D-46"
    assert d[2]["기한"] == "2027-09-30"
    n = r.nhis_voluntary(15, 3_000_000, 186_000)
    assert n["eligible"] and n["voluntary_detail"]["건강보험료(50%경감)"] == 107_850
    assert n["voluntary_monthly"] == 107_850 + 14_170
    assert n["monthly_difference"] == 186_000 - 122_020
    assert r.nhis_voluntary(11, 3_000_000, 186_000)["eligible"] is False


def _dec(pension_status=None, family=None):
    inc = [{"name": "조기노령연금", "amount": 1_000_000, "date": "2026-12-25"},
           {"name": "기타수입", "amount": 400_000, "date": "2026-12-10"},
           {"name": "사업대금", "amount": 2_000_000, "date": "2027-01-15"}]
    if pension_status:
        inc[0] = {**inc[0], "status": pension_status}
    if family:
        inc.append({"name": "가족지원", "amount": family, "date": "2026-12-20"})
    exp = [{"name": "생활비", "amount": 1_800_000}, {"name": "건강보험료(임의계속)", "amount": 122_020}]
    return r.cashflow_month("2026-12", exp, inc)["value"]


def test_main_turns_3_to_5_cashflow():
    assert _dec() == 522_020
    assert _dec("정지") == 1_522_020
    assert _dec("정지", 1_600_000) == -77_980


def test_scenario3_missing_payment_holds_only_that_row():
    out = r.deadlines("2026-12-01", "2026-09-30", None, "2026-11-10")
    rows = out["value"]
    assert rows[0]["상태"] == "보류" and out["held_items"] == ["퇴직금 IRP 이체(과세이연)"]
    assert rows[1]["기한"] == "2027-01-10 전" and rows[2]["상태"] == "진행 중"


def test_deadline_passed():
    rows = r.deadlines("2026-12-01", "2026-09-30", "2026-10-01", "2026-11-10")["value"]
    assert rows[0]["상태"] == "기한 경과" and rows[0]["D-day"] == "D+1"


def test_pension_income():
    a = r.pension_income_check(30_000_000, 12)
    assert a["steps"]["월평균소득금액"] == 1_687_500 and a["value"] == "지급정지 아님"
    b = r.pension_income_check(60_000_000, 12)
    assert b["steps"]["월평균소득금액"] == 3_937_500 and b["value"] == "지급정지 대상"
    # NPS 공표 환산값 역검증: 총급여 50,602,244원이 조기연금 정지선(A값)
    assert r.pension_income_check(50_602_244, 12)["value"] == "지급정지 아님"
    assert r.pension_income_check(50_602_256, 12)["value"] == "지급정지 대상"
    assert r.pension_income_check(60_000_000, 12, pension_type="정상")["value"] == 0
    assert r.pension_income_check(80_000_000, 12, pension_type="정상")["value"] == 199_098


def test_ui_amount():
    assert r.ui_daily_amount(150_000)["value"] == 68_100
    assert r.ui_daily_amount(60_000)["value"] == 66_048


def test_ics():
    rows = r.deadlines("2026-11-25", "2026-09-30", "2026-10-01", "2026-11-10")["value"]
    ics = r.export_ics(rows)
    assert "DTSTART;VALUE=DATE:20261130" in ics and "DTSTART;VALUE=DATE:20270109" in ics
    assert ics.count("BEGIN:VEVENT") == 6


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
