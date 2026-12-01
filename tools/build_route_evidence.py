#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""build_route_evidence.py — C2-B-GEO 径路证据离线生成与校验

产出（供 Python 与 JS 共用同一份语义）：
    data/route_evidence.json     规范源
    site/data/route_evidence.js  window.ROUTE_EVIDENCE（前端直接加载）

判定口径（C2-B-GEO 裁决）：
  只有同时满足以下条件的事件键才写入证据（=允许自动排除）：
    1. 通过方（造成「越行」的那趟车）有唯一 GTFS shape，且 shape 质量 ok；
    2. 通过方 shape 到该站距离 > 2000 m；
    3. 停站方（真正在该站停车的那趟车）到该站距离不超过 2000 m（坐标互证）；
    4. 该事件键下**全部记录**都是 grade=C 且 forced=False；
    5. 不在保护名单内。
  证据按 (走廊, 通过方车次) 组织，值为 [(车站, 停站方车次), ...]。
  运行时 Python/JS 只做查表，不解析 shapes.txt。

用法：
    python tools/build_route_evidence.py                 # 生成（默认取最新 cache 日期）
    python tools/build_route_evidence.py --day 2026-10-27
    python tools/build_route_evidence.py --check         # 只校验现有证据是否与重算一致
    python tools/build_route_evidence.py --jobs 5        # 并行进程数
"""
import os
import sys
import json
import csv
import io
import math
import time
import zipfile
import hashlib
import argparse
import multiprocessing as mp
from collections import defaultdict

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
os.chdir(BASE)

NEAR_M = 500.0          # <=500m：确属经过，保留；也是站点坐标自证中位距离门槛
FAR_M = 2000.0          # >2000m：判为不经过，可排除
STOP_VERIFY_N = 3       # 强几何否决（excl_strong）站点坐标自证最小实停样本数
BBOX_GUARD = 3000.0     # bbox 下界已超此值时不精算（必然 far）
QUAL_MIN_FRAC = 0.9     # shape 质量：自身经停站 >=90% 在 2km 内
PROTECTED = {           # 裁决点名保护（几何上本就 near，这里是二重保险）
    # ("G620","太原") 已于 2026-10-30 22:16 被 C-24 直接排除（出站段分属石太/大西），
    # 事件到不了这一步；条目保留作二重保险——若 C-24 将来放宽，几何否决也不能吃掉它。
    ("G620", "太原"), ("G219", "上饶"), ("G2185", "上饶"),
    ("G1654", "福州南"), ("K342", "沈阳北"),
    ("G256", "福州南"), ("G258", "福州南"),
}

DIR_DATA = os.path.join(BASE, "data")
DIR_COR = os.path.join(BASE, "corridors")
DIR_CACHE = os.path.join(BASE, "cache")
GTFS_ZIP = os.path.join(DIR_DATA, "gtfs", "output_gtfs.zip")
OUT_JSON = os.path.join(DIR_DATA, "route_evidence.json")
OUT_JS = os.path.join(BASE, "site", "data", "route_evidence.js")


# ──────────────────────────── 基础工具 ────────────────────────────
def sha256_file(p, buf=1 << 20):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while True:
            b = f.read(buf)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def poly_dist(lat0, lon0, pts):
    """点到折线最短距离（米）。局部等距投影，足够 2km 量级判定。"""
    kx = 111320.0 * math.cos(math.radians(lat0))
    ky = 110540.0
    best = float("inf")
    prev = None
    for la, lo in pts:
        x = (lo - lon0) * kx
        y = (la - lat0) * ky
        if prev is None:
            best = min(best, math.hypot(x, y))
        else:
            ax, ay = prev
            dx, dy = x - ax, y - ay
            L2 = dx * dx + dy * dy
            t = 0.0 if L2 <= 1e-12 else max(0.0, min(1.0, -(ax * dx + ay * dy) / L2))
            best = min(best, math.hypot(ax + t * dx, ay + t * dy))
        prev = (x, y)
    return best


def iter_shapes():
    """流式产出 (shape_id, [(lat, lon), ...])，只读不落盘。"""
    z = zipfile.ZipFile(GTFS_ZIP)
    cur, buf = None, []
    with z.open("shapes.txt") as f:
        rd = csv.reader(io.TextIOWrapper(f, encoding="utf-8-sig"))
        next(rd)
        for row in rd:
            sid = row[0]
            if sid != cur:
                if cur is not None:
                    yield cur, buf
                cur, buf = sid, []
                # 不能 continue：新 shape 的第一行也要收进 buf。
                # 原来这里 continue，导致**每个 shape 都丢首点**（实测 8,006 个 shape
                # 少 8,006 个点）。首点通常就是始发站附近，丢了之后 poly_dist 从
                # 第二个点起算，短 shape（2–3 点）的里程会整个偏掉。
                # GTFS shapes.txt 按 shape_id 连续分组（实测 8,006 组无重复），
                # 所以这里可以流式 yield；若将来出现非连续分组，需改成累积。
            buf.append((float(row[1]), float(row[2])))
    if cur is not None:
        yield cur, buf


def load_gtfs_meta():
    z = zipfile.ZipFile(GTFS_ZIP)
    with z.open("feed_info.txt") as f:
        feed = list(csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig")))[0]
    stop_ll = {}
    with z.open("stops.txt") as f:
        for r in csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig")):
            stop_ll.setdefault(r["stop_name"].strip(),
                               (float(r["stop_lat"]), float(r["stop_lon"])))
    return feed, stop_ll


def load_corridors():
    out = {}
    for fn in sorted(os.listdir(DIR_COR)):
        if not fn.endswith(".json"):
            continue
        with open(os.path.join(DIR_COR, fn), encoding="utf-8") as fp:
            c = json.load(fp)
        c["_key"] = fn[:-5]
        out[c["_key"]] = c
    return out


def latest_day():
    days = [d for d in os.listdir(DIR_CACHE) if os.path.isdir(os.path.join(DIR_CACHE, d))]
    return sorted(days)[-1] if days else None


# ──────────────────────────── 几何阶段 ────────────────────────────
def build_geometry(day, cor_stations, train_cors, stop_ll, log=print):
    """返回 (train_shape, shape_dist, shape_qual)"""
    trip_by_code = {}
    svc_active = set()
    z = zipfile.ZipFile(GTFS_ZIP)
    with z.open("trips.txt") as f:
        for r in csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig")):
            code = r["trip_short_name"].strip()
            if code:
                trip_by_code.setdefault(code, []).append({
                    "trip_id": r["trip_id"].strip(),
                    "route_id": r["route_id"].strip(),
                    "service_id": r["service_id"].strip(),
                    "shape_id": (r.get("shape_id") or "").strip(),
                    "headsign": (r.get("trip_headsign") or "").strip(),
                })
    with z.open("calendar_dates.txt") as f:
        from datetime import date as _date, timedelta
        import chaiche as C
        d0 = _date.fromisoformat(day)
        w0 = (d0 - timedelta(days=C.ACTIVE_WINDOW_BEFORE)).strftime("%Y%m%d")
        w1 = (d0 + timedelta(days=C.ACTIVE_WINDOW_AFTER)).strftime("%Y%m%d")
        for r in csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig")):
            if w0 <= r["date"] <= w1 and r["exception_type"] == "1":
                svc_active.add(r["service_id"])

    # 每车次需要测距的站：它所属走廊的站点并集 + 它自己的真实经停站（跳过虚拟衔接点）
    own_stops = {}
    for fn in sorted(os.listdir(os.path.join(DIR_CACHE, day))):
        if not fn.endswith(".json"):
            continue
        d = json.load(open(os.path.join(DIR_CACHE, day, fn), encoding="utf-8"))
        for code, sl in (d.get("stops") or {}).items():
            names = [s.get("station_name") for s in sl
                     if s.get("station_name") and not s.get("virtual")]
            if code not in own_stops or len(names) > len(own_stops[code]):
                own_stops[code] = names

    shape_stations = defaultdict(set)   # shape -> 需要测距的站
    train_shape = {}
    for code, cors in train_cors.items():
        recs = trip_by_code.get(code) or []
        if len(recs) != 1:
            continue
        rec = recs[0]
        if not rec["shape_id"] or rec["service_id"] not in svc_active:
            continue
        train_shape[code] = rec
        s = set()
        for c in cors:
            s |= set(cor_stations.get(c) or [])
        s |= set(own_stops.get(code) or [])
        shape_stations[rec["shape_id"]] |= s

    log(f"[geo] 车次有 shape: {len(train_shape)} / {len(train_cors)}；"
        f"待测 shape: {len(shape_stations)}")
    shape_dist = {}
    for sid, pts in iter_shapes():
        need = shape_stations.get(sid)
        if not need:
            continue
        lats = [p[0] for p in pts]
        lons = [p[1] for p in pts]
        bbox = (min(lats), max(lats), min(lons), max(lons))
        m = {}
        for st in need:
            ll = stop_ll.get(st)
            if ll is None:
                continue
            la, lo = ll
            dlat = max(bbox[0] - la, la - bbox[1], 0.0)
            dlon = max(bbox[2] - lo, lo - bbox[3], 0.0)
            lb = max(dlat * 110540.0, dlon * 111320.0 * math.cos(math.radians(la)))
            if lb > BBOX_GUARD:
                m[st] = None            # bbox 下界已远，必然 far
            else:
                m[st] = poly_dist(la, lo, pts)
        shape_dist[sid] = m

    # shape 质量：自身经停站与 shape 的一致性
    shape_qual = {}
    for code, rec in train_shape.items():
        m = shape_dist.get(rec["shape_id"]) or {}
        names = own_stops.get(code) or []
        ds = [m[n] for n in names if m.get(n) is not None]
        if len(ds) < 3:
            shape_qual[code] = {"quality": "no_coord", "n": len(ds)}
            continue
        frac = sum(1 for d in ds if d <= FAR_M) / len(ds)
        d_first = m.get(names[0]) if names else None
        d_last = m.get(names[-1]) if names else None
        ok = (frac >= QUAL_MIN_FRAC and d_first is not None and d_first <= FAR_M
              and d_last is not None and d_last <= FAR_M)
        shape_qual[code] = {"quality": "ok" if ok else ("weak" if frac >= 0.7 else "bad"),
                            "frac": round(frac, 3)}
    return train_shape, shape_dist, shape_qual, own_stops


# ──────────────────────────── 事件扫描 ────────────────────────────
def _scan_one(args):
    key, day = args
    import chaiche as C
    # 关键：扫描必须看**未过滤**的原始判定结果，否则证据会自我强化
    C.ROUTE_FILTER_ENABLED = False
    C.load_stations()
    cor = C.load_corridors()[key]
    payload = C.load_cache(key, day)
    stops = (payload or {}).get("stops") or {}
    rows = []
    for code, tstops in stops.items():
        try:
            res = C._analyze_on(code, dict(cor), payload, tstops, verbose=False)
        except Exception:
            continue
        if not res:
            continue
        for container in ("hits", "weak", "taken", "taken_weak"):
            for rec in (res.get(container) or []):
                st = rec.get("station") or ""
                if not st or "区间" in st:
                    continue
                passer = code if container in ("hits", "weak") else rec.get("code")
                dweller = rec.get("code") if container in ("hits", "weak") else code
                rows.append({
                    "corridor": key, "passer": passer, "dweller": dweller,
                    "station": st, "container": container,
                    "grade": rec.get("grade"), "forced": bool(rec.get("forced")),
                })
    return key, rows


def scan_events(day, jobs, log=print):
    import chaiche as C
    C.load_stations()
    keys = sorted(C.load_corridors())
    if jobs <= 1:
        out = []
        for k in keys:
            _, rows = _scan_one((k, day))
            out.extend(rows)
            log(f"[scan] {k}: {len(rows)}")
        return out
    out = []
    with mp.Pool(processes=jobs) as pool:
        for i, (k, rows) in enumerate(pool.imap_unordered(_scan_one, [(x, day) for x in keys])):
            out.extend(rows)
            if (i + 1) % 10 == 0 or i + 1 == len(keys):
                log(f"[scan] {i+1}/{len(keys)} 走廊，累计 {len(out)} 条事件")
    return out


# ──────────────────────────── 主流程 ────────────────────────────
def build(day, jobs, log=print, dump_path=None):
    corridors = load_corridors()
    cor_stations = {k: [s["name"] for s in c.get("stations") or []] for k, c in corridors.items()}
    train_cors = defaultdict(set)
    for fn in sorted(os.listdir(os.path.join(DIR_CACHE, day))):
        if not fn.endswith(".json"):
            continue
        k = fn[:-5]
        d = json.load(open(os.path.join(DIR_CACHE, day, fn), encoding="utf-8"))
        for code in (d.get("stops") or {}):
            train_cors[code].add(k)
    log(f"[init] 走廊 {len(corridors)}，车次-走廊对 "
        f"{sum(len(v) for v in train_cors.values())}，车次 {len(train_cors)}")

    feed, stop_ll = load_gtfs_meta()
    train_shape, shape_dist, shape_qual, own_stops = build_geometry(
        day, cor_stations, train_cors, stop_ll, log)

    t0 = time.time()
    events = scan_events(day, jobs, log)
    log(f"[scan] 事件 {len(events)} 条，用时 {time.time()-t0:.0f}s")
    if dump_path:
        with open(dump_path, "w", encoding="utf-8") as f:
            for e in events:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
        log(f"[scan] 事件明细已导出 {dump_path}")

    def dist_of(train, station):
        rec = train_shape.get(train)
        if not rec:
            return None, "no_shape"
        d = (shape_dist.get(rec["shape_id"]) or {}).get(station)
        if d is None:
            return None, ("far" if station in (shape_dist.get(rec["shape_id"]) or {}) else "no_meas")
        return d, ("near" if d <= NEAR_M else ("grey" if d <= FAR_M else "far"))

    # 站点坐标自证门禁（C2-B-GEO-STRONG）：全网至少 STOP_VERIFY_N 趟真实经停该站且有 shape 的列车，
    # 其 shape 到该站的中位距离 <= NEAR_M（500m），自动屏蔽上游 stops.txt 坐标漂移站（如青州市、昌平）。
    st_samples = defaultdict(list)
    for code, names in own_stops.items():
        rec = train_shape.get(code)
        if not rec:
            continue
        m = shape_dist.get(rec["shape_id"]) or {}
        for nm in names:
            d = m.get(nm)
            if d is not None:
                st_samples[nm].append(d)
    coord_verified = set()
    for nm, ds in st_samples.items():
        if len(ds) >= STOP_VERIFY_N:
            ds.sort()
            if ds[len(ds) // 2] <= NEAR_M:
                coord_verified.add(nm)
    log(f"[geo] 坐标自证可信站点: {len(coord_verified)} / {len(st_samples)}")

    # 按键聚合
    bykey = defaultdict(list)
    for e in events:
        bykey[(e["corridor"], e["passer"], e["dweller"], e["station"])].append(e)

    excl = defaultdict(lambda: defaultdict(set))
    excl_strong = defaultdict(lambda: defaultdict(set))
    stats = defaultdict(int)
    for (ck, passer, dweller, st), recs in bykey.items():
        if (passer, st) in PROTECTED:
            stats["keep_protected"] += len(recs)
            continue
        is_c_only = all(r["grade"] == "C" and not r["forced"] for r in recs)
        q = (shape_qual.get(passer) or {}).get("quality")
        if q != "ok":
            stats["keep_quality_" + str(q)] += len(recs)
            continue
        d_p, b_p = dist_of(passer, st)
        if st not in stop_ll:
            stats["keep_nocoord"] += len(recs)
            continue
        if b_p != "far":
            stats["keep_near_grey"] += len(recs)
            continue
        d_d, b_d = dist_of(dweller, st)
        if b_d == "far":
            stats["keep_dweller_far"] += len(recs)
            continue
        if is_c_only:
            excl[ck][passer].add((st, dweller))
            stats["exclude"] += len(recs)
            stats["exclude_keys"] += 1
        else:
            # 强几何否决（覆盖 A/B/forced）：须额外满足通过方未停该站 + 站坐标经全网自证可信
            if st in (own_stops.get(passer) or ()):
                stats["keep_grade_passer_stopped"] += len(recs)
                continue
            if st not in coord_verified:
                stats["keep_grade_unverified_coord"] += len(recs)
                continue
            excl_strong[ck][passer].add((st, dweller))
            stats["exclude_strong"] += len(recs)
            stats["exclude_strong_keys"] += 1

    payload = {
        "meta": {
            "version": "c2bgeo-2",
            "rule": "GTFS shape 站级径路核验；excl=整键全 C 且非 forced，excl_strong=坐标自证可信的 A/B/forced 强几何否决",
            "data_day": day,
            "feed_version": feed.get("feed_version"),
            "feed_start_date": feed.get("feed_start_date"),
            "feed_end_date": feed.get("feed_end_date"),
            "gtfs_source": "data/gtfs/output_gtfs.zip",
            "gtfs_sha256": sha256_file(GTFS_ZIP),
            "threshold_m": {"near_le": NEAR_M, "far_gt": FAR_M, "stop_verify_n": STOP_VERIFY_N},
            "shape_quality_min_frac": QUAL_MIN_FRAC,
            "protected": sorted([list(x) for x in PROTECTED]),
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "generator": "tools/build_route_evidence.py",
        },
        "stats": dict(stats),
        "excl": {ck: {p: sorted([list(x) for x in s]) for p, s in d.items()}
                 for ck, d in excl.items()},
        "excl_strong": {ck: {p: sorted([list(x) for x in s]) for p, s in d.items()}
                        for ck, d in excl_strong.items()},
    }
    return payload


def write_out(payload):
    os.makedirs(DIR_DATA, exist_ok=True)
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    js = ("// 自动生成，勿手改。来源：tools/build_route_evidence.py "
          "（C2-B-GEO 径路证据，数据日 %s）\n"
          "// excl=仅 C 且非 forced；excl_strong=坐标自证可信的强几何否决（全等级）；"
          "运行时只查表，不做几何计算。\n"
          "window.ROUTE_EVIDENCE = %s;\n"
          % (payload["meta"]["data_day"],
             json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)))
    with open(OUT_JS, "w", encoding="utf-8") as f:
        f.write(js)
    return os.path.getsize(OUT_JSON), os.path.getsize(OUT_JS)


def key_set(p, field="excl"):
    s = set()
    for ck, by_train in (p.get(field) or {}).items():
        for tr, pairs in by_train.items():
            for st, dw in pairs:
                s.add((ck, tr, dw, st))
    return s


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", default=None)
    ap.add_argument("--jobs", type=int, default=5)
    ap.add_argument("--check", action="store_true", help="只校验现有证据是否与重算一致")
    ap.add_argument("--dump-events", default=None, help="把全库事件明细写成 JSONL（供复核）")
    a = ap.parse_args()

    day = a.day or latest_day()
    if not day:
        print("找不到 cache 日期，请用 --day 指定")
        return 2
    print(f"数据日: {day}")

    payload = build(day, a.jobs, dump_path=a.dump_events)
    st = payload["stats"]
    print("统计:", json.dumps(st, ensure_ascii=False))
    print(f"走廊数: excl={len(payload['excl'])} / excl_strong={len(payload['excl_strong'])}，"
          f"事件键: excl={len(key_set(payload, 'excl'))} / excl_strong={len(key_set(payload, 'excl_strong'))}")

    assert st.get("exclude_keys", 0) == len(key_set(payload, "excl")), "excl 事件键计数不一致"
    assert st.get("exclude_strong_keys", 0) == len(key_set(payload, "excl_strong")), "excl_strong 事件键计数不一致"

    if a.check:
        old = json.load(open(OUT_JSON, encoding="utf-8"))
        A, B = key_set(old, "excl"), key_set(payload, "excl")
        AS, BS = key_set(old, "excl_strong"), key_set(payload, "excl_strong")
        print(f"[check] excl 现有 {len(A)} 键，重算 {len(B)} 键，差异 新增{len(B-A)} 缺失{len(A-B)}")
        print(f"[check] excl_strong 现有 {len(AS)} 键，重算 {len(BS)} 键，差异 新增{len(BS-AS)} 缺失{len(AS-BS)}")
        m_old = {k: v for k, v in (old.get("meta") or {}).items() if k != "generated_at"}
        m_new = {k: v for k, v in payload["meta"].items() if k != "generated_at"}
        print(f"[check] meta 一致（除 generated_at）: {m_old == m_new}")
        if m_old != m_new:
            for k in sorted(set(m_old) | set(m_new)):
                if m_old.get(k) != m_new.get(k):
                    print(f"       {k}: 现有={m_old.get(k)!r} 重算={m_new.get(k)!r}")
        return 0 if A == B and AS == BS and m_old == m_new else 1

    n_json, n_js = write_out(payload)
    print(f"写入 {OUT_JSON} ({n_json} B)")
    print(f"写入 {OUT_JS} ({n_js} B)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
