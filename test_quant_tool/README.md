# test_quant_tool — 6 chat 方案落地对照

本目录是把 SenseAudio_MultiAgentChat 跑出的 6 个量化交易工具方案**真实落地为可执行 Python 项目**的验证。

## 议题

> 我想做一个量化交易工具，给我分析一下可行性方案，需要能支持自定义交易策略，但系统内部要有内置的量化交易策略的，我想把这个工具用来售卖，要能实现睡后收益、管道收益…

## 6 个 chat 落地的项目

| 目录 | chat | 模式 | 最终方案 | 特色模块 |
|------|------|------|----------|---------|
| [01-multi-debate](01-multi-debate/) | 330c59ab0913 | 多模型 互怼 | **C2 量化工作台 SaaS + 策略市场** | `feature_marketplace.py` — 策略上架 + 订阅抽佣 |
| [02-single-research](02-single-research/) | 29a7a1a4d8b8 | 单模型 研讨 | **C2 B 端策略工厂 SaaS** | `feature_b2b.py` — 多租户白标 + 席位制 ARR |
| [03-single-debate](03-single-debate/) | 0ad873f8bb86 | 单模型 互怼 | **C2 分层学习型量化策略市场 SaaS** | `feature_learning.py` — 用户分层 + 课程→策略解锁漏斗 |
| [04-single-fast](04-single-fast/) | 7421a6495056 | 单模型 快速 | **C1 量化策略研究与风控 SaaS** | `feature_risk_dashboard.py` — 组合 VaR/相关性/集中度看板 |
| [05-multi-research](05-multi-research/) | cd3a2a6f11d8 | 多模型 研讨 | **C4 合规量化 IDE 工作台** | `feature_strategy_ide.py` — AST 安全校验 + 用户代码沙箱 |
| [06-multi-fast](06-multi-fast/) | 21749d72c162 | 多模型 快速 | **C1 散户订阅制量化 SaaS 与增长运营** | `feature_growth.py` — Cohort 漏斗 + 留存/流失指标 |

## 共用骨架 `common/`

- [`data.py`](common/data.py) — 合成 OHLCV 数据生成（几何布朗运动 + 周期项 + 多资产 profile）。无网络依赖。
- [`strategies.py`](common/strategies.py) — 6 个内置策略：双均线、RSI 反转、布林带突破、MACD、动量、海龟突破。
- [`backtest.py`](common/backtest.py) — 轻量事件驱动回测器：止盈止损 + 手续费 + 滑点 + 多空 + 完整指标（年化、夏普、回撤、胜率）。

## 跑通验证

每个目录都可独立运行：

```bash
cd /Users/daihuili.vendor/Desktop/work/3-project/skill/SenseAudio_MultiAgentChat
./.venv/bin/python3 test_quant_tool/01-multi-debate/main.py
./.venv/bin/python3 test_quant_tool/02-single-research/main.py
./.venv/bin/python3 test_quant_tool/03-single-debate/main.py
./.venv/bin/python3 test_quant_tool/04-single-fast/main.py
./.venv/bin/python3 test_quant_tool/05-multi-research/main.py
./.venv/bin/python3 test_quant_tool/06-multi-fast/main.py
```

每个 main.py 输出：
1. 项目身份头（chat / 模式 / 方案标题）
2. 合成数据准备（BTC/AAPL/SPY × 300 天）
3. 回测网格（策略 × 资产，输出收益、年化、夏普、回撤、笔数）
4. **特色模块演示**（每个 chat 的方案差异化体现）
5. `✓ 全流程跑通`

## 跟原方案 PLAN.md 的差距

原 PLAN.md 是首席秘书产出的施工级文档（Next.js + FastAPI + PostgreSQL + Celery + TimescaleDB 全栈 SaaS）。本目录的实际落地代码是**最小可跑通骨架**：

| 维度 | 原 PLAN | 实际落地 |
|------|---------|---------|
| 前端 | Next.js + TailwindCSS + ECharts | (无)，CLI 输出 |
| 后端 | FastAPI + Pydantic + SQLAlchemy | Python 直接 import 调用 |
| 数据库 | PostgreSQL + TimescaleDB | 内存数据 |
| 异步任务 | Celery + Redis | 同步调用 |
| 行情数据 | yfinance/AkShare/Tushare/ccxt | 合成数据（无网络） |
| 策略库 | TA-Lib + Backtrader | 自实现 numpy/pandas |
| 部署 | Docker Compose / K8s | 单命令 python 跑 |

留这份骨架的目的不是替代 SaaS 产品，是**验证 6 个不同 chat 产出的方案在产品差异化层面是否真的有差异**——结论看 main.py 输出的特色模块即可对照。
