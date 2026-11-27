"""虚拟模拟器 CLI：跑场景 / 批量矩阵 / 出评分。

用法::

    python -X utf8 -u -m scripts.sim_run --list
    python -X utf8 -u -m scripts.sim_run --scene buy_wanted --rounds 14
    python -X utf8 -u -m scripts.sim_run --all --rounds 8
    python -X utf8 -u -m scripts.sim_run --all --json

为什么不接真机
--------------
模拟器（`sim/`）是**纯 Python 裁判**：它自己维护金币/等级/棋盘/装备，
`apply(op)` 返回"这一动作成没成、被拒的原因"，完全不碰游戏进程。
策略 `sim/policy_rules.py` 吃的是 `info` dict —— 真机走截图识别出同一份 dict，
所以这里跑通的策略可以原样拿到实机上跑。**先在这里验证，再上实机。**

两个策略来源
------------
- ``--policy rules``（默认）：`sim.policy_rules.decide`，真正的规则策略，用来评分。
- ``--policy mock``：场景自带的剧本动作（`sim.scenarios.mock_actions`），
  每场景只跑 1 轮，用来验证"动作链路"本身（合成/给装/换人/卖牌）。

退出码
------
0 全部通过；1 有违规/异常；2 用法错误。
"""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from pathlib import Path

from config.config import default_config
from sim import episode, policy_rules, policy_v1, scenarios, score


def _parse(argv: list[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        prog="python -X utf8 -u -m scripts.sim_run",
        description="虚拟模拟器：跑场景、出评分、查不变量违规（不碰游戏进程）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "例子:\n"
            "  python -X utf8 -u -m scripts.sim_run --list\n"
            "  python -X utf8 -u -m scripts.sim_run --scene buy_wanted --rounds 14\n"
            "  python -X utf8 -u -m scripts.sim_run --all --rounds 8\n"
            "  python -X utf8 -u -m scripts.sim_run --all --policy mock\n"
        ),
    )
    ap.add_argument("--scene", action="append", default=[],
                    help="场景名，可重复（缺省配合 --all 跑全部）")
    ap.add_argument("--all", action="store_true", help="跑全部场景")
    ap.add_argument("--list", action="store_true", help="只列场景名")
    ap.add_argument("--rounds", type=int, default=8, help="每个场景跑几回合（默认 8）")
    ap.add_argument("--policy", choices=("rules", "v1", "mock"), default=None,
                    help="rules=V0.0.0 规则策略并评分; v1=V0.1.0 (keep_gold 六档+升级节奏+两级卖牌); "
                         "mock=场景剧本, 只验证动作链路。缺省: --all 时 mock, --scene 时 rules")
    ap.add_argument("--out", default=None, help="产物目录（默认 workspace/sim_runs）")
    ap.add_argument("--json", action="store_true", help="stdout 只输出一行 JSON")
    ap.add_argument("--quiet", action="store_true", help="不打印每回合进度")
    return ap.parse_args(argv)


def _decider(policy: str):
    if policy == "mock":
        def _mock(state, info, game, round_no):
            return scenarios.mock_actions(game.name)
        return _mock
    if policy == "v1":
        def _v1(state, info, game, round_no):
            return policy_v1.decide(info)
        return _v1
    def _rules(state, info, game, round_no):
        return policy_rules.decide(info)
    return _rules


def _run_one(name: str, *, rounds: int, policy: str, out_dir: Path,
             verbose: bool = True) -> dict:
    dec = _decider(policy)
    res = episode.run_episode(
        name, out_dir=out_dir / name, rounds=rounds, decision_fn=dec, verbose=verbose,
    )
    sc = score.score_episode(res, res.get("rounds_log"))
    last = (res.get("rounds_log") or [{}])[-1]
    return {
        "scene": name,
        "rounds": res["rounds"],
        "violations": len(res["violations"]),
        "score": round(float(sc["total"]), 1),
        "parts": {k: round(float(sc[k]), 1) for k in ("econ", "shape", "survive", "penalty")},
        "stage": last.get("stage"),
        "gold": last.get("gold"),
        "level": last.get("level"),
        "deployed": last.get("deployed"),
        "bench": last.get("bench"),
        "hp": last.get("hp"),
        "ok": res["ok"],
        "first_violation": (res["violations"] or [None])[0],
    }


def _table(rows: list[dict]) -> str:
    head = (f"{'场景':<26}{'回合':>4}{'违规':>5}{'评分':>7}"
            f"{'经济':>6}{'阵型':>6}{'存活':>6}{'0违规':>7}  {'末回合':<10}{'金':>4}")
    lines = [head, "-" * len(head)]
    for r in rows:
        p = r["parts"]
        lines.append(
            f"{r['scene']:<26}{r['rounds']:>4}{r['violations']:>5}{r['score']:>7.1f}"
            f"{p.get('econ', 0):>6.1f}{p.get('shape', 0):>6.1f}"
            f"{p.get('survive', 0):>6.1f}{p.get('penalty', 0):>7.1f}"
            f"  {str(r['stage'] or '-'):<10}{r['gold'] if r['gold'] is not None else '-':>4}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    args = _parse(argv)

    names = list(scenarios.list_scenes())
    if args.list:
        for n in names:
            print(n)
        return 0
    picked = list(args.scene)
    if args.all:
        picked = names
    if not picked:
        print("[X] 要么 --all，要么 --scene <名字>（--list 看有哪些）", file=sys.stderr)
        return 2
    unknown = [n for n in picked if n not in names]
    if unknown:
        print(f"[X] 场景不存在: {unknown}（--list 看有哪些）", file=sys.stderr)
        return 2

    # --all 的本意是"全部场景验收动作链路"（每个场景只跑 1 轮、用自带的剧本动作）；
    # --scene 才是"用规则策略跑多回合、看评分"。所以缺省值按模式给。
    policy = args.policy or ("mock" if args.all else "rules")
    rounds = 1 if policy == "mock" else max(1, int(args.rounds))
    out_root = (Path(args.out) if args.out
                else Path(default_config.PROJECT_ROOT) / "workspace" / "sim_runs")

    rows: list[dict] = []
    errors: list[str] = []
    for name in picked:
        if not args.quiet and not args.json:
            print(f"\n=== 场景 {name} ({rounds} 回合, policy={policy}) ===", flush=True)
        try:
            rows.append(_run_one(name, rounds=rounds, policy=policy, out_dir=out_root,
                                 verbose=not (args.json or args.quiet)))
        except Exception as exc:                      # noqa: BLE001
            errors.append(f"{name}: {type(exc).__name__}: {exc}")
            if not args.json:
                traceback.print_exc()
            rows.append({"scene": name, "rounds": 0, "violations": -1, "score": 0.0,
                         "parts": {}, "stage": None, "gold": None, "level": None,
                         "deployed": None, "bench": None, "hp": None, "ok": False,
                         "first_violation": None})

    bad = [r for r in rows if not r["ok"]]
    avg = sum(r["score"] for r in rows) / max(1, len(rows))

    if args.json:
        print(json.dumps({
            "policy": policy,
            "rounds": rounds,
            "out_dir": str(out_root),
            "scenes": rows,
            "summary": {
                "scenes": len(rows),
                "violations": sum(max(0, r["violations"]) for r in rows),
                "avg_score": round(avg, 2),
                "failed": [r["scene"] for r in bad],
            },
            "errors": errors,
        }, ensure_ascii=False))
        return 0 if not bad and not errors else 1

    print()
    print(_table(rows))
    print()
    if errors:
        for e in errors:
            print(f"[X] {e}")
    if bad:
        print(f"[X] {len(bad)}/{len(rows)} 个场景有违规:")
        for r in bad:
            fv = r["first_violation"]
            if fv:
                print(f"    - {r['scene']} 第{fv['round']}回合 {fv['invariant']}: {fv['detail']}")
            else:
                print(f"    - {r['scene']} 运行异常（见 errors）")
    else:
        print(f"[OK] {len(rows)} 个场景全部无违规, 平均分 {avg:.1f}")
    print(f"产物: {out_root}")
    return 0 if not bad and not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
