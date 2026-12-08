"""법·고시 변경 감시: 공식 페이지에 지금 쓰는 값이 그대로 있는지 확인한다.
값이 페이지에서 사라지면 '변경 의심'으로 보고한다(개정·새 고시 가능성). 주 1회 실행 권장.
python check_sources.py  → 종료코드 0: 모두 그대로, 1: 변경 의심 있음, 2: 페이지를 못 읽음."""
import re
import sys
import urllib.request

# (항목, URL, 페이지에 있어야 할 값들)
WATCH = [
    ("구직급여 상한", "https://www.moel.go.kr/news/enews/report/enewsView.do?news_seq=18736", ["68,100"]),
    ("건강보험료율 2027", "https://www.korea.kr/policy/civilView.do?newsId=156780681", ["7.19"]),
    ("장기요양보험료율 2027", "https://www.korea.kr/news/policyNewsView.do?newsId=148974757", ["0.9994"]),
    ("2027 최저임금", "https://www.minimumwage.go.kr/minWage/policy/decisionMain.do", ["10,700"]),
    ("국민연금 A값", "https://www.nps.or.kr/pnsinfo/ntpsklg/getOHAF0048M0.do?tab=tab2", ["3,193,511"]),
    ("조기노령연금 지급정지 기준", "https://www.nps.or.kr/pnsinfo/ntpsklg/getOHAF0056M0.do", ["3,193,511"]),
    ("과세이연 60일", "https://www.nts.go.kr/nts/cm/cntnts/cntntsView.do?cntntsId=7882&mi=6602", ["60일"]),
    ("임의계속 50% 경감고시", "https://www.nhis.or.kr/lm/lmxsrv/law/lawFullContent.do?SEQ=1400", ["100분의 50"]),
]


def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (rules-watch)"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read()
    for enc in ("utf-8", "euc-kr"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def main() -> int:
    worst = 0
    for name, url, values in WATCH:
        try:
            text = re.sub(r"\s+", " ", fetch(url))
        except Exception as e:  # noqa: BLE001 - 네트워크 오류는 결과로 보고
            print(f"[읽기 실패] {name}: {type(e).__name__} {url}")
            worst = max(worst, 2)
            continue
        missing = [v for v in values if v not in text]
        if missing:
            print(f"[변경 의심] {name}: 페이지에 {missing} 없음 → 개정 여부 확인 {url}")
            worst = max(worst, 1)
        else:
            print(f"[그대로] {name}: {values}")
    return worst


if __name__ == "__main__":
    sys.exit(main())
