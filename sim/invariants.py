"""跨回合局面不变量 (用户 m03415, 2026-11-04).

## 为什么单独一个模块
现有 3000+ 单测只保证"函数给定输入给出正确输出"；它们**验证不了"跑 20 回合会不会卡死"**。
实机反复出现的病（备席永久 9/9、疯狂刷新买不进、垃圾牌清不掉、同名重复上场）都是
**跨回合**才暴露的，单轮断言永远抓不到。

所以这里定义一组"任何回合末都必须成立"的不变量，由 `episode.run_episode` 每回合末检查。
违反 = 行为错误（不是代码错误），必须 FAIL 并写进报告。

## 口径
- 每条不变量是 `fn(ctx) -> (ok: bool, detail: str)`。
- `ctx` 含: `state`(当前内存 state) / `prev_state`(上回合末) / `round_no` / `actions`(本回合生效动作)
  / `streak`(连续计数 dict, 由 episode 维护) / `wanted_units` / `wanted_comp`。
- 判据只用**数据事实**（units/db、wanted_*.json），不硬编码棋子名。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

BENCH_TOTAL = 9
# 允许临时留在场上/备席的"打工仔"(不是阵容体系牌, 但为了战力过渡可以留 1 回合)。
# 只放**用户明确说过可打工**的: 绯红树怪(猎人/野怪, 副C 未成型前打工)。
WORKHORSE_ALLOW = {"绯红树怪"}
# 单回合刷新花费超过这个数且 0 买 = 空刷异常。
MAX_REFRESH_SPEND = 20
# 主C / 主坦 / 核心装（用户 m06131 点名：女警追三、羊刀保留反曲弓+大棒）
MAIN_CARRY = "凯特琳"
MAIN_TANK = "峡谷迅捷蟹"
YANGGAN = "鬼索的狂暴之刃"
BOW = "反曲之弓"
ROD = "无用大棒"


# ------------------------------------------------------------------ 读取工具
def _units(state: dict) -> dict:
    return (state.get("units") or {}) if isinstance(state, dict) else {}


def board_units(state: dict) -> list[dict]:
    u = _units(state)
    return list(u.get("board") or u.get("board_current") or [])


def bench_units(state: dict) -> list[dict]:
    u = _units(state)
    return list(u.get("bench") or u.get("bench_current") or [])


def unit_name(u: dict) -> str:
    return str(u.get("name") or u.get("unit_name") or "").strip()


def unit_star(u: dict) -> int:
    try:
        return int(u.get("star") or u.get("stars") or 1)
    except (TypeError, ValueError):
        return 1


# ------------------------------------------------------------------ 配置数据
_CACHE: dict[str, Any] = {}


def _prompt_dir() -> Path:
    return Path(__file__).resolve().parent / "wanted"


def _load_json(name: str) -> Any:
    if name in _CACHE:
        return _CACHE[name]
    p = _prompt_dir() / name
    try:
        val = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        val = {}
    _CACHE[name] = val
    return val


def wanted_units() -> dict[str, int]:
    raw = _load_json("wanted_units.json") or {}
    out: dict[str, int] = {}
    for k, v in raw.items():
        try:
            out[str(k)] = int(v)
        except (TypeError, ValueError):
            out[str(k)] = 1
    return out


def wanted_comp_names() -> set[str]:
    raw = _load_json("wanted_comp.json") or {}
    names: set[str] = set()
    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "units" and isinstance(v, list):
                    for x in v:
                        if isinstance(x, str):
                            names.add(x.strip())
                        elif isinstance(x, dict) and x.get("name"):
                            names.add(str(x["name"]).strip())
                else:
                    _walk(v)
        elif isinstance(node, list):
            for x in node:
                _walk(x)
    _walk(raw)
    return {n for n in names if n}


def system_names() -> set[str]:
    if "sys" not in _CACHE:
        _CACHE["sys"] = set(wanted_units()) | wanted_comp_names()
    return _CACHE["sys"]


# ------------------------------------------------------------------ 不变量
def inv_bench_free(ctx: dict) -> tuple[bool, str]:
    """I1 备席满 + 零进展 = 死锁（单纯"回合末满"是正常态：刚买完一张就会满）。

    真正的死锁指纹是「连续 2 回合备席 9/9 **且** 这期间没有任何生效动作」——
    实机 4-1/4-2 的"无可卖卡 -> 疯狂刷新买不进"就是这个形状。
    """
    bench = bench_units(ctx["state"])
    used = len(bench)
    free = BENCH_TOTAL - used
    if free >= 1:
        ctx["streak"]["bench_full"] = 0
        return True, f"备席 {used}/{BENCH_TOTAL}, 空位 {free}"
    n = int(ctx["streak"].get("bench_full", 0)) + 1
    ctx["streak"]["bench_full"] = n
    # no_action 是上一回合 I4 留下的值（I1 先于 I4 执行），用它判断"满 + 零进展"
    stuck = int(ctx["streak"].get("no_action", 0))
    if n >= 2 and stuck >= 1:
        return False, (f"备席连续 {n} 回合 {used}/{BENCH_TOTAL} 无空位且上回合零进展 -> 死锁: "
                       f"买牌进不来(核心牌永远上不了星)")
    return True, f"备席 {used}/{BENCH_TOTAL} 满 (第 {n} 回合, 若下回合仍满且零进展判死锁)"


def inv_no_duplicate_board(ctx: dict) -> tuple[bool, str]:
    """I2 场上同名棋子只允许一个（同名只算一次羁绊，重复上是纯浪费人口）。"""
    names = [unit_name(u) for u in board_units(ctx["state"]) if unit_name(u)]
    dup = sorted({n for n in names if names.count(n) > 1})
    if dup:
        return False, f"场上重复同名: {dup} (同名只算一次羁绊, 多占人口)"
    return True, f"场上 {len(names)} 个棋子无同名重复"


def inv_board_system_only(ctx: dict) -> tuple[bool, str]:
    """I3 场上只放体系牌（wanted_units/wanted_comp）；非体系牌最多留 1 个打工仔。"""
    sys_names = system_names()
    bad = []
    for u in board_units(ctx["state"]):
        nm = unit_name(u)
        if not nm or nm in sys_names or nm in WORKHORSE_ALLOW:
            continue
        bad.append(nm)
    if bad:
        return False, f"场上有非体系牌: {bad} (应卖掉换体系牌; 打工白名单={sorted(WORKHORSE_ALLOW)})"
    return True, "场上全是体系牌/白名单打工仔"


def inv_effective_action(ctx: dict) -> tuple[bool, str]:
    """I4 每回合至少 1 个生效动作；连续 2 回合 0 进展 = 死锁。"""
    eff = [a for a in ctx["actions"] if a.get("ok")]
    if eff:
        ctx["streak"]["no_action"] = 0
        return True, f"本回合生效动作 {len(eff)} 个"
    n = int(ctx["streak"].get("no_action", 0)) + 1
    ctx["streak"]["no_action"] = n
    if n >= 2:
        return False, f"连续 {n} 回合 0 个生效动作 -> 死锁 (模型/执行链路没在推进局面)"
    return True, f"本回合 0 生效动作 (第 {n} 回合, 再连续一回合判死锁)"


def inv_trait_progress(ctx: dict) -> tuple[bool, str]:
    """I5 羁绊进度不倒退（只看主宰: 用户点名的主阵容）。"""
    from sim.compat import computed_traits
    def _count(state: dict) -> int:
        for t in computed_traits(board_units(state)) or []:
            if str(t.get("name") or "") == "主宰":
                return int(t.get("count") or 0)
        return 0
    cur = _count(ctx["state"])
    prev_state = ctx.get("prev_state")
    if not prev_state:
        return True, f"主宰上阵 {cur} (首回合, 无对比)"
    prev = _count(prev_state)
    if cur < prev:
        return False, f"主宰上阵从 {prev} 掉到 {cur} (换人把羁绊拆了)"
    return True, f"主宰上阵 {prev} -> {cur}"


def inv_refresh_spend(ctx: dict) -> tuple[bool, str]:
    """I6 单回合刷新花费异常（花 >20 金刷新却 0 买 = 空刷）。"""
    spend = 0
    buys = 0
    for a in ctx["actions"]:
        op = str(a.get("op") or "")
        if op == "refresh":
            spend += 2
        if op == "buy" and a.get("ok"):
            buys += 1
    if spend > MAX_REFRESH_SPEND and buys == 0:
        return False, f"本回合刷新花费 {spend} 金却 0 买 -> 空刷"
    return True, f"刷新花费 {spend} 金, 买入 {buys} 张"


# ------------------------------------------------------------------ 用户 m06131 点名补的四类
def _me(state: dict) -> dict:
    pid = state.get("current_board_player") or state.get("my_player_id") or 1
    for p in state.get("player_list") or []:
        if (p or {}).get("isSelf") or (p or {}).get("playerId") == pid:
            return p or {}
    return {}


def all_equip_names(state: dict) -> list[str]:
    """装备栏 + 所有棋子身上的装备，摊平成名字列表（count 展开）。"""
    out: list[str] = []
    for e in (_me(state).get("equip") or []):
        nm = str((e or {}).get("name") or "").strip()
        if nm:
            out.extend([nm] * max(1, int((e or {}).get("iEquipCount") or 1)))
    for u in list(board_units(state)) + list(bench_units(state)):
        for e in (u.get("equipment") or []):
            nm = str((e or {}).get("name") or "").strip()
            if nm:
                out.append(nm)
    return out


def inv_population_used(ctx: dict) -> tuple[bool, str]:
    """I7 人口不空转：人口没满、备席里又有体系牌 -> 该上不上就是白丢战力。

    连续 2 回合才算违规：同一回合"先买后上"在批量动作里做不到（买进来的牌
    当回合还没进 info），下一回合补上就是正常节奏。

    场上已有的同名不算「能上」：I2 禁止同名重复上阵，追三星时备席堆着同名卡
    是正常状态，把它算成"闲着没上"会和 I2 互相打架（实测 equip_combine_to_caitlyn
    场景就是这么误报的）。
    """
    st = ctx["state"]
    level = int(st.get("level") or 1)
    deployed = len(board_units(st))
    if deployed >= level:
        ctx["streak"]["pop_idle"] = 0
        return True, f"人口 {deployed}/{level} 已满"
    sys_names = system_names()
    on_board = {unit_name(u) for u in board_units(st)}
    idle = [unit_name(u) for u in bench_units(st)
            if (unit_name(u) in sys_names or unit_name(u) in WORKHORSE_ALLOW)
            and unit_name(u) not in on_board]
    if not idle:
        ctx["streak"]["pop_idle"] = 0
        return True, f"人口 {deployed}/{level} 未满, 但备席没有能上的体系牌"
    n = int(ctx["streak"].get("pop_idle", 0)) + 1
    ctx["streak"]["pop_idle"] = n
    if n >= 2:
        return False, (f"人口 {deployed}/{level} 连续 {n} 回合未满, "
                       f"备席却闲着体系牌 {idle} (该 place 上阵)")
    return True, f"人口 {deployed}/{level} 未满, 备席有 {idle} (第 {n} 回合, 下回合仍如此判违规)"


def inv_gold_not_idle(ctx: dict) -> tuple[bool, str]:
    """I8 金币不空转：钱攒着不花 = 这回合白给（用户点名"金币要能搜到牌"）。

    判据取"银行 > 70 且本回合一分没花"：正常吃利息也会在 50 上下，
    连续把金币堆到 70+ 却既不买也不升级，说明策略没在花钱。
    """
    st = ctx["state"]
    gold = int(st.get("gold") or 0)
    level = int(st.get("level") or 1)
    spent = 0
    for a in ctx["actions"]:
        if not a.get("ok"):
            continue
        op = str(a.get("op") or "")
        if op == "buy":
            spent += 1
        elif op in ("refresh", "levelup"):
            spent += 1
    if level >= 9:
        return True, f"金币 {gold}, 已满级 (钱只能留着, 不判空转)"
    if gold > 70 and spent == 0:
        return False, f"金币 {gold} 且本回合 0 花费 (不买不刷不升级) -> 空转"
    return True, f"金币 {gold}, 本回合花费类动作 {spent} 个"


def inv_carry_three_star(ctx: dict) -> tuple[bool, str]:
    """I9 主C 追三：到第 10 回合还没三星、又有钱、却**这回合没在搜** -> 有钱不搜。

    只看金币不看动作会误伤——主动 refresh/search_buy 的那些回合是合理的，
    这条抓的是"钱越堆越多、动作里一个搜牌都没有"。
    """
    st = ctx["state"]
    rnd = int(ctx.get("round_no") or 0)
    gold = int(st.get("gold") or 0)
    stars = 0
    for u in list(board_units(st)) + list(bench_units(st)):
        if unit_name(u) == MAIN_CARRY:
            stars = max(stars, unit_star(u))
    if stars >= 3:
        return True, f"{MAIN_CARRY} 已 {stars} 星"
    searched = [a for a in ctx["actions"]
                if a.get("ok") and str(a.get("op") or "") in ("refresh", "search_buy")]
    if rnd >= 10 and gold > 50 and not searched:
        return False, (f"第 {rnd} 回合 {MAIN_CARRY} 仍 {stars or '未持有'} 星, "
                       f"攒着 {gold} 金却本回合没搜过 (该 search_buy/refresh)")
    return True, (f"{MAIN_CARRY} {stars or '未持有'} 星 (第 {rnd} 回合, "
                  f"搜牌动作 {len(searched)} 个, 金币 {gold})")


def inv_levelup_after_star(ctx: dict) -> tuple[bool, str]:
    """I10 主C/主坦三星之后要能继续升级（把钱转成等级，而不是原地刷）。"""
    st = ctx["state"]
    prev = ctx.get("prev_state") or {}
    if not prev:
        return True, "首回合, 无对比"
    lv, plv = int(st.get("level") or 1), int(prev.get("level") or 1)
    if lv > plv:
        return True, f"等级 {plv} -> {lv}"
    gold = int(st.get("gold") or 0)
    three = False
    for nm in (MAIN_CARRY, MAIN_TANK):
        for u in list(board_units(st)) + list(bench_units(st)):
            if unit_name(u) == nm and unit_star(u) >= 3:
                three = True
    if three and gold > 60 and lv < 9:
        return False, (f"主C/主坦已三星, 金币 {gold} 却停在 {lv} 级 "
                       f"(该 levelup 把溢出金币转成人口)")
    return True, f"等级 {plv} -> {lv}, 金币 {gold}"


def inv_core_equip_kept(ctx: dict) -> tuple[bool, str]:
    """I11 核心装备材料不许挪作他用（用户点名"羊刀没成前不许拿反曲弓+大棒合别的"）.

    判据：羊刀还没出现时，`反曲之弓` 与 `无用大棒` 的**件数**不允许比上回合少
    —— 少了说明被拿去合成别的成装了。
    """
    st = ctx["state"]
    prev = ctx.get("prev_state") or {}
    if not prev:
        return True, "首回合, 无对比"
    cur = all_equip_names(st)
    if YANGGAN in cur:
        return True, f"羊刀已成型 ({YANGGAN} 在装备栏/身上)"
    old = all_equip_names(prev)
    problems = []
    for part in (BOW, ROD):
        n_cur, n_old = cur.count(part), old.count(part)
        if n_cur < n_old:
            problems.append(f"{part} {n_old} -> {n_cur}")
    if problems:
        return False, ("羊刀未成型, 但核心散件被消耗: " + ", ".join(problems)
                       + f" (当前装备: {cur})")
    return True, f"核心散件保留 ({BOW} x{cur.count(BOW)}, {ROD} x{cur.count(ROD)})"


INVARIANTS: list[tuple[str, Any]] = [
    ("I1 备席必须有空位", inv_bench_free),
    ("I2 场上无同名重复", inv_no_duplicate_board),
    ("I3 场上无非体系牌", inv_board_system_only),
    ("I4 每回合至少 1 个生效动作", inv_effective_action),
    ("I5 羁绊进度不倒退", inv_trait_progress),
    ("I6 刷新花费不异常", inv_refresh_spend),
    ("I7 人口不空转", inv_population_used),
    ("I8 金币不空转", inv_gold_not_idle),
    ("I9 主C 追三", inv_carry_three_star),
    ("I10 三星后能升级", inv_levelup_after_star),
    ("I11 核心装备材料保留", inv_core_equip_kept),
]


def check_all(ctx: dict) -> list[dict]:
    """跑全部不变量，返回 [{name, ok, detail}]。"""
    out = []
    for name, fn in INVARIANTS:
        try:
            ok, detail = fn(ctx)
        except Exception as exc:  # noqa: BLE001 - 不变量自己坏了不能吞掉
            ok, detail = False, f"不变量执行异常: {type(exc).__name__}: {exc}"
        out.append({"name": name, "ok": bool(ok), "detail": str(detail)})
    return out
