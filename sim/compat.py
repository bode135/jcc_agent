"""父项目 `trae_agent.mem_provider` / `mem_verify` 在模拟器里的最小替代。

虚拟裁判（`sim/world.py`）原本直接 import 父项目那套内存读模型，只用到四样东西：

1. 经济常量：买经验单价 / 每次经验 / 刷新价 / 升级经验表 / 备席格数
2. 装备名 <-> 内存 `tableId` 映射（`config/equip_name_map.json`）
3. 装备合成配方表（`workspace/scrape_info/v18.3b/chess_info/item_recipes.json`）
4. 格位写法归一（`canonical_cell`）

这里逐条重新实现，不读游戏进程、不依赖 `trae_agent`。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
EQUIP_NAME_MAP_PATH = ROOT / "config" / "equip_name_map.json"
RECIPE_PATH = (ROOT / "workspace" / "scrape_info" / "v18.3b"
               / "chess_info" / "item_recipes.json")
UNITS_JSON_PATH = (ROOT / "workspace" / "scrape_info" / "v18.3b"
                   / "chess_info" / "units.json")

# ---- 经济常量（与父项目 mem_provider 同口径） ----
GOLD_PER_XP_BUY = 4
XP_PER_BUY = 4
REFRESH_COST = 2
BENCH_TOTAL_SLOTS = 9
LEVEL_XP_TABLE: dict[int, int] = {1: 2, 2: 2, 3: 6, 4: 10, 5: 20, 6: 36, 7: 56, 8: 80, 9: 0}

_CACHE: dict[str, Any] = {}


# --------------------------------------------------------------- 装备名表
def _equip_table() -> dict[str, dict]:
    if "equip_table" not in _CACHE:
        try:
            data = json.loads(EQUIP_NAME_MAP_PATH.read_text(encoding="utf-8"))
            table = data.get("table") or {}
        except Exception:  # noqa: BLE001
            table = {}
        _CACHE["equip_table"] = table
    return _CACHE["equip_table"]


def _equip_index() -> dict[str, int]:
    """装备名 -> tableId（同名取第一条，保持稳定）。"""
    if "equip_index" not in _CACHE:
        idx: dict[str, int] = {}
        for tid, row in _equip_table().items():
            nm = str((row or {}).get("name") or "").strip()
            if nm and nm not in idx:
                try:
                    idx[nm] = int(tid)
                except (TypeError, ValueError):
                    continue
        _CACHE["equip_index"] = idx
    return _CACHE["equip_index"]


def equip_name_of(table_id) -> str | None:
    row = _equip_table().get(str(table_id))
    if not row:
        return None
    nm = str(row.get("name") or "").strip()
    return nm or None


def equip_table_of(name: str) -> int | None:
    return _equip_index().get(str(name).strip())


def item_type2(name: str) -> str | None:
    """装备类型：`part`（散件）/ `complete`（成装）/ 其它。查不到返回 None。"""
    tid = equip_table_of(name)
    if tid is None:
        return None
    return (_equip_table().get(str(tid)) or {}).get("type2")


def part_equip_names() -> list[str]:
    """全部散件名（模拟器每回合掉落用；排序保证可复现）。"""
    if "parts" not in _CACHE:
        names = [str((r or {}).get("name") or "").strip()
                 for r in _equip_table().values()
                 if str((r or {}).get("type2") or "") == "part"]
        _CACHE["parts"] = sorted({n for n in names if n})
    return list(_CACHE["parts"])


# --------------------------------------------------------------- 配方表
def load_recipe_doc() -> dict:
    if "recipe" not in _CACHE:
        try:
            _CACHE["recipe"] = json.loads(RECIPE_PATH.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            _CACHE["recipe"] = {}
    return _CACHE["recipe"]


# --------------------------------------------------------------- 格位归一
_CELL_BOARD_RE = re.compile(r"board,?(\d+),?(\d+)|r(\d+)c(\d+)|(\d+)-(\d+)")
_CELL_BENCH_RE = re.compile(r"bench,?(\d+)|(\d+)$")


def canonical_cell(spec: Any) -> str | None:
    """格位写法归一为 `board,<行>,<列>` / `bench,<格>`；认不出返回 None。"""
    if spec is None:
        return None
    text = str(spec).replace(" ", "")
    m = _CELL_BOARD_RE.fullmatch(text)
    if m:
        g = m.groups()
        if g[0] is not None:
            return f"board,{int(g[0])},{int(g[1])}"
        if g[2] is not None:
            return f"board,{int(g[2])},{int(g[3])}"
        if g[4] is not None:
            return f"board,{int(g[4])},{int(g[5])}"
    m = _CELL_BENCH_RE.fullmatch(text)
    if m:
        num = m.group(1) if m.group(1) is not None else m.group(2)
        return f"bench,{int(num)}"
    return None


# --------------------------------------------------------------- 羁绊计算（简化）
def _units_db() -> dict[str, list[str]]:
    """棋子名 -> 羁绊名列表。"""
    if "unit_traits" not in _CACHE:
        out: dict[str, list[str]] = {}
        try:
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
                    elif isinstance(t, dict):
                        tn = str(t.get("name") or "").strip()
                        if tn:
                            traits.append(tn)
                out[nm] = traits
        except Exception:  # noqa: BLE001
            pass
        _CACHE["unit_traits"] = out
    return _CACHE["unit_traits"]


def computed_traits(units: list[dict] | None) -> list[dict]:
    """场上棋子的羁绊计数（同名棋子只算一次）。

    返回 `[{"name": 羁绊名, "count": 上阵数}, ...]`，按 count 降序。
    真实游戏还有档位（2/4/6）与独有羁绊，这里只需要 count —— 不变量 I5 只比较进度。
    """
    seen: set[str] = set()
    counter: dict[str, int] = {}
    for u in units or []:
        nm = str((u or {}).get("name") or "").strip()
        if not nm or nm in seen:
            continue
        seen.add(nm)
        for t in _units_db().get(nm) or []:
            counter[t] = counter.get(t, 0) + 1
    return [{"name": k, "count": v} for k, v in
            sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))]