"""은퇴 전환 매니저 MCP 서버 (Streamable HTTP, 포트 8000, 경로 /mcp)."""
from __future__ import annotations

import os
from datetime import date

from mcp.server.fastmcp import FastMCP

import rules as r

mcp = FastMCP(
    "retire-transition-rules",
    instructions=(
        "한국 퇴직 직후 90일 절차의 세금·건강보험·국민연금·고용보험 계산 도구. "
        "모든 금액은 원 단위 정수, 날짜는 YYYY-MM-DD. 결과의 value/status/basis를 그대로 인용하라."
    ),
    host="0.0.0.0",
    port=int(os.environ.get("PORT", "8000")),
    stateless_http=True,
    json_response=True,
)


@mcp.tool()
def retirement_tax(retirement_pay: int, service_years: int | None = None,
                   hire_date: str | None = None, retire_date: str | None = None,
                   excluded_months: int = 0, irp_transfer: int = 0) -> dict:
    """퇴직소득세(일시금)를 단계별로 계산한다. 근속연수 또는 입사일·퇴사일 중 하나가 필요.
    irp_transfer(연금계좌 이체액)를 주면 과세이연되는 세액도 함께 계산한다."""
    if service_years is None:
        if not (hire_date and retire_date):
            return {"status": "보류", "reason": "근속연수 또는 입사일·퇴사일이 필요합니다",
                    "rules_version": r.RULES_VERSION}
        service_years = r.service_years(date.fromisoformat(hire_date),
                                        date.fromisoformat(retire_date), excluded_months)
    out = r.retirement_tax(retirement_pay, service_years)
    if irp_transfer:
        out["deferral"] = r.deferral(out["steps"]["산출세액_국세"], retirement_pay, irp_transfer)
    return out


@mcp.tool()
def pension_withdrawal_tax(deferred_tax: int, deferred_income: int, account_value: int,
                           receipt_year: int, withdrawal: int) -> dict:
    """IRP 등 연금계좌에서 이연퇴직소득을 연금으로 인출할 때의 세액.
    연금수령한도(평가액/(11-연차)×120%) 안은 70%(10년 이하)·60%(10년 초과)·50%(20년 초과) 세율."""
    return r.pension_withdrawal_tax(deferred_tax, deferred_income, account_value, receipt_year, withdrawal)


@mcp.tool()
def deadlines(base_date: str, separation_date: str | None = None, payment_date: str | None = None,
              first_regional_due: str | None = None) -> dict:
    """기준일(base_date) 기준 기관별 마감표: 과세이연(퇴직금 지급일+60일), 건보 임의계속가입
    (첫 지역보험료 납부기한+2개월 전), 구직급여 수급기간(이직 다음 날부터 12개월).
    기산일이 없는 행만 '보류'로 둔다. base_date는 반드시 사용자 입력값을 쓴다."""
    return r.deadlines(base_date, separation_date, payment_date, first_regional_due)


@mcp.tool()
def nhis_compare(months_insured_in_18: int, regional_premium: int | None = None,
                 avg_monthly_salary: int | None = None, voluntary_notice: int | None = None) -> dict:
    """건강보험 지역가입 고지액과 임의계속가입 보험료를 비교한다.
    자격: 퇴직 전 18개월 중 직장가입 12개월 이상. 공단 안내액(voluntary_notice)이 있으면 우선 사용,
    없으면 보수월액 평균×7.19%×50% + 장기요양(추정)으로 계산."""
    return r.nhis_voluntary(months_insured_in_18, avg_monthly_salary, regional_premium, voluntary_notice)


@mcp.tool()
def pension_income_check(annual_gross_salary: int, months_worked: int, business_income: int = 0,
                         pension_type: str = "조기") -> dict:
    """재취업 소득이 국민연금에 주는 영향. pension_type='조기'면 월평균소득금액이 A값(3,193,511원)을
    넘을 때 지급정지, '정상'이면 재직자 감액액(월)을 계산한다. 월급이 아니라 근로소득금액 기준."""
    return r.pension_income_check(annual_gross_salary, months_worked, business_income, pension_type)


@mcp.tool()
def unemployment_daily_amount(avg_daily_wage: int) -> dict:
    """구직급여 1일 지급액: 이직 전 1일 평균임금×60%, 상한 68,100원·하한 66,048원(2026)."""
    return r.ui_daily_amount(avg_daily_wage)


@mcp.tool()
def cashflow_month(month: str, expenses: list[dict], incomes: list[dict]) -> dict:
    """월별 생활비 부족액(+) 또는 여유액(-). month='YYYY-MM'.
    expenses: [{name, amount}], incomes: [{name, amount, date(YYYY-MM-DD), status}].
    status가 '정지'면 제외하고, 입금일이 그 달 밖이면 제외한다."""
    return r.cashflow_month(month, expenses, incomes)


@mcp.tool()
def export_ics(rows: list[dict], remind_days: int = 7) -> dict:
    """deadlines 결과의 행 목록으로 iCalendar(.ics) 텍스트를 만든다(마감일과 사전 확인일)."""
    return {"filename": "일정.ics", "content": r.export_ics(rows, remind_days),
            "rules_version": r.RULES_VERSION}


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
