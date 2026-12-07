# retire-transition-rules (MCP)

은퇴 전환 매니저의 계산 도구 서버. 한국 퇴직 직후 90일의 세금·건강보험·국민연금·고용보험 마감과 금액을 결정론적으로 계산한다(2026년 기준).

- 전송: Streamable HTTP, `0.0.0.0:8000/mcp`, stateless
- 검증: `python test_rules.py` (국세청 공식 예시 1억 원·20년 → 1,120,000원 재현 포함). Docker 빌드 중에도 실행된다.
- 도구: retirement_tax, pension_withdrawal_tax, deadlines, nhis_compare, pension_income_check, unemployment_daily_amount, cashflow_month, export_ics
- 데이터: 개인 정보 없음. 공식 기준값(국세청·국민건강보험공단·국민연금공단·고용보험법)만 사용.
- 면책: 공식 산식에 따른 모의계산이며 최종 세액·보험료는 각 기관 결정에 따릅니다.
