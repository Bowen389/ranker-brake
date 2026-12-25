"""Shadow paper ledger & zero-lookahead Trailing-10 Strategy Temperature Brake.

Key invariant:
  - The shadow ledger ALWAYS records & settles every triggered S-tier trade (even during SLEEP!),
    using strict T+1 open -> T+2 close (+ limit-up deferral up to engine max_ext; 2j3 T+1 ZT -> T+2 open).
  - Brake evaluation for `asof_date` uses ONLY closed shadow trades with `sell_date <= asof_date`
    (strictly settled before tomorrow's open — ZERO lookahead!).
  - Rule:
      trailing 10 closed mean net return >= 0.0%  -> OPEN  (🟢 正常运行，实盘参与 1~2 笔)
      trailing 10 closed mean net return <  0.0%  -> SLEEP (🔴 策略休眠，实盘空仓 0%，仅虚拟跟踪)
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Callable

import config as cfg
import fetchers as F


def load_ledger(path: Path) -> dict:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {
        "schema": 1,
        "window": cfg.BRAKE_WINDOW,
        "threshold_pct": cfg.BRAKE_THRESHOLD_PCT,
        "open_positions": [],
        "closed_trades": [],
        "last_settled_date": "",
    }


def save_ledger(path: Path, ledger: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")


def evaluate_brake(ledger: dict, asof_date: str) -> dict:
    """Compute exact zero-lookahead temperature brake status as of `asof_date` close (for next trading day).

    Only considers closed shadow trades with `sell_date <= asof_date`.
    """
    settled = [t for t in ledger.get("closed_trades", []) if str(t.get("sell_date", "")) <= asof_date]
    # Keep deterministic chronological order
    settled.sort(key=lambda t: (t.get("sell_date", ""), t.get("buy_date", ""), t.get("code", "")))

    n_total = len(settled)
    w = cfg.BRAKE_WINDOW
    tail = settled[-w:] if n_total >= w else settled
    n_win = len(tail)

    if n_win < w:
        avg_pct = sum(float(t["ret_pct"]) for t in tail) / n_win if n_win else 0.0
        wr_pct = sum(1 for t in tail if float(t["ret_pct"]) > 0) / n_win * 100.0 if n_win else 0.0
        return {
            "status": "OPEN",
            "is_sleeping": False,
            "badge": "🟢 正常运行（样本累计中）",
            "instruction": "实盘正常参与 1~2 笔（每笔 25%，同日同族限 1 笔）",
            "window_size": w,
            "sample_count": n_win,
            "total_closed": n_total,
            "avg_ret_pct": round(avg_pct, 2),
            "win_rate_pct": round(wr_pct, 1),
            "trailing_trades": tail,
            "restart_hint": f"当前累计 {n_win}/{w} 笔已平仓记录，满 {w} 笔后启用温度刹车。",
        }

    sum_pct = sum(float(t["ret_pct"]) for t in tail)
    avg_pct = sum_pct / float(w)
    wr_pct = sum(1 for t in tail if float(t["ret_pct"]) > 0) / float(w) * 100.0
    is_sleep = avg_pct < cfg.BRAKE_THRESHOLD_PCT

    # Compute exact restart/sleep threshold for the very next settled shadow trade!
    oldest = tail[0]
    remaining_9_sum = sum_pct - float(oldest["ret_pct"])
    needed_next_ret = round(-remaining_9_sum, 2)

    if is_sleep:
        if needed_next_ret <= 20.0:
            hint = (
                f"下一笔虚拟平仓后将滑出 `{oldest['buy_date']} {oldest['name']} ({oldest['ret_pct']:+.2f}%)`；"
                f"若新平仓单笔收益 ≥ **{needed_next_ret:+.2f}%**，近 10 笔均值即可翻正并**自动重启实盘**！"
            )
        else:
            hint = (
                f"下一笔虚拟平仓后将滑出 `{oldest['buy_date']} {oldest['name']} ({oldest['ret_pct']:+.2f}%)`，"
                f"剩余 9 笔累计 `{remaining_9_sum:+.2f}%`，预计还需 **2~3 笔**正向虚拟平仓把均值拉回 ≥ 0% 后重启。"
            )
        return {
            "status": "SLEEP",
            "is_sleeping": True,
            "badge": "🔴 策略休眠（实盘空仓 0%）",
            "instruction": "今日实盘 **空仓观望、不下单**；以下候选仅记入虚拟纸面账本用于监测重启信号。",
            "window_size": w,
            "sample_count": w,
            "total_closed": n_total,
            "avg_ret_pct": round(avg_pct, 2),
            "win_rate_pct": round(wr_pct, 1),
            "trailing_trades": tail,
            "needed_next_ret_pct": needed_next_ret,
            "restart_hint": hint,
        }
    else:
        return {
            "status": "OPEN",
            "is_sleeping": False,
            "badge": "🟢 正常运行（实盘 100% 开启）",
            "instruction": "今日实盘正常执行 S 级（≥82 分）1~2 笔（每笔 25%，在持上限 4 仓，严格同日同族限 1 笔）。",
            "window_size": w,
            "sample_count": w,
            "total_closed": n_total,
            "avg_ret_pct": round(avg_pct, 2),
            "win_rate_pct": round(wr_pct, 1),
            "trailing_trades": tail,
            "buffer_next_ret_pct": needed_next_ret,
            "restart_hint": (
                f"当前温度健康（均值 `{avg_pct:+.2f}%`）；下一笔平仓后将滑出 `{oldest['buy_date']} {oldest['name']} ({oldest['ret_pct']:+.2f}%)`，"
                f"安全缓冲线为 `{needed_next_ret:+.2f}%`（低于此值将自动转入休眠）。"
            ),
        }


def settle_open_positions(
    ledger: dict,
    asof_date: str,
    bars_fetcher: Callable[[str, str, str], dict[str, dict]] = F.fetch_qfq_bars,
) -> list[dict]:
    """Settle all open shadow positions whose exit condition is satisfied on or before `asof_date`."""
    open_pos = ledger.get("open_positions", [])
    if not open_pos:
        ledger["last_settled_date"] = max(ledger.get("last_settled_date", ""), asof_date)
        return []

    existing_closed_keys = {(t["buy_date"], t["code"]) for t in ledger.get("closed_trades", [])}
    still_open = []
    newly_closed = []

    for pos in open_pos:
        code = pos["code"]
        buy_date = pos["buy_date"]
        if buy_date >= asof_date:
            # Bought today or in future -> cannot exit until at least T+2
            still_open.append(pos)
            continue

        start_fetch = (dt.date.fromisoformat(buy_date) - dt.timedelta(days=10)).isoformat()
        bars = bars_fetcher(code, start_fetch, asof_date)
        dates_sorted = sorted(d for d in bars.keys() if d <= asof_date)
        if buy_date not in bars or len(dates_sorted) < 2:
            still_open.append(pos)
            continue

        bi = dates_sorted.index(buy_date)
        if bi + 1 >= len(dates_sorted):
            still_open.append(pos)
            continue

        spec = cfg.ENGINES.get(pos["engine_key"])
        max_ext = spec.max_ext if spec else int(pos.get("max_ext", 3))
        is_2j3 = spec.special_2j3_exit if spec else False
        lim = 0.20 if F.is_20cm(code) else 0.10

        buy_qfq_open = float(bars[buy_date]["open"])
        if buy_qfq_open <= 0:
            still_open.append(pos)
            continue
        buy_eff = buy_qfq_open * cfg.BUY_COST_MULT

        # Check 2j3 special exit: sealed ZT on buy_date -> exit at T+2 open
        pc_buy = float(bars[dates_sorted[bi - 1]]["close"]) if bi > 0 else float(pos.get("close_sig", buy_qfq_open))
        sealed_buy = pc_buy > 0 and (bars[buy_date]["close"] / pc_buy - 1.0 >= lim - 0.005)

        exited = False
        sell_date = ""
        sell_px = 0.0
        ext_used = 0

        if is_2j3 and sealed_buy:
            d_t2 = dates_sorted[bi + 1]
            b_t2 = bars[d_t2]
            prev_c = bars[buy_date]["close"]
            # Check not limit-down open
            if b_t2["open"] > 0 and (b_t2["open"] / prev_c - 1.0 > -lim + 0.005):
                sell_date = d_t2
                sell_px = float(b_t2["open"])
                exited = True

        if not exited:
            cur = bi + 1  # T+2
            while cur < len(dates_sorted):
                d_cur = dates_sorted[cur]
                b_cur = bars[d_cur]
                b_prev = bars[dates_sorted[cur - 1]]
                if b_cur["vol"] <= 0 or b_cur["close"] <= 0 or b_prev["close"] <= 0:
                    cur += 1
                    continue
                day_r = b_cur["close"] / b_prev["close"] - 1.0
                if day_r <= -lim + 0.005:
                    # Limit-down close -> cannot sell, defer
                    cur += 1
                    continue
                if max_ext > 0 and ext_used < max_ext and day_r >= lim - 0.005:
                    # Limit-up close -> defer to next trading day
                    ext_used += 1
                    cur += 1
                    continue
                sell_date = d_cur
                sell_px = float(b_cur["close"])
                exited = True
                break

        if exited and sell_date:
            ret_pct = round(((sell_px * cfg.SELL_COST_MULT) / buy_eff - 1.0) * 100.0, 2)
            rec = {
                "sig_date": pos["sig_date"],
                "buy_date": buy_date,
                "sell_date": sell_date,
                "code": code,
                "name": pos["name"],
                "engine_key": pos["engine_key"],
                "lead_engine": pos["lead_engine"],
                "lead_source": pos["lead_source"],
                "lead_family": pos["lead_family"],
                "score": pos["score"],
                "gap_pct": pos["gap_pct"],
                "buy_px": round(buy_qfq_open, 2),
                "sell_px": round(sell_px, 2),
                "ext": ext_used,
                "ret_pct": ret_pct,
                "real_executed": bool(pos.get("real_executed", False)),
            }
            if (buy_date, code) not in existing_closed_keys:
                ledger["closed_trades"].append(rec)
                existing_closed_keys.add((buy_date, code))
                newly_closed.append(rec)
        else:
            still_open.append(pos)

    ledger["open_positions"] = still_open
    ledger["last_settled_date"] = max(ledger.get("last_settled_date", ""), asof_date)
    return newly_closed


def record_open_entries(ledger: dict, chosen_entries: list[dict], trade_date: str, is_sleeping: bool) -> list[dict]:
    """Idempotently record today's triggered S-tier entries into shadow_ledger.open_positions."""
    existing_keys = {(p["buy_date"], p["code"]) for p in ledger.get("open_positions", [])}
    existing_keys |= {(t["buy_date"], t["code"]) for t in ledger.get("closed_trades", [])}
    added = []
    for e in chosen_entries:
        k = (trade_date, e["code"])
        if k in existing_keys:
            continue
        pos = {
            "sig_date": e["sig_date"],
            "buy_date": trade_date,
            "code": e["code"],
            "name": e["name"],
            "engine_key": e["lead_engine"],
            "lead_engine": e["lead_engine_name"],
            "lead_source": e["lead_source"],
            "lead_family": e["lead_family"],
            "lead_family_cn": e["lead_family_cn"],
            "score": e["score"],
            "close_sig": e["close"],
            "buy_px": e["open"],
            "gap_pct": e["gap_pct"],
            "max_ext": cfg.ENGINES[e["lead_engine"]].max_ext,
            "real_executed": not is_sleeping,
        }
        ledger["open_positions"].append(pos)
        existing_keys.add(k)
        added.append(pos)
    return added
