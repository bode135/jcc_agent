"""模拟器用例: 三合一的阶段规则 (测模拟器, 不测实机).

跑法 (项目根目录):
    python -X utf8 -u tests/sim/test_star_phase.py
    python -X utf8 -u -m tests.sim.test_star_phase      # 等价

规则口径
--------
- 同名同星凑够 3 个 -> 合成上一星; 场上那只优先升星
- **准备阶段**: 场上 + 备席一起算 (跨场合成)
- **战斗阶段**: 场上棋子锁定, 只有备席内部的能合

校验项 (每项打印 [OK]/[X], 任一 [X] 退出码 1):
  T1 战斗: 场上 1×一星 + 备席 2×一星, 买第 3 张 -> 只在备席合成, 场上不动
  T2 战斗: 备席 2×一星, 买第 3 张 -> 合成两星, 占 1 格
  T3 准备: 场上 1×一星 + 备席 1×一星, 买第 3 张 -> 合成, **场上那只升**
  T4 准备: 场上 1×两星 + 备席 1×两星 + 2×一星, 买 1×一星 -> 递归升 3 星
  T5 准备: T4 的 9 张口径 (只留 1 张 3 星)
  T6 战斗: 场上 2×一星 + 备席 1×一星, 买 1 张 -> 备席只 2 个, 不合成
  T7 准备: 同 T6 牌面 -> 合成 (对照)
"""

import copy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _bootstrap() -> None:
    """以脚本方式运行时把项目根加入 sys.path (以 -m 包方式运行时无需)."""
    if __package__ in (None, ""):
        sys.path.insert(0, str(ROOT))


_bootstrap()

from sim import scenarios  # noqa: E402
from sim.world import VirtualGame  # noqa: E402

BASE = copy.deepcopy(scenarios.load_scene("buy_wanted")["state"])
PREP = "备战环节"
COMBAT = "战斗环节"
_fails: list[str] = []


def check(cond: bool, name: str, detail: str = "") -> bool:
    """记录并打印一条断言; 返回 ok 便于组合."""
    if not cond:
        _fails.append(name)
    print(f"[{'OK' if cond else 'X'}] {name}" + (f"  ({detail})" if detail else ""))
    return cond


def fresh(phase: str) -> VirtualGame:
    """空棋盘 + 指定阶段 + 满金币的模拟器."""
    st = copy.deepcopy(BASE)
    st["units"]["bench"] = []
    st["units"]["board"] = []
    st["phase"] = phase
    for row in st.get("player_list") or []:
        if row.get("isSelf"):
            row["equip"] = []
    g = VirtualGame(st, shop=[], name="t")
    g.gold = 99
    return g


def put_board(g: VirtualGame, name: str, star: int, cells) -> None:
    for (r, c) in cells:
        g._board_list().append(g._make_board_unit(name, star, r, c))


def put_bench(g: VirtualGame, name: str, star: int, slots) -> None:
    for slot in slots:
        g._bench_list().append(g._make_bench_unit(name, star, slot))


def buy(g: VirtualGame, slot: int, name: str, price: int = 2) -> dict:
    """只往指定槽位放一张牌再买 (避免其它槽位干扰)."""
    g._shop = [None] * 5
    g._shop[slot - 1] = {"name": name, "price": price}
    return g.apply("buy", slot=slot)


def board_units(g: VirtualGame) -> list[tuple[str, int]]:
    return [(u.get("name"), int(u.get("star") or 1)) for u in g._board_list() if u.get("name")]


def bench_units(g: VirtualGame) -> list[tuple[str, int]]:
    return [(u.get("name"), int(u.get("star") or 1)) for u in g._bench_list() if u.get("name")]


print("=" * 70)
print("T1 战斗阶段: 场上 1 个一星 + 备席 2 个一星, 买第 3 张")
print("    期望: 只在备席内部合成 2 星; 场上那个仍是 1 星(不参与)")
g = fresh(COMBAT)
put_board(g, "凯特琳", 1, [(4, 1)])
put_bench(g, "凯特琳", 1, [1, 2])
res = buy(g, 3, "凯特琳")
print(f"    buy -> {res.get('detail')}")
check(bench_units(g) == [("凯特琳", 2)], "备席 = 1 张 2 星", str(bench_units(g)))
check(board_units(g) == [("凯特琳", 1)], "场上仍是 1 星", str(board_units(g)))

print()
print("=" * 70)
print("T2 战斗阶段: 备席 2 个一星, 买第 3 张")
print("    期望: 直接合成 2 星")
g = fresh(COMBAT)
put_bench(g, "凯特琳", 1, [1, 2])
res = buy(g, 3, "凯特琳")
print(f"    buy -> {res.get('detail')}")
check(bench_units(g) == [("凯特琳", 2)], "备席 = 1 张 2 星", str(bench_units(g)))
check(g.bench_used == 1, "备席占 1 格", f"实际 {g.bench_used}")

print()
print("=" * 70)
print("T3 准备阶段: 场上 1 个一星 + 备席 1 个一星, 买第 3 张")
print("    期望: 合成 2 星, 且**场上那只**升星")
g = fresh(PREP)
put_board(g, "凯特琳", 1, [(4, 1)])
put_bench(g, "凯特琳", 1, [1])
res = buy(g, 2, "凯特琳")
print(f"    buy -> {res.get('detail')}")
check(board_units(g) == [("凯特琳", 2)], "场上那只升 2 星", str(board_units(g)))
check(not bench_units(g), "备席那张被吃掉", str(bench_units(g)))

print()
print("=" * 70)
print("T4 准备阶段: 场上 1 个两星 + 备席 1 个两星 + 2 个一星, 买 1 个一星")
print("    期望: 一星合 2 星 -> 三个两星合 3 星, 场上那只升 3 星")
g = fresh(PREP)
put_board(g, "凯特琳", 2, [(4, 1)])
put_bench(g, "凯特琳", 2, [1])
put_bench(g, "凯特琳", 1, [2, 3])
res = buy(g, 4, "凯特琳")
print(f"    buy -> {res.get('detail')}")
check(board_units(g) == [("凯特琳", 3)], "场上那只升 3 星", str(board_units(g)))
check(not bench_units(g), "备席清空", str(bench_units(g)))

print()
print("=" * 70)
print("T5 准备阶段: 9 张总量(场上 1 两星 + 备席 1 两星 + 2 一星 + 买 1)")
print("    期望: 自动升 3 星 (= T4 的 9 张口径)")
g = fresh(PREP)
put_board(g, "凯特琳", 2, [(4, 1)])
put_bench(g, "凯特琳", 2, [1])
put_bench(g, "凯特琳", 1, [2, 3])
total_before = len(board_units(g)) + len(bench_units(g))
res = buy(g, 4, "凯特琳")
after = board_units(g) + bench_units(g)
check(after == [("凯特琳", 3)], "只剩 1 张 3 星", str(after))
check(total_before == 4, "买入前 4 张实体 = 8 张等价", str(total_before))
print(f"    提示: {res.get('star_up') or []}")

print()
print("=" * 70)
print("T6 战斗阶段: 场上 2 个一星 + 备席 1 个一星, 买第 4 张")
print("    期望: 备席只有 2 个 -> 凑不够 3 -> **不合成**")
g = fresh(COMBAT)
put_board(g, "凯特琳", 1, [(4, 1), (4, 2)])
put_bench(g, "凯特琳", 1, [1])
res = buy(g, 2, "凯特琳")
print(f"    buy -> {res.get('detail')}")
check(board_units(g) == [("凯特琳", 1), ("凯特琳", 1)], "场上 2 个仍 1 星", str(board_units(g)))
check(len(bench_units(g)) == 2 and all(s == 1 for _n, s in bench_units(g)),
      "备席 2 个仍 1 星", str(bench_units(g)))

print()
print("=" * 70)
print("T7 准备阶段(对照): 同样的牌面换成准备阶段 -> 应该合成")
g = fresh(PREP)
put_board(g, "凯特琳", 1, [(4, 1), (4, 2)])
put_bench(g, "凯特琳", 1, [1])
res = buy(g, 2, "凯特琳")
print(f"    buy -> {res.get('detail')}")
check(board_units(g) == [("凯特琳", 2)], "场上那只升 2 星", str(board_units(g)))
check(bench_units(g) == [("凯特琳", 1)], "备席剩 1 个 1 星(4 张只合一组)", str(bench_units(g)))

print()
print(f"[{'OK' if not _fails else 'X'}] 共 {len(_fails)} 项失败")
sys.exit(1 if _fails else 0)