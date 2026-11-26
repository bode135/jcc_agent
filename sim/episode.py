"""跨回合离线整局模拟 (用户 m03415, 2026-11-04).

## 解决什么
`verify/virtual/harness.run_scene` 只跑 **一轮决策**，测不出"跑 20 回合会不会卡死"。
本模块把"一轮"扩成"一局"：每回合 决策 -> 执行(虚拟裁判) -> **回合末跑不变量** -> 推进回合。

## 关键设计
- 复用现有叶子替身（`VirtualGame` 裁判 + `VirtualMemReader`），不另造世界。
- `advance_round()` 负责回合推进（回合号/金币+利息/经验/商店刷新），这是"跨回合"的前提。
- 动作直接用 `game.apply()` 打给裁判（`executor` 层的校验已由 run_scene 覆盖；这里要验证的是
  **决策行为 + 跨回合状态**，所以用裁判层执行更轻、更快）。
- 每回合末调用 `invariants.check_all()`，结果写 `assertions.jsonl` 并汇总违规。

## 用法
    python -X utf8 -u -m verify.virtual.episode --scene bench_lock --rounds 8 --out-root verify/out_virtual
"""

from __future__ import annotations

import argparse
import json
import random
import time
from pathlib import Path
from typing import Any, Callable

from sim import invariants, scenarios
from sim.world import VirtualGame

_STRIP_KEYS = {"src_name", "dst_name", "why", "ref", "reason", "explain"}


# ------------------------------------------------------------------ 回合推进
def advance_round(game: VirtualGame, *, win: bool = True, income: int = 5,
                  drop_equip: bool = True) -> str:
    """把一个虚拟对局推进到下一回合（prep 开始）。

    - 回合号 3-6 -> 3-7，3-7 -> 4-1（7 个小回合一个 stage）
    - 金币 = 现有 + 收入(5) + 利息(min(5, 金币//10))
    - 经验 +2（自然经验）
    - 商店按确定性伪随机重刷（`_roll_shop`）
    - **每回合掉一件随机散件**（drop_equip=True；真实游戏由回合奖励/野怪给，
      父项目模拟器没有，用户 m06131 要求补上）
    """
    st = game.state
    stage = str(st.get("stage") or "2-1")
    try:
        major, minor = (int(x) for x in stage.split("-")[:2])
    except (TypeError, ValueError):
        major, minor = 2, 1
    if minor >= 7:
        major, minor = major + 1, 1
    else:
        minor += 1
    st["stage"] = f"{major}-{minor}"
    st["phase"] = "prep"
    st["round_time"] = 30
    gold = int(st.get("gold") or 0)
    interest = min(5, gold // 10)
    st["gold"] = gold + int(income) + interest
    st["exp"] = int(st.get("exp") or 0) + 2
    if not win:
        me = game._me() or {}
        me["hp"] = int(me.get("hp") or 100) - 5
    if drop_equip:
        try:
            from sim.compat import part_equip_names
            pool = part_equip_names()
            if pool:
                rng = random.Random(f"{getattr(game, 'name', '')}:{st['stage']}")
                game.add_equip(pool[rng.randrange(len(pool))])
        except Exception:  # noqa: BLE001 - 掉装备失败不影响回合推进
            pass
    game._roll_shop()
    game._sync_state()
    return st["stage"]


# ------------------------------------------------------------------ 执行动作
def _apply_actions(game: VirtualGame, actions: list[dict]) -> list[dict]:
    results: list[dict] = []
    for act in actions or []:
        if not isinstance(act, dict):
            continue
        op = str(act.get("op") or "").strip()
        if not op:
            continue
        kwargs = {k: v for k, v in act.items() if k != "op" and k not in _STRIP_KEYS}
        try:
            res = game.apply(op, **kwargs)
        except Exception as exc:  # noqa: BLE001 - 裁判崩了也算动作失败
            res = {"ok": False, "detail": f"{type(exc).__name__}: {exc}", "reject": "exception"}
        results.append({"op": op, "ok": bool(res.get("ok")),
                        "detail": str(res.get("detail") or ""),
                        "args": kwargs})
    return results


# ------------------------------------------------------------------ 主流程
def run_episode(
    name: str,
    *,
    out_dir: Path,
    rounds: int = 8,
    llm=None,
    decision_fn: Callable[[dict, dict, VirtualGame, int], list[dict]] | None = None,
    scene: dict | None = None,
    verbose: bool = True,
) -> dict:
    """跑一局跨回合模拟，返回汇总 dict。

    Args:
        decision_fn: `(state, info, game, round_no) -> actions`。给了就不用 LLM（适合
                     精确复现某个策略/回归已知 bug）。不给则用 `llm` 或 MockLLM 走 build_prompt。
    """
    scene = scene or scenarios.load_scene(name)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    game = VirtualGame(scene["state"], shop=scene.get("shop"),
                       name=name, info_extra=scene.get("info_extra"))
    extra = dict(scene.get("info_extra") or {})

    if decision_fn is None:
        from sim import policy_rules
        decision_fn = lambda s, i, g, n: policy_rules.decide(i)  # noqa: E731

    streak: dict[str, int] = {}
    prev_state: dict | None = None
    rows: list[dict] = []
    violations: list[dict] = []
    rounds_log: list[dict] = []

    for round_no in range(1, max(1, int(rounds)) + 1):
        state = game.snapshot()
        # 商店/装备栏必须用"现算"的 info_extra：场景里那份是开局静态快照，
        # 每回合 _roll_shop 之后还用它，策略看到的商店和真实商店就对不上了。
        info = _state_to_info(state, game.info_extra)

        actions = decision_fn(state, info, game, round_no) or []
        actions = [a for a in actions if isinstance(a, dict)]

        results = _apply_actions(game, actions)

        ctx = {
            "state": game.snapshot(),
            "prev_state": prev_state,
            "round_no": round_no,
            "actions": results,
            "streak": streak,
            "game": game,
        }
        checks = invariants.check_all(ctx)
        for chk in checks:
            rows.append({"round": round_no, "stage": ctx["state"].get("stage"),
                         "invariant": chk["name"], "ok": chk["ok"], "detail": chk["detail"]})
            if not chk["ok"]:
                violations.append({"round": round_no, "stage": ctx["state"].get("stage"),
                                   "invariant": chk["name"], "detail": chk["detail"]})

        rounds_log.append({
            "round": round_no,
            "stage": ctx["state"].get("stage"),
            "gold": ctx["state"].get("gold"),
            "level": ctx["state"].get("level"),
            "hp": invariants._me(ctx["state"]).get("hp"),
            "deployed": len(invariants.board_units(ctx["state"])),
            "bench": len(invariants.bench_units(ctx["state"])),
            "board": [{"name": invariants.unit_name(u),
                       "stars": invariants.unit_star(u),
                       "cell": u.get("cell")}
                      for u in invariants.board_units(ctx["state"])],
            "equips": invariants.all_equip_names(ctx["state"]),
            "actions": results,
            "checks": checks,
        })
        if verbose:
            print(f"[episode] 回合 {round_no} stage={ctx['state'].get('stage')} "
                  f"动作={len(results)}(成功{sum(1 for r in results if r['ok'])}) "
                  f"备席={len(invariants.bench_units(ctx['state']))}/{invariants.BENCH_TOTAL} "
                  f"违规={sum(1 for c in checks if not c['ok'])}", flush=True)

        prev_state = ctx["state"]
        advance_round(game)

    _write_outputs(out_dir, name, rounds, rows, violations, rounds_log)
    return {
        "scene": name,
        "rounds": rounds,
        "out_dir": str(out_dir),
        "rows": len(rows),
        "violations": violations,
        "rounds_log": rounds_log,
        "ok": not violations,
    }


def _state_to_info(state: dict, extra: dict) -> dict:
    from sim.state_to_info import state_to_info
    try:
        return state_to_info(state, dict(extra))
    except Exception:  # noqa: BLE001
        return {}


def _scripted_decider(name: str):
    """没给 decision_fn 时用场景自带的剧本动作（只跑一轮，之后空转）。"""
    used = {"n": 0}

    def decider(state, info, game, round_no):
        if used["n"]:
            return []
        used["n"] += 1
        try:
            return scenarios.mock_actions(name, scenarios.load_scene(name))
        except Exception:  # noqa: BLE001
            return []
    return decider


def _write_outputs(out_dir: Path, name: str, rounds: int, rows: list[dict],
                   violations: list[dict], rounds_log: list[dict]) -> None:
    with (out_dir / "assertions.jsonl").open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    with (out_dir / "rounds.jsonl").open("w", encoding="utf-8") as fh:
        for row in rounds_log:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    summary = {
        "scene": name,
        "rounds": rounds,
        "checks": len(rows),
        "failed": sum(1 for r in rows if not r["ok"]),
        "violations": violations,
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="跨回合离线整局模拟")
    ap.add_argument("--scene", required=True)
    ap.add_argument("--rounds", type=int, default=8)
    ap.add_argument("--out-root", default="workspace/sim_runs")
    args = ap.parse_args(argv)

    out_dir = Path(args.out_root) / f"{time.strftime('%Y%m%d_%H%M%S')}_{args.scene}"
    res = run_episode(args.scene, out_dir=out_dir, rounds=args.rounds)
    print(f"[episode] 完成: {res['rounds']} 回合 / 检查 {res['rows']} 条 / "
          f"违规 {len(res['violations'])} 条 -> {out_dir}")
    for v in res["violations"][:20]:
        print(f"[episode] [X] 回合{v['round']} {v['invariant']}: {v['detail']}")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
