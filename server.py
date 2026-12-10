"""은퇴 전환 매니저 MCP 서버 (Streamable HTTP, 포트 8000, 경로 /mcp)."""
from __future__ import annotations

import functools
import logging
import os
from datetime import date
from typing import TypedDict

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

import rules as r

mcp = FastMCP(
    "retire-transition-rules",
    instructions=(
        "한국 퇴직 직후 90일 절차의 세금·건강보험·국민연금·고용보험 계산 도구. "
        "모든 금액은 원 단위 정수, 날짜는 YYYY-MM-DD. 결과는 value(값), status(확정/보류/추정), basis(법령 근거)로 구성된다."
    ),
    host="0.0.0.0",
    port=int(os.environ.get("PORT", "8000")),
    stateless_http=True,
    json_response=True,
)


log = logging.getLogger("retire-rules")

# 모든 도구는 순수 계산: 외부 호출·저장·변경 없음, 같은 입력이면 같은 결과.
PURE = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)


def safe(fn):
    """입력 오류는 '보류'와 이유로 돌려준다. 예상 못 한 오류도 도구 실패 대신 보류로 남긴다."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except r.InputError as e:
            return r.held(str(e), {})
        except Exception as e:  # noqa: BLE001 - 판정 불가를 숨기지 않고 보류로 노출
            log.exception("tool %s failed", fn.__name__)
            return r.held("계산 중 예상하지 못한 오류가 났습니다. 입력값의 형식(날짜 YYYY-MM-DD, 금액은 원 단위 정수)을 확인해 주세요", {})
    return wrapper


@mcp.tool(annotations=PURE)
@safe
def retirement_tax(retirement_pay: int, service_years: float | None = None,
                   hire_date: str | None = None, retire_date: str | None = None,
                   excluded_months: int = 0, irp_transfer: int = 0, withheld_before_transfer: bool = False,
                   payment_date: str | None = None, transfer_date: str | None = None) -> dict:
    """퇴직소득세(일시금)를 단계별로 계산한다. 근속연수 또는 입사일·퇴사일 중 하나가 필요.
    irp_transfer(연금계좌 이체액)를 주면 과세이연되는 세액도 함께 계산한다.
    withheld_before_transfer=True는 세금을 떼고 일반 계좌로 받은 뒤 IRP로 옮긴 경우(환급, 분모=퇴직급여-원천징수 국세).
    payment_date(퇴직금 지급일)·transfer_date(IRP 입금일)를 주면 60일 안인지 확인한다."""
    if service_years is None:
        if not (hire_date and retire_date):
            return {"status": "보류", "reason": "근속연수 또는 입사일·퇴사일이 필요합니다",
                    "rules_version": r.RULES_VERSION}
        service_years = r.service_years(r.parse_date(hire_date, "입사일"),
                                        r.parse_date(retire_date, "퇴사일"), excluded_months)
    out = r.retirement_tax(retirement_pay, service_years)
    if irp_transfer:
        out["deferral"] = r.deferral(out["steps"]["산출세액_국세"], retirement_pay, irp_transfer,
                                     withheld_before_transfer, payment_date, transfer_date)
    return out


@mcp.tool(annotations=PURE)
@safe
def pension_withdrawal_tax(deferred_tax: int, deferred_income: int, account_value: int,
                           receipt_year: int, withdrawal: int,
                           actual_receipt_years: int | None = None) -> dict:
    """IRP 등 연금계좌에서 이연퇴직소득을 연금으로 인출할 때의 세액.
    연금수령한도(평가액/(11-연차)×120%) 안은 70%(10년 이하)·60%(10년 초과)·50%(20년 초과) 세율."""
    return r.pension_withdrawal_tax(deferred_tax, deferred_income, account_value, receipt_year, withdrawal,
                                    actual_receipt_years)


@mcp.tool(annotations=PURE)
@safe
def deadlines(base_date: str, separation_date: str | None = None, payment_date: str | None = None,
              first_regional_due: str | None = None) -> dict:
    """기준일(base_date) 기준 기관별 마감표: 과세이연(퇴직금 지급일+60일), 건보 임의계속가입
    (첫 지역보험료 납부기한+2개월), 구직급여 수급기간(이직 다음 날부터 12개월).
    기산일이 없는 행만 '보류'로 둔다. 기한이 주말·공휴일이면 '권장처리일'(직전 영업일)을 함께 준다. base_date는 계산 기준일."""
    return r.deadlines(base_date, separation_date, payment_date, first_regional_due)


@mcp.tool(annotations=PURE)
@safe
def nhis_compare(months_insured_in_18: float, regional_premium: int | None = None,
                 avg_monthly_salary: int | None = None, voluntary_notice: int | None = None) -> dict:
    """건강보험 지역가입 고지액과 임의계속가입 보험료를 비교한다.
    자격: 퇴직 전 18개월 중 직장가입 12개월 이상. 공단 안내액(voluntary_notice)이 있으면 우선 사용,
    없으면 보수월액 평균×7.19%×50% + 장기요양(추정)으로 계산."""
    return r.nhis_voluntary(months_insured_in_18, avg_monthly_salary, regional_premium, voluntary_notice)


@mcp.tool(annotations=PURE)
@safe
def pension_income_check(annual_gross_salary: int, months_worked: float, business_income: int = 0,
                         pension_type: str = "조기", monthly_pension: int | None = None) -> dict:
    """재취업 소득이 국민연금에 주는 영향. pension_type='조기'면 월평균소득금액이 A값(3,193,511원)을
    넘을 때 지급정지, '정상'이면 재직자 감액액(월)을 계산한다. 월급이 아니라 근로소득금액 기준.
    monthly_pension(월 노령연금액)을 주면 감액을 연금액의 1/2 한도로 자른다."""
    return r.pension_income_check(annual_gross_salary, months_worked, business_income, pension_type, monthly_pension)


@mcp.tool(annotations=PURE)
@safe
def unemployment_benefit(avg_daily_wage: int | None = None, age_at_separation: int | None = None,
                         insured_years: float | None = None, disabled: bool = False,
                         separation_date: str | None = None, daily_hours: float | None = None) -> dict:
    """구직급여: 1일 지급액(이직 전 1일 평균임금×60%, 상한 68,100원·하한 66,048원)과
    소정급여일수(이직일 나이 50세 이상/장애인 여부 × 피보험기간, 120~270일).
    이직일(separation_date)을 주면 그해 기준값을 쓴다(2027.1.1 이후 이직은 하한 68,480원).
    daily_hours(이직 전 1일 소정근로시간, 8 미만 단시간, 4.5처럼 소수 가능)를 주면 하한을 최저임금×시간×80%로 계산한다."""
    return r.ui_benefit(avg_daily_wage, age_at_separation, insured_years, disabled, separation_date, daily_hours)


@mcp.tool(annotations=PURE)
@safe
def rules_check(base_date: str, event_dates: list[str] | None = None) -> dict:
    """법·고시 변경 점검. 기준일과 사건 날짜(퇴직일·이직일·퇴직금 지급일 등)를 넣으면 이 도구가 쓰는
    기준값(최저임금 연동 구직급여 하한·상한, 건강·장기요양 보험료율, 국민연금 A값, 퇴직소득 공제표, 연금수령 세율, 공휴일 표)마다
    적용기간과 상태(적용 중/다음 값 공표됨/개정 예정/갱신 확인 필요)와 공식 출처를 돌려준다.
    flagged는 '적용 중'이 아닌 항목 목록이다."""
    return r.rules_check(base_date, event_dates)


@mcp.tool(annotations=PURE)
@safe
def severance_pay(hire_date: str, last_work_date: str, wages_3m: int, annual_bonus: int = 0,
                  annual_leave_pay: int = 0, ordinary_daily_wage: int | None = None,
                  weekly_hours: float | None = None, plan: str = "퇴직금",
                  excluded_period: bool = False) -> dict:
    """법정 퇴직금 추정. 퇴직금 액수를 모를 때 쓴다.
    hire_date 입사일, last_work_date 근로관계 마지막 날(퇴직일은 그 다음 날), wages_3m 퇴직 전 3개월 임금총액(세전, 따로 넣을 상여·연차수당은 빼고),
    annual_bonus 직전 1년 상여금 총액, annual_leave_pay 직전 1년 연차수당(둘 다 3/12만 더함),
    ordinary_daily_wage 1일 통상임금(평균임금보다 크면 대체), weekly_hours 1주 소정근로시간,
    plan '퇴직금'·'DB'·'DC'. excluded_period=True(퇴직 전 3개월에 육아휴직·출산휴가·휴업 등)면 보류. 1년 미만·주 15시간 미만·DC형은 '해당 없음'. 결과 value를 retirement_tax의 retirement_pay로 넘길 수 있다."""
    return r.severance_pay(hire_date, last_work_date, wages_3m, annual_bonus, annual_leave_pay,
                           ordinary_daily_wage, weekly_hours, plan, excluded_period)


@mcp.tool(annotations=PURE)
@safe
def pension_timing(normal_monthly: int, shift_months: int, birth_year: int | None = None) -> dict:
    """국민연금 받는 시기 비교. normal_monthly 정상 노령연금 예상 월액(부양가족연금액을 뺀 기본 노령연금액),
    shift_months 앞당김은 음수(-1~-60, 조기노령연금 1개월당 0.5% 감액), 늦춤은 양수(1~60, 전액 연기 1개월당 0.6% 가산).
    조정 월액과, 정상 개시월부터 센 누적 수령액 역전 시점(손익분기)을 돌려준다. birth_year를 주면 개시 나이와 손익분기 나이도 준다."""
    return r.pension_timing(normal_monthly, shift_months, birth_year)


# 목록 항목은 속성을 명시해야 한다. 속성 없는 object 스키마는 Builder 호출 계층에서 {}로 비워진다.
class Expense(TypedDict):
    name: str
    amount: int


class Income(TypedDict, total=False):
    name: str
    amount: int
    date: str
    status: str


class DeadlineRow(TypedDict, total=False):
    항목: str
    기한: str
    권장처리일: str
    근거: str


@mcp.tool(annotations=PURE)
@safe
def cashflow_month(month: str, expenses: list[Expense], incomes: list[Income]) -> dict:
    """월별 생활비 부족액(+) 또는 여유액(-). month='YYYY-MM'.
    expenses: [{name, amount}], incomes: [{name, amount, date(YYYY-MM-DD), status}].
    status가 '정지'면 제외하고, '미정'(들어오는 달을 모름)도 제외하며, 입금일이 그 달 밖이면 제외한다."""
    return r.cashflow_month(month, expenses, incomes)


@mcp.tool(annotations=PURE)
@safe
def export_ics(rows: list[DeadlineRow], remind_days: int = 7) -> dict:
    """deadlines 결과의 value(행 목록)를 그대로 넣으면 iCalendar(.ics) 텍스트를 만든다(권장처리일과 7일 전 준비일)."""
    return {"filename": "일정.ics", "content": r.export_ics(rows, remind_days),
            "rules_version": r.RULES_VERSION}


def _inline_refs(schema: dict) -> dict:
    """$ref를 풀어 넣는다. 호출 계층이 $defs를 해석하지 못해도 항목 속성이 남도록."""
    defs = schema.pop("$defs", {})

    def walk(node):
        if isinstance(node, dict):
            ref = node.get("$ref", "")
            if ref.startswith("#/$defs/"):
                return walk(dict(defs[ref.split("/")[-1]]))
            return {k: walk(v) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    return walk(schema)


for _tool in mcp._tool_manager.list_tools():
    _tool.parameters = _inline_refs(_tool.parameters)


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
