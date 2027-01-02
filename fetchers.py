"""Public upstream repo fetchers (5 repos, zero secrets) + SZSE calendar + Tencent quotes & qfq klines."""
from __future__ import annotations

import calendar as pycal
import datetime as dt
import json
import re
import time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests

CN = ZoneInfo("Asia/Shanghai")
RAW_BASE = "https://raw.githubusercontent.com/Bowen389"
SZSE_CAL = "https://www.szse.cn/api/report/exchange/onepersistenthour/monthList"
QT_URL = "https://qt.gtimg.cn/q="
KLINE_URL = "https://web.ifzq.gtimg.cn/appstock/app/newfqkline/get"


def _http_get(url: str, params: dict | None = None, attempts: int = 3, timeout: int = 20) -> bytes | None:
    headers = {"User-Agent": "Mozilla/5.0"}
    for n in range(attempts):
        try:
            r = requests.get(url, params=params, headers=headers, timeout=(8, timeout))
            if r.status_code == 404:
                return None
            r.raise_for_status()
            return r.content
        except requests.RequestException:
            if n == attempts - 1:
                return None
            time.sleep(1 + n)
    return None


def clean_code(raw: Any) -> str:
    s = re.sub(r"\D", "", str(raw or ""))
    return s.zfill(6) if s else ""


def is_20cm(code: str) -> bool:
    return code.startswith(("30", "68"))


def limit_up_cents(pc_cents: int, code: str) -> int:
    return (pc_cents * (120 if is_20cm(code) else 110) + 50) // 100


def limit_down_cents(pc_cents: int, code: str) -> int:
    return (pc_cents * (80 if is_20cm(code) else 90) + 50) // 100


def gap_to_cents(close_cents: int, gap_lo: float, gap_hi: float, hi_exclusive: bool = False) -> tuple[int, int]:
    lo_c = int((close_cents * (1.0 + gap_lo)) + 0.9999999) if gap_lo > -0.9 else 1
    hi_c = int((close_cents * (1.0 + gap_hi)) - 1e-6) if hi_exclusive else int((close_cents * (1.0 + gap_hi)) + 1e-6)
    return max(1, lo_c), max(1, hi_c)


def fetch_calendar_month(ym: str, cache_dir: Path | None = None) -> dict[str, bool]:
    cpath = cache_dir / "calendar" / f"{ym}.json" if cache_dir else None
    cur_ym = dt.datetime.now(CN).strftime("%Y-%m")
    raw = None
    if cpath and cpath.exists() and ym < cur_ym:
        raw = cpath.read_bytes()
    else:
        raw = _http_get(SZSE_CAL, {"month": ym}, attempts=2, timeout=10)
        if raw and cpath:
            cpath.parent.mkdir(parents=True, exist_ok=True)
            cpath.write_bytes(raw)
    if not raw:
        return {}
    data = json.loads(raw)["data"]
    flags = {r["jyrq"]: str(r["jybz"]) == "1" for r in data if r["jyrq"].startswith(ym)}
    y, m = map(int, ym.split("-"))
    return flags if len(flags) == pycal.monthrange(y, m)[1] else {}


def resolve_trading_day(anchor_date: str | None = None, cache_dir: Path | None = None) -> tuple[str, str | None]:
    now = dt.datetime.now(CN)
    d = dt.date.fromisoformat(anchor_date) if anchor_date else (now.date() - dt.timedelta(days=1 if now.hour < 16 else 0))
    cal_cache: dict[str, dict[str, bool]] = {}

    def is_open(day_obj: dt.date) -> bool:
        if day_obj.weekday() > 4:
            return False
        ym = day_obj.strftime("%Y-%m")
        if ym not in cal_cache:
            cal_cache[ym] = fetch_calendar_month(ym, cache_dir)
        fl = cal_cache[ym]
        return fl[day_obj.isoformat()] if day_obj.isoformat() in fl else True

    cur = d
    for _ in range(20):
        if is_open(cur):
            break
        cur -= dt.timedelta(days=1)

    nxt = cur + dt.timedelta(days=1)
    next_str = None
    for _ in range(20):
        if is_open(nxt):
            next_str = nxt.isoformat()
            break
        nxt += dt.timedelta(days=1)
    return cur.isoformat(), next_str


def _load_bytes(repo: str, rel_path: str, local_repos: Path | None) -> bytes | None:
    if local_repos is not None:
        p = local_repos / repo / rel_path
        return p.read_bytes() if p.exists() else None
    return _http_get(f"{RAW_BASE}/{repo}/main/{rel_path}", attempts=3, timeout=20)


def load_ortho(date_iso: str, local_repos: Path | None = None) -> dict:
    raw = _load_bytes("ortho", f"reports/{date_iso}.json", local_repos)
    if not raw:
        return {"ok": False, "reason": f"未发布 reports/{date_iso}.json"}
    data = json.loads(raw.decode("utf-8"))
    if data.get("date") != date_iso:
        return {"ok": False, "reason": f"日期不匹配 ({data.get('date')})"}
    key_map = {
        "rl": "ortho.rl", "g3": "ortho.g3", "v3": "ortho.v3", "core": "ortho.core",
        "rebound_v2": "ortho.rebound_v2", "fb": "ortho.fb", "b2": "ortho.b2", "fore": "ortho.fore",
    }
    engines_out, fore_univ, market_meta = {}, {}, {}
    for sk, full_k in key_map.items():
        g = data.get("strategies", {}).get(sk, {})
        if not g:
            continue
        if sk == "fore":
            fore_univ = g.get("sealed_universe", {})
            market_meta = g.get("market", {}) or {}
        cands = []
        for idx, x in enumerate(g.get("candidates", []), 1):
            code = clean_code(x.get("code"))
            c_c = int(x.get("close_cents") or round(float(x.get("close", 0)) * 100))
            lo_c = int(x.get("low_cents") or round(float(x.get("low", 0)) * 100))
            hi_c = int(x.get("high_cents") or round(float(x.get("high", 0)) * 100))
            cands.append({
                "rank": idx, "code": code, "name": str(x.get("name", code)),
                "close": round(c_c / 100.0, 2), "close_cents": c_c,
                "low_cents": lo_c, "high_cents": hi_c, "gap_text": f"{lo_c/100:.2f}~{hi_c/100:.2f}",
                "tier": str(x.get("tier", "")), "sub_module": str(x.get("sub_module", "")),
                "amount": float(x.get("amount", 0) or 0), "industry_peers": x.get("industry_peers", []),
                "post_score": int(x.get("post_score", 0) or 0),
                "in_arm1": bool(x.get("in_arm1", False)), "in_arm2": bool(x.get("in_arm2", False)),
                "industry": str(x.get("industry", "")),
                "note": str(x.get("note", "")),
            })
        engines_out[full_k] = {"status": str(g.get("status", "未知")), "candidates": cands}
    return {
        "ok": True, "next_session": data.get("next_session"),
        "engines": engines_out, "fore_sealed_universe": fore_univ, "market": market_meta,
    }


def load_meitian(date_iso: str, local_repos: Path | None = None) -> dict:
    """Load consolidated meitian daily JSON (机构净买精选/均衡 + FORE C+N7)."""
    raw = _load_bytes("meitian", f"reports/{date_iso}.json", local_repos)
    if not raw:
        return {"ok": False, "reason": f"未发布 reports/{date_iso}.json"}
    data = json.loads(raw.decode("utf-8"))
    if data.get("date") != date_iso or data.get("error"):
        return {"ok": False, "reason": f"日期不匹配或数据待核验 ({data.get('date')})"}
    engines_out = {}

    # 1. 机构净买精选/均衡 (n5 or guard)
    inst_cands = []
    seen_inst = set()
    for idx, x in enumerate(data.get("opening_plan") or [], 1):
        models = set(x.get("models") or [])
        if not (models & {"n5", "guard"}):
            continue
        code = clean_code(x.get("code"))
        if not code or code in seen_inst:
            continue
        seen_inst.add(code)
        close = float(x.get("close", 0) or 0)
        c_c = int(round(close * 100))
        lo_c = int(x.get("min_fen") or (limit_down_cents(c_c, code) + 1))
        hi_c = int(x.get("max_fen") or (limit_up_cents(c_c, code) - 1))
        net_w = float(x.get("net", 0) or 0) / 10000.0
        inst_cands.append({
            "rank": len(inst_cands) + 1, "code": code, "name": str(x.get("name", code)),
            "close": round(close, 2), "close_cents": c_c,
            "low_cents": lo_c, "high_cents": hi_c, "gap_text": f"{lo_c/100:.2f}~{hi_c/100:.2f}",
            "tier": str(x.get("tag", "")),
            "note": f"meitian机构({x.get('tag','')}) 净买{net_w:,.0f}万",
        })
    engines_out["meitian.inst"] = {"status": "有候选" if inst_cands else "无候选", "candidates": inst_cands}

    # 2. FORE C+N7
    fore_obj = data.get("fore") or {}
    cn7_cands = []
    if not fore_obj.get("error"):
        for x in fore_obj.get("candidates") or []:
            bands = x.get("bands") or []
            if not bands:
                continue
            code = clean_code(x.get("code"))
            c_c = int(x.get("price", 0) or 0)
            if not code or c_c <= 0:
                continue
            lo_c = min(int(b["min_fen"]) for b in bands)
            hi_c = max(int(b["max_fen"]) for b in bands)
            src = "+".join(b.get("source", "") for b in bands[:2])
            cn7_cands.append({
                "rank": len(cn7_cands) + 1, "code": code, "name": str(x.get("name", code)),
                "close": round(c_c / 100.0, 2), "close_cents": c_c,
                "low_cents": lo_c, "high_cents": hi_c, "gap_text": f"{lo_c/100:.2f}~{hi_c/100:.2f}",
                "sub_module": "C" if x.get("C") else "N7",
                "amount": float(x.get("amount", 0) or 0),
                "note": f"FORE {src} · 额{float(x.get('amount',0))/1e8:.2f}亿 · 60日位{float(x.get('position',0)):.1f}%",
            })
    engines_out["meitian.fore_cn7"] = {"status": "有候选" if cn7_cands else "无候选", "candidates": cn7_cands}

    # 3. 10cm 38-N3 机构零卖出 & 4. 20cm 机构零卖≥3000万 (from lhb_extra)
    extra = data.get("lhb_extra") or {}
    if not extra.get("error"):
        for src_k, full_k in (("n3_38", "meitian.n3_38"), ("inst_20cm", "meitian.inst_20cm")):
            rows_ex = []
            for idx, x in enumerate(extra.get(src_k) or [], 1):
                code = clean_code(x.get("code"))
                close = float(x.get("close", 0) or 0)
                if not code or close <= 0:
                    continue
                c_c = int(round(close * 100))
                lo_c = int(x.get("min_fen") or (limit_down_cents(c_c, code) + 1))
                hi_c = int(x.get("max_fen") or (limit_up_cents(c_c, code) - 1))
                net_w = float(x.get("inst_net", 0) or 0) / 10000.0
                rows_ex.append({
                    "rank": idx, "code": code, "name": str(x.get("name", code)),
                    "close": round(close, 2), "close_cents": c_c,
                    "low_cents": lo_c, "high_cents": hi_c, "gap_text": f"{lo_c/100:.2f}~{hi_c/100:.2f}",
                    "n3_tag": str(x.get("n3_tag", "")),
                    "note": f"{x.get('n3_tag','')} · 机构净买{net_w:,.0f}万",
                })
            engines_out[full_k] = {"status": "有候选" if rows_ex else "无候选", "candidates": rows_ex}
    return {"ok": True, "next_session": data.get("next_session"), "engines": engines_out}


def load_v1125(date_iso: str, local_repos: Path | None = None) -> dict:
    raw = _load_bytes("V1125", f"state/{date_iso}.json", local_repos)
    if not raw:
        return {"ok": False, "reason": f"未发布 state/{date_iso}.json"}
    data = json.loads(raw.decode("utf-8"))
    if data.get("date") != date_iso:
        return {"ok": False, "reason": f"日期不匹配 ({data.get('date')})"}
    strats = data.get("strategies", {})
    engines_out = {}
    for sk, full_k, def_lo, def_hi in [("2j3_next", "v1125.2j3", 0.02, 0.06), ("lhb_next", "v1125.lhb", -0.05, 0.199)]:
        g = strats.get(sk, {})
        cands_raw = g.get("candidates", [])
        gated_off = "拦截" in str(g.get("gate", ""))
        status = "门控关闭" if (gated_off and not cands_raw) else ("有候选" if cands_raw else "无候选")
        cands = []
        for idx, x in enumerate(cands_raw, 1):
            code = clean_code(x.get("code"))
            close = float(x.get("close", 0))
            c_c = int(round(close * 100))
            gl = float(x.get("gap_low", g.get("gap_low", def_lo)))
            gh = float(x.get("gap_high", g.get("gap_high", def_hi)))
            if sk == "lhb_next":
                lo_c, _ = gap_to_cents(c_c, gl, 0.0)
                hi_c = limit_up_cents(c_c, code) - 1
            else:
                lo_c, hi_c = gap_to_cents(c_c, gl, gh)
                hi_c = min(hi_c, limit_up_cents(c_c, code) - 1)
            cands.append({
                "rank": idx, "code": code, "name": str(x.get("name", code)),
                "close": round(close, 2), "close_cents": c_c,
                "low_cents": lo_c, "high_cents": hi_c, "gap_text": f"{lo_c/100:.2f}~{hi_c/100:.2f}",
                "turnover": float(x.get("turnover", 0) or 0), "note": str(x.get("note", "")),
            })
        engines_out[full_k] = {"status": status, "candidates": cands}
    return {"ok": True, "market": data.get("market", {}), "engines": engines_out}


def load_hub(date_iso: str, local_repos: Path | None = None) -> dict:
    raw = _load_bytes("alpha-quant-hub", f"reports/{date_iso}.json", local_repos) or _load_bytes("alpha-quant-hub", "reports/latest.json", local_repos)
    if not raw:
        return {"ok": False, "reason": "无法读取 reports/latest.json"}
    data = json.loads(raw.decode("utf-8"))
    if data.get("asof") != date_iso:
        return {"ok": False, "reason": f"latest.json 仍为 {data.get('asof')}，待更新至 {date_iso}"}
    u1_scores = {clean_code(x.get("symbol")): float(x.get("score6", 0.5)) for x in data.get("u1_ranked", []) if x.get("symbol")}
    ind_map = {}
    for lk in ("u1_ranked", "evo_p2", "evo_bf", "evo_fb"):
        for x in data.get(lk, []):
            c = clean_code(x.get("symbol"))
            if c and x.get("ind") and c not in ind_map:
                ind_map[c] = str(x["ind"])
    return {"ok": True, "gates": data.get("gates", {}), "u1_scores": u1_scores, "ind_map": ind_map, "engines": {}}


def load_dmq(date_iso: str, local_repos: Path | None = None) -> dict:
    ymd = date_iso.replace("-", "")
    raw = _load_bytes("daily-master-quant", f"reports/master_report_{ymd}.md", local_repos)
    if not raw:
        return {"ok": False, "reason": f"未发布 reports/master_report_{ymd}.md"}
    txt = raw.decode("utf-8", errors="replace")
    engines_out = {}

    # 38-N3
    n3_cands = []
    m_n3 = re.search(r"=== 2\..*?38-N3.*?\n(.*?)(?:\nTDX loaded|\n=== 3\.)", txt, re.S)
    if m_n3:
        for idx, m in enumerate(re.finditer(
            r"★严格达标\s+#(\d+)\s+(\d{6})\s+(\S+)\s+\|\s+([^|]+)\|\s+收=\s*([\d.]+)\s+涨=\s*([+\-\d.]+)%\s+成交=\s*([\d.]+)亿",
            m_n3.group(1),
        ), 1):
            code, name, info, close = m.group(2), m.group(3), m.group(4).strip(), float(m.group(5))
            c_c = int(round(close * 100))
            n3_cands.append({
                "rank": idx, "code": code, "name": name, "close": close, "close_cents": c_c,
                "low_cents": limit_down_cents(c_c, code) + 1, "high_cents": limit_up_cents(c_c, code) - 1,
                "gap_text": "开盘未封涨跌停", "note": f"{info} · 涨{m.group(6)}%",
            })
    engines_out["dmq.n3_38"] = {"status": "有候选" if n3_cands else "无候选", "candidates": n3_cands}

    # IC-Alpha Pro +vr60 (20cm Top 2)
    ic_cands = []
    m_ic = re.search(r"=== 2\. \[20cm 系统\] IC-Alpha Pro 消融升级版.*?\n(.*?)(?:\n```|\n---)", txt, re.S)
    if m_ic:
        for m in re.finditer(
            r"#\s*(\d+)\s+★Top2候选\s+(\d{6})\s+(\S+)\s+\|\s+\+vr60分=([+\-\d.]+).*?\|\s+收=\s*([\d.]+)",
            m_ic.group(1),
        ):
            code, name, sc, close = m.group(2), m.group(3), float(m.group(4)), float(m.group(5))
            c_c = int(round(close * 100))
            ic_cands.append({
                "rank": int(m.group(1)), "code": code, "name": name, "close": close, "close_cents": c_c,
                "low_cents": limit_down_cents(c_c, code) + 1, "high_cents": limit_up_cents(c_c, code) - 1,
                "gap_text": "20cm开盘未封板", "note": f"+vr60分 {sc:+.3f}",
            })
    engines_out["dmq.ic20"] = {"status": "有候选" if ic_cands else "无候选", "candidates": ic_cands}

    # MB-Alpha Pro 21F
    mb_cands = []
    m_mb = re.search(r"=== 1\. \[10cm 系统\] MB-Alpha Pro 消融升级版.*?\n(.*?)(?:\n=== 2\.)", txt, re.S)
    if m_mb:
        for idx, m in enumerate(re.finditer(
            r"#\s*\d+\s+(?!\(未达)(?:★\S*\s+)?(?:sh\.|sz\.)?(\d{6})\s+(\S+).*?sc21=([+\-\d.]+).*?今收=\s*([\d.]+)",
            m_mb.group(1),
        ), 1):
            code, raw_nm, sc, close = m.group(1), m.group(2), float(m.group(3)), float(m.group(4))
            if sc < 0.08:
                continue
            name = code if re.match(r"^(sh|sz)\.\d{6}$", raw_nm) else raw_nm
            c_c = int(round(close * 100))
            mb_cands.append({
                "rank": idx, "code": code, "name": name, "close": close, "close_cents": c_c,
                "low_cents": limit_down_cents(c_c, code) + 1, "high_cents": c_c,
                "gap_text": f"≤{close:.2f}", "note": f"sc21={sc:+.3f}",
            })
    engines_out["dmq.mb_alpha"] = {"status": "有候选" if mb_cands else "无候选", "candidates": mb_cands}
    return {"ok": True, "engines": engines_out}


def load_top_inst(date_iso: str, local_repos: Path | None = None) -> dict:
    raw = _load_bytes("top", f"reports/{date_iso}.json", local_repos)
    if not raw:
        return {"ok": False, "reason": f"未发布 reports/{date_iso}.json"}
    data = json.loads(raw.decode("utf-8"))
    if data.get("date") != date_iso:
        return {"ok": False, "reason": f"日期不匹配 ({data.get('date')})"}
    lh = data.get("strategies", {}).get("lh", {})
    cands = []
    for idx, x in enumerate(lh.get("candidates", []), 1):
        code = clean_code(x.get("code"))
        close = float(x.get("close", 0))
        c_c = int(round(close * 100))
        q_yi = float(x.get("qualifying_amount_yuan", 0) or 0) / 1e8
        cands.append({
            "rank": idx, "code": code, "name": str(x.get("name", code)),
            "close": round(close, 2), "close_cents": c_c,
            "low_cents": limit_down_cents(c_c, code) + 1, "high_cents": limit_up_cents(c_c, code) - 1,
            "gap_text": "开盘未封涨跌停", "qualifying_yi": round(q_yi, 2),
            "n3_tag": str(x.get("n3_tag", "")), "volume_tag": str(x.get("volume_tag", "")),
            "note": f"合格机构买{q_yi:.2f}亿 · N3:{x.get('n3_tag', '')}",
        })
    return {"ok": True, "engines": {"top.lh": {"status": "有候选" if cands else "无候选", "candidates": cands}}}


def fetch_opening_quotes(codes: set[str], trade_date: str) -> dict[str, dict]:
    watch = sorted(c for c in codes if len(c) == 6)
    if not watch:
        return {}
    stamp = trade_date.replace("-", "")
    out: dict[str, dict] = {}
    for i in range(0, len(watch), 60):
        batch = watch[i : i + 60]
        keys = [("sh" if c.startswith(("5", "6")) else "sz") + c for c in batch]
        raw = _http_get(QT_URL + ",".join(keys), attempts=3, timeout=15)
        if not raw:
            continue
        for line in raw.decode("gbk", "replace").splitlines():
            a = line.split("~")
            if len(a) < 49 or a[2] not in codes or not a[30].startswith(stamp) or a[30][8:14] < "092500":
                continue
            out[a[2]] = {
                "name": a[1].strip(),
                "pc": round(float(a[4]) * 100),
                "open": round(float(a[5]) * 100),
                "now": round(float(a[3]) * 100),
                "cup": round(float(a[47] or 0) * 100),
                "cdn": round(float(a[48] or 0) * 100),
                "ts": a[30],
            }
    return out


def fetch_qfq_bars(code: str, start_date: str, end_date: str) -> dict[str, dict]:
    """Fetch forward-adjusted daily OHLCV bars from Tencent for shadow ledger settlement."""
    sym = ("sh" if code.startswith(("5", "6")) else "sz") + code
    raw = _http_get(KLINE_URL, {"param": f"{sym},day,{start_date},{end_date},30,qfq"}, attempts=3, timeout=12)
    if not raw:
        return {}
    try:
        j = json.loads(raw)["data"][sym]
        bars = j.get("qfqday") or j.get("day") or []
    except Exception:
        return {}
    out = {}
    for b in bars:
        if len(b) < 6:
            continue
        out[str(b[0])] = {
            "open": float(b[1]), "close": float(b[2]),
            "high": float(b[3]), "low": float(b[4]), "vol": float(b[5]),
        }
    return out
