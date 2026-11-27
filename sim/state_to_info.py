"""把虚拟裁判的 state 转成和真机 `extract_info.prompt.snapshot()` **同构**的 info。

## 为什么需要这一层
策略代码只写一份：真机上它吃「截图 → 识别」得到的 info，模拟器上吃「state → 转换」
得到的 info。两者键集合一致，策略才能不改一行地从模拟器搬到实机。

## 结构（与 prompt.snapshot 对齐）
    {
      "game": {stage, round_time, level, xp, exp, exp_need, gold,
               xp_buy_cost, refresh_cost, free_refresh, phase},
      "shop": [{"slot", "name", "price", "races", "jobs", "role", "range"}],
      "players": [{"id", "hp"}],
      "board": [{"cell", "name", "stars", "races", "jobs", "role", "range", "equips"}],
      "bench": [{"slot", "name", "stars", "races", "jobs", "role", "range", "equips"}],
      "equip_bar": [{"slot", "name", "count", "kind"}],
    }
"""

from __future__ import annotations

from typing import Any

from sim.compat import LEVEL_XP_TABLE, REFRESH_COST, GOLD_PER_XP_BUY, XP_PER_BUY

_CACHE: dict[str, Any] = {}


def _unit_meta(name: str) -> dict:
    """棋子静态信息：羁绊 / 职业 / 定位 / 攻距。查不到返回空 dict（不猜）。"""
    if "meta" not in _CACHE:
        meta: dict[str, dict] = {}
        try:
            import json
            from sim.compat import UNITS_JSON_PATH
            doc = json.loads(UNITS_JSON_PATH.read_text(encoding="utf-8"))
            rows = doc.get("units") if isinstance(doc, dict) else doc
            for u in rows or []:
                nm = str((u or {}).get("name") or "").strip()
                if not nm:
                    continue
                traits = []
                for t in (u.get("traits") or []):
                    if isinstance(t, str):
                        traits.append(t)
                    elif isinstance(t, dict) and t.get("name"):
                        traits.append(str(t["name"]))
                meta[nm] = {
                    "races": traits,
                    "jobs": [],
                    "role": str(u.get("role") or ""),
                    "range": u.get("attackRange") or u.get("range"),
                }
        except Exception:  # noqa: BLE001
            pass
        _CACHE["meta"] = meta
    return _CACHE["meta"].get(str(name).strip(), {})


def _equips_of(unit: dict) -> list[str]:
    out = []
    for e in (unit or {}).get("equipment") or []:
        nm = str((e or {}).get("name") or "").strip()
        if nm:
            out.append(nm)
    return out


def _own(state: dict) -> dict:
    pid = state.get("current_board_player") or state.get("my_player_id") or 1
    for p in state.get("player_list") or []:
        if (p or {}).get("isSelf") or (p or {}).get("playerId") == pid:
            return p
    return {}


def state_to_info(state: dict, extra: dict | None = None) -> dict:
    """virtual state -> 与真机同构的 info。"""
    state = state or {}
    extra = dict(extra or {})
    me = _own(state)

    # ---- game ----
    level = int(state.get("level") or me.get("level") or 1)
    exp = int(state.get("exp") or me.get("exp") or 0)
    exp_need = int(LEVEL_XP_TABLE.get(level) or 0)
    game = {
        "stage": state.get("stage"),
        "phase": state.get("phase"),
        "round_time": state.get("round_time"),
        "level": level,
        "xp": [exp, exp_need],
        "exp": exp,
        "exp_need": exp_need,
        "gold": int(state.get("gold") or me.get("gold") or 0),
        "xp_buy_cost": GOLD_PER_XP_BUY,
        "xp_per_buy": XP_PER_BUY,
        "refresh_cost": REFRESH_COST,
        "free_refresh": 0,
    }

    # ---- shop ----
    shop = []
    raw_shop = extra.get("shop") or state.get("shop") or []
    for i, card in enumerate(raw_shop[:5], 1):
        if not card:
            shop.append({"slot": i, "name": "?", "price": None,
                         "races": [], "jobs": [], "role": "", "range": None})
            continue
        nm = str(card.get("name") or "?")
        row = {"slot": i, "name": nm, "price": card.get("price")}
        row.update(_unit_meta(nm))
        shop.append(row)
    while len(shop) < 5:
        shop.append({"slot": len(shop) + 1, "name": "?", "price": None,
                     "races": [], "jobs": [], "role": "", "range": None})

    # ---- players ----
    # 带 isSelf 标记: 策略需要知道"哪一行是我"才能拿到自己的血量
    # (真机侧如果识别不出 isSelf, 策略会退回 game.hp, 见 policy_v1._my_hp)
    players = []
    pid = state.get("current_board_player") or state.get("my_player_id") or 1
    for p in state.get("player_list") or []:
        players.append({"id": p.get("playerId"),
                        "hp": p.get("hp"),
                        "isSelf": bool(p.get("isSelf") or p.get("playerId") == pid)})

    # ---- board / bench ----
    units = state.get("units") or {}
    board = []
    for u in (units.get("board") or units.get("board_current") or []):
        nm = str(u.get("name") or "").strip()
        row = {
            "cell": u.get("cell") or f"r{u.get('half_row')}c{u.get('column')}",
            "name": nm,
            "stars": int(u.get("star") or u.get("stars") or 1),
            "equips": _equips_of(u),
        }
        row.update(_unit_meta(nm))
        board.append(row)

    bench = []
    for u in (units.get("bench") or units.get("bench_current") or []):
        nm = str(u.get("name") or "").strip()
        row = {
            "slot": int(u.get("slot") or 0),
            "name": nm,
            "stars": int(u.get("star") or u.get("stars") or 1),
            "equips": _equips_of(u),
        }
        row.update(_unit_meta(nm))
        bench.append(row)

    # ---- equip_bar（装备栏；权威来源 player_list[cur]["equip"]，空了用 extra）----
    equip_bar = []
    raw_equip = (me or {}).get("equip") or extra.get("equip") or []
    idx = 0
    for e in raw_equip:
        nm = str((e or {}).get("name") or "").strip()
        cnt = int((e or {}).get("iEquipCount") or (e or {}).get("count") or 1)
        for _ in range(max(1, cnt)):
            idx += 1
            equip_bar.append({"slot": idx, "name": nm, "count": 1,
                              "kind": (e or {}).get("type2") or ""})

    return {
        "game": game,
        "shop": shop,
        "players": players,
        "board": board,
        "bench": bench,
        "equip_bar": equip_bar,
    }


def info_missing(info: dict) -> str | None:
    """必备键缺失时返回原因（"未识别不等于空"）；齐全返回 None。"""
    if not info:
        return "info 为空"
    g = info.get("game") or {}
    for key in ("stage", "phase", "gold", "level"):
        if g.get(key) is None:
            return f"game.{key} 缺失"
    if not info.get("board"):
        return "board 为空（可能不在对局或整组识别失败）"
    if "bench" not in info:
        return "bench 缺失"
    return None