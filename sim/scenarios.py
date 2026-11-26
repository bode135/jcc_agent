"""虚拟运行用的场景清单 + 每个场景的"模型应发出的动作"剧本 (mock 决策)。

为什么单独一层
--------------
`verify/virtual_scenes/*.json` 只描述**局面**（棋盘/备席/金币/商店/装备栏）和**期望**
（expect / checks），不掺任何"应该发什么动作"的实现细节 —— 那是测试用例的意图，
和局面数据分开维护才不会互相污染。

本模块负责三件事:
1. `list_scenes()` / `load_scene(name)` —— 扫目录读 JSON（风格与 `verify/driver.py`
   的 `list_scenarios` / `load_scenario` 一致）。
2. `mock_actions(name, scene)` —— 给出"一个正确的模型会发出的动作序列"。虚拟运行时
   用 `MockLLM` 把这段 JSON 当模型回复喂回去，从而在**不连真模型**的前提下把
   决策→执行的整条链路跑通；换真模型时这段就不用了。
3. `check_scene(scene)` —— 场景自检（局面与 expect 自洽性），供单测调用。

用户点名的五个测试点与场景的对应关系：
    equip_combine_to_caitlyn -> 合成羊刀 + 给到女警（装备链路）
    swap_when_full           -> 满员时只能 swap 换人（人口规则）
    free_bench_slots         -> 备战席 9/9 满时卖杂牌腾位（卖/腾位）
    buy_wanted               -> 商店有体系牌时买（买）
    combat_search_buy        -> combat 阶段只允许不碰棋盘的动作（阶段权限）
"""

from __future__ import annotations

import json
from pathlib import Path

SCENES_DIR = Path(__file__).resolve().parent / "scenes"


# --------------------------------------------------------------- 读场景


def _scene_files() -> list[Path]:
    """全部场景 JSON。支持子目录（AI 自动生成的验证用例放 `virtual_scenes/ai/<日期>_<主题>/`，
    与人工维护的顶层场景分开，但同样被 `list_scenes()` 发现并参与 `run_virtual --all`）。
    以 `_` 开头的文件跳过（模板/草稿）。"""
    if not SCENES_DIR.is_dir():
        return []
    return sorted(p for p in SCENES_DIR.rglob("*.json") if not p.name.startswith("_"))


def list_scenes() -> list[str]:
    """全部场景名（按文件名排序，去掉 .json）。"""
    return [p.stem for p in _scene_files()]


def load_scene(name: str) -> dict:
    """按名字读一个场景 JSON（找不到抛 FileNotFoundError，不静默返回空）。"""
    direct = SCENES_DIR / f"{name}.json"
    if direct.is_file():
        return json.loads(direct.read_text(encoding="utf-8"))
    for p in _scene_files():                 # 子目录（如 ai/xxx.json）按 stem 命中
        if p.stem == name:
            return json.loads(p.read_text(encoding="utf-8"))
    raise FileNotFoundError(f"场景不存在: {direct}")


def load_all() -> dict[str, dict]:
    return {name: load_scene(name) for name in list_scenes()}


# --------------------------------------------------------------- mock 决策剧本
#
# 每条都是"一个正确的模型会发出的动作列表"。参数值必须能在对应场景里成立 ——
# 例如 swap_when_full 里凯特琳在 bench,1，目标格 board,4,1 是自家后排的绯红树怪，
# 互换后凯特琳落到后排（远程该在后排）、绯红树怪回备席，人口不变。

MOCK_ACTIONS: dict[str, list[dict]] = {
    # 合成羊刀（反曲之弓 + 无用大棒）再给到场上 2 星凯特琳（board,4,7）
    "equip_combine_to_caitlyn": [
        {"op": "combine", "a": "反曲之弓", "b": "无用大棒", "target": "鬼索的狂暴之刃"},
        {"op": "equip_to", "item": "鬼索的狂暴之刃", "row": 4, "col": 7, "name": "凯特琳"},
    ],
    # 场上 6/6 满员且没有凯特琳：只能 swap（place 到空格会被拒）
    "swap_when_full": [
        {"op": "swap", "src": "bench,1", "dst": "board,4,1"},
    ],
    # 备席 9/9 满：卖三张低价值牌腾出空位（卡兹克x2 / 慎，都在 bench,1~3）
    "free_bench_slots": [
        {"op": "sell", "bench": 1},
        {"op": "sell", "bench": 2},
        {"op": "sell", "bench": 3},
    ],
    # 商店有体系牌：买 2 号槽的凯特琳与 3 号槽的伊莉丝
    "buy_wanted": [
        {"op": "buy", "slot": 2},
        {"op": "buy", "slot": 3},
    ],
    # combat 阶段：只发不碰棋盘的大搜 + 捡球（place / equip_to 会被阶段权限拒）
    "combat_search_buy": [
        {"op": "search_buy", "targets": "凯特琳:9"},
        {"op": "click_ball", "point": [960, 540]},
    ],
    # H4: 场上 5 主宰+凯特琳满员, 备席 希维尔(野兽之灵/猎人); 把洛(第5个主宰)换成希维尔,
    # 主宰仍 4 档不掉 + 野兽之灵2 + 猎人2 纯赚。洛在 board,4,4, 希维尔在 bench,1。
    "h4_trait_5dom": [
        {"op": "swap", "src": "bench,1", "dst": "board,4,4"},
    ],
    # 用户 m01695 第一点: 场上绯红树怪(back,1) -> 用希维尔(bench,1) 换上场。
    "auto_swap_xweier_in": [
        {"op": "swap", "src": "bench,1", "dst": "board,4,1"},
    ],
    # 用户 m01695 第二点: 备席 9/9 满 + 有冗余绯红树怪 -> 卖掉 bench,1 的绯红树怪。
    "auto_sell_hongshu": [
        {"op": "sell", "bench": 1},
    ],
    # 用户 m01695 第三点: 场上 2 星洛(back,2) -> 用阿木木(bench,1) 换上场。
    "auto_swap_amumu_over_luo": [
        {"op": "swap", "src": "bench,1", "dst": "board,4,2"},
    ],
}


def mock_actions(name: str) -> list[dict]:
    """该场景"正确模型"应发出的动作序列（没有剧本时返回空列表）。

    剧本优先取模块级 `MOCK_ACTIONS`（人工场景都在这里）；没有的话兼容
    **场景 JSON 自带 `mock_actions`** —— AI 自动生成的验证用例把剧本写在
    自己的 JSON 里，不必改本文件。
    """
    if name in MOCK_ACTIONS:
        return [dict(a) for a in MOCK_ACTIONS[name]]
    try:
        scene = load_scene(name)
    except Exception:            # noqa: BLE001
        return []
    return [dict(a) for a in (scene.get("mock_actions") or [])]


def mock_reply(name: str) -> str:
    """把剧本包成模型回复的 JSON 文本（MockLLM 直接回这段）。"""
    return json.dumps({
        "think": f"场景 {name}: 按剧本执行",
        "explain": "由 verify.virtual.scenarios.MOCK_ACTIONS 提供",
        "actions": mock_actions(name),
    }, ensure_ascii=False)


# --------------------------------------------------------------- 场景自检


def check_scene(scene: dict) -> list[str]:
    """场景自洽性自检，返回问题列表（空 = 通过）。

    只查"能静态判定"的东西，不 import 游戏数据（那部分由 `_check.py` 做）。
    """
    problems: list[str] = []
    name = scene.get("name") or "?"
    state = scene.get("state")
    if not isinstance(state, dict):
        return [f"{name}: 缺 state"]
    units = state.get("units") or {}
    board = [u for u in (units.get("board") or []) if isinstance(u, dict)]
    bench = [u for u in (units.get("bench") or []) if isinstance(u, dict)]
    level = state.get("level")
    deployed = len([u for u in board if u.get("name")])
    if isinstance(level, int) and deployed > level:
        problems.append(f"{name}: 场上 {deployed} 颗 > 等级 {level}（人口超限，局面不成立）")
    for u in board:
        if u.get("half_row") is None or u.get("column") is None:
            problems.append(f"{name}: 场上单位 {u.get('name')!r} 缺 half_row/column")
    for u in bench:
        if u.get("slot") is None:
            problems.append(f"{name}: 备战席单位 {u.get('name')!r} 缺 slot")
    slots = [u.get("slot") for u in bench if u.get("slot") is not None]
    if len(slots) != len(set(slots)):
        problems.append(f"{name}: 备战席 slot 重复 {slots}")
    if any(not (1 <= int(s) <= 9) for s in slots if s is not None):
        problems.append(f"{name}: 备战席 slot 超出 1-9 {slots}")
    if not scene.get("checks"):
        problems.append(f"{name}: 缺 checks（没有断言就没法验收）")
    # 剧本与 expect 的一致性
    acts = mock_actions(name)
    if not acts:
        problems.append(f"{name}: MOCK_ACTIONS 里没有剧本")
    else:
        want = [a.get("op") for a in ((scene.get("expect") or {}).get("actions_include") or [])]
        got = [a.get("op") for a in acts]
        for w in want:
            if w not in got:
                problems.append(f"{name}: expect 要求发出 {w}, 但剧本里没有")
    return problems
