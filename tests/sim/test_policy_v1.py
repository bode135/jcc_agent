"""模拟器 V0.1.0 策略用例 —— 测 sim/policy_v1.py 与 sim/keep_gold.py。

这些是在模拟器里跑策略的回归：改了 keep 线、升级节奏、卖牌口径、羊刀材料
保留规则中的任何一条，这里都应该先红一次。不涉及实机、不读截图。

跑法：
    python tests/sim/test_policy_v1.py
    python -m tests.sim.test_policy_v1
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sim import policy_v1 as P                      # noqa: E402
from sim.keep_gold import keep_gold_for             # noqa: E402

_fails = 0


def check(cond: bool, name: str, detail: str = "") -> None:
    global _fails
    if cond:
        print(f"[OK] {name}")
    else:
        _fails += 1
        print(f"[X] {name}" + (f" :: {detail}" if detail else ""))


def _info(*, stage="3-2", gold=50, level=6, hp=72,
          shop=None, board=None, bench=None, equips=None) -> dict:
    return {
        "game": {
            "stage": stage, "gold": gold, "level": level, "xp": [0, 10],
            "xp_buy_cost": 4, "refresh_cost": 2, "phase": "备战环节",
        },
        "shop": shop or [],
        "board": board or [],
        "bench": bench or [],
        "equip_bar": equips or [],
        "players": [{"id": 1, "hp": hp, "isSelf": True}],
    }


def _unit(name: str, stars: int = 1, equips=None, cell="r4c1") -> dict:
    return {"name": name, "stars": stars, "cell": cell, "equips": equips or []}


def _ops(acts) -> list:
    return [a.get("op") for a in acts]


# ---------------------------------------------------------------- keep_gold 六档
def test_keep_gold_tiers() -> None:
    print("\n--- keep_gold 六档 ---")
    cases = [
        ("阶段 2-x 前期攒钱", "2-3", 72, 0, 50),
        ("血量 <40 梭哈", "4-1", 35, 0, 0),
        ("阶段 >=4 且主C没三星 死磕", "4-1", 72, 3, 24),
        ("主C 已两星 保 50 慢 D", "3-3", 72, 3, 50),
        ("中血 40~69", "3-3", 55, 0, 24),
        ("其余", "3-3", 72, 0, 12),
    ]
    for label, stage, hp, carry, want in cases:
        kg = keep_gold_for(stage, hp, carry)
        check(kg.value == want, f"{label}: keep={kg.value} (期望 {want})", kg.why)
        check(bool(kg.why), f"{label}: 带 why 说明")


# ---------------------------------------------------------------- 升级节奏
def test_level_rhythm() -> None:
    print("\n--- 升级节奏（2-1 拉4 / 2-5 拉5 / 3-2 拉6 / 双三星上8）---")
    acts = P.decide(_info(stage="2-1", level=3, gold=30))
    check("levelup" in _ops(acts), "2-1 该拉 4 级", str(_ops(acts)))

    acts = P.decide(_info(stage="2-5", level=4, gold=30))
    check("levelup" in _ops(acts), "2-5 该拉 5 级", str(_ops(acts)))

    acts = P.decide(_info(stage="3-2", level=5, gold=30))
    check("levelup" in _ops(acts), "3-2 该拉 6 级", str(_ops(acts)))

    # 3-2 之后、未双三星：不许升级（父项目 :24 硬性）
    acts = P.decide(_info(stage="3-4", level=6, gold=80,
                          board=[_unit("凯特琳", 2), _unit("峡谷迅捷蟹", 1)]))
    check("levelup" not in _ops(acts), "3-4 未双三星不升级", str(_ops(acts)))

    # 双三星之后：立刻上 8
    acts = P.decide(_info(stage="4-3", level=7, gold=90,
                          board=[_unit("凯特琳", 3), _unit("峡谷迅捷蟹", 3)]))
    check("levelup" in _ops(acts), "双三星后该上 8", str(_ops(acts)))


# ---------------------------------------------------------------- 卖牌两级
def test_sell_rules() -> None:
    print("\n--- 卖牌：主C/两星/带装备 不卖 ---")
    wanted = P._wanted()
    owned = {P.MAIN_CARRY: 3, "绯红树怪": 1}

    check(not P._sellable(_unit("凯特琳", 1), wanted, owned),
          "主C 未三星不卖（护卡）")
    check(not P._sellable(_unit("绯红树怪", 2), wanted, owned),
          "两星不卖")
    check(not P._sellable(_unit("绯红树怪", 1, equips=["暴风大剑"]), wanted, owned),
          "带装备不卖")
    check(P._sellable(_unit("绯红树怪", 1), wanted, owned),
          "1 星无装备的非核心可卖")

    rank_protected = P._sell_rank(_unit("凯特琳", 1), wanted, owned)
    rank_free = P._sell_rank(_unit("绯红树怪", 1), wanted, owned)
    check(rank_free < rank_protected, "排序：受保护的牌排在后面（先卖杂牌）",
          f"{rank_free} vs {rank_protected}")


# ---------------------------------------------------------------- 羊刀材料
def test_yanggan_materials() -> None:
    print("\n--- 羊刀材料保留 ---")
    acts = P.decide(_info(equips=["反曲之弓", "无用大棒"], board=[_unit("凯特琳", 1)]))
    combos = [a for a in acts if a.get("op") == "combine"]
    check(bool(combos) and combos[0].get("target") == P.YANGGAN,
          "反曲之弓+无用大棒 -> 合成羊刀", str(combos))

    acts = P.decide(_info(equips=["反曲之弓"], board=[_unit("凯特琳", 1)]))
    combos = [a for a in acts if a.get("op") == "combine"]
    check(not combos, "只有一件散件时不动手（不拿它去合别的）", str(_ops(acts)))

    # 羊刀成型后：给装，且不再重复合成
    acts = P.decide(_info(equips=[P.YANGGAN], board=[_unit("凯特琳", 1)]))
    check(any(a.get("op") == "equip_to" and a.get("item") == P.YANGGAN for a in acts),
          "羊刀成型后给主C 装上", str(acts))
    check(not [a for a in acts if a.get("op") == "combine"], "已成型不再合成")


# ---------------------------------------------------------------- 不空转
def test_no_dead_round() -> None:
    print("\n--- 兜底：整轮没动作时至少刷新一次 ---")
    acts = P.decide(_info(stage="3-4", gold=20, shop=[], board=[], bench=[]))
    check(bool(acts), "空局面也有动作（不让 I4 判死锁）", str(_ops(acts)))


def main() -> int:
    test_keep_gold_tiers()
    test_level_rhythm()
    test_sell_rules()
    test_yanggan_materials()
    test_no_dead_round()
    print()
    if _fails:
        print(f"[X] {_fails} 项失败")
    else:
        print("[OK] 全部通过")
    return 1 if _fails else 0


if __name__ == "__main__":
    sys.exit(main())