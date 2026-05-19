# C4 合规量化 IDE 工作台：施工级实施方案

> 既定方向：不做“荐股/代客理财/收益承诺”，而做**合规量化 IDE 工作台**。核心商业模式是开发者订阅、数据/算力分层、策略模板市场与企业版私有化，卖的是工具能力，不卖收益结果。

## 1) 技术架构

### 总体架构

采用前后端分离 + 策略沙箱执行 + 数据源适配器 + 回测引擎 + 订阅计费的 SaaS 架构。

- 前端：Web IDE、策略编辑器、回测面板、图表可视化、账户中心
- 后端：用户权限、策略管理、回测任务、数据服务、计费订阅、审计合规
- 策略运行层：独立 Python 沙箱，限制网络、文件、CPU、内存与执行时间
- 数据层：行情数据、因子数据、回测结果、用户策略、审计日志
- 部署层：Docker Compose 起步，后续迁移 Kubernetes

### 推荐技术栈

**前端**
- Node.js 20 LTS
- React 18 + TypeScript 5
- Vite 5
- Ant Design 5
- Monaco Editor：策略代码编辑器
- ECharts 5：K线、净值曲线、回撤曲线
- Zustand：轻量状态管理

**后端**
- Python 3.11
- FastAPI 0.110+
- Pydantic v2
- SQLAlchemy 2.x
- Celery 5 + Redis 7：异步回测任务
- PostgreSQL 15：主业务库
- TimescaleDB：行情时序数据扩展
- MinIO：回测报告、日志、导出文件存储

**策略执行与回测**
- pandas 2.x
- numpy 1.26+
- vectorbt / backtrader 二选一，MVP 推荐 backtrader，更易理解
- RestrictedPython / 自研沙箱限制
- Docker 隔离执行环境

**运维与监控**
- Docker Compose
- Nginx
- Prometheus + Grafana
- Sentry
- GitHub Actions CI/CD

---

## 2) 完整目录结构

```bash
quant-ide-saas/
├── frontend/
│   ├── src/
│   │   ├── api/
│   │   ├── components/
│   │   ├── pages/
│   │   │   ├── Dashboard/
│   │   │   ├── StrategyEditor/
│   │   │   ├── BacktestReport/
│   │   │   ├── DataCenter/
│   │   │   └── Billing/
│   │   ├── stores/
│   │   ├── utils/
│   │   └── main.tsx
│   ├── package.json
│   └── vite.config.ts
├── backend/
│   ├── app/
│   │   ├── api/
│   │   │   ├── auth.py
│   │   │   ├── strategies.py
│   │   │   ├── backtests.py
│   │   │   ├── market_data.py
│   │   │   └── billing.py
│   │   ├── core/
│   │   │   ├── config.py
│   │   │   ├── security.py
│   │   │   └── compliance.py
│   │   ├── models/
│   │   ├── schemas/
│   │   ├── services/
│   │   │   ├── strategy_service.py
│   │   │   ├── backtest_service.py
│   │   │   ├── data_service.py
│   │   │   └── billing_service.py
│   │   ├── workers/
│   │   │   └── backtest_worker.py
│   │   └── main.py
│   ├── tests/
│   └── requirements.txt
├── strategy_runtime/
│   ├── sandbox.py
│   ├── executor.py
│   ├── templates/
│   └── requirements.txt
├── docker-compose.yml
├── nginx.conf
└── README.md
```

---

## 3) 核心模块拆解

### 用户与权限模块

职责：注册、登录、套餐权限、API Key、企业空间。

```python
def create_user(email: str, password: str) -> User: ...
def authenticate(email: str, password: str) -> str: ...
def check_plan_limit(user_id: int, feature: str) -> bool: ...
```

### 策略管理模块

职责：保存策略代码、版本管理、模板克隆、发布到内部策略库。

```python
def create_strategy(user_id: int, name: str, code: str) -> Strategy: ...
def update_strategy(strategy_id: int, code: str) -> StrategyVersion: ...
def list_strategies(user_id: int) -> list[Strategy]: ...
def clone_template(user_id: int, template_id: str) -> Strategy: ...
```

### 回测引擎模块

职责：接收策略、标的、周期、资金、手续费参数，异步执行并生成报告。

```python
def submit_backtest(strategy_id: int, params: BacktestParams) -> str: ...
def run_backtest_job(job_id: str) -> BacktestResult: ...
def get_backtest_report(job_id: str) -> BacktestReport: ...
```

### 数据服务模块

职责：统一封装行情、财务、指数、ETF、期货等数据源。

```python
def get_bars(symbol: str, start: str, end: str, interval: str) -> DataFrame: ...
def get_fundamentals(symbol: str, fields: list[str]) -> dict: ...
def sync_market_data(source: str, symbols: list[str]) -> None: ...
```

### 合规模块

职责：敏感词检测、收益承诺拦截、策略发布审核、审计日志。

```python
def scan_strategy_description(text: str) -> ComplianceResult: ...
def block_profit_promise(text: str) -> bool: ...
def write_audit_log(user_id: int, action: str, payload: dict) -> None: ...
```

---

## 4) 内置策略库 5+ 个

> 所有策略作为“学习模板/回测模板”，默认不提供实盘推荐，不承诺收益。

### 1. 双均线趋势策略

- 条件：MA20 上穿 MA60 买入；MA20 下穿 MA60 卖出
- 止盈：收益达到 15% 分批止盈
- 止损：跌破买入价 8% 或 MA20 下穿 MA60

### 2. RSI 超卖反弹策略

- 条件：RSI(14) < 30 且次日放量阳线买入
- 止盈：RSI > 70 或收益达到 10%
- 止损：亏损 5% 或 RSI 持续低于 25 超过 3 日

### 3. 布林带均值回归策略

- 条件：收盘价跌破下轨后重新站回下轨买入
- 止盈：价格触及中轨或上轨
- 止损：再次跌破下轨且亏损超过 6%

### 4. 动量轮动策略

- 条件：从 ETF 池中选择近 20 日涨幅排名前 2 的标的
- 止盈：排名跌出前 4 或收益达到 12%
- 止损：单标的回撤超过 7%

### 5. 突破放量策略

- 条件：收盘价突破近 60 日新高，成交量大于 20 日均量 1.5 倍
- 止盈：收益达到 18% 或跌破 10 日均线
- 止损：亏损 8%

### 6. 低波红利筛选策略

- 条件：股息率、低波动率、盈利稳定性多因子排序
- 止盈：季度调仓时排名跌出前 30%
- 止损：基本面指标恶化或回撤超过 10%

---

## 5) 数据源接入

### MVP 数据源

- AkShare：免费中文金融数据，适合 MVP 验证
- Tushare Pro：A 股行情、财务、指数数据，需要 Token
- yfinance：海外股票/ETF 数据

### 接入方式

```python
class MarketDataProvider:
    def get_bars(self, symbol: str, start: str, end: str, interval: str): ...

class AkshareProvider(MarketDataProvider): ...
class TushareProvider(MarketDataProvider): ...
class YahooProvider(MarketDataProvider): ...
```

### 商业化数据源

后续接入 Wind、聚宽、掘金量化、交易所授权数据。免费版使用延迟数据，高级版使用更高频、更长历史、更完整因子库。

---

## 6) MVP 范围

### P0：必须上线

- 用户注册登录
- 策略代码编辑器
- 5 个内置策略模板
- 日线级回测
- 回测报告：收益、最大回撤、夏普比率、胜率、交易明细
- AkShare/Tushare 数据接入
- 套餐权限限制
- 合规免责声明与敏感词拦截

### P1：增强付费能力

- 策略版本管理
- 参数优化
- 多资产回测
- 自定义因子
- 报告导出 PDF
- 团队协作空间
- 微信生态内容引流页

### P2：商业壁垒

- 策略市场，但必须审核文案与风险描述
- 企业私有化部署
- 高级数据源
- 云端算力包
- AI 策略解释与代码辅助
- 模拟盘，不直接接入实盘交易

---

## 7) 启动步骤

### 安装

```bash
git clone https://github.com/your-org/quant-ide-saas.git
cd quant-ide-saas
```

### 启动基础服务

```bash
docker compose up -d postgres redis minio
```

### 后端

```bash
cd backend
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

### Worker

```bash
cd backend
celery -A app.workers.backtest_worker worker -l info
```

### 前端

```bash
cd frontend
npm install
npm run dev
```

### 测试

```bash
cd backend
pytest tests -v

cd frontend
npm run test
```

---

## 8) 风控合规要点

1. **禁止收益承诺**：全站文案不得出现“稳赚、睡后收益保证、保本、内部信号、躺赚”等表述。商业表达应改为“工具订阅、数据服务、回测研究效率提升”。

2. **不提供个股买卖建议**：内置策略只能作为模板和教学案例，不能直接输出“买入某股票/明日必涨”等结论。用户自定义策略的结果必须标注“历史回测不代表未来收益”。

3. **策略市场强审核**：若开放策略市场，必须审核策略标题、描述、收益展示方式。只允许展示回测指标，不允许包装成投资建议或理财产品。

4. **实盘交易谨慎处理**：MVP 阶段不接券商实盘接口，只做研究、回测、模拟盘。若后续接入，必须引入资质审查、用户风险测评、交易确认与监管合规方案。

5. **审计留痕**：策略发布、回测报告生成、数据调用、订阅支付、管理员审核均写入审计日志，便于追责与合规检查。

---

## 结论

施工优先级是：先做“合规工具 + 回测 IDE + 内置模板 + 数据订阅”，不要一开始做“荐股信号”或“代运营收益”。商业闭环应围绕会员订阅、数据包、算力包、企业版和教育内容转化展开。这样既能形成管道收入，又能最大限度避开金融合规红线。
