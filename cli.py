#!/usr/bin/env python3
"""CLI entrypoint for ranker-brake: ONLY executes S-tier + G1 + Trailing-10 Temperature Brake (SLEEP)."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import engine as ENG
import fetchers as F
import ledger as LG
import report as RP

CN = ZoneInfo("Asia/Shanghai")
ROOT = Path(__file__).resolve().parent
REPORTS_DIR = ROOT / "reports"
CACHE_DIR = ROOT / ".cache"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _auto_backfill_missed_open(ledger: dict, signal_date: str, out_dir: Path) -> None:
    """If yesterday's post-close plan was meant for `signal_date` open, and 09:31 open run was missed,
    backfill the shadow entry using Tencent's official daily open so the shadow ledger NEVER has gaps.
    """
    open_json = out_dir / "open" / f"{signal_date}.json"
    if open_json.exists():
        return
    # Find any previous plan whose next_session == signal_date
    for p in sorted(out_dir.glob("202*.json"), reverse=True)[:5]:
        try:
            prev_plan = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if prev_plan.get("next_session") != signal_date:
            continue
        codes = {s["code"] for s in prev_plan.get("candidates", [])}
        for s in prev_plan.get("candidates", []):
            for tr in s.get("triggers", []):
                for pr in tr.get("industry_peers", []):
                    codes.add(F.clean_code(pr))
        if not codes:
            return
        # Reconstruct open quotes from Tencent daily bars on signal_date
        quotes = {}
        start_d = (dt.date.fromisoformat(signal_date) - dt.timedelta(days=10)).isoformat()
        for c in sorted(codes):
            bars = F.fetch_qfq_bars(c, start_d, signal_date)
            if signal_date in bars:
                ds = sorted(d for d in bars.keys() if d <= signal_date)
                idx = ds.index(signal_date)
                if idx > 0:
                    pc = round(bars[ds[idx - 1]]["close"] * 100)
                    op = round(bars[signal_date]["open"] * 100)
                    quotes[c] = {"name": c, "pc": pc, "open": op, "cup": F.limit_up_cents(pc, c), "cdn": F.limit_down_cents(pc, c)}
        if quotes:
            res = ENG.evaluate_open_orders(prev_plan, quotes, signal_date, ledger.get("open_positions", []))
            LG.record_open_entries(ledger, res["chosen"], signal_date, res["is_sleeping"])
        break


def run_close(date_arg: str | None, local_repos: Path | None, force: bool, out_dir: Path, skip_settle: bool) -> int:
    signal_date, next_session = F.resolve_trading_day(date_arg, CACHE_DIR)
    dated_json = out_dir / f"{signal_date}.json"
    ledger_path = out_dir / "shadow_ledger.json"

    if dated_json.exists() and not force:
        try:
            old = json.loads(dated_json.read_text(encoding="utf-8"))
            if old.get("complete") is True and old.get("date") == signal_date:
                print(f"[SKIP] {signal_date} 盘后报告已完整就绪 (5/5 仓)，跳过重复运行。")
                return 0
        except Exception:
            pass

    ledger = LG.load_ledger(ledger_path)
    newly_closed = []
    if not skip_settle:
        _auto_backfill_missed_open(ledger, signal_date, out_dir)
        newly_closed = LG.settle_open_positions(ledger, signal_date)
        LG.save_ledger(ledger_path, ledger)

    brake = LG.evaluate_brake(ledger, signal_date)
    print(f"[BRAKE] {signal_date} 状态={brake['status']} | 近10笔均值={brake['avg_ret_pct']:+.2f}% | 胜率={brake['win_rate_pct']:.1f}%", flush=True)

    sources = {
        "ortho": F.load_ortho(signal_date, local_repos),
        "meitian": F.load_meitian(signal_date, local_repos),
        "V1125": F.load_v1125(signal_date, local_repos),
        "alpha-quant-hub": F.load_hub(signal_date, local_repos),
        "daily-master-quant": F.load_dmq(signal_date, local_repos),
        "top": F.load_top_inst(signal_date, local_repos),
    }
    if all(not s.get("ok") for s in sources.values()):
        print(f"[PENDING] 核心上游仓库 (ortho / meitian) 均尚未发布 {signal_date} 报告，暂不覆盖现有文件。")
        return 2

    plan = ENG.build_postclose_plan(signal_date, next_session, sources, brake, ledger.get("open_positions", []))
    md = RP.render_postclose_md(plan, ledger, newly_closed)
    js = json.dumps(plan, ensure_ascii=False, indent=2)

    _write(out_dir / f"{signal_date}.md", md)
    _write(dated_json, js)

    latest_json = out_dir / "latest.json"
    update_latest = True
    if latest_json.exists():
        try:
            if json.loads(latest_json.read_text(encoding="utf-8")).get("date", "") > signal_date:
                update_latest = False
        except Exception:
            pass
    if update_latest:
        _write(out_dir / "latest.md", md)
        _write(latest_json, js)

    print(
        f"[DONE] {signal_date} 盘后报告已生成：就绪 {plan['ready_sources']}/{plan['total_sources']} 仓，"
        f"S级候选 {len(plan['candidates'])} 只，刹车状态={brake['status']}。"
    )
    return 0 if plan["complete"] else 2


def run_open(date_arg: str | None, force: bool, out_dir: Path, quotes_file: Path | None) -> int:
    latest_json = out_dir / "latest.json"
    if not latest_json.exists():
        print("[ERROR] 缺少盘后计划 reports/latest.json，请先运行盘后模式。")
        return 1

    plan = json.loads(latest_json.read_text(encoding="utf-8"))
    now = dt.datetime.now(CN)
    trade_date = date_arg or now.date().isoformat()
    expected = plan.get("next_session")
    if not quotes_file and expected and trade_date != expected:
        print(f"[SKIP] 当前日期 {trade_date} 与盘后计划执行日 {expected} 不一致，跳过。")
        return 0
    if not quotes_file:
        hhmm = now.strftime("%H%M")
        if hhmm < "0926" or hhmm > "1510":
            print(f"[SKIP] 当前北京时间 {now.strftime('%H:%M')} 不在 09:26~15:10 开盘核对窗口内。")
            return 0

    open_dir = out_dir / "open"
    dated_json = open_dir / f"{trade_date}.json"
    if dated_json.exists() and not force:
        print(f"[SKIP] {trade_date} 开盘终榜已存在，跳过重复生成。")
        return 0

    ledger_path = out_dir / "shadow_ledger.json"
    ledger = LG.load_ledger(ledger_path)

    codes = {s["code"] for s in plan.get("candidates", [])}
    for s in plan.get("candidates", []):
        for tr in s.get("triggers", []):
            for pr in tr.get("industry_peers", []):
                codes.add(F.clean_code(pr))

    if quotes_file:
        quotes = json.loads(quotes_file.read_text(encoding="utf-8"))
    else:
        print(f"[OPEN] 正在拉取 {trade_date} 09:25+ 实时开盘报价（{len(codes)} 只）...", flush=True)
        quotes = F.fetch_opening_quotes(codes, trade_date)
        if not quotes and codes:
            print("[ERROR] 未获取到有效 09:25+ 开盘报价。")
            return 2

    res = ENG.evaluate_open_orders(plan, quotes, trade_date, ledger.get("open_positions", []))
    # Always record triggered S-tier picks into shadow ledger (even during SLEEP!)
    LG.record_open_entries(ledger, res["chosen"], trade_date, res["is_sleeping"])
    LG.save_ledger(ledger_path, ledger)

    md = RP.render_open_md(res)
    js = json.dumps(res, ensure_ascii=False, indent=2)
    _write(open_dir / f"{trade_date}.md", md)
    _write(dated_json, js)
    _write(open_dir / "latest.md", md)
    _write(open_dir / "latest.json", js)

    print(
        f"[DONE] {trade_date} 开盘终榜已生成：刹车={res['brake']['status']}，"
        f"入选 {len(res['chosen'])} 只 ({[x['code'] for x in res['chosen']]})，已写入虚拟账本。"
    )
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="ranker-brake：五仓 S 级 + 同族限1 + 近10笔虚拟账本休眠刹车")
    ap.add_argument("--open", action="store_true", help="09:31 开盘核对并记录虚拟账本")
    ap.add_argument("--date", type=str, default=None, help="指定信号日（close）或交易日（open）YYYY-MM-DD")
    ap.add_argument("--force", action="store_true", help="强制重算已有报告")
    ap.add_argument("--local-repos", type=Path, default=None, help="本地五仓根目录（离线测试用）")
    ap.add_argument("--quotes-file", type=Path, default=None, help="离线开盘报价 JSON")
    ap.add_argument("--skip-settle", action="store_true", help="跳过盘后虚拟账本结算（仅离线测试用）")
    ap.add_argument("--out", type=Path, default=REPORTS_DIR, help="输出目录")
    args = ap.parse_args()

    if args.open:
        return run_open(args.date, args.force, args.out, args.quotes_file)
    return run_close(args.date, args.local_repos, args.force, args.out, args.skip_settle)


if __name__ == "__main__":
    sys.exit(main())
