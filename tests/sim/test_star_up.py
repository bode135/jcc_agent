"""模拟器用例: 棋子三合一升星 (测模拟器, 不测实机).

跑法 (项目根目录):
    python -X utf8 -u tests/sim/test_star_up.py
    python -X utf8 -u -m tests.sim.test_star_up          # 等价

校验项 (每项打印 [OK]/[X], 任一 [X] 退出码 1):
  * 3 张一星 -> 1 张两星 (备席占 1 格, tabId=20000, 提示文案)
  * 9 张一星 -> 1 张三星 (4 条提示: 3 次两星 + 1 次三星)
  * 场上 2 张 + 备席 1 张 -> **场上那只**升星, 备席被吃掉
  * 不同名不合成
  * 走 `_op_buy` 真链路: 买 3 张自动两星, 金币扣 6

为什么单独测: 三合一升星是状态机 (递归向上合), 出错时不会抛异常,
只会"少合一次"或"多占一格", 必须靠断言抓。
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
_fails: list[str] = []


def check(cond: bool, name: str, detail: str = "") -> bool:
    """记录并打印一条断言; 返回 ok 便于组合."""
    if not cond:
        _fails.append(name)
    print(f"[{'OK' if cond else 'X'}] {name}" + (f"  ({detail})" if detail else ""))
    return cond


def fresh() -> VirtualGame:
    """空棋盘 + 满金币的模拟器 (拆走场景自带的牌与装备)."""
    st = copy.deepcopy(BASE)
    st["units"]["bench"] = []
    st["units"]["board"] = []
    for row in st.get("player_list") or []:
        if row.get("isSelf"):
            row["equip"] = []
    return VirtualGame(st, shop=[], name="t")


def names(lst: list[dict]) -> list[dict]:
    return [u for u in lst if u.get("name")]


def bench_units(g: VirtualGame) -> list[tuple[str, int]]:
    return [(u.get("name"), int(u.get("star") or 1)) for u in g._bench_list() if u.get("name")]


def board_units(g: VirtualGame) -> list[tuple[str, int]]:
    return [(u.get("name"), int(u.get("star") or 1)) for u in g._board_list() if u.get("name")]


print("=" * 70)
print("[1] 备席 3 张一星 -> 1 张两星")
g = fresh()
for slot in (1, 2, 3):
    g._bench_list().append(g._make_bench_unit("凯特琳", 1, slot))
notes = g._try_star_up()
b = names(g._bench_list())
check(len(b) == 1 and int(b[0]["star"]) == 2,
      "3x1星 -> 1 张 2 星", f"实际 {len(b)} 张, star={b[0].get('star') if b else '-'}")
check(notes == ["凯特琳 1星x3 -> 2星"], "提示文案正确", str(notes))
check(g.bench_used == 1, "备席占 1 格", f"实际 {g.bench_used}")
check(int(b[0]["tabId"]) == 20000, "tabId = 20000", f"实际 {b[0]['tabId']}")

print()
print("=" * 70)
print("[2] 备席 9 张一星 -> 1 张三星 (递归)")
g = fresh()
for slot in range(1, 10):
    g._bench_list().append(g._make_bench_unit("凯特琳", 1, slot))
notes = g._try_star_up()
b = names(g._bench_list())
check(len(b) == 1 and int(b[0]["star"]) == 3,
      "9x1星 -> 1 张 3 星", f"实际 {len(b)} 张, star={b[0].get('star') if b else '-'}")
check(len(notes) == 4, "9张 = 3 次两星 + 1 次三星, 共 4 条", str(notes))

print()
print("=" * 70)
print("[3] 场上 2 张 + 备席 1 张 -> 场上那只升星")
g = fresh()
for col in (1, 2):
    g._board_list().append(g._make_board_unit("凯特琳", 1, 4, col))
g._bench_list().append(g._make_bench_unit("凯特琳", 1, 1))
g._sync_state()
g._try_star_up()
check(board_units(g) == [("凯特琳", 2)],
      "场上 1 张 2 星", f"board={board_units(g)} bench={bench_units(g)}")
check(not bench_units(g), "备席那张被吃掉", str(bench_units(g)))

print()
print("=" * 70)
print("[4] 不同名不合成")
g = fresh()
for i, nm in enumerate(("凯特琳", "峡谷迅捷蟹", "瑟庄妮"), start=1):
    g._bench_list().append(g._make_bench_unit(nm, 1, i))
g._try_star_up()
b = names(g._bench_list())
check(len(b) == 3 and all(int(u["star"]) == 1 for u in b),
      "不同名不合成", f"实际 {bench_units(g)}")

print()
print("=" * 70)
print("[5] 走 _op_buy 真链路: 连买 3 张")
g = fresh()
g.gold = 99
g._shop = [{"name": "凯特琳", "price": 2} for _ in range(3)] + [None, None]
for i in range(3):
    res = g.apply("buy", slot=i + 1)
    check(bool(res.get("ok")), f"第 {i + 1} 次买牌 ok", str(res.get("detail")))
check(bench_units(g) == [("凯特琳", 2)],
      "买 3 张自动 2 星", f"实际 {bench_units(g)}")
check(g.gold == 93, "金币扣 6", f"实际 {g.gold}")

print()
print(f"[{'OK' if not _fails else 'X'}] 共 {len(_fails)} 项失败")
sys.exit(1 if _fails else 0)