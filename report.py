"""Clean, mobile-friendly Markdown renderers for ranker-brake post-close and 09:31 open reports."""
from __future__ import annotations


def render_postclose_md(plan: dict, ledger: dict, newly_closed: list[dict]) -> str:
    b = plan["brake"]
    m = plan["macro"]
    comp = f"完整 ({plan['ready_sources']}/{plan['total_sources']})" if plan["complete"] else f"⚠️ 部分就绪 ({plan['ready_sources']}/{plan['total_sources']})"
    mode_tag = "【仅虚拟跟踪 · 实盘空仓】" if b["is_sleeping"] else "【实盘正常参与 1~2 笔】"

    lines = [
        f"# 温度刹车策略日报 · {plan['date']} {b['badge']}",
        "",
        f"> 对应执行日：**{plan['next_session'] or '下一交易日'}** · 上游状态：**{comp}** · 生成时间 `{plan['generated_at']}`",
        "> 规则：**仅执行 S 级（≥82分）+ 严格同日同族限 1 笔（G1）+ 近 10 笔已平仓虚拟账本均值 < 0% 自动休眠（0 仓位）**",
        "",
        "---",
        "",
        "## 一、今日温度刹车总指令",
        "",
        f"- **当前状态**：**{b['badge']}**",
        f"- **明日实盘指令**：{b['instruction']}",
        f"- **近 {b['window_size']} 笔已平仓温度**：均笔 **`{b['avg_ret_pct']:+.2f}%`** ｜ 胜率 **`{b['win_rate_pct']:.1f}%`**（累计已平仓 {b['total_closed']} 笔）",
        f"- **重启 / 缓冲提示**：{b['restart_hint']}",
        f"- **大盘背景**：{m['regime_label']}（沪深300 `{m.get('hs300_close', '—')}` / MA20 `{m.get('hs300_ma20', '—')}` · 中证1000 `{m.get('zz1000_close', '—')}` / MA20 `{m.get('zz1000_ma20', '—')}`）",
        f"- **虚拟账本在持**：`{plan['open_shadow_count']} / 4` 仓（明日可用空位 `{plan['available_slots']}` 仓，每日最多开 `2` 笔）",
        "",
    ]

    if newly_closed:
        lines += [
            "### 今日新平仓结算（虚拟账本）",
            "",
            "| 买入日 | 卖出日 | 代码 | 名称 | 主导策略 | 买入价 | 卖出价 | 顺延 | 净收益% |",
            "|---|---|---|---|---|---:|---:|---:|---:|",
        ]
        for t in newly_closed:
            lines.append(
                f"| {t['buy_date']} | {t['sell_date']} | `{t['code']}` | **{t['name']}** | {t['lead_engine']} "
                f"| {t['buy_px']:.2f} | {t['sell_px']:.2f} | {('+' + str(t['ext']) + '板') if t['ext'] else '—'} | **{t['ret_pct']:+.2f}%** |"
            )
        lines.append("")

    # Tomorrow's S-tier watchlist
    cands = plan.get("candidates", [])
    lines += [
        f"## 二、明日 09:25 S 级候选清单 {mode_tag}（共 {len(cands)} 只）",
        "",
    ]
    if cands:
        if b["is_sleeping"]:
            lines += [
                "> ⚠️ **当前处于休眠期：以下标的实盘一律不买！** 系统将在明日 09:31 自动把触发的 1~2 只记入虚拟账本，用于监测是否翻正重启。",
                "",
            ]
        lines += [
            "| 顺位 | 综合分 | 代码 | 名称 | 板块 | 昨收 | 主导策略（来源） | 正交族 | 明日开盘触发价 | 退出纪律 |",
            "|---:|---:|---|---|---|---:|---|---|---|---|",
        ]
        for idx, s in enumerate(cands, 1):
            lines.append(
                f"| {idx} | **{s['score']:.1f}** | `{s['code']}` | **{s['name']}** | {s['board']} | {s['close']:.2f} "
                f"| {s['lead_engine_name']} (`{s['lead_source']}`) | {s['lead_family_cn']} | **{s['lead_gap_text']}** | {s['lead_exit_rule']} |"
            )
        lines.append("")
    else:
        lines += ["明日无达到 S 级（≥82 分）门槛的候选，继续空仓等待。", ""]

    # Trailing 10 closed shadow trades table (transparent audit of brake state!)
    tail = b.get("trailing_trades", [])
    lines += [
        f"## 三、温度刹车依据：最近 {len(tail)} 笔已平仓虚拟账本明细",
        "",
        "| 序 | 买入日 | 卖出日 | 代码 | 名称 | 主导策略 | 净收益% | 实盘状态 |",
        "|---:|---|---|---|---|---|---:|---|",
    ]
    for idx, t in enumerate(tail, 1):
        ex_tag = "实盘" if t.get("real_executed") else "休眠虚拟"
        slide_mark = " *(下笔滑出)*" if idx == 1 and len(tail) == b["window_size"] else ""
        lines.append(
            f"| {idx} | {t['buy_date']} | {t['sell_date']} | `{t['code']}` | {t['name']}{slide_mark} "
            f"| {t['lead_engine']} | **{t['ret_pct']:+.2f}%** | {ex_tag} |"
        )
    lines.append("")

    # Open shadow positions
    open_pos = ledger.get("open_positions", [])
    if open_pos:
        lines += [
            f"## 四、当前在持虚拟仓位（{len(open_pos)} 只，待后续收盘结算）",
            "",
            "| 买入日 | 代码 | 名称 | 主导策略 | 买入价 | 缺口% | 实盘状态 |",
            "|---|---|---|---|---:|---:|---|",
        ]
        for p in open_pos:
            lines.append(
                f"| {p['buy_date']} | `{p['code']}` | **{p['name']}** | {p['lead_engine']} "
                f"| {p['buy_px']:.2f} | {p['gap_pct']:+.2f}% | {'实盘' if p.get('real_executed') else '休眠虚拟'} |"
            )
        lines.append("")

    # Upstream status
    lines += [
        "## 五、上游 5 仓同步状态",
        "",
        " ｜ ".join(f"`{k}`: {'✅' if v['ok'] else '⏳ ' + v['detail']}" for k, v in plan["sources"].items()),
        "",
        f"[当日计划 JSON]({plan['date']}.json) · [最新 09:31 开盘核对](open/latest.md) · [虚拟账本 JSON](shadow_ledger.json)",
        "",
        "> 仅供量化研究与纸面纪律跟踪，不构成投资建议，不连接券商自动下单。",
    ]
    return "\n".join(lines) + "\n"


def render_open_md(res: dict) -> str:
    b = res["brake"]
    chosen = res.get("chosen", [])
    skipped_g1 = res.get("skipped_by_g1", [])

    if res["is_sleeping"]:
        title_badge = "🔴 策略休眠 · 今日实盘空仓 0%"
        banner = "> 🛑 **休眠指令：近 10 笔已平仓均值为 `{:+.2f}%` (< 0%)，今日实盘严格空仓不下单！** 下表标的仅自动记入虚拟账本，用于监测重启信号。".format(b["avg_ret_pct"])
    else:
        title_badge = "🟢 正常运行 · 实盘执行终榜"
        banner = "> ✅ **开仓指令：近 10 笔已平仓均值为 `{:+.2f}%` (≥ 0%)，今日按以下 S 级锁榜执行（每笔 25% 固定仓位）。**".format(b["avg_ret_pct"])

    lines = [
        f"# 09:31 开盘终榜 · {res['trade_date']} ｜ {title_badge}",
        "",
        f"> 对应盘后信号日 **{res['signal_date']}** · 核对时间 `{res['checked_at']}` · 市场状态：**{res['macro']['regime_label']}**",
        "",
        banner,
        "",
        f"- **重启 / 缓冲提示**：{b['restart_hint']}",
        "",
        "---",
        "",
    ]

    sec_title = "## 一、今日虚拟跟踪入账名单（实盘不买）" if res["is_sleeping"] else "## 一、今日实盘优先执行名单（1~2 笔，每笔 25%）"
    lines += [sec_title, ""]
    if chosen:
        lines += [
            "| 顺位 | 终榜分 | 代码 | 名称 | 板块 | 昨收 | 正式开盘 | 缺口% | 触发主导策略（来源） | 正交族 | 退出纪律 |",
            "|---:|---:|---|---|---|---:|---:|---:|---|---|---|",
        ]
        for idx, s in enumerate(chosen, 1):
            lines.append(
                f"| **#{idx}** | **{s['score']:.1f}** | `{s['code']}` | **{s['name']}** | {s['board']} "
                f"| {s['close']:.2f} | **{s['open']:.2f}** | {s['gap_pct']:+.2f}% "
                f"| {s['lead_engine_name']} (`{s['lead_source']}`) | {s['lead_family_cn']} | {s['lead_exit_rule']} |"
            )
        lines.append("")
    else:
        lines += ["今日 09:25 无满足 S 级（≥82 分）且落入开盘触发区间的标的，今日 **0 笔**（含虚拟盘）。", ""]

    if skipped_g1:
        lines += [
            "## 二、同日同族限制（G1）自动拦截明细",
            "",
            "> 以下标的虽达 S 级且触发开盘区间，但因当日同一正交族已入选更高分标的，按 G1 纪律自动跳过：",
            "",
        ]
        for s in skipped_g1:
            lines.append(f"- `{s['code']}` **{s['name']}**（{s['lead_engine_name']} / {s['lead_family_cn']}，终榜分 {s['score']:.1f}，开盘 {s['open']:.2f} / {s['gap_pct']:+.2f}%）")
        lines.append("")

    # Compact audit table
    lines += [
        "## 三、S 级候选开盘核验明细",
        "",
        "| 代码 | 名称 | 策略 | 昨收 | 触发区间 | 正式开盘 | 缺口% | 判定 |",
        "|---|---|---|---:|---|---:|---:|---|",
    ]
    for r in res.get("audit_rows", []):
        op_s = f"{r['open']:.2f}" if r["open"] is not None else "—"
        gp_s = f"{r['gap_pct']:+.2f}%" if r["gap_pct"] is not None else "—"
        lines.append(f"| `{r['code']}` | {r['name']} | {r['engine_name']} | {r['close']:.2f} | {r['gap_text']} | {op_s} | {gp_s} | {r['status']} |")

    lines += [
        "",
        f"[当日开盘 JSON]({res['trade_date']}.json) · [返回盘后日报](../latest.md)",
        "",
        "> 仅核对 09:25 后腾讯正式开盘价与当日参考前收；停牌、除权、ST/退市及开盘封涨跌停已自动跳过。",
    ]
    return "\n".join(lines) + "\n"
