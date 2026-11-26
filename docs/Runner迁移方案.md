# Runner 迁移方案：把父项目主循环拆成分层状态机（纯图色）

> 目标仓库：`jcc_robot_by_img`，分支 `feat/agent-hfsm`
> 来源：`E:\projects\pycharmProjects\jcc_robot`
> 依据图：`docs/runner_flow.drawio`（主流程 53 节点）、`dev_docs/runner_flow/runner_ocr_flow.drawio`（图色取数 25 节点）、`dev_docs/diagrams/phase_permission.drawio`（动作闸门 19 节点）、`play_agent/docs/Runner设计图_20261112.drawio`（三线程）、`play_agent/docs/决策数据流图_20261112.drawio`（决策 9 步）
> 本文只给方案，不含实现代码。

## 0. 一页纸结论

**要迁的不是 `Runner` 这个类，是它 `run()` 里那条 719 行的 if/elif 主循环业务流。** 流程图把它画得很清楚，一共 9 个分支段：

开场等待 → 海克斯 → 补人循环 → 取数 → 组 prompt → 等 Agent → 执行（逐个带前后快照）→ 战斗只做非棋盘动作 → 回下一回合。

**迁法**：把这条链拆成 HFSM（`game_flow` 的 18 个状态扩到 22 个，Prep 从 5 步细化到 7 步），三个数据层（帧 / 识别 / 决策执行）分开，内存判据全部换成帧比对。

**代价**：约 4~5 人日，分 10 步走，每步可独立验收、可中止。

**最大风险**：纯图色取数有 5 个已知失真（见第 5 节），其中「备战席识别失败」和「阶段判错」会直接导致错误动作。方案用 `info_missing` 闸门 + 帧比对兜底，但**不保证首次真机就跑得动**。

## 1. 父项目主循环拆解（`runner_flow.drawio` 读出来的）

一条回合的完整链路（方括号里是父项目的实现位置）：

```
start-prep
 ├─ 获取 time_info（stage / phase / round_time）
 ├─ 等开场动画：remain_time 离最近整十过去 2s?       [run:3530-3591]
 ├─ 海克斯选取阶段? ──是──> 调 LLM 选海克斯 ──> 捡奖励球
 │                    └─否──> 读取 state_info
 ├─ 场上满员? (board_units < level)
 │    否 ──> bench 为空? ──是──> 商店随便买一张 ──┐
 │              └──否──> 上场 bench 奕子到空位 ──┤──> 回到「读取 state_info」
 ├─ 提取商店/棋盘/备战席/装备  [本次迁移的核心：纯图色怎么取]
 ├─ 组 prompt（+ 知识库 + 临时记忆）
 ├─ 汇总发给 Agents，等回复（等待期间：清旧动作 / 聊天 / 捡球）
 ├─ 汇总子 Agent 输出 → 可靠动作序列（不自动重排，防时序冲突）
 ├─ 进动作池
 ├─ 循环：输出一个动作
 │    ├─ 执行前快照 → 执行 → 执行后快照 → 动作校验（成功?）
 │    ├─ 校验失败 → 临时记忆系统（下次别这么干）
 │    └─ remain_time 剩 5s 以上? ──否──> 读 prep 最终状态 → end-prep
 └─ end-prep → start-combat
      ├─ 获取 time_info → 捡奖励球
      ├─ remain_time 剩 5s 以上?
      │    是 ──> 动作池：只清理不涉及棋盘的动作（search_buy / combine / equip_to）
      │            └─ 池为空? ──否──> 继续清 ──是──> 等 combat 结束
      └─ combat 结束 ──> start-prep（下一回合）
```

**五个必须保留的机制**（丢掉任何一个都会明显变差）：

1. **开场动画等待**：`remain_time` 对齐到整十再等 2s，否则第一帧是过场动画，识别全是垃圾。
2. **补人循环**：场上不满员时不是直接决策，而是先「买一张 / 上一只」再重新读盘，避免在不满员状态下让 Agent 决策。
3. **动作不重排**：Agent 给的顺序原样执行。反例是 `[equip_to 羊刀 → bench1 女警]` 和 `[place bench1 → r4c1]` 必须保持前者在前，否则装备丢了目标。
4. **剩余 5s 闸门**：下一个动作前若剩余时间 < 5s（或读不到），停下来读最终状态。防止动作被过场动画吞掉。
5. **战斗期只做非棋盘动作**：战斗中点棋盘无效，只放行 buy / sell 备战席 / refresh / levelup / search_buy / combine（有窗口）/ equip_to（仅开战 10s 内）。

## 2. 目标状态树（HFSM）

在 `play_agent/runner_human/state_machine/game_flow.py` 的 18 状态基础上改，**保留语义、细化 Prep**：

```
Game
├─ Boot            探窗口 / 起模拟器 / 清场
├─ Waiting         等对局（phase=unknown 持续 → 重开判定）
└─ Play            父层每拍：poll_state + 阶段守卫（phase 一变一拍拉走）
    ├─ Prep
    │   ├─ OpenWait    等开场动画（remain_time 对齐 + 2s）
    │   ├─ Gather      取 info（poll + gather + info_missing 判定）
    │   ├─ PreClean    腾备席空位 / 修正人口超员（模型动作之前）
    │   ├─ Decide      组 prompt → 决策 → 时效闸（based_on_seq）
    │   ├─ Dispatch    逐动作：时间闸 5s → 动作闸门 → 前快照 → 执行 → 后快照 → 校验
    │   ├─ PostFallback 站位 / 补人口 / 买牌 / 合成 / 给装
    │   └─ ClosePrep   读 prep 最终状态 → end-prep
    ├─ Combat
    │   ├─ CollectBalls 捡奖励球
    │   ├─ FlushPool    冲池：只跑非棋盘动作（search_buy / combine / equip_to）
    │   ├─ SearchBuy    大搜（战斗中搜牌不占上阵格）
    │   └─ PrefetchBench 预抓下回合备席
    ├─ Augment       海克斯（等浮层消失 → 选一张 → 等浮层再消失）
    └─ Draft         选秀（每回合一次，必须早于 prep 分支）
└─ Over            结算 / 出局 / 重开
```

**为什么这样分层**（照抄父项目 README 的理由）：父状态 `Play` 每拍先跑阶段守卫，一旦 phase 变了就把深陷子流程的执行链拉走 —— 这正是 prep 执行到一半被拉进 combat 时能立刻收手的原因。子状态只关心自己做完没有。

**新增的两个状态**：
- `OpenWait`：父项目把它写在 `run()` 的回合边沿里（`_RoundTimeline` + `round_start_delay` 内存 2s / 图色 4s）。纯图色版必须显式等，否则第一帧是过场。
- `ClosePrep`：父项目在 prep 末尾再读一次最终状态（`读取 prep 最终状态`），用于复盘/记账。

## 3. 三个数据层（纯图色替代内存）

父项目的 `Runner设计图` 给了三线程模型，**脚手架已经有前两层**（`scripts/overlay_client.py` 的 Worker 就是「分项分频识别」），只差第三层。

| 层 | 父项目 | 脚手架现状 | 迁移要做 |
|---|---|---|---|
| ① 帧 | 线程 A：30fps 只抓帧 → `FrameBus` | `overlay_client.Worker` 主线程抓帧（10fps） | 抽成 `agent/frame.py::FrameHub`（latest 覆盖，不做队列） |
| ② 识别 | 线程 B：分项分频 → `SnapshotHub.image` | `Worker._recog_loop` 每项一条线程 | 抽成 `agent/observer.py`（沿用现有分频：units 0.1s / shop 1.5s / equip 1.0s / bequip 2.0s / game 1.0s） |
| ③ 决策执行 | 线程 D：唯一写者 + `input_lock` | **无** | 新写 `agent/loop.py`（状态机 + 决策 + 执行） |

**关键约定（照抄父项目的串行铁律）**：①②只读不写，只有 ③ 能碰键鼠，点击/拖拽全程 `input_lock` 串行。脚手架 `control/fallback.py` 里已有这把锁的雏形（`_CHANNEL_IMPL_OVERRIDE` 是测试注入点），扩展成全局互斥即可。

**没有内存槽了**，所以 `SnapshotHub` 只剩单槽：`merged()` 直接返回最近一次完整识别结果 + `data_flags`（哪些区域陈旧 / 缺键）。

## 4. 执行闸门与校验

### 4.1 动作闸门（`phase_permission.drawio` 的完整规则）

```python
def gate(op, args, live) -> "allow" | "deny" | "defer":
    if phase == "prep":      return allow                     # prep 内一律允许
    if phase != "combat":    return deny                      # augment/draft/unknown 浮层占屏
    if op in ("buy", "levelup"):                              # 左下角纯 UI 点击
        pass                                                  # 豁免尾部保护
    else:
        if live.round_time is None or live.round_time < 5:    # COMBAT_TAIL_BLOCK_SECONDS
            return defer                                      # 尾部保护：入池，下回合做
    if op == "combine":
        if live.combat_elapsed is None or live.combat_elapsed > 10:
            return deny                                       # 合成只在开战 10s 内
        return allow
    if op == "equip_to" or targets_board(op):
        return defer                                          # 战斗中点棋盘无效 → 入池
    return allow                                              # buy/sell 备战席/refresh/levelup
```

`targets_board(op)`：`place` 全算；`swap` 含 board 才算；`equip_to`/`sell` 带 `row,col` 才算；`buy`/`combine`/`refresh`/`levelup` 不算。

**`defer` 不是丢弃** —— 进 `action_pool`，下回合开口时冲池。这是父项目「动作池」的全部作用。

### 4.2 校验（内存判据 → 帧比对）

父项目 `verify` 主判据是内存（`judge_action(before, after, action)`），纯图色版全部换成帧比对：

| 动作 | 判据（before/after 帧） |
|---|---|
| `buy` | 商店该格像素变化 + 金币变小 |
| `sell` | 源格像素变化 |
| `place` / `swap` | 源格与目标格都变化 |
| `refresh` | 商店区域整体像素差 > 阈值 |
| `levelup` | 等级数字变化 + 金币变小 |
| `equip_to` | 目标棋子装备槽出现新图标 |
| `combine` | 确认弹窗出现并被点掉 → 件数 −1 |
| `use_remover` | 该装备消失 |

这些判据 `scripts/game.py` **已经实现了**（复核判据那一节），迁移时直接复用 `control/fallback.py::PixelDiffVerifier`，不要重写。

### 4.3 记账（`journal`）

每个动作写一行 jsonl：`{ts, stage, phase, op, args, gate, ok, before_hash, after_hash, cost_ms, note}`。这份 jsonl 就是复盘层的输入（见 `docs/接入方案.md` 5.5 节）。

## 5. 纯图色取数的 5 个失真点（`runner_ocr_flow.drawio` 明确列的）

父项目自己在图上写了「图色链路已知失真，这就是引入内存源的原因」：

| 失真 | 后果 | 我们的兜底 |
|---|---|---|
| 名字认错 / 漏检 | 决策基于错误棋子 | YOLO 置信度 + `PORTRAIT_MATCH_ENABLED` 可开；`unknown` 不猜 |
| 备战席识别失败（回合一长就掉） | 备战席少几只 | `info_missing` 判缺 → 本轮不发决策；连续 3 回合失败 → 停 |
| 阶段判错（中央人口 "7/7" OCR 成 717 → 判 augment） | 进错分支 | 阶段三源交叉：顶栏 phase + 中央人口形状 + 血量条颜色；不一致 → `unknown` |
| 静态组整组失败（玩家行 0/8） | 缺血量信息 | 允许缺，`data_flags` 标注，决策照走（血量只影响站位） |
| 本地 ONNX 内存不足 → 轮询抛 | 整轮崩 | 捕获后降级为 `unknown` + 等下一拍 |

**核心原则（父项目原话）**：`info_missing(info)` 有缺键 → **本轮不发送**给 Agent，等下一个 prep 重新识别；连续 `RECOGNIZE_FAIL_MAX_STREAK` 回合 → 存证截图 + 报错停止。

这条比「硬着头皮决策」重要得多：**宁可少动一手，不要基于错盘面动一手**。

## 6. 文件清单

### 6.1 直接拷（约 1000 行）

| 来源 | 去向 | 行数 |
|---|---|---|
| `play_agent/runner_human/state_machine/core.py` | `agent/state_machine/core.py` | 680 |
| `play_agent/runner_human/state_machine/game_flow.py` | `agent/state_machine/game_flow.py`（改状态树） | 307 |
| `play_agent/runner_human/state_machine/README.md` | `agent/state_machine/README.md` | 168 |
| `run_mem_v3/scheduler.py` | `agent/scheduler.py`（窗口预算） | 72 |

### 6.2 新写（约 1600 行）

| 文件 | 内容 | 行数 |
|---|---|---|
| `agent/frame.py` | `FrameHub`：单线程抓帧 + latest | 120 |
| `agent/observer.py` | 分项分频识别（复用 overlay_client 的 Worker 结构） | 350 |
| `agent/info.py` | `gather_info()` + `info_missing()` + `data_flags` | 300 |
| `agent/gate.py` | 动作闸门 + `targets_board` + 动作池 | 200 |
| `agent/verify.py` | 帧比对校验（复用 `control/fallback.py`） | 150 |
| `agent/journal.py` | jsonl 记账 | 80 |
| `agent/policy.py` | 决策注入点：`decide(info) -> list[action]`（默认规则，可换 Agent） | 250 |
| `agent/loop.py` | 状态机 handlers + 主循环 | 350 |
| `agent/ctx.py` | `Ctx`（当前帧 / 快照 / 动作池 / 预算 / 日志） | 100 |
| `scripts/run_agent.py` | CLI：`--dry-run` / `--img` / `--max-rounds` / `--ld-index` | 120 |

### 6.3 不拷

`Runner` 整类、`manual_runner.py`、`run_mem_v2/v3` 的 `state.py`/`executor.py`、`mem_provider.py`、frida 相关、`policy/主宰女警`、`agents/gpt_base`。

## 7. 迁移 benchmark（S0–S9）

每步都能独立验收、独立提交、可中止。

| 步 | 做什么 | 验收标准 | 工作量 | 风险 |
|---|---|---|---|---|
| **S0** | 拷 `core.py` + `game_flow.py` + README + `scheduler.py`，改状态树为 22 状态 | `python -m agent.state_machine --dry-run` 打印 60 拍，Prep 七步按序循环，`describe()` 树与本文第 2 节一致 | 0.5 人时 | 无（纯拷贝） |
| **S1** | `frame.py` + 单源 `poll_state`（顶栏模板 OCR + 玩家列表） | 对 `board_ingame.png` 输出 `stage=3-6 phase=prep rt=20 is_over=False`，耗时 < 20ms | 2 人时 | 低 |
| **S2** | `info.py`：把现有 5 个识别项拼成一份 info + `info_missing` | 对同一帧输出完整 dict；人为删掉 shop 键 → `info_missing` 返 True 并说明缺什么 | 4 人时 | 中（键名要对齐） |
| **S3** | `ctx.py` + `loop.py` 的 `Waiting`/`OpenWait`/`Gather` 三个 handler | `--img` 固定帧 + `--dry-run` 跑 20 拍：Waiting→Play/Prep→OpenWait（预算不足直接跳）→Gather 出 info | 4 人时 | 低 |
| **S4** | `policy.py` 最小规则（买/卖/升级/站位/给装）+ `Decide` handler | 给定固定 info，输出动作与人工预期一致（表驱动用例 10 条） | 4 人时 | 中 |
| **S5** | `gate.py` + `verify.py` + `journal.py` + `Dispatch` handler | `--dry-run` 下整局跑完，每个动作打印「闸门=allow/defer/deny → 校验=ok/skip」；jsonl 有完整记录 | 1 天 | **中高**（闸门规则多） |
| **S6** | `PreClean` + `PostFallback` | 造一个「备战席满 + 人口不足」的快照，PreClean 先卖/腾位，PostFallback 再补人 | 4 人时 | 中 |
| **S7** | `Combat` 四步（捡球 / 冲池 / 大搜 / 预抓备席） | 固定帧模拟：进入 combat 后只做非棋盘动作，`search_buy` 能跑 2 轮，回合切换回 Prep | 1 天 | 中 |
| **S8** | 真机单回合闭环（关掉 dry-run，只跑到 prep 结束） | 一局 prep 里能自己：买 1 张牌 / 上阵 1 只 / 给 1 件装备，全程无错动作 | 1 天 | **高**（真机） |
| **S9** | 接复盘（`review/` 吃 journal jsonl） | 跑完一局产出 3~5 条告警（含 PR16 升级节奏 / PR20 金币闲置） | 4 人时 | 低 |

**合计**：约 4.5 人日（S0-S7 约 2.5 天纯离线可做，S8 需要模拟器在场）。

**建议节奏**：**S0-S3 一天内做完**（全是离线、可回滚），拿到一份能跑的状态机 + 真 info，再决定要不要往下。S4-S7 是主体工作量，S8 是全风险所在。

## 8. 与现有脚手架的关系

| 现有资产 | 迁移后怎么用 |
|---|---|
| `scripts/overlay_client.py` 的 Worker 多线程分项识别 | 抽成 `agent/observer.py`，客户端继续独立可用 |
| `control/fallback.py`（点击兜底 + 像素校验） | `agent/verify.py` 直接用 |
| `scripts/game.py` 的 18 个子命令 | `agent/loop.py` 的动作执行层直接 `subprocess` 调，或 refactor 成 import |
| `utils/digit_tpl.py` | `poll_state` 的 stage/round_time 用它（3.8ms） |
| `extract_info/prompt.py` | `Decide` 组 prompt 时用 `snapshot()` + `to_markdown()` |
| `overlay/debug_overlay.py` | 加 `deferred` / `info_missing` 两个诊断层（可选） |

**不重复造轮子**：执行层不要新写点击逻辑，直接复用 `scripts.game` 的子命令（`--json` 返回结构化的 ok/detail）。

## 9. 风险与回滚

| 风险 | 概率 | 影响 | 应对 |
|---|---|---|---|
| 纯图色 info 不够决策用（缺羁绊/攻距） | 高 | 决策质量低 | `dynamic_probe`（逐格点详情卡）可后补；先只用静态 info |
| 阶段判错导致错分支 | 中 | 动作被拒/乱点 | 三源交叉 + `unknown` 时不动作 |
| 真机上动作被过场吞 | 中 | 校验失败率高 | 5s 尾闸 + 帧比对重试 |
| 状态机状态划分不合用 | 中 | 要改状态树 | S3 就能发现，改 `game_flow.py` 即可，不影响其它层 |
| 工作量超预期 | 中 | 拖期 | 每步可独立提交；S3 后可随时停 |

**回滚**：全部新代码在 `agent/` 包 + `scripts/run_agent.py`，不动现有 5 个 CLI。删掉这两个即可回到迁移前状态（`git revert` 分支即可）。

## 10. 需要确认的三件事

1. **决策层接什么**：内置一套规则策略（`policy.py` 250 行，能自己打但很笨），还是只留 `decide(info) -> actions` 注入点、由外部 Agent 提供（脚手架保持"视觉工具"定位）？
2. **真机验证谁来做**：S8 需要模拟器开着跑一局，我可以自动跑到 prep 结束并录屏取证，但"打得对不对"需要你判断。
3. **是否要 `dynamic_probe`**（逐格点详情卡拿羁绊/职业/攻距）：纯图色静态识别拿不到这三项，而父项目策略严重依赖羁绊。做的话 +1 天，不做则决策层只能做"经济 + 站位 + 装备"这类不依赖羁绊的规则。