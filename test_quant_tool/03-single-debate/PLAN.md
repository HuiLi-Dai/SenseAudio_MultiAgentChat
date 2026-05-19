# C2 分层学习型量化策略市场 SaaS：施工级实施方案

> 定位：面向个人量化学习者、半专业交易者与策略创作者，提供“内置策略 + 自定义策略 + 回测 + 模拟盘 + 实盘接入 + 策略市场”的分层 SaaS。商业化以订阅费、策略市场分成、专业功能增值为主；对外表达必须避免承诺“稳赚/保本/睡后收益”，改为“自动化执行、策略订阅收入、持续性产品收入”。

## 1) 技术架构

### 总体架构
采用前后端分离 + Python 量化引擎 + 任务队列 + 多租户 SaaS 架构。

- 前端：Next.js 14 + React 18 + TypeScript 5 + TailwindCSS 3 + Zustand
- 后端 API：Python 3.11 + FastAPI 0.110 + Pydantic v2
- 策略引擎：Python 3.11 + pandas 2.2 + numpy 1.26 + TA-Lib / pandas-ta + vectorbt 可选
- 数据库：PostgreSQL 15，存用户、策略、订单、订阅、回测记录
- 时序数据：ClickHouse 23 或 TimescaleDB，MVP 可先用 PostgreSQL 分区表
- 缓存/队列：Redis 7 + Celery 5.3
- 消息通知：Webhook + 企业微信/Telegram/邮件
- 部署：Docker Compose MVP；生产用 Kubernetes + GitHub Actions CI/CD
- 网关：Nginx / Traefik
- 支付：Stripe 国际版；国内可预留微信/支付宝服务商接口

### 核心服务
1. user-service：注册登录、权限、会员等级。
2. strategy-service：策略创建、版本管理、审核、上下架。
3. backtest-service：回测任务、指标计算、报告生成。
4. market-data-service：行情数据接入、清洗、存储。
5. trade-service：模拟盘/实盘订单、券商 API 适配。
6. marketplace-service：策略市场、订阅、分成结算。
7. risk-service：风控规则、限额、熔断、黑白名单。

## 2) 完整目录结构

```bash
quant-saas/
├── apps/
│   ├── web/                         # Next.js 前端
│   │   ├── app/
│   │   ├── components/
│   │   ├── lib/api.ts
│   │   ├── stores/
│   │   └── package.json
│   └── admin/                       # 管理后台，可 P1 实现
├── services/
│   ├── api/                         # FastAPI 主服务
│   │   ├── main.py
│   │   ├── routers/
│   │   ├── schemas/
│   │   ├── dependencies.py
│   │   └── config.py
│   ├── engine/                      # 策略与回测引擎
│   │   ├── base.py
│   │   ├── runner.py
│   │   ├── backtester.py
│   │   ├── indicators.py
│   │   └── builtins/
│   ├── workers/                     # Celery 异步任务
│   │   ├── celery_app.py
│   │   ├── backtest_tasks.py
│   │   └── data_tasks.py
│   └── adapters/                    # 数据源/交易所/券商适配
│       ├── binance.py
│       ├── ccxt_adapter.py
│       ├── alpaca.py
│       └── tushare.py
├── packages/
│   └── sdk/                         # 给策略作者使用的 Python SDK
├── migrations/
├── tests/
├── docker-compose.yml
├── .env.example
└── README.md
```

## 3) 核心模块拆解与接口签名

### 策略基类
```python
class StrategyBase:
    name: str
    version: str
    symbols: list[str]

    def init(self, context: dict) -> None: ...
    def on_bar(self, bar: dict, portfolio: dict) -> list[dict]: ...
    def risk_check(self, order: dict, portfolio: dict) -> bool: ...
```
职责：统一内置策略和用户自定义策略的执行规范。

### 回测模块
```python
def run_backtest(strategy_id: str, user_id: str, params: dict, start: str, end: str, capital: float) -> dict: ...
```
职责：读取历史行情，运行策略，输出收益率、最大回撤、夏普比率、胜率、交易明细。

### 策略市场模块
```python
def publish_strategy(strategy_id: str, creator_id: str, pricing: dict) -> dict: ...
def subscribe_strategy(user_id: str, strategy_id: str, plan_id: str) -> dict: ...
def settle_revenue(strategy_id: str, period: str) -> dict: ...
```
职责：支持策略审核、订阅、分成、下架、退款规则。

### 交易执行模块
```python
def place_order(user_id: str, broker: str, symbol: str, side: str, qty: float, order_type: str, price: float | None = None) -> dict: ...
def cancel_order(user_id: str, broker: str, order_id: str) -> dict: ...
def sync_positions(user_id: str, broker: str) -> list[dict]: ...
```
职责：对接模拟盘和实盘券商，所有实盘必须先经过 risk-service。

### 风控模块
```python
def validate_order(user_id: str, order: dict, portfolio: dict, rules: dict) -> tuple[bool, str]: ...
def trigger_circuit_breaker(user_id: str, reason: str) -> None: ...
```
职责：控制单笔仓位、日亏损、杠杆、频率、黑名单标的。

## 4) 内置策略库 5+ 个

1. **双均线趋势策略**
- 条件：MA20 上穿 MA60 买入；MA20 下穿 MA60 卖出。
- 止盈止损：止盈 12%，止损 5%，移动止损 3%。

2. **RSI 超买超卖策略**
- 条件：RSI14 < 30 买入；RSI14 > 70 卖出。
- 止盈止损：止盈 8%，止损 4%。

3. **布林带均值回归策略**
- 条件：价格跌破下轨买入，回到中轨止盈；突破上轨减仓。
- 止盈止损：止盈至中轨或 10%，止损 5%。

4. **MACD 趋势确认策略**
- 条件：DIF 上穿 DEA 且柱体转正买入；反向死叉卖出。
- 止盈止损：止盈 15%，止损 6%。

5. **网格交易策略**
- 条件：设定价格区间，按 1%-2% 网格低买高卖。
- 止盈止损：跌破区间下沿 5% 停止；总回撤超过 10% 熔断。

6. **动量轮动策略**
- 条件：每周选择过去 20 日涨幅排名前 N 的标的等权配置。
- 止盈止损：单标的止损 7%，组合最大回撤 12% 降仓。

## 5) 数据源接入

MVP 优先选择易接入、低成本数据源：
- 加密货币：CCXT SDK，支持 Binance、OKX、Bybit 等；先开放模拟盘和小范围实盘。
- 美股：Alpaca API，支持行情、模拟交易、实盘交易。
- A 股数据：Tushare / AkShare，用于学习、回测和研究展示；实盘交易需谨慎处理券商合规。

接口示例：
```python
class MarketDataAdapter:
    def fetch_ohlcv(self, symbol: str, timeframe: str, since: str, limit: int) -> list[dict]: ...
    def fetch_ticker(self, symbol: str) -> dict: ...
```

## 6) MVP 范围

### P0：必须上线
- 用户注册登录、会员权限。
- 内置策略 5 个以上。
- 历史回测、指标报告。
- 模拟盘交易。
- 策略参数可视化配置。
- 策略市场雏形：上架、订阅、评分。
- 基础风控：仓位、止损、日亏损限制。

### P1：增强商业闭环
- 策略作者后台、分成结算。
- 策略审核机制。
- 付费订阅套餐。
- 私域裂变邀请码。
- 多数据源行情对比。
- 实盘 API 白名单接入。

### P2：规模化
- AI 策略助手。
- 组合策略编排。
- 多租户机构版。
- 开放 SDK 与开发者生态。
- 风控报告、合规审计日志。

## 7) 启动步骤

```bash
# 1. 克隆项目
git clone https://github.com/your-org/quant-saas.git
cd quant-saas

# 2. 配置环境变量
cp .env.example .env

# 3. 启动基础设施
docker compose up -d postgres redis clickhouse

# 4. 安装后端依赖
cd services/api
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
alembic upgrade head
uvicorn main:app --reload --port 8000

# 5. 启动 worker
cd ../workers
celery -A celery_app worker -l info

# 6. 启动前端
cd ../../apps/web
pnpm install
pnpm dev

# 7. 运行测试
cd ../../
pytest tests/ -q
```

## 8) 风控合规要点

1. **禁止收益承诺**：页面、课程、销售话术不得使用“稳赚、保本、躺赚、保证睡后收益”等表达，只能描述工具能力和历史回测结果。
2. **回测与实盘隔离**：回测报告必须标注“历史表现不代表未来收益”，模拟盘默认开启，实盘需二次确认和风险测评。
3. **策略审核机制**：策略市场上架前检查夸大宣传、过高杠杆、马丁格尔、异常高频、黑名单资产等风险。
4. **用户适当性管理**：按新手、进阶、专业用户分层开放功能，新手默认不能开启高杠杆和自动实盘。
5. **审计与留痕**：订单、信号、参数修改、风险触发、收益展示全部记录，便于纠纷处理。

## 结论
先做 P0：学习型量化 SaaS + 内置策略 + 回测 + 模拟盘 + 策略市场雏形。不要一开始重仓实盘交易和复杂 AI，先验证用户是否愿意为“策略学习、参数化回测、订阅优秀策略”付费。真正的管道收益来自订阅制会员和策略市场分成，而不是对用户承诺交易收益。
