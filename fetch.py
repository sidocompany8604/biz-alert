# 지원사업 공고 수집기. 세 출처(기업마당, K-Startup, 소상공인24)의 목록을 받아
# 처음 본 공고만 "다음 알림 묶음" data/new/YYYY-MM-DD.json 에 쌓는다.
# 같은 이름의 .txt 는 그 json 을 알림이 그대로 읽을 수 있게 풀어 쓴 글이다.
# 이미 본 공고는 data/seen.json 에 출처별로 id -> 등록일 로 적어 둔다.
# 표준 라이브러리 + curl 만 쓴다. 한 출처가 실패해도 나머지는 저장하고, 실패는 묶음 파일에 남긴다.
#
# 시험용 환경변수
#   BIZ_NOW  : "지금 시각" 바꿔 넣기 (예: 2026-12-31T08:19:00+09:00, 시간대가 없으면 한국 시간)
#   BIZ_FAKE : 폴더 경로. 그 안의 <출처>.json(항목 배열 또는 {"error": "..."})을 사이트 대신 읽는다.
import datetime, html, json, os, re, subprocess, sys

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
NEW = os.path.join(DATA, "new")
SEEN = os.path.join(DATA, "seen.json")
KST = datetime.timezone(datetime.timedelta(hours=9))
SOURCES = ["기업마당", "K-Startup", "소상공인24"]
CUTOFF_HM = (7, 40)    # 이 시각 전에 시작한 실행은 오늘 묶음, 뒤면 내일 묶음 (알림은 07:50)
NEW_DAYS = 14          # 등록일이 묶음 날짜 기준 14일 이내여야 "새 공고"
KEEP_DAYS = 45         # seen 에서 등록일이 45일 넘은 것만 지운다
SEED_CUTOFF = "2026-12-28"  # 첫 수집 때 K-Startup·소상공인24 에서 이 날 이하 등록분은 조용히 seen 으로
STALE_HOURS = 3       # 바뀐 게 없어도 묶음의 성공 시각이 이만큼 낡으면 갱신해 쓴다
BIZ_MAX_PAGES = 30     # 기업마당 쪽 수 한도 (한 쪽 15건쯤, 14일 창은 20쪽쯤)
KS_MAX_PAGES = 20      # K-Startup 탭별 쪽 수 한도
LEGACY_DAYS = 7       # 예전 방식 날짜 파일 data/YYYY-MM-DD.json (기업마당만)


def clean(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", str(s or "")))).strip()


def tkey(title):
    return re.sub(r"\s+", "", title or "")


def curl(url, *extra, timeout=40, tries=1):
    err = ""
    for _ in range(tries):
        r = subprocess.run(["curl", "-sS", "-L", "--fail", "-m", str(timeout), "-A", "Mozilla/5.0", *extra, url],
                           capture_output=True)
        if r.returncode == 0:
            return r.stdout.decode("utf-8", "replace")
        err = f"curl {r.returncode} {r.stderr.decode('utf-8', 'replace').strip()[:150]}"
    raise RuntimeError(f"{url.split('/')[2]}: {err}")


# ---------- 출처별 수집: (항목 목록, 오류 문자열) 을 돌려준다. 오류가 있어도 받은 만큼은 돌려준다 ----------

BIZ = "https://www.bizinfo.go.kr"
BIZ_LIST = BIZ + "/sii/siia/selectSIIA200View.do?rows=100&cpage={page}"
BIZ_DETAIL = BIZ + "/sii/siia/selectSIIA200Detail.do?pblancId={id}"


def biz_parse(page):
    """목록 표 칸 순서: 번호, 지원분야, 지원사업명, 신청기간, 소관부처·지자체, 사업수행기관, 등록일, 조회수"""
    m = re.search(r"<tbody>(.*?)</tbody>", page, re.S)
    if not m:
        raise RuntimeError("기업마당 목록 표(tbody)를 찾지 못함")
    rows = []
    for tr in re.findall(r"<tr>(.*?)</tr>", m.group(1), re.S):
        td = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)
        pid = re.search(r"pblancId=(PBLN_\d+)", tr)
        if len(td) < 8 or not pid:
            raise RuntimeError(f"기업마당 행 구조가 예상과 다름: {clean(tr)[:100]}")
        reg = clean(td[6])
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", reg):
            raise RuntimeError(f"기업마당 등록일 형식 이상: {reg!r}")
        rows.append({"id": pid.group(1), "field": clean(td[1]), "title": clean(td[2]), "period": clean(td[3]),
                     "org": clean(td[4]), "agency": clean(td[5]), "reg": reg, "url": BIZ_DETAIL.format(id=pid.group(1))})
    return rows


def biz_page(page):
    fake = os.environ.get("BIZ_FAKE") and os.path.join(os.environ["BIZ_FAKE"], "기업마당_pages.json")
    if fake:  # 시험용: 쪽 배열. {"error": ...} 인 쪽은 접속 실패로 친다
        pages = load(fake, [])
        pg = pages[page - 1] if page <= len(pages) else []
        if isinstance(pg, dict):
            raise RuntimeError(pg["error"])
        return pg
    # 접속이 안 되는 러너가 있어 짧게 시도하고 넘어간다 (다음 시간 실행이 다시 시도)
    return biz_parse(curl(BIZ_LIST.format(page=page), "--connect-timeout", "20", timeout=25, tries=3 if page == 1 else 2))


def fetch_bizinfo(cutoff, info):
    """full 이면 등록일 창(cutoff) 끝까지 훑고, 아니면 id가 모두 seen 인 쪽이 연속 2번 나오면 멈춘다."""
    items, err = {}, ""
    info["reached_end"], info["oldest"], info["full_done"] = False, None, False
    full, known = info.get("full", True), info.get("known", set())
    first_len, all_known = None, 0
    for page in range(1, BIZ_MAX_PAGES + 1):
        try:
            rows = biz_page(page)
        except Exception as e:
            err = f"{page}쪽: {e}"
            break
        first_len = first_len or len(rows)
        for r in rows:
            items.setdefault(r["id"], r)
        if rows:
            info["oldest"] = min(info["oldest"] or "9", rows[-1]["reg"])
        if not rows or len(rows) < first_len:
            info["reached_end"] = info["full_done"] = True
            break
        if rows[-1]["reg"] < cutoff:  # 등록일 창 밖 -> 정상 종료
            info["full_done"] = True
            break
        all_known = all_known + 1 if all(r["id"] in known for r in rows) else 0
        if not full and all_known >= 2:  # 이미 본 쪽이 연속 2번 -> 정상 종료
            break
    else:
        info["warn"] = f"일부만 받음({BIZ_MAX_PAGES}쪽 한도)"
    info["pages"] = page
    out = [dict(r, org="/".join(filter(None, [r["org"], r.get("agency", "")]))) for r in items.values()]
    for x in out:
        x.pop("agency", None)
    info["rows"] = list(items.values())
    return out, err


KS = "https://www.k-startup.go.kr/web/contents/bizpbanc-ongoing.do"


def fetch_kstartup(cutoff, info):
    out, errs = {}, []
    for cls in ("PBC010", "PBC020"):
        try:
            for p in range(1, KS_MAX_PAGES + 1):
                t = curl(f"{KS}?page={p}&pbancClssCd={cls}")
                i = t.find('id="bizPbancList"')
                blocks = re.split(r'<li class="notice">', t[i:])[1:] if i > 0 else []
                if not blocks:
                    if p == 1:
                        raise RuntimeError(f"{cls} 목록을 찾지 못함")
                    break
                regs = []
                for it in blocks:
                    m = re.search(r"go_view\((\d+)\)", it)
                    d = re.search(r"등록일자\s*(\d{4}-\d{2}-\d{2})", it)
                    if not (m and d):
                        continue
                    regs.append(d.group(1))
                    f = [clean(x) for x in re.findall(r'<span class="flag[^"]*">(.*?)</span>', it, re.S)]
                    f = [x for x in f if not re.fullmatch(r"D-\d+|오늘마감|마감임박", x)]
                    lst = [clean(x) for x in re.findall(r'<span class="list">(.*?)</span>', it, re.S)]
                    tt = re.search(r'<p class="tit">(.*?)</p>', it, re.S)
                    s = re.search(r"시작일자\s*([\d-]+)", it)
                    e = re.search(r"마감일자\s*([\d-]+)", it)
                    out[m.group(1)] = {"id": m.group(1), "field": "/".join(f[:2]), "title": clean(tt.group(1)) if tt else "",
                                       "org": lst[1] if len(lst) > 1 and "일자" not in lst[1] else "",
                                       "period": f"{s.group(1) if s else '미정'} ~ {e.group(1) if e else '미정'}",
                                       "reg": d.group(1), "url": f"{KS}?schM=view&pbancSn={m.group(1)}"}
                if not regs and p == 1:
                    raise RuntimeError(f"{cls} 목록에서 공고를 읽지 못함")
                if not regs or max(regs) < cutoff:
                    break
            else:
                info["warn"] = (info.get("warn", "") + f" {cls} 일부만 받음({KS_MAX_PAGES}쪽 한도)").strip()
        except Exception as e:
            errs.append(f"{cls}: {e}")
    return list(out.values()), "; ".join(errs)


SB = "https://www.sbiz24.kr"
SBLINK = {"A": "pbanc/{s}", "C": "loanProduct/{s}", "B": "extldPbanc/{i}", "D": "lcgPbanc/{s}"}


def fetch_sbiz24(cutoff, info):
    out, n = {}, 100
    try:
        for p in range(10):
            body = json.dumps({"sortModel": [], "search": {"aplySeYn": "N", "sbrPbancYn": "N", "itrstPbancYn": "N"},
                               "paging": True, "startRow": p * n, "endRow": (p + 1) * n})
            j = json.loads(curl(SB + "/api/combinePbanc/list", "-X", "POST", "-H", "Content-Type: application/json",
                                "-H", "Accept: application/json", "-H", "Origin-Method: GET", "--data-binary", body))
            L = j["data"]["default"]["list"]
            for x in L:
                reg = (x.get("regDt") or "")[:10]
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", reg):
                    continue
                g, sn, pid = x.get("pbancGubun"), x.get("pbancSn"), x.get("pbancId")
                iid = pid or f"{g}{sn}"
                out[iid] = {"id": iid, "field": " ".join(filter(None, [x.get("bizType"), x.get("rcrtTypeCdNm")])),
                            "title": clean(x.get("pbancNm")), "org": clean(x.get("departNm")),
                            "period": x.get("aplyPd") or "미정", "reg": reg,
                            "url": SB + "/#/" + SBLINK.get(g, "pbanc/{s}").format(s=sn, i=pid)}
            if p == 0 and not L:
                raise RuntimeError("목록이 비어 있음")
            if len(L) < n or min((x.get("regDt") or "9")[:10] for x in L) < cutoff:
                break
    except Exception as e:
        return list(out.values()), str(e)[:300]
    return list(out.values()), ""


def fetch_fake(name):
    path = os.path.join(os.environ["BIZ_FAKE"], name + ".json")
    if not os.path.exists(path):
        return [], "가짜 자료 없음"
    with open(path, encoding="utf-8") as f:
        j = json.load(f)
    if isinstance(j, dict):
        return j.get("items", []), j.get("error", "")
    return j, ""


# ---------- 파일 ----------

def load(path, default):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return default


def dump(path, obj):
    """내용이 바뀐 때만 쓴다. 바뀌었으면 True."""
    return write_text(path, json.dumps(obj, ensure_ascii=False, indent=1) + "\n")


def write_text(path, text):
    old = open(path, encoding="utf-8").read() if os.path.exists(path) else None
    if text == old:
        return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return True


def bundle_text(b):
    """묶음 json 내용 -> 알림이 그대로 읽는 글. 출처마다 머리줄 하나, 그 아래 공고 한 줄씩."""
    def cell(v):
        return " ".join(str(v or "").split()).replace("|", "/")
    sources, items = b.get("sources", {}), b.get("items", [])
    out = [f"묶음 날짜 {b.get('date', '?')} · 파일 갱신 {b.get('updated', '?')}"]
    for s in dict.fromkeys([*sources, *(x["source"] for x in items)]):
        st, rows = sources.get(s, {}), [x for x in items if x["source"] == s]
        lo = st.get("last_ok") or ""
        lo = f"{lo[5:7]}/{lo[8:10]} {lo[11:16]}" if len(lo) >= 16 else "없음"
        if st.get("ok", True):
            out.append(f"## {s}: {len(rows)}건 · 마지막 수집 {lo}")
        else:
            out.append(f"## {s}: 수집 실패 ({cell(st.get('error'))[:80]}) · 마지막 성공 {lo}"
                       + (f" · 그 전에 받은 {len(rows)}건" if rows else ""))
        out += [" | ".join(cell(x.get(k)) for k in ("field", "title", "org", "period", "reg", "url")) for x in rows]
    return "\n".join(out) + "\n"


def write_legacy(rows, info, today):
    """예전 알림 스크립트가 읽던 등록일별 파일(기업마당만). 받은 범위가 덜 찬 날은 쓰지 않는다."""
    if not rows:
        return False
    cutoff = (today - datetime.timedelta(days=LEGACY_DAYS - 1)).isoformat()
    oldest, reached_end = info["oldest"] or "9", info["reached_end"]
    by_day = {}
    for r in rows:
        by_day.setdefault(r["reg"], []).append(r)
    for n in range(LEGACY_DAYS):
        d = (today - datetime.timedelta(days=n)).isoformat()
        if d > oldest or reached_end:
            by_day.setdefault(d, [])
    changed = False
    for day, lst in by_day.items():
        if day < cutoff or (day <= oldest and not reached_end):
            continue  # 범위 밖이거나 목록 끝까지 받지 못한 날
        path = os.path.join(DATA, f"{day}.json")
        merged = {x["id"]: x for x in load(path, [])}  # 마감되어 목록에서 빠진 공고도 남긴다
        merged.update({x["id"]: x for x in lst})
        changed |= dump(path, sorted(merged.values(), key=lambda x: x["id"], reverse=True))
    return changed


# ---------- 본체 ----------

def now_kst():
    s = os.environ.get("BIZ_NOW")
    if not s:
        return datetime.datetime.now(KST)
    t = datetime.datetime.fromisoformat(s)
    return (t if t.tzinfo else t.replace(tzinfo=KST)).astimezone(KST)


def main():
    now = now_kst().replace(microsecond=0)
    today = now.date()
    batch = today if (now.hour, now.minute) < CUTOFF_HM else today + datetime.timedelta(days=1)
    new_from = (batch - datetime.timedelta(days=NEW_DAYS)).isoformat()
    keep_from = (today - datetime.timedelta(days=KEEP_DAYS)).isoformat()
    fetch_from = min(new_from, (today - datetime.timedelta(days=LEGACY_DAYS - 1)).isoformat())
    print(f"지금 {now.isoformat()} -> 묶음 날짜 {batch}, 새 공고 기준 등록일 {new_from} 이후")

    seen = load(SEEN, {})
    for k in SOURCES + ["기업마당_제목", "K-Startup_알린제목"]:
        seen.setdefault(k, {})
    seen.setdefault("seeded", ["기업마당"])
    seen_before = json.dumps(seen, ensure_ascii=False, sort_keys=True)

    bpath = os.path.join(NEW, f"{batch}.json")
    bundle_exists = os.path.exists(bpath)
    old_bundles = sorted(f for f in os.listdir(NEW) if f.endswith(".json")) if os.path.isdir(NEW) else []
    prev = load(os.path.join(NEW, old_bundles[-1]), {}) if old_bundles else {}
    bundle = load(bpath, {"date": batch.isoformat(), "items": []})
    prev_src = prev.get("sources", {})

    fetchers = {"기업마당": fetch_bizinfo, "K-Startup": fetch_kstartup, "소상공인24": fetch_sbiz24}
    status, got = {}, {}
    today_s = today.isoformat()
    infos = {s: {} for s in SOURCES}
    # 기업마당: 그날 첫 성공 실행(또는 전체 훑기를 한 번도 못 했으면 매번)은 창 끝까지, 그 밖엔 이미 본 쪽 2번 연속에서 멈춤
    infos["기업마당"].update(full=seen.get("기업마당_전체훑기") != today_s, known=set(seen["기업마당"]))
    for name in SOURCES:
        info = infos[name]
        try:
            fake = os.environ.get("BIZ_FAKE")
            if fake and not (name == "기업마당" and os.path.exists(os.path.join(fake, "기업마당_pages.json"))):
                items, err = fetch_fake(name)
            else:
                items, err = fetchers[name](fetch_from, info)
        except Exception as e:  # 예상 못 한 오류도 그 출처만 실패로
            items, err = [], f"{type(e).__name__}: {e}"
        got[name] = items
        ok = not err
        last = now.isoformat() if ok else prev_src.get(name, {}).get("last_ok", "")
        note = err or info.get("warn", "")  # 한도에 닿은 경우: 받은 만큼 저장, ok 는 true, error 에 남김
        status[name] = {"ok": ok, "last_ok": last, "error": note[:300]}
        extra = f" ({info['pages']}쪽, {'전체 훑기' if info.get('full') else '이미 본 쪽에서 멈춤'})" if "pages" in info else ""
        print(f"{name}: {'성공' if ok else '실패'} {len(items)}건 받음{extra}" + (f" / {note}" if note else ""))
        if name == "기업마당" and ok and info.get("full") and info.get("full_done"):
            seen["기업마당_전체훑기"] = today_s
        if err:
            print(f"::warning::{name} 수집 실패: {err[:200]}")

    added = {s: 0 for s in SOURCES}
    skipped = {s: 0 for s in SOURCES}

    def mark(src, x):
        seen[src][x["id"]] = x["reg"]

    def take(src, x):
        mark(src, x)
        bundle["items"].append({"source": src, "id": x["id"], "field": x.get("field", ""), "title": x.get("title", ""),
                                "org": x.get("org", ""), "period": x.get("period", ""), "reg": x["reg"],
                                "url": x.get("url", "")})
        added[src] += 1

    # 기업마당을 먼저 처리해야 겹침 판단(id·제목)이 된다
    for src in SOURCES:
        seeding = src not in seen["seeded"]
        for x in sorted(got[src], key=lambda x: (x["reg"], x["id"])):
            if x["reg"] < keep_from or x["id"] in seen[src]:
                continue
            key = tkey(x.get("title"))
            if src == "기업마당":
                seen["기업마당_제목"][key] = max(x["reg"], seen["기업마당_제목"].get(key, ""))
                if key in seen["K-Startup_알린제목"]:  # K-Startup 으로 이미 알린 같은 제목
                    mark(src, x); skipped[src] += 1; continue
            if src == "소상공인24" and x["id"] in seen["기업마당"]:
                mark(src, x); skipped[src] += 1; continue
            if src == "K-Startup" and key in seen["기업마당_제목"]:
                mark(src, x); skipped[src] += 1; continue
            if x["reg"] < new_from or (seeding and x["reg"] <= SEED_CUTOFF):
                mark(src, x); continue
            take(src, x)
            if src == "소상공인24" and x["id"].startswith("PBLN_"):
                seen["기업마당"][x["id"]] = x["reg"]  # 기업마당 쪽에서 다시 알리지 않게
            if src == "K-Startup":
                seen["K-Startup_알린제목"][key] = x["reg"]
        if seeding and status[src]["ok"]:
            seen["seeded"].append(src)

    for k in SOURCES + ["기업마당_제목", "K-Startup_알린제목"]:  # 등록일 45일 넘은 것만 지운다
        seen[k] = dict(sorted((i, r) for i, r in seen[k].items() if r >= keep_from))

    legacy_changed = False
    if not os.environ.get("BIZ_FAKE") and infos["기업마당"].get("rows"):
        legacy_changed = write_legacy(infos["기업마당"]["rows"], infos["기업마당"], today)

    seen_changed = json.dumps(seen, ensure_ascii=False, sort_keys=True) != seen_before
    if seen_changed:
        dump(SEEN, seen)
    ok_changed = any(status[s]["ok"] != prev_src.get(s, {}).get("ok") for s in SOURCES)
    n_new = sum(added.values())
    # 수집이 살아 있음을 알리려고, 묶음에 적힌 성공 시각이 3시간 넘게 낡았으면 시각만이라도 갱신해 쓴다
    def stale(s):
        t = bundle.get("sources", {}).get(s, {}).get("last_ok")
        return not t or now - datetime.datetime.fromisoformat(t) > datetime.timedelta(hours=STALE_HOURS)
    stale_ok = any(status[s]["ok"] and stale(s) for s in SOURCES)
    if n_new or not bundle_exists or ok_changed or seen_changed or legacy_changed or stale_ok:
        bundle.update({"date": batch.isoformat(), "updated": now.isoformat(), "sources": status})
        dump(bpath, {k: bundle[k] for k in ("date", "updated", "sources", "items")})
        why = "새 묶음" if not bundle_exists else ("새 공고" if n_new else ("성공/실패 바뀜" if ok_changed else
               ("기록 갱신" if seen_changed or legacy_changed else "성공 시각 3시간 넘어 갱신")))
        print(f"묶음 {batch}: 이번에 {n_new}건 추가 ({why}), 묶음 전체 {len(bundle['items'])}건")
    else:
        print(f"묶음 {batch}: 새 공고 없음, 상태 같음 -> 파일 그대로")
    write_text(os.path.join(NEW, f"{batch}.txt"), bundle_text(load(bpath, bundle)))  # json 이 그대로여도 txt 가 없거나 다르면 쓴다
    print("출처별 추가: " + ", ".join(f"{s} {added[s]}" for s in SOURCES)
          + " / 겹쳐서 뺌: " + ", ".join(f"{s} {skipped[s]}" for s in SOURCES))
    print(f"SUMMARY: {batch} +{n_new} (" + " ".join(f"{s}:{'ok' if status[s]['ok'] else 'fail'}" for s in SOURCES) + ")")


if __name__ == "__main__":
    main()
