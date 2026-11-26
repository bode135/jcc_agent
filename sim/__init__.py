"""纯图色版策略的**离线对局模拟器**（吃虚拟裁判，不碰游戏窗口）。

模块职责：

| 模块 | 作用 |
|---|---|
| `world.py` | 虚拟裁判 `VirtualGame`：十个动作的接收/拒绝与状态结算 |
| `state_to_info.py` | virtual state -> 与真机 `snapshot()` 同构的 info |
| `policy_rules.py` | 最简单策略：`decide(info) -> [action]`（纯规则，无 LLM） |
| `invariants.py` | 回合末不变量（备席/人口/体系/空刷/羁绊/主C三星/装备保留） |
| `episode.py` | 跨回合跑一局：决策 -> 执行 -> 不变量 -> 推进回合 |
| `score.py` | 一局打分（经济/阵型/存活/违规） |
| `scenes/` | 初始局面场景 JSON |
| `wanted/` | 阵容目标表（wanted_units / wanted_comp / wanted_equipments） |

跑一局：

    python -X utf8 -u -m scripts.sim_run --scene equip_combine_to_caitlyn --rounds 12
"""

from __future__ import annotations

__all__ = ["world", "state_to_info", "policy_rules", "invariants", "episode", "score"]