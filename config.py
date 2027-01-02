"""Core strategy registry & parameters for ranker-brake (S-tier + G1 + Trailing-10 Sleep Brake).

Strictly executes ONLY the double-window validated strategy temperature brake:
  - Candidate universe: 5 public upstream repos (ortho, V1125, alpha-quant-hub, daily-master-quant, top)
  - Entry threshold: S-tier >= 82.0 score
  - Risk cap G1: Strictly max 1 trade per orthogonal family per day (no same-family stacking)
  - Account slots: Max 2 new buys/day, max 4 concurrent positions (25% fixed slot each)
  - Temperature Brake (zero lookahead):
      Look at trailing 10 strictly CLOSED shadow trades (sell_date <= signal_date).
      * mean_10 >= 0.0%  -> OPEN  (🟢 正常运行，实盘 100% 按指令参与 1~2 笔)
      * mean_10 <  0.0%  -> SLEEP (🔴 策略休眠，实盘 0% 空仓，仅虚拟盘继续跟踪等待均值翻正重启)
"""
from __future__ import annotations

from dataclasses import dataclass

# Production execution parameters (validated across 2025-11~2026-07 AND 2026-08~2026-12-25)
MIN_S_SCORE = 82.0          # Only S-tier trades enter the execution & shadow ledger
MAX_DAILY_BUYS = 2          # 1~2 trades per day
MAX_CONCURRENT_SLOTS = 4    # 4 slots x 25%
MAX_PER_FAMILY_PER_DAY = 1  # G1: strict 1-per-family/day
BRAKE_WINDOW = 10           # Trailing 10 closed shadow trades
BRAKE_THRESHOLD_PCT = 0.0   # < 0.0% => SLEEP; >= 0.0% => OPEN

# Core consolidated sources (system is complete when these 2 are ready; legacy repos are optional)
CORE_SOURCES = ("ortho", "meitian")
LEGACY_OPTIONAL_SOURCES = ("V1125", "alpha-quant-hub", "daily-master-quant", "top")

# Realistic round-trip friction: buy 10bp slip + 2.5bp comm + 0.1bp transfer; sell +5bp stamp
BUY_COST_MULT = 1.0 + 0.001 + 0.00026
SELL_COST_MULT = 1.0 - 0.001 - 0.00076

CROSS_FAMILY_BONUS_PER_FAM = 2.0
CROSS_FAMILY_BONUS_CAP = 4.0
U1_F6_WEIGHT = 3.0
FB_C2_BONUS = 3.5
TOP_LH_N3_BONUS = 4.0
TOP_LH_BIG_INST_BONUS = 2.0
DMQ_IC20_TOP1_BONUS = 2.5

REGIME_LABELS = {
    "R1_BULL":  "R1 大小盘共振强市 (HS300≥MA20 且 ZZ1000≥MA20)",
    "R2_LARGE": "R2 大盘强小盘弱 (HS300≥MA20 且 ZZ1000<MA20)",
    "R3_SMALL": "R3 小盘占优市 (HS300<MA20 且 ZZ1000≥MA20)",
    "R4_BEAR":  "R4 大小盘双弱防守市 (HS300<MA20 且 ZZ1000<MA20)",
}


@dataclass(frozen=True)
class EngineSpec:
    key: str
    name: str
    source: str
    family: str
    family_cn: str
    board: str
    base_score: float
    regime_adj: dict[str, float]
    max_daily: int
    max_slots: int      # Engine's own real concurrent-slot discipline (e.g., G3 <= 1!)
    max_ext: int        # Max close limit-up deferral days
    exit_rule: str
    special_2j3_exit: bool = False


# Only primary orthogonal engines capable of reaching S-tier (or providing cross-family confirmation)
ENGINES: dict[str, EngineSpec] = {
    "ortho.fore": EngineSpec(
        key="ortho.fore", name="FORE-CM2", source="ortho",
        family="F_LOW_FB", family_cn="低炸板首板", board="10cm",
        base_score=88.0,
        regime_adj={"R1_BULL": 0, "R2_LARGE": 0, "R3_SMALL": 0, "R4_BEAR": +4},
        max_daily=2, max_slots=5, max_ext=3,
        exit_rule="T+2收盘卖，涨停顺延≤3次",
    ),
    "ortho.rebound_v2": EngineSpec(
        key="ortho.rebound_v2", name="Rebound-S+ v2", source="ortho",
        family="F_REBOUND", family_cn="强势反包", board="10cm",
        base_score=88.0,
        regime_adj={"R1_BULL": +2, "R2_LARGE": 0, "R3_SMALL": +2, "R4_BEAR": +2},
        max_daily=2, max_slots=4, max_ext=5,
        exit_rule="T+2收盘卖，涨停顺延≤5次；T+1较开盘浮亏≥5%次日开盘止损",
    ),
    "meitian.fore_cn7": EngineSpec(
        key="meitian.fore_cn7", name="FORE C+N7", source="meitian",
        family="F_LOW_FB", family_cn="低炸板首板", board="10cm",
        base_score=88.0,
        regime_adj={"R1_BULL": 0, "R2_LARGE": 0, "R3_SMALL": +2, "R4_BEAR": +4},
        max_daily=2, max_slots=3, max_ext=3,
        exit_rule="T+2收盘卖（C优先，N7低位补位）",
    ),
    "meitian.inst": EngineSpec(
        key="meitian.inst", name="机构净买精选", source="meitian",
        family="F_LHB_INST", family_cn="龙虎榜机构", board="10cm",
        base_score=86.0,
        regime_adj={"R1_BULL": +2, "R2_LARGE": -2, "R3_SMALL": +2, "R4_BEAR": 0},
        max_daily=2, max_slots=5, max_ext=0,
        exit_rule="T+2收盘卖（跌停/停牌顺延）",
    ),
    "meitian.n3_38": EngineSpec(
        key="meitian.n3_38", name="38-N3 机构零卖出 (10cm)", source="meitian",
        family="F_LHB_INST", family_cn="龙虎榜机构", board="10cm",
        base_score=86.0,
        regime_adj={"R1_BULL": 0, "R2_LARGE": -4, "R3_SMALL": +4, "R4_BEAR": +2},
        max_daily=2, max_slots=2, max_ext=3,
        exit_rule="T+2收盘卖，涨停顺延≤3次",
    ),
    "meitian.inst_20cm": EngineSpec(
        key="meitian.inst_20cm", name="20cm 机构零卖≥5000万", source="meitian",
        family="F_LHB_20CM", family_cn="20cm龙虎榜", board="20cm",
        base_score=85.0,
        regime_adj={"R1_BULL": +3, "R2_LARGE": -2, "R3_SMALL": +2, "R4_BEAR": -8},
        max_daily=1, max_slots=2, max_ext=3,
        exit_rule="T+2收盘卖涨停顺延≤3次；T+1较开盘浮亏≥5%次日开盘止损（建议半仓）",
    ),
    "ortho.g3": EngineSpec(
        key="ortho.g3", name="G3 单独运行", source="ortho",
        family="F_REBOUND", family_cn="强势反包", board="10cm",
        base_score=86.0,
        regime_adj={"R1_BULL": 0, "R2_LARGE": 0, "R3_SMALL": 0, "R4_BEAR": +2},
        max_daily=1, max_slots=1, max_ext=5,
        exit_rule="T+2收盘卖涨停顺延≤5次；T+1较开盘浮亏≥7%次日开盘止损（本引擎最多在持1只）",
    ),
    "dmq.n3_38": EngineSpec(
        key="dmq.n3_38", name="38-N3 零卖出机构", source="daily-master-quant",
        family="F_LHB_INST", family_cn="龙虎榜机构", board="10cm",
        base_score=86.0,
        regime_adj={"R1_BULL": 0, "R2_LARGE": -4, "R3_SMALL": +4, "R4_BEAR": +2},
        max_daily=2, max_slots=2, max_ext=3,
        exit_rule="T+2收盘卖，涨停顺延≤3次",
    ),
    "ortho.b2": EngineSpec(
        key="ortho.b2", name="23-B2+ 复权首板N1", source="ortho",
        family="F_LOW_N1", family_cn="低位首板N1", board="10cm",
        base_score=84.0,
        regime_adj={"R1_BULL": 0, "R2_LARGE": 0, "R3_SMALL": 0, "R4_BEAR": +2},
        max_daily=1, max_slots=2, max_ext=4,
        exit_rule="T+2收盘卖，涨停顺延≤4次",
    ),
    "ortho.core": EngineSpec(
        key="ortho.core", name="Core-Rebound", source="ortho",
        family="F_REBOUND", family_cn="强势反包", board="10cm",
        base_score=82.0,
        regime_adj={"R1_BULL": +2, "R2_LARGE": -2, "R3_SMALL": 0, "R4_BEAR": 0},
        max_daily=2, max_slots=6, max_ext=5,
        exit_rule="T+2收盘卖，涨停顺延≤5次",
    ),
    "ortho.rl": EngineSpec(
        key="ortho.rl", name="RL-Dragon+", source="ortho",
        family="F_RELAY", family_cn="连板龙头", board="10cm",
        base_score=80.0,
        regime_adj={"R1_BULL": +4, "R2_LARGE": 0, "R3_SMALL": +2, "R4_BEAR": 0},
        max_daily=1, max_slots=2, max_ext=4,
        exit_rule="T+2收盘卖，涨停顺延≤4次",
    ),
    "v1125.lhb": EngineSpec(
        key="v1125.lhb", name="LHB-Next", source="V1125",
        family="F_LHB_INST", family_cn="龙虎榜机构", board="10cm/20cm",
        base_score=80.0,
        regime_adj={"R1_BULL": +2, "R2_LARGE": -4, "R3_SMALL": 0, "R4_BEAR": -8},
        max_daily=2, max_slots=4, max_ext=3,
        exit_rule="T+2收盘卖，涨停顺延≤3次",
    ),
    "dmq.mb_alpha": EngineSpec(
        key="dmq.mb_alpha", name="MB-Alpha Pro 21F", source="daily-master-quant",
        family="F_WASH_IC", family_cn="洗盘多因子IC", board="10cm",
        base_score=78.0,
        regime_adj={"R1_BULL": 0, "R2_LARGE": 0, "R3_SMALL": 0, "R4_BEAR": 0},
        max_daily=1, max_slots=2, max_ext=0,
        exit_rule="T+2收盘卖",
    ),
    "top.lh": EngineSpec(
        key="top.lh", name="top 龙虎榜机构席位", source="top",
        family="F_LHB_INST", family_cn="龙虎榜机构", board="10cm/20cm",
        base_score=74.0,
        regime_adj={"R1_BULL": +4, "R2_LARGE": -8, "R3_SMALL": +6, "R4_BEAR": -6},
        max_daily=2, max_slots=3, max_ext=0,
        exit_rule="T+2收盘卖（无条件退出）",
    ),
    "v1125.2j3": EngineSpec(
        key="v1125.2j3", name="2j3-Next 高开中军", source="V1125",
        family="F_HIGH_2J3", family_cn="高开一进二", board="10cm",
        base_score=74.0,
        regime_adj={"R1_BULL": +8, "R2_LARGE": -4, "R3_SMALL": +6, "R4_BEAR": -20},
        max_daily=2, max_slots=3, max_ext=0,
        exit_rule="T+1封板→T+2开盘卖；未封→T+2收盘卖",
        special_2j3_exit=True,
    ),
    "dmq.ic20": EngineSpec(
        key="dmq.ic20", name="IC-Alpha Pro +vr60 (20cm)", source="daily-master-quant",
        family="F_LHB_20CM", family_cn="20cm龙虎榜", board="20cm",
        base_score=72.0,
        regime_adj={"R1_BULL": +8, "R2_LARGE": -4, "R3_SMALL": +4, "R4_BEAR": -16},
        max_daily=2, max_slots=4, max_ext=3,
        exit_rule="T+2收盘卖，涨停顺延≤3次",
    ),
    "ortho.v3": EngineSpec(
        key="ortho.v3", name="V3-Next+ 低波突破", source="ortho",
        family="F_BREAKOUT", family_cn="强势低波突破", board="10cm",
        base_score=70.0,
        regime_adj={"R1_BULL": +4, "R2_LARGE": -6, "R3_SMALL": 0, "R4_BEAR": -10},
        max_daily=2, max_slots=5, max_ext=3,
        exit_rule="T+2收盘卖，涨停顺延≤3次",
    ),
    "ortho.fb": EngineSpec(
        key="ortho.fb", name="FB-Next 弱市首板", source="ortho",
        family="F_WEAK_FB", family_cn="弱市首板低开", board="10cm",
        base_score=68.0,
        regime_adj={"R1_BULL": -6, "R2_LARGE": 0, "R3_SMALL": -6, "R4_BEAR": +4},
        max_daily=3, max_slots=6, max_ext=5,
        exit_rule="T+2收盘卖，涨停顺延≤5次",
    ),
}
