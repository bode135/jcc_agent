"""金币持有下限 (keep_gold) 的唯一决策入口。

照搬父项目 `trae_agent/keep_gold.py` 的六档表（口径来自父项目 6 次实机事故），
去掉对 `trae_agent.config` 的依赖后放进模拟器，供 `sim/policy_v1.py` 使用。

## 分档表（唯一事实源）

按顺序匹配，先命中先返回：

| 序号 | 条件 | 值 | 依据 |
|---|---|---|---|
| 1 | 阶段 <= 2 | 50 | 前期一分钱不花在刷新上，攒着吃利息 |
| 2 | hp < 40 | 0 | 低血梭哈搜牌，别再存钱等死 |
| 3 | 阶段 >= 4 且主C未三星（< 9 张，含未知） | 24 | 4-1 起死磕三星 |
| 4 | 主C已两星（>= 3 张） | 50 | 两星后慢慢攒 |
| 5 | 40 <= hp < 70 | 24 | 中血留一点利息 |
| 6 | 其余 | 12 | 3-2 升 6 级后只留 12，其余全梭哈搜主C |

第 3 条**必须排在 4 之前** —— 否则「两星后慢慢攒」会把「4-1 起未三星死磕」整条吃掉
（父项目 2026-11-12 就是这么一路攒到金币 100、女警停在 6/9 的）。

第 4 条（两星 -> 50）**必须排在中血档之前**（父项目 2026-11-20 实机反馈）：
女警 3-2 就已两星，但血量一路在 40~69，旧顺序先命中「中血 24」，于是 3-3~3-7
整段疯狂搜牌。口径是「女警两星、3-2 之后就该保 50 吃利息」，血量档只该在
主C还没两星时兜底。

## 未知输入怎么处理

- `hp=None`：**绝不**当成"血很多"落进 50 档，按未知走保守分支。
- `carry_copies=None`：按"未三星"处理 —— 宁可多搜，不许继续攒钱。
- `stage` 解析不出来：`major=None`，跳过阶段相关档位，只按血量/主C星级决定。
"""

from __future__ import annotations

from dataclasses import dataclass

# 4-1 起主C未三星时只留这点钱（父项目 CAITLYN_HUNT_KEEP_GOLD）
CAITLYN_HUNT_KEEP_GOLD = 24
# 前期吃满利息的档位
FULL_INTEREST = 50


@dataclass(frozen=True)
class KeepGold:
    """一次 keep_gold 决策：数值 + 人话理由（理由直接进日志/复盘）。"""

    value: int
    why: str
    major: int | None = None
    hp: int | None = None
    carry: int | None = None

    def describe(self) -> str:
        """一行人类可读，例：`24 (阶段 4, 血量 61, 主C 6/9 张未三星 → 4-1 起主C未三星, 只留这点死磕三星)`。"""
        bits: list[str] = []
        if self.major is not None:
            bits.append(f"阶段 {self.major}")
        bits.append("血量 未知" if self.hp is None else f"血量 {self.hp}")
        if self.carry is not None:
            bits.append(f"主C {self.carry}/9 张{'未三星' if self.carry < 9 else '已三星'}")
        return f"{self.value} ({', '.join(bits)} → {self.why})"


def stage_major(stage) -> int | None:
    """`"4-1"` -> `4`；解析不出来返回 `None`。

    旧代码解析失败时悄悄给 `99`（于是永远落进"4 阶段之后"的分支），
    看起来像兜底、实际是把未知当已知 —— 改成 None，让分档自己走未知分支。
    """
    try:
        return int(str(stage).split("-")[0])
    except (IndexError, TypeError, ValueError):
        return None


def keep_gold_for(stage, hp, carry_copies=None) -> KeepGold:
    """**唯一入口**：问「这个局面该留多少金币」。

    Args:
        stage: 当前阶段字符串，如 `"4-1"`；`None`/乱码 -> 跳过阶段档位。
        hp: 自己血量；`None` = 未知（战斗阶段常见，不许当"血很多"）。
        carry_copies: 主C（凯特琳/女警）当前副本数（1星=1 / 2星=3 / 3星=9 折算）；
            `None` = 未知，按"未三星"处理。

    Returns:
        `KeepGold`：`.value` 是金币下限，`.why` / `.describe()` 是给人和模型看的理由。
    """
    major = stage_major(stage)
    hp_ok = isinstance(hp, int)
    carry = carry_copies if isinstance(carry_copies, int) else None

    def _mk(value: int, why: str) -> KeepGold:
        return KeepGold(value=value, why=why, major=major, hp=hp, carry=carry)

    # 1) 前期: 一分钱不花在刷新上, 攒着吃利息
    if major is not None and major <= 2:
        return _mk(FULL_INTEREST, "前期攒钱吃利息, 不花钱刷新")

    # 2) 低血梭哈: 比任何攒钱规则优先级都高
    if hp_ok and hp < 40:
        return _mk(0, "低血梭哈搜牌, 别再存钱等死")

    # 3) 4-1 起主C未三星: 死磕三星, 不许继续攒钱 (必须排在 4 之前)
    if major is not None and major >= 4 and (carry is None or carry < 9):
        return _mk(int(CAITLYN_HUNT_KEEP_GOLD), "4-1 起主C未三星, 只留这点死磕三星")

    # 4) 主C两星之后慢慢攒 (必须排在中血档之前, 否则两星后血量 40~69 仍被判 24)
    if carry is not None and carry >= 3:
        return _mk(FULL_INTEREST, "主C已两星, 慢慢攒利息慢 D")

    # 5) 中血留一点利息 (主C还没两星时才是常态兜底)
    if hp_ok and 40 <= hp < 70:
        return _mk(24, "中血留一点利息")

    # 6) 其余: 3-2 升 6 后只留一点防身, 其余全梭哈搜主C
    return _mk(12, "梭哈搜主C两星, 只留防身钱")


__all__ = ["KeepGold", "keep_gold_for", "stage_major",
           "CAITLYN_HUNT_KEEP_GOLD", "FULL_INTEREST"]