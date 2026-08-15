# quant_life

A股量化学习项目。目前包含紫金矿业（`601899.XSHG`）MACD 绿柱扩大反转策略。

## 策略规则

使用标准 MACD 参数 `12, 26, 9`，柱值定义为：

```text
MACD柱 = 2 × (DIF - DEA)
```

交易规则：

- MACD 柱连续3个交易日为负，并且一天比一天更负：下一交易日开盘全仓买入；
- MACD 柱从非正值转为正值：下一交易日开盘全部卖出；
- 已持仓时不重复买入；
- 交易按100股整数手执行。

回测计入0.03%佣金（最低5元）、卖出0.05%印花税和0.1%滑点。所有信号只使用当日及以前的数据，并在下一交易日执行。

## 环境

建议使用 Python 3.11 或更新版本：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

RQData 需要单独配置有效授权。不要把本地授权或账号信息提交到仓库。

## 运行

```powershell
.\.venv\Scripts\python.exe .\research\02_zijin_macd_histogram.py
```

默认回测时间为2024-01-01至2026-08-15，也可以覆盖参数：

```powershell
.\.venv\Scripts\python.exe .\research\02_zijin_macd_histogram.py `
  --start 2024-01-01 `
  --end 2026-08-15 `
  --initial-cash 100000 `
  --expanding-days 3
```

生成的交易记录、每日净值、汇总和图表位于 `reports/`，该目录默认不提交Git。

## 当前历史结果

在紫金矿业2024-01-01至2026-08-14的数据上，默认参数得到18笔完整交易、63.97%总收益和24.59%最大回撤。历史表现不代表未来收益，本项目仅用于量化学习和策略验证。
