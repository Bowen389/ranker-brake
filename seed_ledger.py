# -*- coding: utf-8 -*-
"""Seed reports/shadow_ledger.json from verified 2026-08-03 ~ 2026-12-24 closed G1 S-tier trades
AND generate standalone reports/backtest_aug_dec25.html comparing Brake-Sleep vs Baseline.
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np

ROOT = Path(r"C:\Users\HBWve\.gemini\antigravity\scratch\ranker-brake")
SRC_JSON = Path(r"C:\Users\HBWve\.gemini\antigravity\scratch\daily-ranker\reports\aug_to_dec25_2026_trades.json")
sys.path.insert(0, str(ROOT))
import config as cfg
import ledger as LG

ENGINE_KEY_BY_NAME = {v.name: k for k, v in cfg.ENGINES.items()}
FAM_KEY_BY_CN = {v.family_cn: v.family for v in cfg.ENGINES.values()}


def _fix_gap(v: float) -> float:
    return round(v * 0.01, 2) if abs(v) > 25.0 else round(v, 2)


def main():
    raw = json.loads(SRC_JSON.read_text(encoding="utf-8"))
    base_trades = raw["mode_s"]["trades"]
    dates = raw["mode_s"]["curves"]["dates"]
    hs_nav = raw["hs300_nav"]
    hs_ret = raw["hs300_ret_pct"]

    # Step 1: Apply strict G1 (max 1 trade per orthogonal family per day) across Aug 3 ~ Dec 24 closed trades
    seen_df = set()
    g1_trades = []
    for t in base_trades:
        k = (t["buy_date"], t["lead_family"])
        if k in seen_df:
            continue
        seen_df.add(k)
        t_clean = dict(t)
        t_clean["gap_pct"] = _fix_gap(float(t["gap_pct"]))
        g1_trades.append(t_clean)

    # Step 2: Replay trailing-10 zero-lookahead sleep brake strictly on g1_trades
    closed_for_seed = []
    brake_trades_html = []
    base_trades_html = []

    date_pos = {d: i for i, d in enumerate(dates)}
    n_days = len(dates)
    dr_brake = np.zeros(n_days, dtype=float)
    dr_base = np.zeros(n_days, dtype=float)

    # Track compounded equity for brake & baseline
    def sim_curves_and_tags(trades_list, apply_brake: bool):
        dr = np.zeros(n_days, dtype=float)
        out_rows = []
        cum_pnl = 0.0
        comp_eq = 100000.0
        comp_open = []
        comp_curve = np.full(n_days, 100000.0, dtype=float)
        by_bd = {}
        # Pre-compute brake decision per trade strictly from prior closed trades (sell_date < buy_date)
        decisions = []
        for idx, t in enumerate(trades_list):
            bd = t["buy_date"]
            prior_closed = [x for x in trades_list[:idx] if x["sell_date"][:10] < bd]
            if len(prior_closed) >= 10:
                avg10 = float(np.mean([x["ret_pct"] for x in prior_closed[-10:]]))
            else:
                avg10 = 0.0
            sleeping = apply_brake and (len(prior_closed) >= 10) and (avg10 < 0.0)
            decisions.append((sleeping, round(avg10, 2)))

        for idx, t in enumerate(trades_list):
            sleeping, avg10 = decisions[idx]
            bd = t["buy_date"]
            sd_raw = t["sell_date"][:10]
            bi = date_pos.get(bd, 0)
            si = date_pos.get(sd_raw, n_days - 1)
            hold = max(1, si - bi + 1)
            ret = float(t["ret_pct"]) * 0.01
            pnl = 0.0 if sleeping else 25000.0 * ret
            if not sleeping:
                chunk = (ret / 4.0) / float(hold)
                for j in range(bi, min(si + 1, n_days)):
                    dr[j] += chunk
                by_bd.setdefault(bi, []).append((si, ret))
            cum_pnl += pnl
            row = dict(t)
            row["avg10_pre"] = avg10
            row["brake_state"] = "休眠跳过" if sleeping else "实盘执行"
            row["real_executed"] = not sleeping
            row["pnl_yuan"] = round(pnl, 2)
            row["cum_ret_pct"] = round(cum_pnl / 100000.0 * 100.0, 2)
            out_rows.append(row)

        # Compounded equity daily curve
        cash = 100000.0
        for i in range(n_days):
            cur_eq = cash + sum(p[1] for p in comp_open)
            for si, ret in by_bd.get(i, []):
                alloc = min(cur_eq / 4.0, cash)
                cash -= alloc
                comp_open.append((si, alloc, alloc * (1.0 + ret)))
            still = []
            for p in comp_open:
                if p[0] <= i:
                    cash += p[2]
                else:
                    still.append(p)
            comp_open = still
            comp_curve[i] = cash + sum(p[1] for p in comp_open)
        if comp_open:
            comp_curve[-1] = cash + sum(p[2] for p in comp_open)

        eq_s = 100000.0 * (1.0 + np.cumsum(dr))
        dd_s = (eq_s - np.maximum(100000.0, np.maximum.accumulate(eq_s))) / 100000.0
        tot = float(np.sum(dr))
        ann = tot * (252.0 / n_days)
        mdd = float(np.min(dd_s))
        vol = float(np.std(dr, ddof=1) * math.sqrt(252.0))
        sh = ann / vol if vol > 1e-9 else 0.0
        cal = ann / abs(mdd) if mdd < -1e-9 else 0.0

        exec_rows = [r for r in out_rows if r["real_executed"]]
        rets = np.array([r["ret_pct"] for r in exec_rows], dtype=float)
        wr = float((rets > 0).mean() * 100.0) if len(rets) else 0.0
        avg_r = float(rets.mean()) if len(rets) else 0.0
        pf = float(rets[rets > 0].sum() / abs(rets[rets < 0].sum())) if (rets < 0).any() else 9.99

        monthly = []
        for ym in sorted({d[:7] for d in dates}):
            idxs = [k for k, d in enumerate(dates) if d[:7] == ym]
            sub_e = [r for r in exec_rows if r["month"] == ym]
            sub_sk = [r for r in out_rows if r["month"] == ym and not r["real_executed"]]
            monthly.append({
                "month": ym,
                "exec_n": len(sub_e),
                "skip_n": len(sub_sk),
                "wr": round(float(np.mean([x["ret_pct"] > 0 for x in sub_e]) * 100.0), 1) if sub_e else 0.0,
                "ret_pct": round(float(np.sum(dr[idxs]) * 100.0), 2),
            })

        return {
            "summary": {
                "tot_simple_pct": round(tot * 100.0, 2),
                "ann_simple_pct": round(ann * 100.0, 1),
                "mdd_simple_pct": round(mdd * 100.0, 2),
                "tot_comp_pct": round((comp_curve[-1] / 100000.0 - 1.0) * 100.0, 2),
                "sharpe": round(sh, 2),
                "calmar": round(cal, 2),
                "exec_trades": len(exec_rows),
                "skip_trades": len(out_rows) - len(exec_rows),
                "win_rate_pct": round(wr, 1),
                "avg_ret_pct": round(avg_r, 2),
                "pf": round(pf, 2),
            },
            "curves": {
                "simple_nav": [round(float(x / 100000.0), 4) for x in eq_s],
                "comp_nav": [round(float(x / 100000.0), 4) for x in comp_curve],
                "dd_pct": [round(float(x * 100.0), 2) for x in dd_s],
            },
            "monthly": monthly,
            "rows": out_rows,
        }

    res_brake = sim_curves_and_tags(g1_trades, apply_brake=True)
    res_base = sim_curves_and_tags(base_trades, apply_brake=False)

    # Seed shadow_ledger.json with ALL closed G1 trades through 2026-12-24 (exclude 2026-12-25 open trade so cli --open records it cleanly!)
    for r in res_brake["rows"]:
        if r["buy_date"] >= "2026-12-25":
            continue
        ek = ENGINE_KEY_BY_NAME.get(r["lead_engine"], "ortho.g3")
        fam = FAM_KEY_BY_CN.get(r["lead_family"], "F_REBOUND")
        closed_for_seed.append({
            "sig_date": r["sig_date"],
            "buy_date": r["buy_date"],
            "sell_date": r["sell_date"][:10],
            "code": r["code"],
            "name": r["name"],
            "engine_key": ek,
            "lead_engine": r["lead_engine"],
            "lead_source": r["lead_source"],
            "lead_family": fam,
            "score": r["score"],
            "gap_pct": r["gap_pct"],
            "buy_px": r["buy_px"],
            "sell_px": r["sell_px"],
            "ext": r["ext"],
            "ret_pct": r["ret_pct"],
            "real_executed": r["real_executed"],
        })

    seed_ledger = {
        "schema": 1,
        "window": cfg.BRAKE_WINDOW,
        "threshold_pct": cfg.BRAKE_THRESHOLD_PCT,
        "open_positions": [],
        "closed_trades": closed_for_seed,
        "last_settled_date": "2026-12-24",
    }
    LG.save_ledger(ROOT / "reports" / "shadow_ledger.json", seed_ledger)

    # Build clean standalone HTML report inside ranker-brake/reports/backtest_aug_dec25.html
    payload = {
        "dates": dates,
        "hs300_nav": hs_nav,
        "hs300_ret_pct": hs_ret,
        "brake": res_brake,
        "base": res_base,
    }
    data_js = json.dumps(payload, ensure_ascii=False)
    html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Ranker Brake · 温度刹车（近10笔&lt;0休眠）2026.08~12.25 实证明细</title>
<style>
  :root {{ --bg:#0b1020; --card:#121933; --card2:#182246; --border:#263360; --text:#e8eeff; --muted:#8f9ec7; --up:#ff5c6c; --dn:#2bd48a; --blue:#5b8cff; --gold:#ffb84d; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:20px 24px 56px; background:var(--bg); color:var(--text); font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif; line-height:1.5; }}
  .wrap {{ max-width:1420px; margin:0 auto; }}
  .hero {{ background:linear-gradient(135deg,#17234c,#101730); border:1px solid var(--border); border-radius:16px; padding:20px 24px; margin-bottom:16px; }}
  .hero h1 {{ margin:0 0 6px; font-size:21px; }}
  .hero .sub {{ color:var(--muted); font-size:13px; }}
  .kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(175px,1fr)); gap:12px; margin-bottom:16px; }}
  .kpi {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:13px 15px; }}
  .kpi .l {{ color:var(--muted); font-size:12px; }}
  .kpi .v {{ font-size:22px; font-weight:700; margin:3px 0; }}
  .kpi .h {{ color:var(--muted); font-size:11px; }}
  .up {{ color:var(--up); }} .dn {{ color:var(--dn); }}
  .panel {{ background:var(--card); border:1px solid var(--border); border-radius:14px; padding:16px 18px; margin-bottom:16px; }}
  .ptitle {{ font-size:15px; font-weight:700; margin:0 0 12px; display:flex; justify-content:space-between; flex-wrap:wrap; gap:8px; align-items:center; }}
  canvas {{ width:100%; height:310px; display:block; cursor:crosshair; }}
  table {{ width:100%; border-collapse:collapse; font-size:12.5px; font-variant-numeric:tabular-nums; }}
  th,td {{ padding:7px 9px; border-bottom:1px solid rgba(38,51,96,0.7); text-align:right; white-space:nowrap; }}
  th {{ background:var(--card2); color:var(--muted); position:sticky; top:0; }}
  th.l,td.l {{ text-align:left; }}
  tr.skipped {{ opacity:0.52; }}
  .scroll {{ max-height:600px; overflow:auto; border:1px solid var(--border); border-radius:10px; }}
  .b-exec {{ background:rgba(91,140,255,0.22); color:#96b8ff; padding:2px 7px; border-radius:6px; font-size:11px; font-weight:600; }}
  .b-skip {{ background:rgba(255,184,77,0.18); color:#ffc978; padding:2px 7px; border-radius:6px; font-size:11px; font-weight:600; }}
  .filters {{ display:flex; gap:10px; flex-wrap:wrap; margin-bottom:10px; align-items:center; }}
  .filters select,.filters input {{ background:var(--card2); border:1px solid var(--border); color:var(--text); padding:6px 10px; border-radius:8px; font-size:12.5px; }}
  .tip {{ position:fixed; display:none; pointer-events:none; background:rgba(11,16,32,0.95); border:1px solid var(--blue); border-radius:8px; padding:8px 11px; font-size:12px; z-index:99; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="hero">
    <h1>Ranker Brake · 策略温度刹车（同族限1 + 近10笔&lt;0自动休眠）2026.08~12.25 实证</h1>
    <div class="sub">区间：<b>2026-08-03 ~ 2026-12-25 盘中</b>（99交易日，同期沪深300 <b>{hs_ret:+.2f}%</b>）｜仅做 S 级 ≥82 分（4仓×25%，每日1~2笔，双边30.2bp摩擦）｜零未来函数</div>
  </div>
  <div id="kpis" class="kpis"></div>
  <div class="panel">
    <div class="ptitle">
      <span>累计单利净值对比：温度刹车休眠版 vs 无刹车原版 vs 沪深300</span>
      <span style="font-size:12px;color:var(--muted)">🔴 刹车休眠版(单利) ｜ 🔵 无刹车原版(单利) ｜ ⚪ 沪深300</span>
    </div>
    <canvas id="cv"></canvas>
  </div>
  <div class="panel">
    <div class="ptitle"><span>月度表现拆解（含每月实盘笔数 vs 休眠过滤笔数）</span></div>
    <table id="tm"></table>
  </div>
  <div class="panel">
    <div class="ptitle"><span>全部虚拟账本与实盘执行明细（共 {len(res_brake['rows'])} 笔：实盘 {res_brake['summary']['exec_trades']} 笔 / 休眠跳过 {res_brake['summary']['skip_trades']} 笔）</span></div>
    <div class="filters">
      <select id="fm" onchange="renderTbl()"><option value="">全部月份</option></select>
      <select id="fs" onchange="renderTbl()"><option value="">全部状态</option><option value="exec">仅实盘执行</option><option value="skip">仅休眠跳过</option></select>
      <input id="fq" placeholder="搜索代码/名称/策略..." oninput="renderTbl()" />
      <span id="fstat" style="color:var(--muted);font-size:12px;margin-left:auto"></span>
    </div>
    <div class="scroll">
      <table>
        <thead><tr>
          <th>#</th><th class="l">买入日</th><th class="l">卖出日</th><th class="l">代码</th><th class="l">名称</th>
          <th>终榜分</th><th class="l">主导策略</th><th>开盘前近10笔</th><th class="l">刹车判定</th>
          <th>缺口%</th><th>买价</th><th>卖价</th><th>顺延</th><th>单笔净收益</th><th>实盘盈亏(元)</th><th>累计单利%</th>
        </tr></thead>
        <tbody id="tb"></tbody>
      </table>
    </div>
  </div>
</div>
<div id="tip" class="tip"></div>
<script>
const D = {data_js};
const bs = D.brake.summary, ns = D.base.summary;
document.getElementById('kpis').innerHTML = [
  {{ l:'刹车版单利累计', v:`+${{bs.tot_simple_pct.toFixed(2)}}%`, c:'up', h:`无刹车原版 +${{ns.tot_simple_pct.toFixed(2)}}%` }},
  {{ l:'刹车版复利累计', v:`+${{bs.tot_comp_pct.toFixed(2)}}%`, c:'up', h:`无刹车复利 +${{ns.tot_comp_pct.toFixed(2)}}%` }},
  {{ l:'刹车版最大回撤', v:`${{bs.mdd_simple_pct.toFixed(2)}}%`, c:'dn', h:`无刹车原版 ${{ns.mdd_simple_pct.toFixed(2)}}%` }},
  {{ l:'夏普 / 卡玛', v:`${{bs.sharpe.toFixed(2)}} / ${{bs.calmar.toFixed(2)}}`, c:'', h:`无刹车 ${{ns.sharpe.toFixed(2)}} / ${{ns.calmar.toFixed(2)}}` }},
  {{ l:'实盘笔数 / 休眠跳过', v:`${{bs.exec_trades}} / ${{bs.skip_trades}}`, c:'', h:`精准过滤 ${{bs.skip_trades}} 笔冷期交易` }},
  {{ l:'实盘胜率 / 均笔', v:`${{bs.win_rate_pct.toFixed(1)}}% / +${{bs.avg_ret_pct.toFixed(2)}}%`, c:'up', h:`盈利因子 PF = ${{bs.pf.toFixed(2)}}` }},
].map(k => `<div class="kpi"><div class="l">${{k.l}}</div><div class="v ${{k.c}}">${{k.v}}</div><div class="h">${{k.h}}</div></div>`).join('');

document.getElementById('tm').innerHTML = `<thead><tr><th class="l">月份</th><th>刹车版实盘笔数</th><th>休眠跳过笔数</th><th>实盘胜率</th><th>刹车版月收益</th><th>无刹车原版月收益</th></tr></thead><tbody>` +
  D.brake.monthly.map((m,i) => `<tr>
    <td class="l"><b>${{m.month}}</b></td><td>${{m.exec_n}}</td><td>${{m.skip_n}}</td><td>${{m.wr.toFixed(1)}}%</td>
    <td class="${{m.ret_pct>=0?'up':'dn'}}"><b>${{m.ret_pct>=0?'+':''}}${{m.ret_pct.toFixed(2)}}%</b></td>
    <td class="${{D.base.monthly[i].ret_pct>=0?'up':'dn'}}">${{D.base.monthly[i].ret_pct>=0?'+':''}}${{D.base.monthly[i].ret_pct.toFixed(2)}}%</td>
  </tr>`).join('') + '</tbody>';

const ms = [...new Set(D.brake.rows.map(r => r.month))].sort();
document.getElementById('fm').innerHTML = '<option value="">全部月份</option>' + ms.map(x => `<option value="${{x}}">${{x}}</option>`).join('');

function renderTbl() {{
  const fm = document.getElementById('fm').value, fs = document.getElementById('fs').value, q = document.getElementById('fq').value.trim().toLowerCase();
  const rows = D.brake.rows.filter(r => {{
    if (fm && r.month !== fm) return false;
    if (fs === 'exec' && !r.real_executed) return false;
    if (fs === 'skip' && r.real_executed) return false;
    if (q && !(r.code.includes(q) || r.name.toLowerCase().includes(q) || r.lead_engine.toLowerCase().includes(q))) return false;
    return true;
  }});
  const ex = rows.filter(x => x.real_executed);
  const pnl = ex.reduce((a,b) => a + b.pnl_yuan, 0);
  document.getElementById('fstat').innerHTML = `显示 ${{rows.length}} 笔（实盘 ${{ex.length}} 笔，实盘盈亏 <b class="${{pnl>=0?'up':'dn'}}">${{pnl>=0?'+':''}}${{pnl.toFixed(0)}}元</b>）`;
  document.getElementById('tb').innerHTML = rows.map((r,i) => `<tr class="${{r.real_executed?'':'skipped'}}">
    <td>${{i+1}}</td><td class="l"><b>${{r.buy_date}}</b></td><td class="l">${{r.sell_date}}</td>
    <td class="l"><code>${{r.code}}</code></td><td class="l"><b>${{r.name}}</b></td>
    <td>${{r.score.toFixed(1)}}</td><td class="l">${{r.lead_engine}}</td>
    <td class="${{r.avg10_pre>=0?'up':'dn'}}">${{r.avg10_pre>=0?'+':''}}${{r.avg10_pre.toFixed(2)}}%</td>
    <td class="l"><span class="${{r.real_executed?'b-exec':'b-skip'}}">${{r.brake_state}}</span></td>
    <td class="${{r.gap_pct>=0?'up':'dn'}}">${{r.gap_pct>=0?'+':''}}${{r.gap_pct.toFixed(2)}}%</td>
    <td>${{r.buy_px.toFixed(2)}}</td><td>${{r.sell_px.toFixed(2)}}</td><td>${{r.ext>0?'+'+r.ext+'板':'—'}}</td>
    <td class="${{r.ret_pct>=0?'up':'dn'}}"><b>${{r.ret_pct>=0?'+':''}}${{r.ret_pct.toFixed(2)}}%</b></td>
    <td class="${{r.pnl_yuan>=0?'up':'dn'}}">${{r.real_executed?((r.pnl_yuan>=0?'+':'')+r.pnl_yuan.toFixed(0)):'0 (跳过)'}}</td>
    <td class="${{r.cum_ret_pct>=0?'up':'dn'}}"><b>${{r.cum_ret_pct>=0?'+':''}}${{r.cum_ret_pct.toFixed(2)}}%</b></td>
  </tr>`).join('');
}}

function drawChart() {{
  const cv = document.getElementById('cv'), dpr = window.devicePixelRatio || 1;
  const W = cv.clientWidth, H = 310; cv.width = W*dpr; cv.height = H*dpr;
  const ctx = cv.getContext('2d'); ctx.scale(dpr, dpr);
  const a1 = D.brake.curves.simple_nav, a2 = D.base.curves.simple_nav, hs = D.hs300_nav, n = D.dates.length;
  const pad = {{ l:52, r:20, t:16, b:28 }}, pw = W-pad.l-pad.r, ph = H-pad.t-pad.b;
  let mn = Math.min(...a1,...a2,...hs,0.95), mx = Math.max(...a1,...a2,...hs,1.05);
  const sp = (mx-mn)||0.1; mn -= sp*0.08; mx += sp*0.08;
  const X = i => pad.l + (i/(n-1))*pw, Y = v => pad.t + (1-(v-mn)/(mx-mn))*ph;
  ctx.strokeStyle = 'rgba(38,51,96,0.55)'; ctx.fillStyle = '#8f9ec7'; ctx.font = '11px sans-serif'; ctx.textAlign = 'right';
  for (let g=0;g<=4;g++) {{
    const v = mn + (mx-mn)*(g/4), y = Y(v);
    ctx.beginPath(); ctx.moveTo(pad.l,y); ctx.lineTo(W-pad.r,y); ctx.stroke();
    ctx.fillText(((v-1)*100>=0?'+':'')+((v-1)*100).toFixed(0)+'%', pad.l-7, y+4);
  }}
  const line = (arr, col, w) => {{ ctx.strokeStyle=col; ctx.lineWidth=w; ctx.beginPath(); arr.forEach((v,i)=>i?ctx.lineTo(X(i),Y(v)):ctx.moveTo(X(i),Y(v))); ctx.stroke(); }};
  line(hs,'#8f9ec7',1.5); line(a2,'#5b8cff',2.0); line(a1,'#ff5c6c',2.6);
  ctx.textAlign='center'; for(let i=0;i<n;i+=Math.floor(n/8)) ctx.fillText(D.dates[i].slice(5), X(i), H-8);
  const tip = document.getElementById('tip');
  cv.onmousemove = e => {{
    const r = cv.getBoundingClientRect(), idx = Math.max(0,Math.min(n-1,Math.round(((e.clientX-r.left-pad.l)/pw)*(n-1))));
    const v1=(a1[idx]-1)*100, v2=(a2[idx]-1)*100, vh=(hs[idx]-1)*100;
    tip.style.display='block'; tip.style.left=Math.min(window.innerWidth-220,e.clientX+14)+'px'; tip.style.top=(e.clientY-20)+'px';
    tip.innerHTML=`<b>${{D.dates[idx]}}</b><br/>刹车版单利: <b class="${{v1>=0?'up':'dn'}}">${{v1>=0?'+':''}}${{v1.toFixed(2)}}%</b><br/>无刹车原版: <b class="${{v2>=0?'up':'dn'}}">${{v2>=0?'+':''}}${{v2.toFixed(2)}}%</b><br/>沪深300: <b>${{vh>=0?'+':''}}${{vh.toFixed(2)}}%</b>`;
  }};
  cv.onmouseleave = () => tip.style.display='none';
}}
window.addEventListener('resize', drawChart); drawChart(); renderTbl();
</script>
</body>
</html>"""
    (ROOT / "reports" / "backtest_aug_dec25.html").write_text(html, encoding="utf-8")
    print(f"Seeded {len(closed_for_seed)} closed shadow trades through 2026-12-24.")
    print(f"Brake Summary (8~12.25): {res_brake['summary']}")
    print(f"HTML written to: {ROOT / 'reports' / 'backtest_aug_dec25.html'}")


if __name__ == "__main__":
    main()
