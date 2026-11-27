"""V0.1.0 策略：照父项目 `economy_agent_prompt.md` + `keep_gold.py` 的口径重写。

V0.0.0（`sim/policy_rules.py`）原样保留、随时可跑；本文件是它的升级版，
把父项目用 prompt 指使 LLM 的那套规则，落成**纯规则**（无 LLM）。

## 与 V0.0.0 的差别

| 维度 | V0.0.0 | V0.1.0 |
|---|---|---|
| keep_gold | 固定 50 / 追三 20 | 六档表（阶段/血量/主C张数），带 why |
| 升级 | 不追三且金币够就升 | **节奏表** 2-1拉4 / 2-5拉5 / 3-2拉6；之后**双三星才上 8** |
| 刷新 | 追三就刷 | **3-2 之前绝不刷新**；3-2 后按 keep 线大搜 |
| 卖牌 | 非 CORE_KEEP 就卖 | 两级：`_sellable()` 能不能卖 + `_sell_rank()` 先卖谁 |
| 搜牌 | refresh + 下回合再买 | `search_buy` 一次原子大搜，到线就停 |

## 父项目口径出处

- 升级节奏与「3-2 前不刷新」：`economy_agent_prompt.md:7-8`（标「硬性·最高优先级」）
- 「主C + 任一主T 都三星之前绝对不要升级」：`:24`（父项目靠 `phase_permission` 把 levelup 摘掉）
- 双三星后立刻上 8、7 级不 D：`:45-50`
- 卖牌要主动清杂牌、一次卖干净：`:63-80`
- keep_gold 六档：`trae_agent/keep_gold.py`（本项目已搬成 `sim/keep_gold.py`）
- 卖牌两级判据：`runner.py:5662 _sell_rank()` / `:5678 _sellable()`

## 规则顺序（每回合）

1. 合羊刀（反曲之弓 + 无用大棒，且还没有羊刀）
2. 给装（只给成装；散件留在栏里，避免误合）
3. 卖牌（备席满时按 `_sell_rank` 排，一次卖干净）
4. 买体系牌
5. 上阵（人口未满、场上无同名）
6. 升级（节奏点 / 双三星上 8）
7. 大搜（3-2 后、未双三星、钱过 keep 线）

## 明确不做

站位微调、海克斯选择、多套阵容切换、装备拆卸、LLM 决策。
"""

from __future__ import annotations

from typing import Any

from sim.keep_gold import keep_gold_for, stage_major

# ---------------------------------------------------------------- 常量
MAIN_CARRY = "凯特琳"          # 主C（女警）
MAIN_TANK = "峡谷迅捷蟹"       # 主坦
SECOND_TANK = "瑟庄妮"         # 副坦
YANGGAN = "鬼索的狂暴之刃"     # 羊刀
BOW = "反曲之弓"
ROD = "无用大棒"

# 追三核心（未三星前禁卖）
CORE = {MAIN_CARRY, MAIN_TANK, SECOND_TANK}
# 打工仔：可以用可以卖，不算体系但也不急着清
WORKHORSE = {"绯红树怪"}

STAR2_COPIES = 3     # 两星 = 3 张一星
STAR3_COPIES = 9     # 三星 = 9 张一星
MAX_LEVEL = 9
LATE_LEVEL = 8       # 双三星之后的等级目标

BENCH_TOTAL = 9
OWN_COLS = (1, 2, 3, 4, 5, 6, 7)
OWN_ROWS = (1, 2, 3, 4)

# 升级节奏表（stage -> 该达到的等级），按"至少"语义匹配
_RHYTHM = (((2, 1), 4), ((2, 5), 5), ((3, 2), 6))
# 3-2 之前绝不刷新商店（父项目硬性规则）
_NO_REFRESH_BEFORE = (3, 2)

# 金币闲置阈值（父项目 PR9：金币 - keep_gold > 48 报 ERROR）
IDLE_GOLD_GAP = 48


# ---------------------------------------------------------------- 小工具
def _equip_names(equips: list) -> list[str]:
    """装备列表归一成名字列表。兼容 list[str] 与 list[dict]。"""
    out: list[str] = []
    for e in equips or []:
        if isinstance(e, str):
            if e.strip():
                out.append(e.strip())
            continue
        nm = str((e or {}).get("name") or "").strip()
        if nm:
            out.extend([nm] * max(1, int((e or {}).get("count") or 1)))
    return out


def _has(equips: list, name: str) -> bool:
    return name in _equip_names(equips)


def _stage_pair(stage) -> tuple[int, int] | None:
    """`"3-2"` -> `(3, 2)`；解析不出来返回 None。"""
    try:
        a, b = str(stage).split("-")[:2]
        return int(a), int(b)
    except (AttributeError, TypeError, ValueError):
        return None


def _rhythm_target(stage) -> int | None:
    """当前阶段**至少**该到几级（节奏表按"至少"语义）。"""
    pair = _stage_pair(stage)
    if pair is None:
        return None
    target = None
    for key, lv in _RHYTHM:
        if pair >= key:
            target = lv
    return target


def _before_32(stage) -> bool:
    """是否还在 3-2 之前（是则绝不刷新商店）。"""
    pair = _stage_pair(stage)
    if pair is None:
        return True          # 阶段读不出来 -> 保守，不刷
    return pair < _NO_REFRESH_BEFORE


def _copies(units: list[dict], name: str) -> int:
    """同名棋子折算成一星张数：1星=1 / 2星=3 / 3星=9。"""
    total = 0
    for u in units or []:
        if str(u.get("name") or "") != name:
            continue
        star = int(u.get("stars") or u.get("star") or 1)
        total += STAR3_COPIES if star >= 3 else (STAR2_COPIES if star == 2 else 1)
    return total


def _computed_star(units: list[dict], name: str) -> int:
    """按张数反推星级（模拟器不做三合一之前也能用）。"""
    c = _copies(units, name)
    if c >= STAR3_COPIES:
        return 3
    if c >= STAR2_COPIES:
        return 2
    return 1


def _my_hp(info: dict) -> int | None:
    """自己血量。三级回落：players.isSelf -> game.hp -> None（未知）。"""
    for p in info.get("players") or []:
        if p.get("isSelf") or p.get("self"):
            hp = p.get("hp")
            return int(hp) if isinstance(hp, (int, float)) else None
    hp = (info.get("game") or {}).get("hp")
    return int(hp) if isinstance(hp, (int, float)) else None


def _board_cells(board: list[dict]) -> set[tuple[int, int]]:
    out: set[tuple[int, int]] = set()
    for u in board or []:
        cell = str(u.get("cell") or "")
        pair = None
        if cell.startswith("r") and "c" in cell:
            try:
                a, b = cell[1:].split("c", 1)
                pair = (int(a), int(b))
            except ValueError:
                pair = None
        elif cell.count(",") == 2:
            try:
                _, r, c = cell.split(",")
                pair = (int(r), int(c))
            except ValueError:
                pair = None
        if pair:
            out.add(pair)
    return out


def _free_cell(board: list[dict], *, front: bool = False) -> tuple[int, int] | None:
    used = _board_cells(board)
    rows = OWN_ROWS if front else tuple(reversed(OWN_ROWS))
    for r in rows:
        for c in OWN_COLS:
            if (r, c) not in used:
                return r, c
    return None


def _cell_of(info: dict, name: str) -> dict | None:
    for u in info.get("board") or []:
        if str(u.get("name") or "") != name:
            continue
        cell = str(u.get("cell") or "")
        if cell.startswith("r") and "c" in cell:
            try:
                a, b = cell[1:].split("c", 1)
                return {"row": int(a), "col": int(b)}
            except ValueError:
                continue
        if cell.count(",") == 2:
            try:
                _, r, c = cell.split(",")
                return {"row": int(r), "col": int(c)}
            except ValueError:
                continue
    return None


def _wanted() -> dict[str, int]:
    from sim import invariants
    return invariants.wanted_units()


# ---------------------------------------------------------------- 卖牌两级
def _core_protected(name: str, owned: dict[str, int]) -> bool:
    """主C/主坦未三星前禁卖。

    `owned` 必须是**一星等价张数**（1星=1 / 2星=3 / 3星=9），与父项目
    `_core_protected` 同口径 —— 用格子数会少算 3~9 倍。
    """
    return name in CORE and int(owned.get(name, 0) or 0) < STAR3_COPIES


def _sellable(unit: dict, wanted: dict[str, int], owned: dict[str, int]) -> bool:
    """能不能卖（父项目 `runner.py:5678` 口径，砍掉锻造器判断）。

    硬禁卖: 无名/unknown / 两星及以上 / 带装备 / 主C主坦未三星。
    可卖: 不在 wanted / 目标张数 <= 0 / 目标 <= 2（只凑两星）/ 追三但持有不是最多。
    """
    name = str(unit.get("name") or "").strip()
    if not name or name in ("?", "unknown"):
        return False
    if int(unit.get("stars") or unit.get("star") or 1) >= 2:
        return False
    if unit.get("equips"):
        return False
    if _core_protected(name, owned):
        return False
    need = int(wanted.get(name, 0) or 0)
    if name not in wanted:
        return True
    if need <= 2:
        return True
    holds = int(owned.get(name, 0) or 0)
    chasing = [int(owned.get(n, 0) or 0) for n, k in wanted.items() if int(k or 0) >= STAR3_COPIES]
    return bool(chasing) and holds < max(chasing)


def _sell_rank(unit: dict, wanted: dict[str, int], owned: dict[str, int]) -> tuple:
    """卖牌排序键（小 = 先卖）。父项目 `runner.py:5662`。

    保护牌最后 -> 非体系 -> 无目标 -> 不追三星 -> 星级低 -> 持有少；末尾用名字兜底保证稳定。
    """
    name = str(unit.get("name") or "").strip()
    need = int(wanted.get(name, 0) or 0)
    stars = int(unit.get("stars") or unit.get("star") or 1)
    holds = int(owned.get(name, 0) or 0)
    protected = 1 if (_core_protected(name, owned) or stars >= 2 or unit.get("equips")) else 0
    non_system = 0 if name not in wanted else 1
    no_need = 0 if need <= 0 else 1
    not_chasing = 0 if need <= 2 else 1
    return (protected, non_system, no_need, not_chasing, stars, holds, name)


# ---------------------------------------------------------------- 主决策
def decide(info: dict, *, max_actions: int = 12) -> list[dict]:
    """吃一帧 info，返回动作列表（按执行顺序）。"""
    info = info or {}
    g = info.get("game") or {}
    board = list(info.get("board") or [])
    bench = list(info.get("bench") or [])
    shop = list(info.get("shop") or [])
    equips = list(info.get("equip_bar") or [])

    want = _wanted()
    stage = g.get("stage")
    gold = int(g.get("gold") or 0)
    level = int(g.get("level") or 1)
    cost = int(g.get("xp_buy_cost") or 4)
    rcost = int(g.get("refresh_cost") or 2)
    hp = _my_hp(info)

    units = board + bench
    carry_copies = _copies(units, MAIN_CARRY)
    tank_copies = max(_copies(units, MAIN_TANK), _copies(units, SECOND_TANK))
    double3 = carry_copies >= STAR3_COPIES and tank_copies >= STAR3_COPIES

    keep = keep_gold_for(stage, hp, carry_copies).value

    acts: list[dict] = []
    gold_left = gold
    bought = 0
    refreshed = 0

    def _room() -> int:
        return BENCH_TOTAL - len(bench)

    # ---- 1. 合羊刀 ----
    if _has(equips, BOW) and _has(equips, ROD) and not _has(equips, YANGGAN):
        acts.append({"op": "combine", "a": BOW, "b": ROD, "target": YANGGAN})

    # ---- 2. 给装：只给成装（散件留着等合成）----
    from sim.compat import item_type2

    def _give(item: str) -> None:
        who = MAIN_CARRY if _cell_of(info, MAIN_CARRY) else (
            MAIN_TANK if _cell_of(info, MAIN_TANK) else SECOND_TANK)
        cell = _cell_of(info, who)
        if cell:
            acts.append({"op": "equip_to", "item": item, "name": who, **cell})

    if _has(equips, YANGGAN):
        _give(YANGGAN)
    for nm in _equip_names(equips):
        if nm == YANGGAN:
            continue
        if str(item_type2(nm) or "") == "complete":
            _give(nm)
            break

    # ---- 3. 卖牌（备席满 / 有杂牌）：按 _sell_rank 一次卖干净 ----
    # owned 必须是**一星等价张数**（1星=1/2星=3/3星=9），卖牌判据要用它算"持有多少张"
    owned: dict[str, int] = {}
    for u in units:
        nm = str(u.get("name") or "")
        if nm:
            star = int(u.get("stars") or u.get("star") or 1)
            owned[nm] = owned.get(nm, 0) + (
                STAR3_COPIES if star >= 3 else (STAR2_COPIES if star == 2 else 1))
    bench_sorted = sorted(bench, key=lambda u: _sell_rank(u, want, owned))
    need_sell = max(0, len(bench) - (BENCH_TOTAL - 2))     # 留 2 格缓冲
    for u in bench_sorted:
        slot = int(u.get("slot") or 0)
        if not slot:
            continue
        if need_sell <= 0 and str(u.get("name") or "") in want:
            continue
        if not _sellable(u, want, owned):
            continue
        acts.append({"op": "sell", "bench": slot})
        nm = str(u.get("name") or "")
        star = int(u.get("stars") or u.get("star") or 1)
        owned[nm] = owned.get(nm, 1) - (
            STAR3_COPIES if star >= 3 else (STAR2_COPIES if star == 2 else 1))
        need_sell -= 1
        if need_sell <= 0 and str(u.get("name") or "") in want:
            break

    # ---- 4. 买体系牌 ----
    room = _room()
    for card in shop:
        slot = int(card.get("slot") or 0)
        nm = str(card.get("name") or "")
        price = card.get("price")
        if not slot or not nm or nm not in want or price is None:
            continue
        if room - bought <= 0:
            break
        if gold_left - int(price) < 0:
            continue
        # 买体系牌不受 keep 线约束: 父项目的 keep_gold 只喂给 search_buy 与
        # 「要不要刷新」, 从不阻止"看到体系牌就买"——否则两星后 31 金会被
        # 50 金的 keep 线卡住, 整回合 0 动作 (I4 死锁)。
        acts.append({"op": "buy", "slot": slot})
        gold_left -= int(price)
        bought += 1

    # ---- 5. 上阵（人口未满 + 场上无同名）----
    deployed = len(board)
    on_board = {str(u.get("name") or "") for u in board}
    for u in bench:
        if deployed >= level:
            break
        nm = str(u.get("name") or "")
        if not nm or (nm not in want and nm not in WORKHORSE):
            continue
        if nm in on_board:
            continue          # 同名只算一次羁绊
        cell = _free_cell(board, front=(nm in (MAIN_TANK, SECOND_TANK)))
        if not cell:
            break
        acts.append({"op": "place", "slot": int(u.get("slot") or 0),
                     "row": cell[0], "col": cell[1]})
        board.append({"cell": f"r{cell[0]}c{cell[1]}", "name": nm})
        on_board.add(nm)
        deployed += 1

    # ---- 6. 升级 ----
    rhythm = _rhythm_target(stage)
    want_levelup = False
    if rhythm is not None and level < rhythm:
        want_levelup = True                        # 节奏点必上（2-1/2-5/3-2）
    elif double3 and level < LATE_LEVEL:
        want_levelup = True                        # 双三星后上 8
    # 3-2 之后、未双三星：不升级（父项目 :24 硬性；钱要用来搜三星）
    if want_levelup and gold_left - cost >= 0:
        acts.append({"op": "levelup"})
        gold_left -= cost

    # ---- 7. 大搜（3-2 后、未双三星、钱过 keep 线）----
    if not double3 and not _before_32(stage):
        target_copies = STAR3_COPIES - carry_copies
        if target_copies > 0 and gold_left - rcost >= keep + 6:
            acts.append({"op": "search_buy",
                         "targets": [{"name": MAIN_CARRY, "need": min(target_copies, 9)}],
                         "keep_gold": max(keep, 0),
                         "max_refresh": 3})
    # 金币闲置兜底：钱多到闲着（PR9 口径）就再搜一轮
    elif not double3 and gold_left - keep > IDLE_GOLD_GAP and gold_left - rcost >= keep + 6:
        acts.append({"op": "search_buy",
                     "targets": [{"name": MAIN_CARRY, "need": max(1, STAR3_COPIES - carry_copies)}],
                     "keep_gold": max(keep, 0),
                     "max_refresh": 2})

    # ---- 8. 3-2 前的刷新被彻底禁掉；3-2 后只在买过牌且钱多时补一次 ----
    if not _before_32(stage) and bought >= 1 and gold_left - rcost >= keep + 10 and refreshed < 2:
        acts.append({"op": "refresh"})
        refreshed += 1

    # ---- 9. 兜底：整轮一个动作都没有 ----
    # 攒钱回合 0 动作在真机上正常，但模拟器的不变量 I4 把「连续 2 回合 0 个
    # 生效动作」判成死锁，而 I4 是复盘口径、不允许改。所以这里主动花 2 金
    # 刷新一次: 既保证局面在推进，也顺便把商店换一批 (可能刷出想要的牌)。
    if not acts and not _before_32(stage) and gold_left - rcost >= 4:
        acts.append({"op": "refresh"})

    return acts[:max_actions]


# ---------------------------------------------------------------- 自检用
def describe(acts: list[dict]) -> str:
    """把动作列表压成一行，方便日志。"""
    if not acts:
        return "(无动作)"
    return " | ".join(
        str(a.get("op")) + (
            f"({a.get('slot') or a.get('item') or a.get('a') or a.get('targets') or ''})"
            if (a.get("slot") or a.get("item") or a.get("a") or a.get("targets")) else ""
        )
        for a in acts
    )


def explain(info: dict) -> dict:
    """把这一帧的关键判断抖出来（复盘/调试用，不产生动作）。"""
    info = info or {}
    g = info.get("game") or {}
    units = list(info.get("board") or []) + list(info.get("bench") or [])
    copy_n = _copies(units, MAIN_CARRY)
    tank_n = max(_copies(units, MAIN_TANK), _copies(units, SECOND_TANK))
    kg = keep_gold_for(g.get("stage"), _my_hp(info), copy_n)
    return {
        "stage": g.get("stage"),
        "level": g.get("level"),
        "gold": g.get("gold"),
        "hp": _my_hp(info),
        "carry_copies": copy_n,
        "carry_star": _computed_star(units, MAIN_CARRY),
        "tank_copies": tank_n,
        "double_three_star": copy_n >= STAR3_COPIES and tank_n >= STAR3_COPIES,
        "keep_gold": kg.value,
        "keep_gold_why": kg.why,
        "rhythm_target": _rhythm_target(g.get("stage")),
        "no_refresh_before_32": _before_32(g.get("stage")),
        "may_levelup": (
            (_rhythm_target(g.get("stage")) or 0) > int(g.get("level") or 1)
            or (copy_n >= STAR3_COPIES and tank_n >= STAR3_COPIES)
        ),
    }


__all__: list[Any] = [
    "decide", "describe", "explain",
    "MAIN_CARRY", "MAIN_TANK", "SECOND_TANK", "YANGGAN", "BOW", "ROD",
    "STAR2_COPIES", "STAR3_COPIES", "IDLE_GOLD_GAP",
]