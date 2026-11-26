"""最简单策略：吃 `info` 出动作序列（纯规则，无 LLM）。

## 定位
这是"先把动作链路跑通"的那一版策略，不是最优打法。它的职责只有三件：

1. **把用户点名的动作都用上** —— buy / sell / place / swap / combine / equip_to /
   refresh / levelup / search_buy / click_ball；
2. **行为可解释** —— 每一步都能对着规则说出为什么，方便复盘时定位是"策略错"还是
   "识别错"；
3. **不违规** —— 每回合的动作序列拿去跑 `sim.invariants`，任何一条红都算策略的锅。

## 为什么策略吃 info 而不是吃图片
真机上 info 来自"截图 → 识别"，模拟器上 info 来自"虚拟 state → 转换"（`sim.state_to_info`）。
两者同构，所以这份策略不改一行就能从模拟器搬到实机 —— 这是"先模拟后实机"能成立的前提。

## 规则顺序（优先级从高到低）
1. 合羊刀：反曲之弓 + 无用大棒 -> 鬼索的狂暴之刃（**只在两件都在、且还没有羊刀时**）
2. 给装：羊刀 -> 凯特琳（主C），其次主坦
3. 买体系牌：商店里有 wanted、备席有空位、钱够
4. 上阵：人口没满、备席有体系牌
5. 升级：金币超过利息底线 + 4
6. 刷新：等级 >= 6、金币超过底线 + 2、且本回合已经买过（避免空刷）

## 明确不做（留给后续版本的策略层）
- 追三的取舍（卖谁保谁）、站位微调、海克斯选择、多套阵容切换。
"""

from __future__ import annotations

from typing import Any

# 装备与阵容的关键名字（写成常量，方便改）
YANGGAN = "鬼索的狂暴之刃"   # 羊刀：主C 的核心装
BOW = "反曲之弓"
ROD = "无用大棒"
MAIN_CARRY = "凯特琳"
MAIN_TANK = "峡谷迅捷蟹"
# 追三核心：备席满时优先保这几张，其余先卖
CORE_KEEP = {MAIN_CARRY, MAIN_TANK, "瑟庄妮"}

# 每回合保底留的钱（吃 5 块利息）
KEEP_GOLD = 50
# 备席总格数
BENCH_TOTAL = 9
# 己方半场（4 行 x 7 列）
OWN_ROWS = (1, 2, 3, 4)
OWN_COLS = (1, 2, 3, 4, 5, 6, 7)


def _names(equips: list[dict]) -> list[str]:
    out = []
    for e in equips or []:
        nm = str((e or {}).get("name") or "").strip()
        if nm:
            out.extend([nm] * max(1, int((e or {}).get("count") or 1)))
    return out


def _has(equips: list[dict], name: str) -> bool:
    return name in _names(equips)


def _board_cells(board: list[dict]) -> set[tuple[int, int]]:
    out: set[tuple[int, int]] = set()
    for u in board or []:
        cell = str((u or {}).get("cell") or "")
        # r3c2 / board,3,2 两种写法都吃
        row = col = None
        if cell.startswith("r") and "c" in cell:
            try:
                a, b = cell[1:].split("c", 1)
                row, col = int(a), int(b)
            except ValueError:
                pass
        elif "," in cell:
            parts = cell.split(",")
            if len(parts) == 3:
                try:
                    row, col = int(parts[1]), int(parts[2])
                except ValueError:
                    pass
        if row and col:
            out.add((row, col))
    return out


def _free_cell(board: list[dict], *, front: bool = False) -> tuple[int, int] | None:
    """找一个空位。front=True 优先前排（坦克），否则后排优先（输出）。"""
    used = _board_cells(board)
    rows = (1, 2, 3, 4) if front else (4, 3, 2, 1)
    for r in rows:
        for c in OWN_COLS:
            if (r, c) not in used:
                return r, c
    return None


def _deployed(info: dict) -> int:
    return len(info.get("board") or [])


def _unit_cell(info: dict, name: str) -> dict | None:
    for u in info.get("board") or []:
        if str(u.get("name") or "") == name:
            cell = str(u.get("cell") or "")
            row = col = None
            if cell.startswith("r") and "c" in cell:
                try:
                    a, b = cell[1:].split("c", 1)
                    row, col = int(a), int(b)
                except ValueError:
                    pass
            if row and col:
                return {"row": row, "col": col}
    return None


def _wanted() -> dict[str, int]:
    from sim import invariants
    return invariants.wanted_units()


def decide(info: dict, *, keep_gold: int = KEEP_GOLD,
           max_actions: int = 10) -> list[dict]:
    """吃一帧 info，返回动作列表（按执行顺序）。"""
    info = info or {}
    g = info.get("game") or {}
    board = info.get("board") or []
    bench = info.get("bench") or []
    shop = info.get("shop") or []
    equips = info.get("equip_bar") or []
    want = _wanted()

    acts: list[dict] = []
    gold = int(g.get("gold") or 0)
    level = int(g.get("level") or 1)
    bought = 0
    refreshed = 0

    def _room() -> int:
        return BENCH_TOTAL - len(bench)

    # ---- 追三：主C 还没 3 星就破利息线（用户 m06131：钱要能搜到女警）----
    carry_star = 0
    for u in list(board) + list(bench):
        if str(u.get("name") or "") == MAIN_CARRY:
            carry_star = max(carry_star, int(u.get("stars") or 1))
    chasing = carry_star < 3

    # ---- 1. 合羊刀（两件都在、还没有成装）----
    if _has(equips, BOW) and _has(equips, ROD) and not _has(equips, YANGGAN):
        acts.append({"op": "combine", "a": BOW, "b": ROD, "target": YANGGAN})

    # ---- 2. 给装：只给"不会再被合成"的东西 ----
    # 成装直接穿；散件**一律留在装备栏**——除非它就是羊刀的料（那样上面已经合掉了）。
    # 这条规则是用户点名的：羊刀没成之前，反曲之弓/无用大棒不许被拿去合别的。
    from sim.compat import item_type2

    def _give(item: str) -> None:
        cell = _unit_cell(info, MAIN_CARRY) or _unit_cell(info, MAIN_TANK)
        if cell:
            acts.append({"op": "equip_to", "item": item,
                         "name": MAIN_CARRY if _unit_cell(info, MAIN_CARRY) else MAIN_TANK,
                         **cell})

    if _has(equips, YANGGAN):
        _give(YANGGAN)
    for nm in _names(equips):
        if nm == YANGGAN:
            continue
        if str(item_type2(nm) or "") == "complete":
            _give(nm)
            break

    # ---- 3. 买体系牌（追三时不看利息线，只看买不买得起）----
    keep = 20 if (chasing and gold >= 40) else keep_gold
    for card in shop:
        slot = int(card.get("slot") or 0)
        nm = str(card.get("name") or "")
        price = card.get("price")
        if not slot or not nm or nm not in want or price is None:
            continue
        if _room() - bought <= 0:
            break
        if gold - int(price) < 0:
            continue
        if gold - int(price) < keep and int(price) <= 2:
            continue
        acts.append({"op": "buy", "slot": slot})
        gold -= int(price)
        bought += 1

    # ---- 4. 上阵（人口没满；场上已有同名的跳过）----
    deployed = _deployed(info)
    on_board = {str(u.get("name") or "") for u in board}
    for u in bench:
        if deployed >= level:
            break
        nm = str(u.get("name") or "")
        if nm not in want and nm not in {"绯红树怪"}:
            continue
        if nm and nm in on_board:
            continue  # 同名只算一次羁绊, 重复上阵白占人口
        cell = _free_cell(board, front=(nm in (MAIN_TANK, "瑟庄妮")))
        if not cell:
            break
        acts.append({"op": "place", "slot": int(u.get("slot") or 0),
                     "row": cell[0], "col": cell[1]})
        board = board + [{"cell": f"r{cell[0]}c{cell[1]}", "name": nm}]
        on_board.add(nm)
        deployed += 1

    # ---- 4.5 备席满了：先卖"不是追三核心"的牌，腾位置给主C ----
    if _room() - bought <= 0:
        counts: dict[str, int] = {}
        for u in list(board) + list(bench):
            nm = str(u.get("name") or "")
            if nm:
                counts[nm] = counts.get(nm, 0) + 1
        for u in bench:
            slot = int(u.get("slot") or 0)
            nm = str(u.get("name") or "")
            if not slot or not nm:
                continue
            if nm not in CORE_KEEP:
                acts.append({"op": "sell", "bench": slot})
                counts[nm] = counts.get(nm, 1) - 1
                continue
            need = int(want.get(nm, 0))
            if counts.get(nm, 0) > max(need, 3):
                # 超过目标张数（追三只要 9 张），多的卖掉换钱
                acts.append({"op": "sell", "bench": slot})
                counts[nm] -= 1

    # ---- 5. 升级（溢出金币；追三期间优先搜牌，不升级）----
    cost = int(g.get("xp_buy_cost") or 4)
    if not chasing and gold - cost >= keep_gold and level < 9:
        acts.append({"op": "levelup"})
        gold -= cost

    # ---- 6. 刷新（追三时主动搜；否则只在本回合买过东西后刷）----
    rcost = int(g.get("refresh_cost") or 2)
    if chasing and level >= 6 and gold - rcost >= keep + 6 and refreshed < 2:
        acts.append({"op": "refresh"})
        refreshed += 1
    elif level >= 6 and bought >= 1 and gold - rcost >= keep_gold + 10 and refreshed < 3:
        acts.append({"op": "refresh"})
        refreshed += 1

    return acts[:max_actions]


# ------------------------------------------------------------------ 自检用
def describe(acts: list[dict]) -> str:
    """把动作列表压成一行，方便日志。"""
    if not acts:
        return "(无动作)"
    return " | ".join(
        str(a.get("op")) + (
            f"({a.get('slot') or a.get('item') or a.get('a') or ''})"
            if (a.get("slot") or a.get("item") or a.get("a")) else ""
        )
        for a in acts
    )


__all__: list[Any] = ["decide", "describe", "KEEP_GOLD", "YANGGAN", "BOW", "ROD",
                      "MAIN_CARRY", "MAIN_TANK"]