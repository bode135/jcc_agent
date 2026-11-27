# 模拟器用例（测模拟器，不测实机）

这一组用例**只测 `sim/` 离线模拟器**本身的规则是否正确，不碰截图、不碰模拟器窗口、不加载 ONNX 模型，全部跑完不到 1 秒。

## 和其它自测的区别

| 位置 | 测什么 | 需要什么 |
|---|---|---|
| `tests/sim/`（本目录） | 模拟器的**规则**：三合一升星、阶段限制、动作是否被接受 | 只要 Python |
| `tools/selftest_recognize.py` | 识别层：YOLO / OCR / 血条 / 装备 | 权重 + 测试图 |
| `tools/selftest_extract.py` | 抽取层：结构化信息 | 测试图 |
| `tools/selftest_ops.py` | 操作层：点击/拖拽/复核 | 雷电模拟器窗口 |
| `tools/selftest_overlay.py` | 绘制层：框是否画对 | 测试图 |
| `tools/selftest_prompt.py` | 结构化文本 | 测试图 |

## 怎么跑

```bash
python -X utf8 -u tests/sim/test_star_up.py
python -X utf8 -u -m tests.sim.test_star_up        # 等价
```

也可以一键跑全部（含本目录）：

```bash
python -X utf8 -u tools/selfcheck.py --full
```

每条断言打印 `[OK]` / `[X]`，任一 `[X]` 退出码 1。

## 现有用例

| 文件 | 覆盖 | 条数 |
|---|---|---|
| `test_star_up.py` | 棋子三合一：3×一星→两星、9×一星→三星（递归）、场上优先、不同名不合、走 `_op_buy` 真链路 | 14 |
| `test_star_phase.py` | 三合一的阶段规则：战斗阶段场上锁定 / 战斗阶段备席内能合 / 准备阶段跨场合成 / 递归到三星 | 7 |

## 为什么这些必须单独测

三合一升星是**递归状态机**，出错时通常不抛异常，而是：

- 「少合一次」—— 一星合出两星后不再往上合（变量遮蔽的典型症状）
- 「多占一格」—— 删牌删在了临时对象上，备席占用数虚高

这两种都不会让程序崩，只会让策略评分莫名其妙变低。所以要用断言把**张数、星级、备席占用格数**逐项钉住。

## 加新用例

1. 在本目录新建 `test_<主题>.py`，照抄现有文件头部（`ROOT = parents[2]` + `_bootstrap()`）
2. 用 `check(cond, "断言名", "实际值")` 写断言，失败时记进 `_fails`
3. 结尾 `sys.exit(1 if _fails else 0)`
4. 在 `tools/selfcheck.py` 的 `SELFTESTS` 里加一行 `("tests.sim.test_xxx", ["-m"])`
5. 本表补一行