"""Unit tests for ranker-brake: zero-lookahead temperature brake, settlement, and G1 enforcement."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config as cfg
import engine as ENG
import ledger as LG
import report as RP


class TestRankerBrake(unittest.TestCase):
    def _make_closed(self, rets: list[float], base_day: int = 1) -> list[dict]:
        out = []
        for i, r in enumerate(rets):
            d = base_day + i
            out.append({
                "sig_date": f"2026-12-{d:02d}",
                "buy_date": f"2026-12-{d:02d}",
                "sell_date": f"2026-12-{d+1:02d}",
                "code": f"0000{i:02d}",
                "name": f"测试{i}",
                "engine_key": "ortho.g3",
                "lead_engine": "G3 单独运行",
                "lead_source": "ortho",
                "lead_family": "F_REBOUND",
                "score": 88.0,
                "gap_pct": 0.5,
                "buy_px": 10.0,
                "sell_px": round(10.0 * (1 + r / 100.0), 2),
                "ext": 0,
                "ret_pct": r,
                "real_executed": True,
            })
        return out

    def test_brake_sleep_and_restart_zero_lookahead(self):
        # 10 closed trades averaging -1.0% -> SLEEP
        closed = self._make_closed([-2.0, -1.0, -2.0, 1.0, -1.0, -1.0, -2.0, 1.0, -2.0, -1.0], base_day=1)
        # Add an 11th trade that settles AFTER asof_date (must be ignored by zero-lookahead guard!)
        future_trade = dict(closed[0], sell_date="2026-12-20", buy_date="2026-12-19", code="999999", ret_pct=50.0)
        led = {"open_positions": [], "closed_trades": closed + [future_trade]}

        b_sleep = LG.evaluate_brake(led, "2026-12-15")
        self.assertEqual(b_sleep["status"], "SLEEP")
        self.assertTrue(b_sleep["is_sleeping"])
        self.assertAlmostEqual(b_sleep["avg_ret_pct"], -1.0, places=2)
        # Oldest is -2.0%; remaining 9 sum = -8.0% -> needs >= +8.0% next trade to wake up!
        self.assertAlmostEqual(b_sleep["needed_next_ret_pct"], 8.0, places=2)

        # Once the +50% trade settles on 2026-12-20, brake immediately restarts to OPEN!
        b_wake = LG.evaluate_brake(led, "2026-12-20")
        self.assertEqual(b_wake["status"], "OPEN")
        self.assertFalse(b_wake["is_sleeping"])
        self.assertGreater(b_wake["avg_ret_pct"], 0.0)

    def test_settlement_limit_up_extension(self):
        led = {
            "open_positions": [{
                "sig_date": "2026-12-01", "buy_date": "2026-12-02", "code": "000001", "name": "平安",
                "engine_key": "ortho.g3", "lead_engine": "G3 单独运行", "lead_source": "ortho",
                "lead_family": "F_REBOUND", "score": 88.0, "close_sig": 10.0, "buy_px": 10.0,
                "gap_pct": 0.0, "max_ext": 5, "real_executed": False,
            }],
            "closed_trades": [],
            "last_settled_date": "",
        }
        # Mock bars: 12-02 buy at 10.00, 12-03 limit-up +10% (11.00 -> defer!), 12-04 close 11.50 (exit!)
        mock_bars = {
            "2026-12-01": {"open": 9.8, "close": 10.0, "high": 10.0, "low": 9.7, "vol": 100},
            "2026-12-02": {"open": 10.0, "close": 10.0, "high": 10.2, "low": 9.9, "vol": 100},
            "2026-12-03": {"open": 10.5, "close": 11.0, "high": 11.0, "low": 10.4, "vol": 100},
            "2026-12-04": {"open": 11.2, "close": 11.5, "high": 11.6, "low": 11.0, "vol": 100},
        }
        closed = LG.settle_open_positions(led, "2026-12-04", bars_fetcher=lambda c, s, e: mock_bars)
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0]["sell_date"], "2026-12-04")
        self.assertEqual(closed[0]["ext"], 1)
        self.assertGreater(closed[0]["ret_pct"], 14.0)
        self.assertEqual(len(led["open_positions"]), 0)

    def test_strict_g1_blocks_same_family_double_buy(self):
        plan = {
            "date": "2026-12-21",
            "macro": {"regime": "R3_SMALL", "regime_label": "R3"},
            "brake": {"status": "OPEN", "is_sleeping": False, "avg_ret_pct": 1.2, "restart_hint": "ok"},
            "fore_sealed_universe": {},
            "candidates": [
                {
                    "code": "000066", "name": "中国长城", "board": "10cm", "close": 13.77, "close_cents": 1377,
                    "score": 84.0, "u1_score6": None,
                    "triggers": [{
                        "engine_key": "ortho.core", "engine_name": "Core-Rebound", "source": "ortho",
                        "family": "F_REBOUND", "family_cn": "强势反包", "engine_score": 84.0,
                        "rank_in_engine": 1, "low_cents": 1309, "high_cents": 1459, "gap_text": "13.09~14.59",
                        "exit_rule": "T+2",
                    }],
                },
                {
                    "code": "605488", "name": "福莱新材", "board": "10cm", "close": 54.96, "close_cents": 5496,
                    "score": 83.2, "u1_score6": None,
                    "triggers": [{
                        "engine_key": "ortho.core", "engine_name": "Core-Rebound", "source": "ortho",
                        "family": "F_REBOUND", "family_cn": "强势反包", "engine_score": 83.2,
                        "rank_in_engine": 2, "low_cents": 5222, "high_cents": 5825, "gap_text": "52.22~58.25",
                        "exit_rule": "T+2",
                    }],
                },
            ],
        }
        quotes = {
            "000066": {"name": "中国长城", "pc": 1377, "open": 1440, "cup": 1515, "cdn": 1239},
            "605488": {"name": "福莱新材", "pc": 5496, "open": 5700, "cup": 6046, "cdn": 4946},
        }
        res = ENG.evaluate_open_orders(plan, quotes, "2026-12-22", [])
        self.assertEqual([x["code"] for x in res["chosen"]], ["000066"])
        self.assertEqual([x["code"] for x in res["skipped_by_g1"]], ["605488"])
        md = RP.render_open_md(res)
        self.assertIn("同日同族限制（G1）", md)

    def test_two_core_repo_standalone_mode(self):
        """Verify ranker-brake marks complete with ONLY ortho + meitian (zero dependency on retired legacy repos)."""
        sources = {
            "ortho": {
                "ok": True,
                "market": {"hs300_close": 4000.0, "hs300_ma20": 3950.0, "zz1000_close": 6100.0, "zz1000_ma20": 6000.0},
                "fore_sealed_universe": {},
                "engines": {
                    "ortho.rebound_v2": {
                        "status": "有候选",
                        "candidates": [{
                            "rank": 1, "code": "600001", "name": "示例反包", "close": 10.0, "close_cents": 1000,
                            "low_cents": 950, "high_cents": 1060, "gap_text": "9.50~10.60", "note": "Arm1 60分",
                        }],
                    }
                },
            },
            "meitian": {
                "ok": True,
                "engines": {
                    "meitian.inst": {
                        "status": "有候选",
                        "candidates": [{
                            "rank": 1, "code": "000001", "name": "示例机构", "close": 12.0, "close_cents": 1200,
                            "low_cents": 1164, "high_cents": 1199, "gap_text": "11.64~11.99", "note": "meitian机构",
                        }],
                    },
                    "meitian.n3_38": {
                        "status": "有候选",
                        "candidates": [{
                            "rank": 1, "code": "600519", "name": "示例零卖", "close": 20.0, "close_cents": 2000,
                            "low_cents": 1801, "high_cents": 2199, "gap_text": "18.01~21.99", "note": "N3单席零卖",
                        }],
                    },
                    "meitian.inst_20cm": {
                        "status": "有候选",
                        "candidates": [{
                            "rank": 1, "code": "300750", "name": "示例20cm", "close": 50.0, "close_cents": 5000,
                            "low_cents": 4750, "high_cents": 5999, "gap_text": "47.50~59.99", "note": "20cm零卖5500万",
                        }],
                    },
                },
            },
            "V1125": {"ok": False, "reason": "retired"},
            "alpha-quant-hub": {"ok": False, "reason": "retired"},
            "daily-master-quant": {"ok": False, "reason": "retired"},
            "top": {"ok": False, "reason": "retired"},
        }
        brake = {"status": "OPEN", "is_sleeping": False, "avg_ret_pct": 1.5, "win_rate_pct": 60.0, "count": 10, "restart_hint": "ok"}
        plan = ENG.build_postclose_plan("2026-12-31", "2027-01-04", sources, brake, [])
        self.assertTrue(plan["complete"])
        self.assertEqual(plan["macro"]["regime"], "R1_BULL")
        self.assertEqual(len(plan["candidates"]), 4)
        self.assertEqual(plan["candidates"][0]["lead_engine"], "ortho.rebound_v2")
        lead_keys = {c["lead_engine"] for c in plan["candidates"]}
        self.assertIn("meitian.n3_38", lead_keys)
        self.assertIn("meitian.inst_20cm", lead_keys)


if __name__ == "__main__":
    unittest.main()
