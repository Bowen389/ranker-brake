"""S-tier post-close candidate scoring & 09:31 opening verifier with strict G1 + slot discipline."""
from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from statistics import median
from zoneinfo import ZoneInfo

import config as cfg
import fetchers as F

CN = ZoneInfo("Asia/Shanghai")


def determine_regime(v1125_res: dict, hub_res: dict, ortho_res: dict | None = None) -> dict:
    omkt = (ortho_res or {}).get("market", {}) if (ortho_res or {}).get("ok") else {}
    mkt = v1125_res.get("market", {}) if v1125_res.get("ok") else {}
    gates = hub_res.get("gates", {}) if hub_res.get("ok") else {}
    hs_c = omkt.get("hs300_close", mkt.get("csi300_close", gates.get("hs300_close")))
    hs_ma20 = omkt.get("hs300_ma20", mkt.get("csi300_ma20", gates.get("hs300_ma20")))
    zz_c = omkt.get("zz1000_close", mkt.get("csi1000_close", gates.get("zz1000_close")))
    zz_ma20 = omkt.get("zz1000_ma20", mkt.get("csi1000_ma20", gates.get("zz1000_ma20")))

    hs_ok = bool(hs_c is not None and hs_ma20 is not None and float(hs_c) >= float(hs_ma20))
    zz_ok = bool(zz_c is not None and zz_ma20 is not None and float(zz_c) >= float(zz_ma20))
    regime = "R1_BULL" if (hs_ok and zz_ok) else ("R2_LARGE" if hs_ok else ("R3_SMALL" if zz_ok else "R4_BEAR"))

    return {
        "regime": regime,
        "regime_label": cfg.REGIME_LABELS[regime],
        "hs300_close": hs_c, "hs300_ma20": hs_ma20,
        "zz1000_close": zz_c, "zz1000_ma20": zz_ma20,
        "quadrant": mkt.get("quadrant"),
    }


def _cand_score(ek: str, cand: dict, regime: str) -> float:
    spec = cfg.ENGINES[ek]
    sc = spec.base_score + spec.regime_adj.get(regime, 0.0)
    sc -= min((int(cand.get("rank", 1)) - 1) * 0.8, 4.0)
    if ek == "ortho.fb":
        if cand.get("tier") == "C2":
            sc += cfg.FB_C2_BONUS
        elif cand.get("tier") == "C1":
            sc -= 1.5
    elif ek == "ortho.fore" and cand.get("sub_module") == "M2":
        sc -= 5.0
    elif ek == "top.lh":
        if cand.get("n3_tag") == "N3":
            sc += cfg.TOP_LH_N3_BONUS
        if float(cand.get("qualifying_yi", 0) or 0) >= 0.50:
            sc += cfg.TOP_LH_BIG_INST_BONUS
    elif ek == "dmq.ic20" and int(cand.get("rank", 1)) == 1:
        sc += cfg.DMQ_IC20_TOP1_BONUS
    elif ek == "v1125.2j3" and float(cand.get("turnover", 0) or 0) >= 35.0:
        sc -= 2.0
    return round(sc, 2)


def build_postclose_plan(date_iso: str, next_session: str | None, sources: dict[str, dict], brake: dict, open_positions: list[dict]) -> dict:
    """Build post-close S-tier watchlist (score >= 82) paired with live Temperature Brake status."""
    macro = determine_regime(sources.get("V1125", {}), sources.get("alpha-quant-hub", {}), sources.get("ortho", {}))
    regime = macro["regime"]

    engine_data: dict[str, dict] = {}
    for res in sources.values():
        if res.get("ok"):
            engine_data.update(res.get("engines", {}))

    hub = sources.get("alpha-quant-hub", {})
    u1_scores = hub.get("u1_scores", {}) if hub.get("ok") else {}
    ind_map = hub.get("ind_map", {}) if hub.get("ok") else {}

    # Count open shadow positions per engine to respect per-engine max_slots (e.g. G3 <= 1!)
    open_by_engine: dict[str, int] = defaultdict(int)
    held_codes = set()
    for p in open_positions:
        open_by_engine[p["engine_key"]] += 1
        held_codes.add(p["code"])

    by_code: dict[str, list[dict]] = defaultdict(list)
    for ek, spec in cfg.ENGINES.items():
        snap = engine_data.get(ek)
        if not snap or snap["status"] != "有候选":
            continue
        if open_by_engine[ek] >= spec.max_slots:
            continue
        for cand in snap["candidates"]:
            sc = _cand_score(ek, cand, regime)
            by_code[cand["code"]].append({
                "engine_key": ek,
                "engine_name": spec.name,
                "source": spec.source,
                "family": spec.family,
                "family_cn": spec.family_cn,
                "score": sc,
                "cand": cand,
                "exit_rule": spec.exit_rule,
            })

    s_tier_candidates = []
    for code, hits in by_code.items():
        if code in held_codes:
            continue
        name = next((h["cand"]["name"] for h in hits if h["cand"]["name"] and h["cand"]["name"] != code), code)
        close = next((h["cand"]["close"] for h in hits if h["cand"].get("close")), 0.0)
        close_cents = next((h["cand"]["close_cents"] for h in hits if h["cand"].get("close_cents")), int(round(close * 100)))

        # Deduplicate by orthogonal family
        fam_best: dict[str, dict] = {}
        for h in hits:
            f = h["family"]
            if f not in fam_best or h["score"] > fam_best[f]["score"]:
                fam_best[f] = h
        ordered = sorted(fam_best.values(), key=lambda x: -x["score"])
        lead = ordered[0]
        extra_pos = [x for x in ordered[1:] if x["score"] >= 66.0]
        res_bonus = min(len(extra_pos) * cfg.CROSS_FAMILY_BONUS_PER_FAM, cfg.CROSS_FAMILY_BONUS_CAP)
        f6 = u1_scores.get(code)
        f6_adj = round((f6 - 0.5) * cfg.U1_F6_WEIGHT, 2) if f6 is not None else 0.0
        penny_pen = -5.0 if 0 < close < 3.0 else 0.0
        final_score = round(min(99.0, max(35.0, lead["score"] + res_bonus + f6_adj + penny_pen)), 1)

        if final_score < cfg.MIN_S_SCORE:
            continue

        triggers = []
        for h in sorted(hits, key=lambda x: -x["score"]):
            c = h["cand"]
            triggers.append({
                "engine_key": h["engine_key"],
                "engine_name": h["engine_name"],
                "source": h["source"],
                "family": h["family"],
                "family_cn": h["family_cn"],
                "engine_score": h["score"],
                "rank_in_engine": c["rank"],
                "low_cents": c["low_cents"],
                "high_cents": c["high_cents"],
                "gap_text": c["gap_text"],
                "tier": c.get("tier", ""),
                "sub_module": c.get("sub_module", ""),
                "amount": c.get("amount", 0),
                "industry_peers": c.get("industry_peers", []),
                "note": c.get("note", ""),
                "exit_rule": h["exit_rule"],
            })

        s_tier_candidates.append({
            "code": code,
            "name": name,
            "ind": ind_map.get(code, ""),
            "board": "20cm" if F.is_20cm(code) else "10cm",
            "close": close,
            "close_cents": close_cents,
            "score": final_score,
            "lead_engine": lead["engine_key"],
            "lead_engine_name": lead["engine_name"],
            "lead_source": lead["source"],
            "lead_family": lead["family"],
            "lead_family_cn": lead["family_cn"],
            "lead_gap_text": lead["cand"]["gap_text"],
            "lead_low_cents": lead["cand"]["low_cents"],
            "lead_high_cents": lead["cand"]["high_cents"],
            "lead_exit_rule": lead["exit_rule"],
            "all_engines": [h["engine_name"] for h in sorted(hits, key=lambda x: -x["score"])],
            "n_families": len(ordered),
            "u1_score6": round(f6, 4) if f6 is not None else None,
            "triggers": triggers,
        })

    s_tier_candidates.sort(key=lambda x: (-x["score"], -x["n_families"], x["code"]))

    ready_cnt = sum(1 for r in sources.values() if r.get("ok"))
    core_ready = all(sources.get(k, {}).get("ok") for k in cfg.CORE_SOURCES)
    return {
        "schema": 1,
        "date": date_iso,
        "next_session": next_session,
        "generated_at": dt.datetime.now(CN).isoformat(timespec="seconds"),
        "complete": core_ready,
        "core_ready": sum(1 for k in cfg.CORE_SOURCES if sources.get(k, {}).get("ok")),
        "core_total": len(cfg.CORE_SOURCES),
        "ready_sources": ready_cnt,
        "total_sources": len(sources),
        "sources": {k: {"ok": bool(v.get("ok")), "detail": "已就绪" if v.get("ok") else ("可选旧仓未发布" if k in cfg.LEGACY_OPTIONAL_SOURCES else v.get("reason", "待发布"))} for k, v in sources.items()},
        "macro": macro,
        "brake": brake,
        "open_shadow_count": len(open_positions),
        "available_slots": max(0, cfg.MAX_CONCURRENT_SLOTS - len(open_positions)),
        "candidates": s_tier_candidates,
        "fore_sealed_universe": sources.get("ortho", {}).get("fore_sealed_universe", {}) if sources.get("ortho", {}).get("ok") else {},
    }


def _valid_quote(q: dict | None, ref_close_cents: int, code: str) -> bool:
    if not q or not q.get("open") or int(q.get("pc", 0)) != ref_close_cents:
        return False
    nm = str(q.get("name", "")).strip().upper()
    if not nm or re.search(r"ST|退|^[NCS]", nm):
        return False
    cup = int(q.get("cup") or 0)
    if cup not in (0, F.limit_up_cents(ref_close_cents, code)):
        return False
    return True


def evaluate_open_orders(plan: dict, quotes: dict[str, dict], trade_date: str, open_positions: list[dict]) -> dict:
    """Verify 09:25+ opening quotes, enforce per-engine caps + G1 (strict 1-per-family/day) + 4-slot cap."""
    fore_univ = plan.get("fore_sealed_universe", {})

    def peers_positive(peers: list[str]) -> bool:
        vals = []
        for c in peers:
            info = fore_univ.get(c)
            q = quotes.get(c)
            if info and _valid_quote(q, int(info["close_cents"]), c):
                vals.append(100.0 * (q["open"] - q["pc"]) / q["pc"])
        return bool(vals) and median(vals) > 0.0

    # Group by engine to verify each engine's exact open-time trigger & cap
    by_engine: dict[str, list[dict]] = defaultdict(list)
    by_code_plan = {s["code"]: s for s in plan.get("candidates", [])}
    for s in plan.get("candidates", []):
        for tr in s.get("triggers", []):
            by_engine[tr["engine_key"]].append({"stock": s, "trig": tr})

    triggered_by_code: dict[str, list[dict]] = defaultdict(list)
    audit_rows = []

    for ek, items in by_engine.items():
        spec = cfg.ENGINES[ek]
        eligible = []
        for it in items:
            s, tr = it["stock"], it["trig"]
            code, ref_c = s["code"], int(s["close_cents"])
            q = quotes.get(code)
            op = int(q["open"]) if q and q.get("open") else 0
            gap_pct = (100.0 * (op - ref_c) / ref_c) if (q and int(q.get("pc", 0)) == ref_c and op > 0) else None
            dn, up = F.limit_down_cents(ref_c, code), F.limit_up_cents(ref_c, code)

            if not q:
                st = "缺少开盘报价"
            elif not _valid_quote(q, ref_c, code):
                st = "参考价变化/风险/停牌跳过"
            elif not (dn < op < up):
                st = "开盘封涨跌停跳过"
            elif not (int(tr["low_cents"]) <= op <= int(tr["high_cents"])):
                st = "区间外"
            elif ek == "ortho.fore" and tr.get("sub_module") == "M2" and not peers_positive(tr.get("industry_peers", [])):
                st = "M2同业中位数≤0跳过"
            else:
                st = "合格"
                eligible.append((tr["rank_in_engine"], s, tr, op, gap_pct))

            audit_rows.append({
                "code": code, "name": s["name"], "engine_name": spec.name, "family_cn": spec.family_cn,
                "score": s["score"], "close": s["close"], "gap_text": tr["gap_text"],
                "open": (round(op / 100.0, 2) if op else None),
                "gap_pct": (round(gap_pct, 2) if gap_pct is not None else None),
                "status": st,
            })

        # Engine-specific open sorting
        if ek == "ortho.fb":
            eligible.sort(key=lambda t: (0 if t[2].get("tier") == "C2" else 1, t[4], t[1]["code"]))
        elif ek == "ortho.fore":
            c_only = [t for t in eligible if t[2].get("sub_module") == "C"]
            if c_only:
                c_only.sort(key=lambda t: (0 if t[3] * 100 < 97 * int(t[1]["close_cents"]) else 1, -float(t[2].get("amount", 0)), t[1]["code"]))
                eligible = c_only
        elif ek == "v1125.2j3":
            eligible.sort(key=lambda t: (-t[4], t[1]["code"]))
        else:
            eligible.sort(key=lambda t: (t[0], t[1]["code"]))

        for _, s, tr, op, gp in eligible[: spec.max_daily]:
            triggered_by_code[s["code"]].append({
                "engine_key": ek,
                "engine_name": spec.name,
                "source": spec.source,
                "family": spec.family,
                "family_cn": spec.family_cn,
                "engine_score": float(tr["engine_score"]),
                "open": round(op / 100.0, 2),
                "gap_pct": round(gp, 2),
                "exit_rule": tr["exit_rule"],
            })

    # Re-score triggered stocks & enforce S-tier >= 82 + G1 (1/family/day) + max_daily=2 + 4-slot cap!
    ranked_triggered = []
    for code, hits in triggered_by_code.items():
        base_s = by_code_plan[code]
        fam_best: dict[str, dict] = {}
        for h in hits:
            f = h["family"]
            if f not in fam_best or h["engine_score"] > fam_best[f]["engine_score"]:
                fam_best[f] = h
        ordered = sorted(fam_best.values(), key=lambda x: -x["engine_score"])
        lead = ordered[0]
        extra_pos = [x for x in ordered[1:] if x["engine_score"] >= 66.0]
        res_bonus = min(len(extra_pos) * cfg.CROSS_FAMILY_BONUS_PER_FAM, cfg.CROSS_FAMILY_BONUS_CAP)
        f6 = base_s.get("u1_score6")
        f6_adj = round((f6 - 0.5) * cfg.U1_F6_WEIGHT, 2) if f6 is not None else 0.0
        penny_pen = -5.0 if 0 < base_s["close"] < 3.0 else 0.0
        final_score = round(min(99.0, max(35.0, lead["engine_score"] + res_bonus + f6_adj + penny_pen)), 1)
        if final_score < cfg.MIN_S_SCORE:
            continue
        ranked_triggered.append({
            "sig_date": plan["date"],
            "code": code,
            "name": base_s["name"],
            "board": base_s["board"],
            "close": base_s["close"],
            "open": lead["open"],
            "gap_pct": lead["gap_pct"],
            "score": final_score,
            "lead_engine": lead["engine_key"],
            "lead_engine_name": lead["engine_name"],
            "lead_source": lead["source"],
            "lead_family": lead["family"],
            "lead_family_cn": lead["family_cn"],
            "lead_exit_rule": lead["exit_rule"],
            "triggered_engines": [h["engine_name"] for h in sorted(hits, key=lambda x: -x["engine_score"])],
            "n_families": len(ordered),
        })

    ranked_triggered.sort(key=lambda x: (-x["score"], -x["n_families"], x["code"]))

    # Enforce strict G1 (max 1 per family per day), max_daily=2, max_slots=4, no duplicate held code
    held_codes = {p["code"] for p in open_positions}
    avail_slots = max(0, cfg.MAX_CONCURRENT_SLOTS - len(open_positions))
    chosen = []
    skipped_by_g1 = []
    used_fams = set()

    for st in ranked_triggered:
        if len(chosen) >= min(cfg.MAX_DAILY_BUYS, avail_slots):
            break
        if st["code"] in held_codes:
            continue
        if st["lead_family"] in used_fams:
            skipped_by_g1.append(st)
            continue
        chosen.append(st)
        used_fams.add(st["lead_family"])

    brake = plan["brake"]
    return {
        "schema": 1,
        "trade_date": trade_date,
        "signal_date": plan["date"],
        "checked_at": dt.datetime.now(CN).isoformat(timespec="seconds"),
        "macro": plan["macro"],
        "brake": brake,
        "is_sleeping": bool(brake["is_sleeping"]),
        "chosen": chosen,
        "skipped_by_g1": skipped_by_g1,
        "all_triggered_s": ranked_triggered,
        "audit_rows": audit_rows,
    }
