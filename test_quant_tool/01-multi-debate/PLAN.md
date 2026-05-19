# C2 量化工作台 SaaS + 策略市场：施工级落地实施方案

> 定位：面向个人量化爱好者、半专业交易者与小型投顾团队，提供「策略创建/回测/模拟盘/实盘接入/策略市场」一体化 SaaS。商业模式以订阅费 + 策略市场抽佣 + 高级数据/算力包为主。注意：产品宣传不能承诺“稳赚”“睡后收益”，应表述为“自动化执行与策略订阅收入”。

## 1) 技术架构

### 前端
- 语言：TypeScript 5.x
- 框架：Next.js 14.x + React 18.x
- UI：Ant Design 5.x + Tailwind CSS 3.x
- 图表：TradingView Lightweight Charts 4.x、ECharts 5.x
- 状态管理：Zustand 4.x
- 请求：TanStack Query 5.x + Axios 1.x

选型理由：Next.js 适合 SaaS 控制台、SEO 落地页和权限页面统一；Ant Design 提升后台搭建效率；TradingView 图表适合 K 线、指标叠加与回测可视化。

### 后端
- 语言：Python 3.11+
- API 框架：FastAPI 0.110+
- ORM：SQLAlchemy 2.x
- 任务队列：Celery 5.x
- 定时调度：APScheduler 3.x
- WebSocket：FastAPI WebSocket
- 策略执行：Python 沙箱化执行 + 受限 API

选型理由：Python 量化生态成熟，便于对接 pandas、numpy、TA-Lib、backtrader/vectorbt。FastAPI 性能足够，接口文档自动生成，适合快速迭代。

### 数据库与中间件
- 主库：PostgreSQL 15.x，存用户、策略、订单、订阅、权限、交易记录
- 时序数据：TimescaleDB 2.x，用于 K 线、Tick、指标数据
- 缓存：Redis 7.x，用于行情缓存、任务状态、限流
- 对象存储：MinIO 或 S3，存回测报告、日志文件、策略包
- 消息队列：Redis Broker 起步，后期可切 RabbitMQ/Kafka

### 外部依赖
- 支付：Stripe / Paddle；国内可预留微信支付、支付宝接口
- 通知：邮件 SMTP、企业微信/Telegram Bot、站内信
- 行情：Polygon.io、Twelve Data、Yahoo Finance、Binance API、ccxt
- 券商/交易所：Interactive Brokers、Alpaca、Binance、OKX；国内 A 股实盘需谨慎合规，MVP 先做行情与模拟盘。

## 2) 完整目录结构

```bash
quant-saas/
├── apps/
│   ├── web/
│   │   ├── app/
│   │   │   ├── dashboard/
│   │   │   ├── strategies/
│   │   │   ├── backtests/
│   │   │   ├── marketplace/
│   │   │   └── settings/
│   │   ├── components/
│   │   │   ├── charts/KlineChart.tsx
│   │   │   ├── strategy/StrategyEditor.tsx
│   │   │   └── backtest/BacktestReport.tsx
│   │   ├── lib/api.ts
│   │   └── package.json
│   └── api/
│       ├── app/
│       │   ├── main.py
│       │   ├── core/config.py
│       │   ├── core/security.py
│       │   ├── db/session.py
│       │   ├── models/
│       │   │   ├── user.py
│       │   │   ├── strategy.py
│       │   │   ├── backtest.py
│       │   │   ├── market_data.py
│       │   │   └── subscription.py
│       │   ├── schemas/
│       │   ├── routers/
│       │   │   ├── auth.py
│       │   │   ├── strategies.py
│       │   │   ├── backtests.py
│       │   │   ├── market.py
│       │   │   ├── marketplace.py
│       │   │   └── orders.py
│       │   ├── services/
│       │   │   ├── strategy_service.py
│       │   │   ├── backtest_engine.py
│       │   │   ├── risk_engine.py
│       │   │   ├── data_provider.py
│       │   │   ├── broker_gateway.py
│       │   │   └── billing_service.py
│       │   ├── strategies/builtins/
│       │   │   ├── ma_cross.py
│       │   │   ├── rsi_reversal.py
│       │   │   ├── boll_breakout.py
│       │   │   ├── macd_trend.py
│       │   │   └── grid_trading.py
│       │   ├── workers/tasks.py
│       │   └── tests/
│       └── pyproject.toml
├── infra/
│   ├── docker-compose.yml
│   ├── nginx.conf
│   └── migrations/
├── docs/
│   ├── api.md
│   ├── compliance.md
│   └── strategy-sdk.md
└── README.md
```

## 3) 核心模块拆解

### 用户与权限模块
职责：注册登录、JWT 鉴权、套餐权限、API Key 管理。
接口：
```python
def create_user(email: str, password: str) -> User: ...
def issue_token(user_id: str) -> str: ...
def check_permission(user_id: str, feature: str) -> bool: ...
```

### 策略模块
职责：创建自定义策略、保存参数、版本管理、上架策略市场。
接口：
```python
def create_strategy(user_id: str, name: str, code: str, params: dict) -> Strategy: ...
def validate_strategy_code(code: str) -> ValidationResult: ...
def publish_strategy(strategy_id: str, pricing: dict) -> MarketplaceItem: ...
```

### 回测引擎
职责：加载历史行情、执行策略、计算收益曲线、最大回撤、夏普比率、胜率。
接口：
```python
def run_backtest(strategy_id: str, symbol: str, start: str, end: str, capital: float) -> BacktestResult: ...
def calculate_metrics(equity_curve: list[float], trades: list[dict]) -> dict: ...
```

### 行情数据模块
职责：对接外部 API、清洗 K 线、缓存、落库。
接口：
```python
def fetch_ohlcv(symbol: str, timeframe: str, start: str, end: str) -> list[Bar]: ...
def sync_market_data(provider: str, symbols: list[str]) -> SyncReport: ...
```

### 风控模块
职责：仓位控制、最大亏损、黑名单标的、频率限制、异常熔断。
接口：
```python
def pre_trade_check(user_id: str, order: OrderIntent) -> RiskDecision: ...
def enforce_stop_loss(position: Position, price: float) -> OrderIntent | None: ...
```

### 交易网关模块
职责：统一封装模拟盘、券商、交易所接口。
接口：
```python
def place_order(account_id: str, symbol: str, side: str, qty: float, order_type: str) -> OrderResult: ...
def get_positions(account_id: str) -> list[Position]: ...
```

### 策略市场模块
职责：策略上架、订阅、分成、评分、退款与下架。
接口：
```python
def subscribe_strategy(user_id: str, strategy_id: str, plan_id: str) -> Subscription: ...
def calculate_revenue_share(strategy_id: str, period: str) -> RevenueReport: ...
```

## 4) 内置策略库

### 1. 双均线趋势策略 MA Cross
- 条件：短均线 MA20 上穿长均线 MA60 买入；MA20 下穿 MA60 卖出。
- 参数：short_window=20，long_window=60，position_pct=0.3。
- 止盈止损：单笔盈利 12% 止盈；亏损 6% 止损；最大持仓 30 天。

### 2. RSI 超卖反转策略
- 条件：RSI14 < 30 且价格站回 5 日均线买入；RSI14 > 70 或跌破买入价卖出。
- 参数：rsi_period=14，buy_threshold=30，sell_threshold=70。
- 止盈止损：止盈 10%；止损 5%；连续 3 次止损暂停该标的 7 天。

### 3. 布林带突破策略
- 条件：收盘价突破布林带上轨且成交量大于 20 日均量 1.5 倍买入。
- 参数：period=20，std=2，volume_multiplier=1.5。
- 止盈止损：移动止盈 8%；跌回中轨清仓；硬止损 5%。

### 4. MACD 趋势跟随策略
- 条件：DIF 上穿 DEA，且 MACD 柱由负转正买入；DIF 下穿 DEA 卖出。
- 参数：fast=12，slow=26，signal=9。
- 止盈止损：收益达到 15% 后启动 5% 回撤止盈；固定止损 7%。

### 5. 网格交易策略 Grid Trading
- 条件：在设定价格区间内，每下跌一个网格买入，每上涨一个网格卖出。
- 参数：lower_price，upper_price，grid_count=20，per_grid_capital。
- 止盈止损：跌破下边界 3% 停止补仓；总浮亏超过 12% 熔断；突破上边界全部止盈。

### 6. 动量轮动策略
- 条件：每周选择过去 20 日收益最高的前 N 个标的持有。
- 参数：lookback=20，top_n=3，rebalance=weekly。
- 止盈止损：单标的回撤 8% 卖出；组合最大回撤 15% 降仓 50%。

## 5) 数据源接入

MVP 建议优先支持美股与加密资产，减少国内证券实盘合规复杂度。

- 加密行情/交易：ccxt 4.x，对接 Binance、OKX、Bybit。
- 美股行情：Polygon.io / Twelve Data；低成本回测可用 yfinance 0.2.x。
- 回测数据集：日线、小时线、分钟线 OHLCV；字段包括 symbol、timestamp、open、high、low、close、volume。
- 数据落库：原始数据先入 TimescaleDB，前端查询走 Redis 缓存；定时任务每日/每小时增量同步。

## 6) MVP 范围

### P0 必做
1. 用户注册登录与套餐权限：支撑 SaaS 付费闭环。
2. 策略编辑器与参数化配置：允许用户创建、复制、调整策略。
3. 5 个内置策略：降低新手门槛，作为转化样板。
4. 回测引擎与报告：输出收益率、最大回撤、夏普、交易明细。
5. 行情数据接入：至少支持加密资产与美股日线/小时线。
6. 模拟盘：避免一开始碰实盘合规风险，同时验证留存。

### P1 重要
1. 策略市场：支持创作者上架、用户订阅、平台抽佣。
2. WebSocket 实时行情：增强专业感。
3. 风控模板：用户可配置最大仓位、单日亏损、止损规则。
4. 支付订阅：月付/年付/高级套餐。

### P2 可延后
1. 实盘交易：等合规、风控、用户规模成熟后接入。
2. AI 策略助手：辅助解释指标、生成策略模板。
3. 团队版/白标版：面向机构客户，提高客单价。

## 7) 启动步骤

```bash
# 1. 克隆项目
git clone git@github.com:your-org/quant-saas.git
cd quant-saas

# 2. 启动基础设施
cd infra
docker compose up -d postgres redis minio

# 3. 启动后端
cd ../apps/api
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
alembic upgrade head
uvicorn app.main:app --reload --port 8000

# 4. 启动 Celery Worker
celery -A app.workers.tasks worker -l info

# 5. 启动前端
cd ../web
pnpm install
pnpm dev

# 6. 测试
cd ../api
pytest
cd ../web
pnpm test
```

## 8) 风控合规要点

1. 禁止收益承诺：所有页面避免“稳赚、保本、睡后收益”等措辞，改为“自动化策略工具、历史回测不代表未来收益”。
2. 投资者适当性提示：用户首次使用需勾选风险声明，明确平台不构成投资建议。
3. 策略审核机制：上架策略必须展示历史回测区间、最大回撤、风险等级，禁止虚假宣传。
4. 实盘权限隔离：MVP 先做模拟盘；实盘交易必须接入更严格 KYC、API Key 加密和风控熔断。
5. 数据合规：明确行情数据授权范围，避免将未授权数据二次售卖。

## 最终建议

第一阶段不要贪大做全交易闭环，应先用“回测 + 模拟盘 + 内置策略 + 策略市场雏形”验证付费意愿。真正商业价值来自两端：一端让普通用户低门槛使用策略，另一端吸引策略作者持续上架并由平台抽佣。先卖工具订阅，再做策略市场，最后再谨慎开放实盘交易。
