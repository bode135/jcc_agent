"""虚拟对局裁判 `VirtualGame`: 用一份内存 state 冒充"真实的金铲铲游戏"。

## 为什么需要它
`executor._dispatch` 发出的动作必须有"游戏"来应答。真实游戏会拒绝"满员时把备席棋子
拖到场上空格"（用户点名的"移动不上去"），虚拟世界必须**精确复现**这条规则，
否则那个最关键的测试点根本测不出来。

## 设计原则
- **只做裁判**：接受/拒绝 + 改自己那份 state；不做任何截图/键鼠/读真内存。
- **规则不硬编码名字/费用**：费用查 units.json，配方查 item_recipes.json，
  装备名/tableId 查 mem_provider（config/equip_name_map.json）。
- **装备栏权威来源 = `state.player_list[cur]["equip"]`**（契约 §4.3）：`mem_provider.
  inventory_ids` 就是从这里读（`iTableID` / `iEquipCount`）。combine / equip_to / sell
  都必须改这里；`info_extra["equip"]` 只在种子没写内存字段时兜底初始化。

## state 结构（与 scripts/mem_bench/scenes.make_state 一致）
- `units["board"]` / `["bench"]`：我方棋子列表。**本类把 `board_current`/`bench_current`
  别名到同一列表** —— mem_verify.snapshot / mem_provider._own_units 优先读 `*_current`，
  不别名就会"改了但快照看不见"。
  场上每颗带 `half_row`(1..4 我方, 1=最前排) / `column`(1..7) / `row` / `col` /
  `half` / `cell` / `equipment`；备席每颗带 `slot`(1..9) / `equipment`。
- `player_list[cur]["equip"]`：装备栏，每条 `{iTableID, iEquipCount, iLevel}`。
- `gold` / `level` / `stage` / `phase` / `round_time` / `current_board_player`。

## 已知简化（契约未覆盖，明确标注，不静默假设）
1. **做三合一自动升星**：同名同星凑够 3 个立刻合成上一星，场上那只优先升星。
   **准备阶段**场上 + 备席一起算；**战斗阶段**场上棋子锁定、只有备席内部的能合。
   2026-11-27 补上 —— 真实游戏就是这个行为，不补则追三永不成立。
2. **卖价**按张数折算 `price * 3**(star-1)`（契约未规定卖价，取 TFT 常规口径）。
3. **刷新出的商店**由确定性伪随机生成（种子见 `_roll_shop`），只为让 buy/search_buy 有牌
   可买；真实概率表未复刻（契约未要求）。
4. **search_buy 的 status 恒为"目标已满足/有进展未完成"**（lead 要求：executor 只认这两个
   状态，否则会 raise）。这是虚拟世界为"可测"做的取舍：它不模拟"白跑一趟"的失败态。
"""

from __future__ import annotations

import copy
import hashlib
import random
from typing import Any

from sim.compat import (
    GOLD_PER_XP_BUY,
    LEVEL_XP_TABLE,
    REFRESH_COST,
    XP_PER_BUY,
)

try:  # 备席格数 (真实游戏 9 格)
    from sim.compat import BENCH_TOTAL_SLOTS as _BENCH_TOTAL
except Exception:  # noqa: BLE001
    _BENCH_TOTAL = 9

BOARD_ROWS = 4          # 己方 4 行 (own_row 1..4; 1 = 最前排)
BOARD_COLS = 7          # 7 列
BENCH_TOTAL_SLOTS = int(_BENCH_TOTAL or 9)
SHOP_SLOTS = 5          # 商店 5 张卡
MAX_UNIT_EQUIPS = 3     # 一个棋子最多 3 件装备


class VirtualReject(Exception):
    """虚拟世界拒绝某个动作 (规则不允许)。dispatch 会翻成 executor 能看懂的执行失败。"""

    def __init__(self, detail: str, reject: str | None = None):
        super().__init__(detail)
        self.detail = detail
        self.reject = reject if reject is not None else detail


# --------------------------------------------------------------- 名字与配方解析
_UNIT_DB = None
_RECIPE_DOC = None
_EQUIP_ALIAS = None      # 装备名/昵称/别名 -> 正式名
_UNIT_ALIAS = None       # 棋子名/别名 -> 正式名


def _unit_db():
    global _UNIT_DB
    if _UNIT_DB is None:
        from units import db as units_db
        _UNIT_DB = units_db
    return _UNIT_DB


def _recipe_doc() -> dict:
    """复用 mem_verify 的配方加载器（唯一数据源，不另读一份 json）。"""
    global _RECIPE_DOC
    if _RECIPE_DOC is None:
        from sim.compat import load_recipe_doc as _load_recipe_doc
        _RECIPE_DOC = _load_recipe_doc() or {}
    return _RECIPE_DOC


def _equip_alias() -> dict[str, str]:
    """装备名/昵称/别名 -> 正式名。

    为什么需要：`units.db.find_item("羊刀")` 是 None（羊刀是**昵称**），而用户口语、
    模型输出里经常出现"羊刀""大剑"这类简称。昵称关系在 `item_recipes.json` 的
    `result.nickname` 与 `items.json` 的 `otherNames` 里是**数据事实**，不是猜测，
    所以这里建一张别名表把它们归一到正式名；查不到仍返回 None（绝不模糊猜）。
    """
    global _EQUIP_ALIAS
    if _EQUIP_ALIAS is not None:
        return _EQUIP_ALIAS
    alias: dict[str, str] = {}
    try:
        db = _unit_db().load_db()
        for it in db.get("items") or []:
            nm = it.get("name")
            if not nm:
                continue
            alias[str(nm).strip()] = nm
            for a in it.get("otherNames") or []:
                alias.setdefault(str(a).strip(), nm)
            nk = it.get("nickname")
            if nk:
                alias.setdefault(str(nk).strip(), nm)
    except Exception:  # noqa: BLE001
        pass
    for r in _recipe_doc().get("recipes") or []:
        res = r.get("result") or {}
        nm = res.get("name")
        if not nm:
            continue
        alias[str(nm).strip()] = nm
        nk = res.get("nickname")
        if nk:
            alias.setdefault(str(nk).strip(), nm)
        for a in res.get("otherNames") or []:
            alias.setdefault(str(a).strip(), nm)
    _EQUIP_ALIAS = alias
    return alias


def _unit_alias() -> dict[str, str]:
    global _UNIT_ALIAS
    if _UNIT_ALIAS is None:
        alias: dict[str, str] = {}
        try:
            for u in _unit_db().load_db().get("units") or []:
                nm = u.get("name")
                if not nm:
                    continue
                alias[str(nm).strip()] = nm
                for a in u.get("otherNames") or []:
                    alias.setdefault(str(a).strip(), nm)
        except Exception:  # noqa: BLE001
            pass
        _UNIT_ALIAS = alias
    return _UNIT_ALIAS


def resolve_unit_name(name: Any) -> str | None:
    """棋子名/别名 -> 库里正式名；查不到返回 None（不猜）。"""
    if not name:
        return None
    text = str(name).strip()
    if not text:
        return None
    nm = _unit_alias().get(text)
    if nm:
        return nm
    u = _unit_db().find_unit(text)
    return u.get("name") if u else None


def resolve_equip_name(name: Any) -> str | None:
    """装备名/昵称/别名 -> 库里正式名；查不到返回 None（不猜）。"""
    if not name:
        return None
    text = str(name).strip()
    if not text:
        return None
    nm = _equip_alias().get(text)
    if nm:
        return nm
    it = _unit_db().find_item(text)
    return it.get("name") if it else None


def _unit_price(name: str) -> int | None:
    u = _unit_db().find_unit(name)
    price = (u or {}).get("price")
    return int(price) if isinstance(price, (int, float)) else None


def _equip_table_id(name: str) -> int | None:
    from sim.compat import equip_table_of
    return equip_table_of(name)


def _item_type2(name: str) -> str | None:
    it = _unit_db().find_item(name)
    return (it or {}).get("type2")


def find_recipe_result(a: str, b: str) -> dict | None:
    """两件散件 -> 成品 result dict（含 name/nickname/equipId）；无配方返回 None。"""
    try:
        from sim import recipes as rm
        doc = _recipe_doc()
        if not doc:
            return None
        return rm.find_recipe(doc, a, b)
    except Exception:  # noqa: BLE001
        return None


# --------------------------------------------------------------- 格位工具
def _parse_cell(spec: Any) -> tuple[str, int, int | None]:
    """'board,行,列' / 'bench,格' -> ('board', 行, 列) / ('bench', 格, None)。"""
    from sim.compat import canonical_cell
    cell = canonical_cell(spec)
    if not cell:
        raise VirtualReject(f"格位描述非法: {spec!r} (应为 board,行,列 或 bench,格)",
                            f"格位描述非法: {spec!r}")
    parts = cell.split(",")
    if parts[0] == "board":
        return "board", int(parts[1]), int(parts[2])
    return "bench", int(parts[1]), None


def _cell_text(kind: str, row: int, col: int | None = None) -> str:
    return f"board,{row},{col}" if kind == "board" else f"bench,{row}"


def _detect_place_shape(src_spec: Any, dst_spec: Any) -> bool:
    """place 与 swap 共用 do_swap，只能靠形状区分。

    契约 §五：src 是 `bench,N` 且 dst 是 `board,r,c` ⇒ place（备席棋子上场），
    其余 ⇒ swap。这是**唯一**区分依据，必须锁死（tests/virtual/test_virtual_dispatch.py）。
    """
    try:
        ks, _rs, cs = _parse_cell(src_spec)
        kd, _rd, cd = _parse_cell(dst_spec)
    except VirtualReject:
        return False
    return ks == "bench" and cs is None and kd == "board" and cd is not None


# --------------------------------------------------------------- 像素坐标 (懒加载)
_PIXEL_CACHE: dict = {}


def _lazy_pixel(name: str, arg):
    key = f"_px_{name}"
    if key not in _PIXEL_CACHE:
        try:
            import scripts.get_current_state_by_mem as g
            _PIXEL_CACHE[key] = getattr(g, name, None)
        except Exception:  # noqa: BLE001
            _PIXEL_CACHE[key] = None
    fn = _PIXEL_CACHE[key]
    if fn is None:
        return None
    try:
        return fn(*arg)
    except Exception:  # noqa: BLE001
        return None


# --------------------------------------------------------------- VirtualGame
class VirtualGame:
    """虚拟对局：持有一份可变 state，按金铲铲规则接受/拒绝动作。"""

    def __init__(self, state: dict, *, shop: list | None = None, name: str = "",
                 strict: bool = True, info_extra: dict | None = None):
        self.name = name or "virtual"
        self.strict = strict
        self.state: dict = copy.deepcopy(state or {})
        self._seq = 0
        self._audit: list[dict] = []
        self._rng_roll = 0
        self._info_extra_input = copy.deepcopy(info_extra) if info_extra else {}

        # 关键：把 board/bench 与 *_current 别名到同一列表（见模块 docstring）
        units = self.state.setdefault("units", {})
        if units.get("board") is None:
            units["board"] = units.get("board_current") or []
        if units.get("bench") is None:
            units["bench"] = units.get("bench_current") or []
        units["board_current"] = units["board"]
        units["bench_current"] = units["bench"]

        self._pid = self.state.get("my_player_id") or \
            self.state.get("current_board_player") or 1

        # 从 state 初始化权威模型（board/bench 直接就地引用 state 里的 dict，改它即改 state）
        self._load_units_from_state()
        self._bag: list[dict] = self._load_bag_from_state(info_extra)
        self._shop: list[dict | None] = self._load_shop(shop, info_extra)
        self._sync_state()

    # ------------------------------------------------------------ 初始化
    def _load_units_from_state(self) -> None:
        units = self.state.get("units") or {}
        for group in ("board", "bench"):
            for u in units.get(group) or []:
                self._normalize_unit(u, group)

    def _normalize_unit(self, u: dict, group: str) -> None:
        """补齐 equipment 的 tableId/name，补齐格位字段（make_state 已给全，这里兜底）。"""
        for e in u.get("equipment") or []:
            tid = e.get("tableId")
            nm = (e.get("name") or "").strip() or None
            if (tid in (None, 0)) and nm:
                real = _equip_table_id(nm)
                if real is not None:
                    e["tableId"] = int(real)
            if not nm and e.get("tableId") not in (None, 0):
                e["name"] = _equip_name(int(e["tableId"]))
        if group == "board":
            hr = u.get("half_row")
            col = u.get("column")
            if hr is not None and col is not None:
                u.setdefault("half", "self")
                u.setdefault("row", BOARD_ROWS - int(hr))
                u.setdefault("col", int(col) - 1)
                u.setdefault("cell", f"r{int(hr)}c{int(col)}")
                if not u.get("center"):
                    u["center"] = _lazy_pixel("pixel_of", (u["row"], u["col"]))
        else:
            slot = u.get("slot")
            if slot is not None and not u.get("center"):
                u["center"] = _lazy_pixel("pixel_bench", (int(slot),))

    def _load_bag_from_state(self, info_extra: dict | None) -> list[dict]:
        """装备栏：优先内存口径 `player_list[cur]["equip"]`，空了才用 info_extra 播种。

        展开成"一件一条"（count>1 也拆开），这样 combine 取同件两件时天然可分。
        """
        me = self._me()
        bag: list[dict] = []
        for item in (me or {}).get("equip") or []:
            tid = item.get("iTableID", item.get("tableId"))
            try:
                tid = int(tid)
            except (TypeError, ValueError):
                continue
            nm = item.get("name") or _equip_name(tid) or equip_name_of_safe(tid)
            if not nm:
                continue
            cnt = item.get("iEquipCount", item.get("count")) or 1
            for _ in range(max(1, int(cnt))):
                bag.append({"name": str(nm).strip(), "tableId": tid,
                            "type2": _item_type2(nm), "count": 1})
        if bag:
            return bag
        for e in (info_extra or {}).get("equip") or []:
            nm = resolve_equip_name(e.get("name"))
            if not nm:
                continue
            tid = _equip_table_id(nm)
            for _ in range(max(1, int(e.get("count") or 1))):
                bag.append({"name": nm, "tableId": tid,
                            "type2": e.get("type2") or _item_type2(nm), "count": 1})
        return bag

    def _load_shop(self, shop: list | None, info_extra: dict | None) -> list[dict | None]:
        raw = shop if shop is not None else (info_extra or {}).get("shop")
        out: list[dict | None] = [None] * SHOP_SLOTS
        for i, entry in enumerate((raw or [])[:SHOP_SLOTS]):
            if entry is None:
                continue
            if isinstance(entry, str):
                nm = resolve_unit_name(entry)
                if not nm:
                    if self.strict:
                        raise KeyError(f"商店棋子 {entry!r} 不在 units.db (不许用查不到的名字造局面)")
                    continue
                out[i] = {"name": nm, "price": _unit_price(nm), "type": "unit"}
            elif isinstance(entry, dict):
                nm = resolve_unit_name(entry.get("name"))
                if not nm:
                    if self.strict:
                        raise KeyError(f"商店棋子 {entry.get('name')!r} 不在 units.db")
                    continue
                out[i] = {"name": nm, "price": entry.get("price") or _unit_price(nm),
                          "type": "unit"}
        return out

    def _make_board_unit(self, name: str, star: int, own_row: int, col: int,
                         *, equips=()) -> dict:
        mem_row = BOARD_ROWS - own_row      # own_row 1..4 -> mem row 3..0
        eq = []
        for (t, nm) in equips:
            if not nm:
                continue
            tid = int(t) if t not in (None, 0) else (_equip_table_id(nm) or 0)
            eq.append({"tableId": tid, "count": 1, "name": nm})
        return {
            "playerId": self._pid, "name": name, "star": star,
            "tabId": star * 10000 if star else 0, "heroId": 0, "level": 1,
            "hp": 900, "hpMax": 900, "isFighting": False, "addr": 0, "equipment": eq,
            "row": mem_row, "col": col - 1, "half": "self",
            "half_row": own_row, "column": col,
            "cell": f"r{own_row}c{col}",
            "center": _lazy_pixel("pixel_of", (mem_row, col - 1)),
        }

    def _make_bench_unit(self, name: str, star: int, slot: int, *, equips=()) -> dict:
        eq = []
        for (t, nm) in equips:
            if not nm:
                continue
            tid = int(t) if t not in (None, 0) else (_equip_table_id(nm) or 0)
            eq.append({"tableId": tid, "count": 1, "name": nm})
        return {
            "playerId": self._pid, "name": name, "star": star,
            "tabId": star * 10000 if star else 0, "heroId": 0, "level": 1,
            "hp": 900, "hpMax": 900, "isFighting": False, "addr": 0, "equipment": eq,
            "col": slot - 1, "slot": slot,
            "center": _lazy_pixel("pixel_bench", (slot,)),
        }

    # ------------------------------------------------------------ 视图
    def _me(self) -> dict | None:
        cur = self.state.get("current_board_player")
        for p in self.state.get("player_list") or []:
            if p.get("playerId") == cur:
                return p
        return None

    @property
    def _board(self) -> dict[tuple[int, int], dict]:
        out: dict[tuple[int, int], dict] = {}
        for u in self.state.get("units", {}).get("board") or []:
            if not u.get("name"):
                continue
            try:
                out[(int(u.get("half_row")), int(u.get("column")))] = u
            except (TypeError, ValueError):
                continue
        return out

    @property
    def _bench(self) -> dict[int, dict]:
        out: dict[int, dict] = {}
        for u in self.state.get("units", {}).get("bench") or []:
            if not u.get("name"):
                continue
            try:
                out[int(u.get("slot"))] = u
            except (TypeError, ValueError):
                continue
        return out

    def _board_list(self) -> list[dict]:
        # 注意不能写成 `... .get("board") or []`: 空列表是 falsy, 会返回一个新 list,
        # 调用方 append 的棋子直接丢掉（bench 清空后买牌就是这个形状）。
        units = self.state.setdefault("units", {})
        lst = units.get("board")
        if lst is None:
            lst = []
            units["board"] = lst
        return lst

    def _bench_list(self) -> list[dict]:
        units = self.state.setdefault("units", {})
        lst = units.get("bench")
        if lst is None:
            lst = []
            units["bench"] = lst
        return lst

    @property
    def gold(self) -> int:
        return int(self.state.get("gold") or 0)

    @gold.setter
    def gold(self, value: int) -> None:
        self.state["gold"] = int(value)

    @property
    def level(self) -> int:
        return int(self.state.get("level") or 1)

    @level.setter
    def level(self, value: int) -> None:
        self.state["level"] = int(value)

    @property
    def exp(self) -> int:
        me = self._me() or {}
        return int(me.get("exp") or self.state.get("exp") or 0)

    @exp.setter
    def exp(self, value: int) -> None:
        self.state["exp"] = int(value)
        me = self._me()
        if me is not None:
            me["exp"] = int(value)

    @property
    def deployed(self) -> int:
        return len([u for u in self._board_list() if u.get("name")])

    @property
    def bench_used(self) -> int:
        return len([u for u in self._bench_list() if u.get("name")])

    @property
    def audit(self) -> list[dict]:
        return list(self._audit)

    @property
    def shop(self) -> list[dict | None]:
        return list(self._shop)

    @property
    def info_extra(self) -> dict:
        """prompt 展示口径（现算）：装备栏 slot 顺序 + 商店。

        商店要**保留空槽位**（`None`）—— 槽号就是 `apply("buy", slot=N)` 的 N，
        过滤掉空槽会让 slot 整体前移，策略按槽号买就会买到别的牌。
        """
        equip = [{"slot": i + 1, "name": e["name"], "type2": e.get("type2"),
                  "formula_name": None} for i, e in enumerate(self._bag)]
        return {"equip": equip,
                "shop": [dict(c) if c else None for c in self._shop]}

    def snapshot(self):
        """当前 state 的深拷贝（模拟器不需要父项目那套 Snap 包装）。"""
        return copy.deepcopy(self.state)

    # ------------------------------------------------------------ state 同步
    def _sync_state(self) -> None:
        """把装备栏写回内存口径 `player_list[cur]["equip"]`，并刷新金币/等级/经验。"""
        me = self._me()
        if me is None:
            me = {"playerId": self._pid, "name": "我", "isSelf": True, "equip": []}
            self.state.setdefault("player_list", []).insert(0, me)
            self.state["current_board_player"] = me["playerId"]
        rows = []
        for e in self._bag:
            if not e.get("name"):
                continue
            rows.append({"iTableID": int(e["tableId"] or 0),
                         "iEquipCount": int(e.get("count") or 1),
                         "iLevel": 1, "name": e["name"]})
        me["equip"] = rows
        me["gold"] = self.state.get("gold")
        me["level"] = self.state.get("level")
        me["exp"] = self.state.get("exp", me.get("exp", 0))
        # 保证别名关系（防止外部替换了列表对象）
        units = self.state.setdefault("units", {})
        units["board_current"] = units.get("board") or []
        units["bench_current"] = units.get("bench") or []

    # ------------------------------------------------------------ apply
    def apply(self, op: str, **kw) -> dict:
        """执行一个动作，返回 `{"ok","detail","reject"}`（可带 stage_times 等附加键）。"""
        self._seq += 1
        handler = getattr(self, f"_op_{op}", None)
        if handler is None:
            res = {"ok": False, "detail": f"虚拟世界不支持的操作: {op}",
                   "reject": f"虚拟世界不支持的操作: {op}"}
        else:
            try:
                res = handler(**kw)
            except VirtualReject as exc:
                res = {"ok": False, "detail": exc.detail, "reject": exc.reject}
            except TypeError as exc:
                res = {"ok": False, "detail": f"动作参数错误: {exc}",
                       "reject": f"动作参数错误: {exc}"}
        res.setdefault("reject", None)
        self._audit.append({
            "seq": self._seq, "op": op, "args": dict(kw), "ok": bool(res.get("ok")),
            "reject": res.get("reject"), "detail": res.get("detail", ""),
            "gold": self.gold, "deployed": self.deployed,
        })
        return res

    # ------------------------------------------------------------ 规则实现
    def _first_free_slot(self) -> int | None:
        for slot in range(1, BENCH_TOTAL_SLOTS + 1):
            if slot not in self._bench:
                return slot
        return None

    # ------------------------------------------------------------ 三合一升星
    def _in_combat(self) -> bool:
        """当前是不是战斗阶段（`state["phase"]` 里带"战斗"或 combat）。"""
        ph = str(self.state.get("phase") or "")
        return "战斗" in ph or "combat" in ph.lower()

    def _all_units(self, *, include_board: bool = True) -> list[tuple[str, object, dict]]:
        """场上 + 备席的所有棋子：`[(kind, key, unit)]`，kind 是 "bench"/"board"。

        `include_board=False` 时只返回备席 —— 战斗阶段场上棋子锁定，不参与三合一。
        """
        out: list[tuple[str, object, dict]] = []
        for slot, u in list(self._bench.items()):
            if u and u.get("name"):
                out.append(("bench", slot, u))
        if include_board:
            for key, u in list(self._board.items()):
                if u and u.get("name"):
                    out.append(("board", key, u))
        return out

    def _drop_unit(self, unit: dict) -> None:
        """按对象身份删掉一个棋子（升星时吃掉另外两个）。

        **必须改 list**：`self._bench` / `self._board` 是每次访问现建的 property dict，
        `pop()` 改的是临时对象，棋盘/备席一个都不会少（2026-11-27 踩过）。
        """
        for lst in (self._bench_list(), self._board_list()):
            lst[:] = [u for u in lst if u is not unit]

    def _try_star_up(self, name: str | None = None) -> list[str]:
        """三合一升星，返回提示文案列表。

        真实游戏规则：同名同星持有数达到 3 立刻合成；**场上 + 备席一起算**，
        场上那只优先升星。合成后若上一星级又凑够 3 个继续向上合，3 星封顶。
        """
        notes: list[str] = []
        # 注意: 这里不能叫 on_board —— 下面统计"场上命中"的列表会用同名变量把它覆盖成 list，
        # 空 list 是 falsy，第二轮就会变成"只扫备席"（2026-11-27 踩过：一星合出两星后
        # 不再继续合三星，就是因为场上那只被自己判成了"不含场上"）。
        with_board = not self._in_combat()    # 战斗阶段场上棋子锁定
        for _ in range(12):            # 最多 3 层，12 轮足够
            merged = False
            for star in (1, 2):
                groups: dict[str, list[tuple[str, object, dict]]] = {}
                for kind, key, u in self._all_units(include_board=with_board):
                    if int(u.get("star") or 1) != star:
                        continue
                    nm = str(u.get("name") or "")
                    if not nm:
                        continue
                    if name and nm != name:
                        continue
                    groups.setdefault(nm, []).append((kind, key, u))
                hit = None
                for nm, lst in groups.items():
                    if len(lst) >= 3:
                        hit = (nm, lst)
                        break
                if not hit:
                    continue
                nm, lst = hit
                board_hits = sorted([t for t in lst if t[0] == "board"], key=lambda t: t[1])
                bench_hits = sorted([t for t in lst if t[0] == "bench"], key=lambda t: t[1])
                ordered = board_hits + bench_hits
                keep = ordered[0]
                for _kind, _key, u in ordered[1:3]:
                    self._drop_unit(u)
                ku = keep[2]
                ku["star"] = star + 1
                ku["tabId"] = (star + 1) * 10000
                notes.append(f"{nm} {star}星x3 -> {star + 1}星")
                merged = True
                break
            if not merged:
                break
        return notes

    def _op_buy(self, *, slot: int | None = None, all: bool = False, **kw) -> dict:
        slots = list(range(1, SHOP_SLOTS + 1)) if all else [int(slot)]
        bought: list[str] = []
        first_reject: str | None = None
        for i in slots:
            if i < 1 or i > SHOP_SLOTS:
                continue
            card = self._shop[i - 1]
            if not card or not card.get("name"):
                first_reject = first_reject or f"商店第{i}槽为空"
                if all:
                    continue
                raise VirtualReject(first_reject, first_reject)
            price = int(card.get("price") or _unit_price(card["name"]) or 0)
            if self.gold < price:
                first_reject = first_reject or f"金币不足 (gold={self.gold} < cost={price})"
                if all:
                    continue
                raise VirtualReject(first_reject, first_reject)
            free = self._first_free_slot()
            if free is None:
                first_reject = first_reject or \
                    f"备战席已满 ({self.bench_used}/{BENCH_TOTAL_SLOTS})"
                if all:
                    continue
                raise VirtualReject(first_reject, first_reject)
            self.gold -= price
            self._bench_list().append(self._make_bench_unit(card["name"], 1, free))
            self._shop[i - 1] = None
            bought.append(f"槽{i}:{card['name']}({price}金)")
        if not bought:
            detail = first_reject or "没有可买的目标"
            raise VirtualReject(detail, detail)
        star_notes = self._try_star_up()
        self._sync_state()
        rest = f" (首个失败: {first_reject})" if first_reject else ""
        extra = ("; " + "; ".join(star_notes)) if star_notes else ""
        return {"ok": True, "detail": f"买入 {', '.join(bought)}{extra}{rest}",
                "reject": None, "star_up": star_notes}

    def _op_sell(self, *, bench: int | None = None, row: int | None = None,
                 col: int | None = None, **kw) -> dict:
        if bench is not None:
            kind, r, c = "bench", int(bench), None
        elif row is not None and col is not None:
            kind, r, c = "board", int(row), int(col)
        else:
            raise VirtualReject("sell 需要 bench 或 row+col", "sell 参数缺失")
        cell = _cell_text(kind, r, c)
        unit = self._bench.get(r) if kind == "bench" else self._board.get((r, c))
        if not unit:
            raise VirtualReject(f"格位 {cell} 为空", f"格位 {cell} 为空")
        price = _unit_price(unit.get("name")) or 0
        star = int(unit.get("star") or 1)
        refund = price * (3 ** (star - 1))
        self.gold += refund
        lst = self._bench_list() if kind == "bench" else self._board_list()
        lst[:] = [u for u in lst if u is not unit]   # 按对象身份删, 防两颗同名棋子 dict 相等删错
        self._sync_state()
        return {"ok": True,
                "detail": f"卖出 {cell} 的 {unit.get('name')}({star}星) 回 {refund} 金",
                "reject": None}

    def _op_place(self, *, slot: int, row: int, col: int, **kw) -> dict:
        """备席第 slot 格棋子上场到 (row,col)。契约 §四.1 核心规则。"""
        slot, row, col = int(slot), int(row), int(col)
        src = self._bench.get(slot)
        if not src:
            raise VirtualReject(f"格位 bench,{slot} 为空", f"格位 bench,{slot} 为空")
        if not (1 <= row <= BOARD_ROWS and 1 <= col <= BOARD_COLS):
            raise VirtualReject(f"目标格 board,{row},{col} 越界 (行 1..4, 列 1..7)",
                                f"目标格 board,{row},{col} 越界")
        dst = self._board.get((row, col))
        if dst:
            # 目标格有子 -> 语义即互换, 接受
            self._swap_between(("bench", slot, None), ("board", row, col))
            self._sync_state()
            return {"ok": True,
                    "detail": f"place 到已有棋子的 board,{row},{col}: 与 {dst.get('name')} 互换",
                    "reject": None}
        if self.deployed >= self.level:
            # 满员 + 目标格为空 -> 必须拒, 且点明用 swap（用户第 2 个测试点）
            msg = (f"人口已满 (deployed={self.deployed}/level={self.level}) 且目标格为空: "
                   f"必须用 swap 换人")
            raise VirtualReject(msg, msg)
        src["half_row"], src["column"] = row, col
        src["row"], src["col"] = BOARD_ROWS - row, col - 1
        src["half"] = "self"
        src["cell"] = f"r{row}c{col}"
        src["center"] = _lazy_pixel("pixel_of", (src["row"], src["col"]))
        src.pop("slot", None)
        self._bench_list()[:] = [u for u in self._bench_list() if u is not src]
        self._board_list().append(src)
        self._sync_state()
        return {"ok": True,
                "detail": f"上场 bench,{slot} 的 {src.get('name')} -> board,{row},{col}",
                "reject": None}

    def _op_swap(self, *, src: Any, dst: Any, **kw) -> dict:
        ks, rs, cs = _parse_cell(src)
        kd, rd, cd = _parse_cell(dst)
        src_unit = self._bench.get(rs) if ks == "bench" else self._board.get((rs, cs))
        dst_unit = self._bench.get(rd) if kd == "bench" else self._board.get((rd, cd))
        if not src_unit and not dst_unit:
            raise VirtualReject("两端都为空", "两端都为空")
        src_cell = _cell_text(ks, rs, cs)
        dst_cell = _cell_text(kd, rd, cd)
        # 与 place 同规则: 满员时把备席棋子放到**空的**棋盘格 = 上不去
        if (src_unit and not dst_unit and ks == "bench" and kd == "board"
                and self.deployed >= self.level):
            msg = (f"人口已满 (deployed={self.deployed}/level={self.level}): "
                   f"不能把备战席棋子放到空的 {dst_cell}, 需与场上棋子交换")
            raise VirtualReject(msg, msg)
        self._swap_between((ks, rs, cs), (kd, rd, cd))
        self._sync_state()
        desc = (f"{src_cell}({src_unit.get('name') if src_unit else '空'}) <-> "
                f"{dst_cell}({dst_unit.get('name') if dst_unit else '空'})")
        return {"ok": True, "detail": f"swap {desc}", "reject": None}

    def _swap_between(self, a: tuple, b: tuple) -> None:
        """把 a、b 两格的棋子互换（任一格可以为空 = 移动）。"""
        def get(cell):
            kind, r, c = cell
            return self._bench.get(r) if kind == "bench" else self._board.get((r, c))

        def take(cell):
            kind, r, c = cell
            lst = self._bench_list() if kind == "bench" else self._board_list()
            unit = get(cell)
            lst[:] = [u for u in lst if u is not unit]

        def put(cell, unit):
            kind, r, c = cell
            if kind == "bench":
                unit["slot"] = r
                unit["col"] = r - 1
                unit["center"] = _lazy_pixel("pixel_bench", (r,))
                for k in ("half_row", "column", "row", "half", "cell"):
                    unit.pop(k, None)
                self._bench_list().append(unit)
            else:
                hr, column = r, c
                unit["half_row"] = hr
                unit["column"] = column
                unit["row"] = BOARD_ROWS - hr
                unit["col"] = column - 1
                unit["half"] = "self"
                unit["cell"] = f"r{hr}c{column}"
                unit["center"] = _lazy_pixel("pixel_of", (unit["row"], unit["col"]))
                unit.pop("slot", None)
                self._board_list().append(unit)

        ua, ub = get(a), get(b)
        if ua is None and ub is None:
            return
        if ua is not None:
            take(a)
        if ub is not None:
            take(b)
        if ua is not None:
            put(b, ua)
        if ub is not None:
            put(a, ub)

    # ---- 装备栏 ----
    def _bag_find(self, *, name: Any = None, slot: int | None = None,
                  exclude: set[int] | None = None) -> tuple[int, dict] | None:
        exclude = exclude or set()
        if slot is not None:
            idx = int(slot) - 1
            if 0 <= idx < len(self._bag) and idx not in exclude:
                return idx, self._bag[idx]
            return None
        if isinstance(name, int):
            for idx, e in enumerate(self._bag):
                if idx in exclude:
                    continue
                if int(e.get("tableId") or 0) == name:
                    return idx, e
            return None
        want = resolve_equip_name(name)
        if not want:
            return None
        for idx, e in enumerate(self._bag):
            if idx in exclude:
                continue
            if e["name"] == want:
                return idx, e
        return None

    def _op_combine(self, *, a: Any = None, b: Any = None, target: Any = None,
                    a_slot: int | None = None, b_slot: int | None = None, **kw) -> dict:
        fa = self._bag_find(name=a, slot=a_slot)
        if fa is None:
            label = a if a is not None else a_slot
            raise VirtualReject(f"装备栏没有 {label}", f"装备栏没有 {label}")
        ia, ea = fa
        fb = self._bag_find(name=b, slot=b_slot, exclude={ia})
        if fb is None:
            label = b if b is not None else b_slot
            raise VirtualReject(f"装备栏没有 {label}", f"装备栏没有 {label}")
        ib, eb = fb
        rec = find_recipe_result(ea["name"], eb["name"])
        if not rec:
            raise VirtualReject(f"这两件不能合成 ({ea['name']} + {eb['name']})",
                                f"这两件不能合成 ({ea['name']} + {eb['name']})")
        result_name = rec.get("name")
        if target:
            want = resolve_equip_name(target) or str(target).strip()
            if want != result_name:
                msg = (f"配方不符, 已拒绝合成: {ea['name']}+{eb['name']} "
                       f"实际合成【{result_name}】, 不是【{want}】")
                raise VirtualReject(msg, msg)
        # 消耗两件散件, 成品排到最前（真实游戏: 成装排在散件前面）
        for idx in sorted([ia, ib], reverse=True):
            del self._bag[idx]
        self._bag.insert(0, {"name": result_name,
                             "tableId": _equip_table_id(result_name),
                             "type2": rec.get("type2") or _item_type2(result_name),
                             "count": 1})
        self._sync_state()
        return {"ok": True,
                "detail": f"合成 {ea['name']} + {eb['name']} => {result_name}",
                "reject": None,
                "stage_times": _zero_stage_times(), "cost_ms": 0.0}

    def _unit_at(self, *, bench: int | None, row: int | None, col: int | None):
        if bench is not None:
            return ("bench", int(bench), None), self._bench.get(int(bench))
        if row is not None and col is not None:
            return ("board", int(row), int(col)), self._board.get((int(row), int(col)))
        raise VirtualReject("equip_to 需要 bench 或 row+col", "equip_to 参数缺失")

    def _op_equip_to(self, *, item: Any = None, slot: int | None = None,
                     row: int | None = None, col: int | None = None,
                     bench: int | None = None, name: Any = None, **kw) -> dict:
        (kind, r, c), unit = self._unit_at(bench=bench, row=row, col=col)
        cell = _cell_text(kind, r, c)
        if not unit:
            raise VirtualReject(f"目标格无棋子 ({cell})", "目标格无棋子")
        fb = self._bag_find(name=item if item is not None else name, slot=slot)
        if fb is None:
            label = item if item is not None else (slot if slot is not None else name)
            raise VirtualReject(f"没有这件装备 {label}", f"没有这件装备 {label}")
        ib, entry = fb
        cur = list(unit.get("equipment") or [])
        if len(cur) >= MAX_UNIT_EQUIPS:
            raise VirtualReject(f"目标格装备已满 {MAX_UNIT_EQUIPS} 件 ({cell})",
                                f"目标格装备已满 {MAX_UNIT_EQUIPS} 件")
        note = ""
        # name（目标棋子名）只做提示: 真实 executor 也是按格号执行并留痕, 不因昵称差异丢动作
        if name:
            want = resolve_unit_name(name) or str(name).strip()
            if unit.get("name") and want != unit.get("name"):
                note = f" (name 参数={name} 与格上 {unit.get('name')} 不符, 按格号执行)"
        # 散件 + 身上散件 -> 自动合成（真实游戏行为）
        fused = None
        if entry.get("type2") == "part":
            for existing in list(cur):
                if _item_type2(existing.get("name")) != "part":
                    continue
                rec = find_recipe_result(existing.get("name"), entry["name"])
                if rec:
                    fused = (existing, rec)
                    break
        del self._bag[ib]
        if fused:
            old, rec = fused
            cur.remove(old)
            result_name = rec.get("name")
            cur.append({"tableId": _equip_table_id(result_name), "count": 1,
                        "name": result_name})
            detail = (f"给装 {entry['name']} 到 {cell} 的 {unit.get('name')}: "
                      f"与身上 {old.get('name')} 自动合成 {result_name}{note}")
        else:
            cur.append({"tableId": entry["tableId"], "count": 1, "name": entry["name"]})
            detail = f"给装 {entry['name']} -> {cell} 的 {unit.get('name')}{note}"
        unit["equipment"] = cur
        self._sync_state()
        return {"ok": True, "detail": detail, "reject": None,
                "stage_times": _zero_stage_times(),
                "evidence": {"tid": entry["tableId"], "cell": cell, "item": entry["name"]}}

    def add_equip(self, name: Any) -> bool:
        """往装备栏塞一件（模拟器专用：每回合掉落，真实游戏由回合奖励给）。

        不是 `apply()` 的动作 —— 它不是玩家能主动做的事，别混进动作池。
        """
        nm = resolve_equip_name(name) or str(name or "").strip()
        if not nm:
            return False
        tid = _equip_table_id(nm)
        if not tid:
            return False
        self._bag.append({"tableId": tid, "name": nm,
                          "type2": _item_type2(nm), "count": 1})
        self._sync_state()
        return True

    def _op_levelup(self, *, times: int = 1, **kw) -> dict:
        times = max(1, int(times))
        need = GOLD_PER_XP_BUY * times
        if self.gold < need:
            raise VirtualReject(f"金币不足 (gold={self.gold} < cost={need})",
                                f"金币不足 (gold={self.gold} < cost={need})")
        before = self.gold
        self.gold -= need
        exp = self.exp + XP_PER_BUY * times
        lv = self.level
        while lv < 9:
            need_exp = int(LEVEL_XP_TABLE.get(str(lv)) or LEVEL_XP_TABLE.get(lv) or 0)
            if need_exp <= 0 or exp < need_exp:
                break
            exp -= need_exp
            lv += 1
        self.level = lv
        self.exp = exp
        self._sync_state()
        return {"ok": True,
                "detail": f"买经验 {times} 次: 金币 {before}->{self.gold}, 等级 {lv}, 经验 {exp}",
                "reject": None, "hit": True, "gold_before": before,
                "gold_after": self.gold, "times": times}

    def _op_refresh(self, *, times: int = 1, **kw) -> dict:
        times = max(1, int(times))
        need = REFRESH_COST * times
        if self.gold < need:
            raise VirtualReject(f"金币不足 (gold={self.gold} < cost={need})",
                                f"金币不足 (gold={self.gold} < cost={need})")
        self.gold -= need
        for _ in range(times):
            self._roll_shop()
        self._sync_state()
        return {"ok": True, "detail": f"刷新商店 {times} 次, 花费 {need} 金",
                "reject": None, "times": times, "hit": True,
                "pixel_diff": 0.0, "waited": 0.0}

    def _roll_shop(self) -> None:
        """确定性刷新：按等级可出费用上限从 units.json 抽 5 张（不硬编码名字）。"""
        self._rng_roll += 1
        max_cost = {1: 1, 2: 1, 3: 2, 4: 3, 5: 3, 6: 4, 7: 4, 8: 5, 9: 5}.get(self.level, 5)
        try:
            pool = [u["name"] for u in (_unit_db().load_db().get("units") or [])
                    if (u.get("price") or 0) <= max_cost]
        except Exception:  # noqa: BLE001
            pool = []
        if not pool:
            self._shop = [None] * SHOP_SLOTS
            return
        seed = int(hashlib.md5(
            f"{self.name}|{self._rng_roll}|{self.level}".encode("utf-8")).hexdigest()[:12], 16)
        rng = random.Random(seed)
        self._shop = [{"name": nm, "price": _unit_price(nm), "type": "unit"}
                      for nm in (rng.choice(pool) for _ in range(SHOP_SLOTS))]

    def _op_search_buy(self, *, targets: Any = None, keep_gold: int = 0,
                       max_gold: int | None = None, max_refresh: int = 12,
                       max_seconds: float | None = None, no_clean: bool = False,
                       verify: bool = True, allow_combat: bool = True, **kw) -> dict:
        """大搜的虚拟模拟：刷新 + 有目标就买。返回结构对齐 executor 期望。"""
        avoid_gold = max(0, int(keep_gold or 0))
        want = _parse_targets(targets)
        bought_counts: dict[str, int] = {}
        bought = 0
        refreshes = 0

        def _satisfied() -> bool:
            return all(bought_counts.get(nm, 0) >= cnt for nm, cnt in want.items())

        def _sweep() -> int:
            gained = 0
            for i, card in enumerate(self._shop):
                if not card or not card.get("name"):
                    continue
                nm = card["name"]
                if nm not in want or bought_counts.get(nm, 0) >= want[nm]:
                    continue
                price = int(card.get("price") or _unit_price(nm) or 0)
                if self.gold < price:
                    continue
                free = self._first_free_slot()
                if free is None:
                    continue
                self.gold -= price
                self._bench_list().append(self._make_bench_unit(nm, 1, free))
                self._shop[i] = None
                bought_counts[nm] = bought_counts.get(nm, 0) + 1
                gained += 1
            return gained

        if not want:
            return _search_result(0, 0, bought_counts, "目标已满足", "无目标")
        limit = max(0, int(max_refresh if max_refresh is not None else 12))
        while True:
            bought += _sweep()
            if _satisfied() or refreshes >= limit:
                break
            if self.gold - REFRESH_COST < avoid_gold:
                break
            self.gold -= REFRESH_COST
            refreshes += 1
            self._roll_shop()
        self._sync_state()
        status = "目标已满足" if _satisfied() else "有进展未完成"
        stopped = "达成目标" if _satisfied() else "刷新次数用尽"
        return _search_result(bought, refreshes, bought_counts, status, stopped)

    def _op_click_ball(self, *, x: float | None = None, y: float | None = None, **kw) -> dict:
        """拾取奖励球：恒接受，不改状态。"""
        return {"ok": True, "detail": f"拾球 ({x},{y})", "reject": None}


def _zero_stage_times() -> dict:
    """cmd_combine / cmd_equip_to 的六段耗时占位（executor 图色口径会读这几个键）。"""
    return {"截图识别": 0.0, "内存前读": 0.0, "图色前校验": 0.0,
            "拖拽": 0.0, "内存后读": 0.0, "后校验复读": 0.0}


def _search_result(bought: int, refreshes: int, counts: dict, status: str,
                   stopped: str) -> dict:
    return {"ok": True, "detail": f"大搜: 买到 {counts}, 刷新 {refreshes} 次, 结果 {status}",
            "reject": None, "bought": [None] * int(bought), "refreshes": int(refreshes),
            "status": status, "bought_counts": dict(counts), "stopped": stopped,
            "skipped": False, "noop": False}


def _parse_targets(targets: Any) -> dict[str, int]:
    """把 executor 传来的 targets 归一成 {正式名: 目标张数}。

    支持 `"凯特琳:9,蔚:1"` 字符串、`[{"name":..,"need":..}]`、`["凯特琳", ...]`。
    名字查不到就保留原名（只当精确匹配用，不猜别名）。
    """
    out: dict[str, int] = {}
    parts: list = []
    if isinstance(targets, str):
        parts = [p for p in targets.replace("，", ",").split(",") if p.strip()]
        for part in parts:
            sep = ":" if ":" in part else ("：" if "：" in part else None)
            if sep:
                nm, cnt = part.split(sep, 1)
            else:
                nm, cnt = part, "1"
            real = resolve_unit_name(nm) or nm.strip()
            try:
                n = int(cnt)
            except (TypeError, ValueError):
                n = 1
            out[real] = out.get(real, 0) + max(1, n)
    elif isinstance(targets, (list, tuple)):
        for entry in targets:
            if isinstance(entry, dict):
                real = resolve_unit_name(entry.get("name")) or str(entry.get("name") or "").strip()
                n = int(entry.get("need") or entry.get("count") or 1)
            else:
                real = resolve_unit_name(entry) or str(entry).strip()
                n = 1
            if real:
                out[real] = out.get(real, 0) + max(1, n)
    return {k: v for k, v in out.items() if k}


# 兼容别名：外部可能直接 import 这两个名字
def equip_name_of_safe(table_id) -> str | None:
    return _equip_name(table_id)


def _equip_name(table_id) -> str | None:
    from sim.compat import equip_name_of
    return equip_name_of(table_id)
