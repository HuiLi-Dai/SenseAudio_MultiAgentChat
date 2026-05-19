# C1 最终方案：散户订阅制量化 SaaS 与增长运营落地施工文档

## 0. 产品定位
做一个面向个人投资者的量化交易工具：用户可订阅 SaaS，使用内置策略进行回测、模拟盘、信号提醒，也支持自定义策略。商业模式以月/年订阅为主，后续扩展策略商城和机构白标。注意：产品应定位为“量化研究、回测、信号辅助与风控工具”，不承诺收益，不代客理财，不默认自动实盘交易。

---

## 1. 技术架构

### 前端
- 框架：Next.js 14.x + React 18.x + TypeScript 5.x
- UI：Ant Design 5.x + TailwindCSS 3.x
- 图表：ECharts 5.x、Lightweight Charts 4.x
- 状态管理：Zustand 4.x
- 选型理由：Next.js 利于 SEO 和落地页转化，React 生态成熟，Ant Design 提升后台类产品开发效率，Lightweight Charts 适合 K 线与交易信号展示。

### 后端
- 语言：Python 3.11
- Web 框架：FastAPI 0.110.x
- 异步任务：Celery 5.3.x + Redis 7.x
- 策略与回测：Backtrader 1.9.x、Pandas 2.2.x、NumPy 1.26.x、TA-Lib 0.4.x
- API 文档：OpenAPI / Swagger
- 选型理由：Python 是量化生态首选，FastAPI 性能与工程化兼顾，Celery 适合回测任务、行情同步、信号计算等异步任务。

### 数据库与存储
- 主库：PostgreSQL 15.x
- 时序/行情扩展：TimescaleDB 2.x
- 缓存：Redis 7.x
- 对象存储：阿里云 OSS / AWS S3，用于存储回测报告、导出文件、日志归档
- 选型理由：PostgreSQL 可靠，TimescaleDB 适合行情 K 线数据，Redis 支持缓存、任务队列和限流。

### 外部依赖
- 行情：Tushare Pro、AkShare、BaoStock；美股/加密可预留 Polygon.io、Alpaca、Binance API
- 支付：Stripe / Paddle；中国市场可接入微信支付、支付宝
- 登录：手机号验证码、微信扫码、邮箱登录
- 通知：企业微信机器人、邮件、短信、App Push 预留

---

## 2. 项目目录结构

```bash
quant-saas/
├── apps/
│   ├── web/                         # Next.js 前端
│   │   ├── app/
│   │   │   ├── dashboard/
│   │   │   ├── strategies/
│   │   │   ├── backtests/
│   │   │   ├── billing/
│   │   │   └── login/
│   │   ├── components/
│   │   │   ├── charts/KLineChart.tsx
│   │   │   ├── strategy/StrategyEditor.tsx
│   │   │   └── backtest/BacktestReport.tsx
│   │   ├── lib/api.ts
│   │   └── package.json
│   └── api/                         # FastAPI 后端
│       ├── main.py
│       ├── core/
│       │   ├── config.py
│       │   ├── security.py
│       │   └── limiter.py
│       ├── modules/
│       │   ├── auth/
│       │   ├── users/
│       │   ├── market_data/
│       │   ├── strategies/
│       │   ├── backtest/
│       │   ├── signals/
│       │   ├── billing/
│       │   └── risk/
│       ├── strategies_builtin/
│       │   ├── ma_cross.py
│       │   ├── rsi_reversal.py
│       │   ├── boll_breakout.py
│       │   ├── momentum_rotation.py
│       │   └── grid_trading.py
│       ├── workers/
│       │   ├── celery_app.py
│       │   ├── tasks_backtest.py
│       │   └── tasks_market_sync.py
│       └── tests/
├── packages/
│   └── shared-types/
├── docker-compose.yml
├── pyproject.toml
├── .env.example
└── README.md
```

---

## 3. 核心模块拆解

### 3.1 用户与订阅模块
职责：注册登录、会员等级、权益控制、支付回调。输入为用户信息、订单信息；输出为 JWT、订阅状态、权限结果。

关键接口：
```python
POST /api/auth/login
GET /api/users/me
POST /api/billing/create-checkout-session
POST /api/billing/webhook
```

### 3.2 行情数据模块
职责：拉取、清洗、存储日线/分钟线行情。输入为 symbol、周期、日期范围；输出为标准 OHLCV 数据。

关键签名：
```python
def fetch_bars(symbol: str, timeframe: str, start: date, end: date) -> list[Bar]
def normalize_bars(raw: list[dict]) -> list[Bar]
```

### 3.3 策略引擎模块
职责：加载内置策略与用户自定义策略，统一执行信号计算。输入为策略参数、行情数据；输出为买卖信号、仓位建议。

关键签名：
```python
class BaseStrategy:
    def generate_signals(self, bars: pd.DataFrame, params: dict) -> pd.DataFrame: ...
```

### 3.4 回测模块
职责：执行历史回测，计算收益率、最大回撤、夏普比率、胜率、交易明细。输入为策略、标的、时间范围、初始资金；输出为报告。

关键接口：
```python
POST /api/backtests
GET /api/backtests/{id}
```

### 3.5 风控模块
职责：限制单票仓位、总仓位、止损止盈、黑名单标的、异常波动保护。输出为是否允许交易或信号降级。

关键签名：
```python
def validate_signal(signal: Signal, portfolio: Portfolio, rules: RiskRules) -> RiskDecision
```

### 3.6 信号提醒模块
职责：按订阅权限推送每日/盘中策略信号。输入为策略信号；输出为站内通知、邮件、企业微信提醒。

---

## 4. 内置策略库

### 4.1 双均线趋势策略
触发条件：短期均线上穿长期均线买入，下穿卖出。参数：short_window=20，long_window=60。止盈止损：单笔盈利 15% 止盈，亏损 8% 止损；最大持仓 30%。

### 4.2 RSI 超卖反转策略
触发条件：RSI 低于 30 且次日回升买入；RSI 高于 70 卖出。参数：rsi_period=14，buy_threshold=30，sell_threshold=70。止盈止损：盈利 10% 止盈，亏损 6% 止损。

### 4.3 布林带突破策略
触发条件：收盘价突破上轨且成交量放大 1.5 倍买入；跌破中轨卖出。参数：period=20，std=2，volume_factor=1.5。止盈止损：移动止盈 8%，固定止损 5%。

### 4.4 动量轮动策略
触发条件：每周/月计算候选池近 20 日或 60 日收益率，买入排名前 N 的标的。参数：lookback=60，top_n=3，rebalance=weekly。止盈止损：单标的最大仓位 20%，组合最大回撤 12% 时降低仓位。

### 4.5 网格交易策略
触发条件：在设定价格区间内每下跌一格买入、上涨一格卖出。参数：lower_price、upper_price、grid_count=10、capital_per_grid。止盈止损：跌破下边界 3% 停止补仓，突破上边界清仓或暂停。

---

## 5. 数据源接入

### 国内市场
- Tushare Pro：适合稳定获取 A 股日线、财务、指数数据。
- AkShare：免费覆盖广，适合 MVP 阶段补充数据。
- BaoStock：可用于 A 股历史 K 线回测数据。

### 回测数据集
MVP 阶段优先支持 A 股日线级别：沪深 300、中证 500、创业板指及用户自选股池。数据字段包括 open、high、low、close、volume、amount、adjust_factor。后续再支持分钟线和实时行情。

---

## 6. MVP 范围

### P0 必做
1. 用户注册登录与订阅权限：支持免费、专业版、旗舰版，控制回测次数、策略数量、导出权限。  
2. 行情同步与 K 线展示：支持 A 股日线数据，用户可查看标的走势与信号点。  
3. 内置 5 个策略：可配置参数，可直接回测。  
4. 回测报告：展示收益曲线、最大回撤、胜率、交易明细。  
5. 风控规则：仓位限制、止盈止损、回撤保护，避免用户误解为稳赚工具。  
6. 支付订阅：完成闭环变现。

### P1 重要
1. 自定义策略编辑器：允许用户通过模板或 Python 子集配置策略。  
2. 信号提醒：每日收盘后推送策略信号。  
3. 策略参数优化：网格搜索寻找较优参数，但必须提示过拟合风险。  
4. 邀请返佣：支持渠道分销，形成低成本增长。

### P2 可延后
1. 实盘交易接口：合规风险高，先不做默认上线。  
2. 策略市场：等用户与策略供给成熟后再做。  
3. 机构白标：作为第二增长曲线。  
4. App 客户端：先用 Web/H5 验证付费。

---

## 7. 启动步骤

```bash
# 1. 克隆项目
git clone git@github.com:your-org/quant-saas.git
cd quant-saas

# 2. 启动数据库与 Redis
docker compose up -d postgres redis

# 3. 后端安装
cd apps/api
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn main:app --reload --port 8000

# 4. Celery worker
celery -A workers.celery_app worker -l info

# 5. 前端安装
cd ../web
pnpm install
pnpm dev

# 6. 测试
cd ../api
pytest tests -q
cd ../web
pnpm test
```

---

## 8. 风控与合规要点

1. 不承诺收益：所有页面必须标注“历史回测不代表未来表现，工具仅供研究参考”。避免使用稳赚、睡后收益保证、保本等表述。  
2. 不默认代客交易：MVP 只提供回测、模拟和信号提醒，不直接托管用户资金，不替用户下单。  
3. 风险测评与适当性提示：用户首次使用前完成风险确认，展示最大回撤、亏损概率和策略失效风险。  
4. 数据授权合规：行情数据必须确认商用授权，避免用免费源直接商业化售卖。  
5. 策略隔离：用户自定义策略运行在沙箱中，限制文件、网络和系统调用，防止安全风险。

最终建议：先按 C1 做标准化订阅 SaaS，P0 在 8-10 周内完成，验证付费转化与留存；当月付费用户超过 500、续费率超过 50% 后，再考虑策略市场 C2 或机构白标 C3。
