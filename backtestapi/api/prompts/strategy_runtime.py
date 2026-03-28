"""Shared authoring rules for AI-generated strategies.

User code is loaded as ``BaseStrategy`` subclasses; at backtest time the loader
binds ``BaseStrategy`` to ``VnpyStrategyBase`` (vn.py ``CtaTemplate``). Prompts
must teach the model this contract so generated Python actually runs.
"""

from __future__ import annotations

# Appended to modification/optimization system prompts so the web copilot and
# LLM API use the same constraints as the Cursor vnpy-simple-strategy skill.
STRATEGY_AUTHORING_CONSTRAINTS_ZH = """
## 平台执行模型（违反则代码无法回测）

1. **唯一允许的导入**
   `from core.strategy.base import BaseStrategy, Bar`
   不要添加其他 import（除标准库 `typing` 若确实需要，但优先不写）。

2. **运行时**
   引擎会把你的类当作 **vn.py CTA 策略** 加载：基类名写 `BaseStrategy` 即可。
   **禁止** 在用户策略里写：`import vnpy`、`vnpy_ctastrategy`、`BarData` 或任何 `vnpy.*`。

3. **Bar 字段**（`on_bar(self, bar: Bar)`）
   使用 `bar.open`、`bar.high`、`bar.low`、`bar.close`、`bar.volume`、`bar.datetime`；金额可用 `bar.amount`。

4. **仅允许使用的实例 API**
   - `self.get_close_prices(n)` — 最近 n 日收盘价 `list[float]`
   - `self.get_bars(n)` — 最近 n 根 K 线
   - `self.position`、`self.cash`、`self.total_value`
   - `self.buy(price=..., quantity=...)` / `self.sell(price=..., quantity=...)`
   - `self.log("...")`
   不要使用 `self.cta_engine`、`self.pos` 等 vn.py 模板内部属性名，除非模板里已有且你能确认兼容。

5. **A 股整百股**
   手数必须为 100 的整数倍；建仓前 `quantity >= 100` 才可 `buy`。

6. **禁止的 import（与平台校验器一致）**
   `os`、`sys`、`subprocess`、`socket`、`pathlib`、`shutil`、`ctypes`，以及 **任何 vnpy 相关包**。

7. **指标与信号**
   没有预制指标库时，用 `get_close_prices` 在类内手写 `_sma` / `_ema` 等**纯函数**。
   **金叉/死叉**必须用 **上一根 bar 结束时的指标** 与 **包含当前 bar 收盘后的指标** 比较（与内置双均线模板同一模式），不要在未定义清楚时用同一根 bar 杜撰交叉。

8. **MACD（12, 26, 9）常用定义（用户提到 MACD 时遵循）**
   - EMA 递推：`alpha = 2/(span+1)`，`ema = alpha * x + (1-alpha) * ema_prev`
   - DIF = EMA12 − EMA26；DEA = EMA(DIF, 9)
   - **金叉**：上一根 DIF ≤ DEA 且当前根 DIF > DEA
   - **死叉**：上一根 DIF ≥ DEA 且当前根 DIF < DEA
   - 历史长度不足时 `return`，不交易。

9. **风控**
   须保留模板中的 `max_drawdown` 类属性及 `on_bar` 开头「最大回撤平仓」代码块（见用户消息中的模板）；不得删除或改成空逻辑。

10. **输出**
    只输出**一份完整可执行的策略源码**（从 import 到类定义结束）；不要 markdown 围栏、不要说明书放在代码里。
"""
