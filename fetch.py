# 기업마당(bizinfo) 지원사업 공고 목록을 등록일 최신순으로 받아
# 최근 7일 치를 data/YYYY-MM-DD.json (그날 등록 공고 배열)로 저장한다.
# 표준 라이브러리 + curl 만 쓴다. 한 쪽이라도 받기에 실패하면 아무 파일도 쓰지 않고 오류로 끝난다.
import datetime, html, json, os, re, subprocess, sys

BASE = "https://www.bizinfo.go.kr"
LIST = BASE + "/sii/siia/selectSIIA200View.do?rows={rows}&cpage={page}"
DETAIL = BASE + "/sii/siia/selectSIIA200Detail.do?pblancId={id}"
ROWS, MAX_PAGES, DAYS = 100, 10, 7
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
KST = datetime.timezone(datetime.timedelta(hours=9))


def clean(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def get(url):
    r = subprocess.run(["curl", "-sS", "-L", "--fail", "-m", "60", "--retry", "2",
                        "-A", "Mozilla/5.0", url], capture_output=True)
    if r.returncode:
        raise RuntimeError(f"{url}: curl {r.returncode} {r.stderr.decode('utf-8', 'replace').strip()[:200]}")
    return r.stdout.decode("utf-8", "replace")


def parse(page):
    """목록 페이지에서 공고 행을 뽑는다. 표 머리(8칸) 순서:
    번호, 지원분야, 지원사업명, 신청기간, 소관부처·지자체, 사업수행기관, 등록일, 조회수"""
    m = re.search(r"<tbody>(.*?)</tbody>", page, re.S)
    if not m:
        raise RuntimeError("목록 표(tbody)를 찾지 못함")
    rows = []
    for tr in re.findall(r"<tr>(.*?)</tr>", m.group(1), re.S):
        td = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)
        pid = re.search(r"pblancId=(PBLN_\d+)", tr)
        if len(td) < 8 or not pid:
            raise RuntimeError(f"행 구조가 예상과 다름: {clean(tr)[:100]}")
        reg = clean(td[6])
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", reg):
            raise RuntimeError(f"등록일 형식 이상: {reg!r}")
        rows.append({"id": pid.group(1), "field": clean(td[1]), "title": clean(td[2]),
                     "period": clean(td[3]), "org": clean(td[4]), "agency": clean(td[5]),
                     "reg": reg, "url": DETAIL.format(id=pid.group(1))})
    return rows


def main():
    today = datetime.datetime.now(KST).date()
    cutoff = (today - datetime.timedelta(days=DAYS - 1)).isoformat()
    items, seen_dates, first_len = {}, [], None
    for page in range(1, MAX_PAGES + 1):
        rows = parse(get(LIST.format(rows=ROWS, page=page)))  # 실패하면 예외로 끝난다
        first_len = first_len or len(rows)
        print(f"page {page}: {len(rows)} rows, reg {rows[-1]['reg'] if rows else '-'}..{rows[0]['reg'] if rows else '-'}")
        for r in rows:
            items.setdefault(r["id"], r)
            seen_dates.append(r["reg"])
        if not rows or rows[-1]["reg"] < cutoff:
            break
    if not items:
        raise RuntimeError("공고를 하나도 받지 못함")
    oldest = min(seen_dates)
    reached_end = not rows or len(rows) < first_len
    by_day = {}
    for r in items.values():
        by_day.setdefault(r["reg"], []).append(r)
    # 받은 범위 안에서 등록 공고가 없는 날(주말 등)은 빈 배열 파일로 남긴다
    for n in range(DAYS):
        d = (today - datetime.timedelta(days=n)).isoformat()
        if d > oldest or reached_end:
            by_day.setdefault(d, [])
    os.makedirs(OUT, exist_ok=True)
    for day in sorted(by_day, reverse=True):
        if day < cutoff:
            continue
        if day == oldest and not reached_end:
            print(f"{day}: 목록 끝까지 받지 못해 일부만 있음 -> 쓰지 않음 ({len(by_day[day])}건 확인)")
            continue
        path = os.path.join(OUT, f"{day}.json")
        merged = {}
        if os.path.exists(path):  # 마감되어 목록에서 빠진 공고도 남겨 둔다
            with open(path, encoding="utf-8") as f:
                merged = {x["id"]: x for x in json.load(f)}
        merged.update({x["id"]: x for x in by_day[day]})
        text = json.dumps(sorted(merged.values(), key=lambda x: x["id"], reverse=True),
                          ensure_ascii=False, indent=1) + "\n"
        old = open(path, encoding="utf-8").read() if os.path.exists(path) else None
        if text != old:
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        print(f"{day}: {len(merged)}건 {'변경' if text != old else '그대로'}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"오류: {e}", file=sys.stderr)
        sys.exit(1)
