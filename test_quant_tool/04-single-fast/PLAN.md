# 量化策略研究与风控 SaaS 落地实施方案

本方案基于群内共识 C1：量化策略研究与风控 SaaS。定位不是承诺稳赚或代客操盘，而是提供策略回测、风险评估、组合监控、策略模板和订阅制工具，商业模式以 SaaS 订阅为主，可叠加高级数据包、策略模板市场、机构版席位费。

## 1. 技术架构

### 前端
- 语言：TypeScript 5.x
- 框架：Next.js 14.x + React 18.x
- UI：Tailwind CSS 3.4.x + shadcn/ui + ECharts 5.x
- 状态管理：Zustand 4.x
- 请求层：TanStack Query 5.x + Axios 1.x

选型理由：Next.js 适合 SaaS 控制台、登录态、SEO 与权限页；ECharts 适合收益曲线、回撤、持仓、风险热力图；TanStack Query 方便处理行情和回测任务的异步状态。

### 后端
- 语言：Python 3.11.x
- API 框架：FastAPI 0.115.x
- 数据校验：Pydantic 2.x
- ORM：SQLAlchemy 2.x + Alembic 1.13.x
- 异步任务：Celery 5.4.x
- 缓存/队列：Redis 7.x
- 回测计算：pandas 2.2.x、numpy 2.x、vectorbt 0.26.x、backtesting.py 0.3.x
- 行情接入：ccxt 4.x、AkShare 1.14.x、yfinance 0.2.x

选型理由：Python 金融生态成熟，FastAPI 开发效率高，Celery 适合长耗时回测任务，vectorbt 适合向量化回测，backtesting.py 适合策略原型验证。

### 数据库
- 主库：PostgreSQL 16.x
- 时序扩展：TimescaleDB 2.15.x
- 对象存储：S3 兼容存储，MinIO 2024.x 或云厂商 OSS/COS

选型理由：PostgreSQL 负责用户、订阅、策略、任务、权限；TimescaleDB 存储 K 线与指标时序数据；对象存储保存回测报告、导出文件和大规模历史数据快照。

### 外部依赖
- 支付：Stripe 或 Paddle；国内可接入微信支付/支付宝企业版
- 登录：邮箱验证码、OAuth2，可后续接企业微信/飞书
- 监控：Prometheus + Grafana + Sentry
- 部署：Docker Compose 起步，后续 Kubernetes

## 2. 目录结构

```text
quant-risk-saas/
  apps/
    web/
      app/
        dashboard/
        strategies/
        backtests/
        risk/
        billing/
      components/
      lib/
      hooks/
      package.json
  services/
    api/
      app/
        main.py
        core/
          config.py
          security.py
          permissions.py
        api/
          v1/
            auth.py
            strategies.py
            backtests.py
            market_data.py
            risk.py
            billing.py
        models/
          user.py
          strategy.py
          backtest.py
          market.py
          subscription.py
        schemas/
          strategy.py
          backtest.py
          risk.py
        services/
          strategy_service.py
          backtest_service.py
          risk_service.py
          data_service.py
          billing_service.py
        engines/
          strategy_base.py
          builtin_strategies.py
          backtest_engine.py
          metrics.py
        workers/
          celery_app.py
          tasks.py
        db/
          session.py
          migrations/
      tests/
  infra/
    docker-compose.yml
    nginx.conf
    prometheus.yml
  scripts/
    seed_builtin_strategies.py
    fetch_history_data.py
  README.md
```

## 3. 核心模块拆解

### 策略管理模块
职责：管理内置策略、自定义策略、参数模板、版本发布。
输入：策略代码、参数、标的、周期、用户权限。
输出：策略详情、参数校验结果、可执行策略配置。
关键接口：
```python
def create_strategy(user_id: int, payload: StrategyCreate) -> StrategyDTO
def validate_strategy_params(strategy_id: int, params: dict) -> ValidationResult
def list_builtin_strategies() -> list[StrategyDTO]
```

### 回测引擎模块
职责：按标的、周期、手续费、滑点、参数执行回测。
输入：strategy_id、symbol、timeframe、start/end、capital、fee、slippage。
输出：收益曲线、交易记录、指标报告、风险评分。
关键接口：
```python
def submit_backtest(user_id: int, req: BacktestRequest) -> BacktestJobDTO
def run_backtest(job_id: int) -> BacktestResultDTO
def get_backtest_report(job_id: int) -> BacktestReportDTO
```

### 风控评分模块
职责：计算最大回撤、夏普、胜率、盈亏比、波动率、连续亏损、仓位风险。
输入：equity_curve、trades、benchmark。
输出：RiskScore、风险解释、优化建议。
关键接口：
```python
def calculate_metrics(equity_curve: DataFrame, trades: DataFrame) -> MetricsDTO
def generate_risk_score(metrics: MetricsDTO) -> RiskScoreDTO
```

### 行情数据模块
职责：拉取、清洗、缓存股票/ETF/加密资产行情。
输入：数据源、symbol、timeframe、日期区间。
输出：标准 OHLCV 数据。
关键接口：
```python
def fetch_ohlcv(source: str, symbol: str, timeframe: str, start: str, end: str) -> DataFrame
def sync_market_data(symbols: list[str], timeframe: str) -> SyncResult
```

### 订阅与权限模块
职责：套餐、席位、调用次数、策略库权限、导出权限。
输入：user_id、plan、payment_event。
输出：用户权益、账单状态。
关键接口：
```python
def get_entitlements(user_id: int) -> EntitlementDTO
def handle_payment_webhook(event: PaymentEvent) -> None
```

## 4. 内置策略库

1. 双均线趋势策略
- 触发条件：短均线上穿长均线买入，下穿卖出。
- 参数：fast_ma=20，slow_ma=60，timeframe=1d。
- 止盈止损：固定止损 8%，移动止盈回撤 10%。

2. RSI 超卖反弹策略
- 触发条件：RSI14 低于 30 买入，高于 70 或跌破入场价止损卖出。
- 参数：rsi_period=14，buy_threshold=30，sell_threshold=70。
- 止盈止损：止盈 12%，止损 6%。

3. 布林带均值回归策略
- 触发条件：收盘价跌破下轨买入，回到中轨或上轨卖出。
- 参数：period=20，std=2。
- 止盈止损：止盈 8%，止损 5%，超过 10 根 K 线未回归强制退出。

4. 动量突破策略
- 触发条件：价格突破过去 N 日最高价且成交量放大。
- 参数：lookback=55，volume_multiplier=1.5。
- 止盈止损：ATR 3 倍移动止损，单笔最大亏损 2% 账户权益。

5. ETF 轮动策略
- 触发条件：每周/月计算候选 ETF 近 60 日动量，持有排名前 1-3 个。
- 参数：lookback=60，rebalance=weekly，top_n=2。
- 止盈止损：组合最大回撤 10% 降仓，单 ETF 跌破 20 日均线剔除。

6. 网格风控模拟策略
- 触发条件：在设定价格区间内分层买入卖出。
- 参数：grid_count=10，range_low，range_high，capital_per_grid。
- 止盈止损：跌破区间下沿 3% 停止加仓，组合亏损达 12% 清仓。

## 5. 数据源接入

### 行情来源
- 加密资产：ccxt 接 Binance、OKX 等交易所公开 K 线。
- 美股/ETF：yfinance 用于 MVP 级别验证，商业化后换 Polygon.io、Tiingo、IEX Cloud。
- A 股/ETF：AkShare 用于研究演示，商业化需采购合规授权数据源，如 Wind、同花顺 iFinD、聚源等。

### 回测数据集
- MVP：日线 OHLCV，覆盖近 3-5 年 ETF、指数、主流加密资产。
- 增强版：分钟级数据、复权因子、分红、停牌、交易日历、手续费模型。
- 存储规范：统一字段 timestamp、symbol、open、high、low、close、volume、source、adjust_type。

## 6. MVP 范围

### P0 必做
- 用户注册登录：支持邮箱登录和基础权限控制，是 SaaS 收费的基础。
- 内置策略库：至少上线 5 个可配置策略，让用户无需写代码即可体验。
- 回测任务系统：支持提交、排队、执行、查看报告，是核心价值交付。
- 风险报告：展示收益率、最大回撤、夏普、胜率、交易明细，强化合规定位。
- 订阅套餐：区分免费版、专业版、团队版，限制回测次数、策略数量和导出权限。

### P1 重要
- 自定义策略编辑器：允许用户用受限 DSL 或 Python 模板配置策略。
- 报告导出：支持 PDF/CSV，便于投顾、研究员和社群客户传播。
- 组合监控：支持多个策略组合的风险汇总和净值曲线。
- 模板市场：官方或认证作者发布策略模板，形成管道收入。

### P2 可延后
- 实盘交易接口：合规风险高，建议后置，并默认只做模拟盘或用户自托管。
- AI 策略解释：用 LLM 解释回测结果和风险，但不能给确定性收益承诺。
- 移动端 App：初期用响应式 Web 足够，等留存稳定后再开发。

## 7. 启动步骤

```bash
# 克隆项目
git clone <repo_url>
cd quant-risk-saas

# 启动基础设施
cd infra
docker compose up -d postgres redis minio

# 后端安装
cd ../services/api
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
alembic upgrade head
python ../../scripts/seed_builtin_strategies.py
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

# 启动 Celery
celery -A app.workers.celery_app worker -l info

# 前端安装
cd ../../apps/web
pnpm install
pnpm dev

# 测试
cd ../../services/api
pytest
cd ../../apps/web
pnpm test
```

## 8. 风控/合规要点

1. 明确产品定位：只提供研究、回测、风控和教育工具，不承诺收益，不代客理财，不默认提供自动下单。
2. 收益展示合规：所有策略报告必须标注历史回测不代表未来收益，并展示最大回撤、亏损区间、手续费与滑点假设。
3. 权限与数据合规：商业化行情必须采购授权数据源，不能将个人免费接口包装为商业数据服务。
4. 策略审核机制：用户发布到模板市场前必须经过风控评分、极端行情测试和敏感文案审核。
5. 防止误导营销：禁止使用稳赚、睡后暴富、保本收益等表述，对外应表达为提升研究效率和风险识别能力。

## 商业落地建议

首版不要做实盘交易机器人，而要做量化策略研究与风控 SaaS。收费路径为免费试用吸引用户，专业版订阅提升回测次数和策略模板，团队版提供多人协作与数据权限，后续通过策略模板市场、数据包、机构私有化部署形成持续收入。这样既能接近用户想要的管道收益，又能把合规和交付风险控制在可承受范围内。
