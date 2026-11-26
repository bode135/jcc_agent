"""一局打多少分（M3）：经济 / 阵型 / 存活 / 违规，四项加权成 0~100。

## 为什么要有分数
不变量只能回答"有没有犯硬错"（备席死锁、空转、材料被吃）。它回答不了
"这局打得比上一版策略好还是差"。改策略时如果没有一个可比的分，就只能凭感觉。

## 打分口径（全部从 rounds_log 推，不依赖任何内存真值）
- **经济 (30)**：金币利用率 = 实际花掉的钱 / (收入 + 起始金币)。长期攒着 = 低分；
  花光了但没买到东西（空刷）由 I6 抓，不在这一项扣。
- **阵型 (35)**：人口达成率（deployed/level 的回合均值，25）+ 体系牌数（10）。
- **存活 (20)**：最终 hp / 100。
- **违规 (15)**：15 - 5*违规条数，最低 0。

四项相加就是总分。同场景、同回合数下横向对比才有意义。
"""

from __future__ import annotations

from typing import Any


def _avg(xs: list[float]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def score_episode(result: dict, rounds_log: list[dict] | None = None) -> dict:
    """给一局打分。`result` 是 `run_episode` 的返回值。"""
    log = rounds_log or result.get("rounds_log") or []
    violations = result.get("violations") or []
    n = max(1, len(log))

    # ---- 经济：算"花掉的钱" ----
    # 每回合收入 = 上回合金币 + 5 + 利息(<=5)，花掉 = 期望 - 实际
    spent_total = 0
    income_total = 0
    for prev, cur in zip(log, log[1:]):
        g0 = int(prev.get("gold") or 0)
        g1 = int(cur.get("gold") or 0)
        income = 5 + min(5, g0 // 10)
        income_total += income
        spent_total += max(0, g0 + income - g1)
    econ = 30.0
    if income_total > 0:
        rate = min(1.0, spent_total / income_total)
        econ = 30.0 * rate

    # ---- 阵型 ----
    pop_rate = _avg([
        min(1.0, float(r.get("deployed") or 0) / max(1, int(r.get("level") or 1)))
        for r in log
    ])
    sys_hits = []
    for r in log:
        names = [str(u.get("name") or "") for u in (r.get("board") or [])]
        sys_hits.append(len([x for x in names if x]))
    shape = 25.0 * pop_rate + 10.0 * min(1.0, _avg(sys_hits) / 6.0)

    # ---- 存活 ----
    hp = 0
    for r in log:
        v = r.get("hp")
        if v is not None:
            hp = int(v)
    hp = hp or (result.get("final_hp") or 0)
    survive = 20.0 * min(1.0, float(hp) / 100.0)

    # ---- 违规 ----
    pen = 15.0 - 5.0 * len(violations)
    pen = max(0.0, pen)

    total = econ + shape + survive + pen
    return {
        "total": round(total, 1),
        "econ": round(econ, 1),
        "shape": round(shape, 1),
        "survive": round(survive, 1),
        "penalty": round(pen, 1),
        "detail": {
            "rounds": n,
            "spent": spent_total,
            "income": income_total,
            "pop_rate": round(pop_rate, 3),
            "avg_board": round(_avg(sys_hits), 2),
            "hp": hp,
            "violations": len(violations),
        },
    }


def format_score(sc: dict) -> str:
    d = sc.get("detail") or {}
    return (f"总分 {sc['total']:.1f} = 经济 {sc['econ']:.1f} + 阵型 {sc['shape']:.1f} "
            f"+ 存活 {sc['survive']:.1f} + 未违规 {sc['penalty']:.1f} "
            f"(回合 {d.get('rounds')}, 花费 {d.get('spent')}/{d.get('income')}, "
            f"人口达成 {d.get('pop_rate')}, 违规 {d.get('violations')})")


__all__: list[Any] = ["score_episode", "format_score"]