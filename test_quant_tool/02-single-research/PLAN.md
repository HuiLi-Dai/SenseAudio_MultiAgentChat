# B 端策略工厂 SaaS 实施方案

## 0. 产品定位与商业边界

本方案基于已确定方向：**B 端策略工厂 SaaS**。产品不是面向散户的“荐股/代客理财/稳赚工具”，而是面向投研团队、量化工作室、金融教育机构、私域财经内容团队、企业内部投研部门的**策略研发、回测、风控、组合管理与报告生成平台**。

核心商业价值在于：

- 用标准化 SaaS 交付替代定制化项目交付，降低边际成本；
- 通过内置策略模板降低客户上手门槛；
- 通过自定义策略 DSL / Python SDK 满足专业客户扩展需求；
- 通过数据源、回测、风控、报告、权限、租户隔离形成长期订阅壁垒；
- 以 B 端年费、席位费、数据增值包、私有化部署费实现管道收益。

商业上建议采用双层产品结构：

1. **标准 SaaS 版**：适合小型投研团队、财经内容机构、量化爱好者社群运营方；
2. **企业增强版 / 私有化版**：适合有合规、权限、审计、内网部署需求的机构客户。

---

## 1. 技术架构

### 1.1 总体架构

系统采用前后端分离、模块化单体优先、后续可拆微服务的架构。MVP 阶段不建议一开始上复杂微服务，否则研发、部署、运维成本过高。推荐采用：

- 前端：Next.js 管理后台 + 策略编辑器 + 可视化看板；
- 后端：FastAPI 提供 API 服务；
- 策略执行：Python 回测与任务引擎；
- 数据库：PostgreSQL 存储业务数据；
- 时序数据：TimescaleDB 扩展或 ClickHouse；
- 缓存与队列：Redis + Celery；
- 对象存储：MinIO / S3 存储报告、回测结果、日志文件；
- 容器化：Docker Compose 起步，企业版支持 Kubernetes；
- 鉴权：JWT + RBAC + 租户隔离；
- 监控：Prometheus + Grafana + Sentry。

### 1.2 技术选型、版本与理由

#### 前端

- 语言：TypeScript 5.x
- 框架：Next.js 14.x
- UI：Ant Design 5.x 或 Shadcn UI
- 图表：ECharts 5.x、TradingView Lightweight Charts
- 状态管理：Zustand 4.x
- 请求库：TanStack Query 5.x

理由：Next.js 生态成熟，利于 SaaS 管理后台、服务端渲染、权限路由和后续官网转化页统一。TypeScript 能降低复杂业务系统维护风险。ECharts 适合收益曲线、回撤、因子分析等图表，TradingView Lightweight Charts 适合 K 线展示。

#### 后端

- 语言：Python 3.11+
- API 框架：FastAPI 0.110+
- ORM：SQLAlchemy 2.x
- 数据校验：Pydantic 2.x
- 任务队列：Celery 5.x
- 缓存：Redis 7.x

理由：量化策略、指标计算、数据处理天然适合 Python 生态。FastAPI 性能、类型提示、自动文档能力优秀，便于 B 端客户联调。Python 生态拥有 Pandas、NumPy、TA-Lib、Backtrader、VectorBT 等成熟工具。

#### 数据层

- 主库：PostgreSQL 15+
- 时序扩展：TimescaleDB 2.x
- 分析库可选：ClickHouse 23+
- 对象存储：MinIO RELEASE.2024+ 或 AWS S3

理由：PostgreSQL 适合租户、用户、订单、策略、权限、报告等关系数据。TimescaleDB 可承载 K 线、指标、回测净值等时序数据。若后续数据规模很大，可将行情与回测明细迁移到 ClickHouse。

#### 运维部署

- 本地：Docker Compose
- 企业部署：Kubernetes 1.28+
- 网关：Nginx 1.24+
- CI/CD：GitHub Actions / GitLab CI
- 监控：Prometheus + Grafana
- 错误追踪：Sentry

理由：MVP 用 Docker Compose 足够，降低上线门槛；当客户进入企业私有化部署，再提供 Helm Chart 与 K8s 方案。

---

## 2. 完整目录结构

```text
quant-strategy-saas/
├── README.md
├── docker-compose.yml
├── .env.example
├── Makefile
├── apps/
│   ├── web/
│   │   ├── package.json
│   │   ├── next.config.js
│   │   ├── tsconfig.json
│   │   ├── src/
│   │   │   ├── app/
│   │   │   │   ├── login/
│   │   │   │   ├── dashboard/
│   │   │   │   ├── strategies/
│   │   │   │   ├── backtests/
│   │   │   │   ├── reports/
│   │   │   │   ├── data-sources/
│   │   │   │   └── settings/
│   │   │   ├── components/
│   │   │   │   ├── charts/
│   │   │   │   ├── strategy-editor/
│   │   │   │   ├── layout/
│   │   │   │   └── forms/
│   │   │   ├── hooks/
│   │   │   ├── lib/
│   │   │   ├── store/
│   │   │   └── types/
│   │   └── public/
│   └── api/
│       ├── pyproject.toml
│       ├── alembic.ini
│       ├── app/
│       │   ├── main.py
│       │   ├── core/
│       │   │   ├── config.py
│       │   │   ├── security.py
│       │   │   ├── logging.py
│       │   │   └── permissions.py
│       │   ├── db/
│       │   │   ├── session.py
│       │   │   ├── models.py
│       │   │   └── migrations/
│       │   ├── modules/
│       │   │   ├── auth/
│       │   │   ├── tenants/
│       │   │   ├── users/
│       │   │   ├── strategies/
│       │   │   ├── backtests/
│       │   │   ├── data_sources/
│       │   │   ├── risk/
│       │   │   ├── reports/
│       │   │   ├── billing/
│       │   │   └── audit/
│       │   ├── quant/
│       │   │   ├── engine/
│       │   │   ├── indicators/
│       │   │   ├── strategies_builtin/
│       │   │   ├── portfolio/
│       │   │   ├── risk_control/
│       │   │   └── data_adapter/
│       │   ├── workers/
│       │   │   ├── celery_app.py
│       │   │   ├── tasks_backtest.py
│       │   │   ├── tasks_data_sync.py
│       │   │   └── tasks_report.py
│       │   └── tests/
│       └── scripts/
│           ├── init_db.py
│           ├── seed_builtin_strategies.py
│           └── sync_market_data.py
├── packages/
│   ├── sdk-python/
│   └── strategy-dsl/
├── infra/
│   ├── nginx/
│   ├── prometheus/
│   ├── grafana/
│   └── k8s/
└── docs/
    ├── api.md
    ├── compliance.md
    ├── strategy-sdk.md
    └── deployment.md
```

---

## 3. 核心模块拆解

### 3.1 租户与权限模块

职责：支持多租户隔离、企业组织、角色权限、席位管理。B 端 SaaS 必须从第一天设计租户隔离，否则后期返工成本极高。

核心接口签名：

```python
class TenantService:
    def create_tenant(self, name: str, plan: str, owner_email: str) -> TenantDTO: ...
    def get_tenant(self, tenant_id: str) -> TenantDTO: ...
    def update_plan(self, tenant_id: str, plan: str) -> TenantDTO: ...

class PermissionService:
    def check_permission(self, user_id: str, tenant_id: str, action: str, resource: str) -> bool: ...
    def assign_role(self, user_id: str, tenant_id: str, role: str) -> None: ...
```

### 3.2 策略管理模块

职责：创建、编辑、复制、版本管理策略；支持内置策略、自定义策略、参数模板、策略上下架。

```python
class StrategyService:
    def create_strategy(self, tenant_id: str, author_id: str, payload: StrategyCreate) -> StrategyDTO: ...
    def update_strategy(self, strategy_id: str, payload: StrategyUpdate) -> StrategyDTO: ...
    def publish_version(self, strategy_id: str, note: str) -> StrategyVersionDTO: ...
    def clone_builtin_strategy(self, tenant_id: str, builtin_id: str) -> StrategyDTO: ...
    def list_strategies(self, tenant_id: str, filters: StrategyFilter) -> list[StrategyDTO]: ...
```

### 3.3 策略执行与回测引擎

职责：将策略、行情、参数、交易成本、风控规则输入回测引擎，输出收益曲线、交易记录、指标统计、风险评估。

```python
class BacktestEngine:
    def run(self, config: BacktestConfig) -> BacktestResult: ...
    def load_market_data(self, symbols: list[str], start: str, end: str, frequency: str) -> MarketDataFrame: ...
    def calculate_metrics(self, equity_curve: DataFrame, trades: DataFrame) -> PerformanceMetrics: ...

class BacktestService:
    def submit_backtest(self, tenant_id: str, user_id: str, request: BacktestRequest) -> BacktestJobDTO: ...
    def get_backtest_result(self, job_id: str) -> BacktestResultDTO: ...
    def cancel_backtest(self, job_id: str) -> bool: ...
```

关键指标包括：年化收益率、最大回撤、夏普比率、卡玛比率、胜率、盈亏比、换手率、交易次数、单笔最大亏损、最长回撤周期。

### 3.4 数据源接入模块

职责：统一封装不同数据源，屏蔽接口差异。支持行情、财务数据、指数成分、宏观数据、另类数据。

```python
class DataSourceAdapter:
    def fetch_bars(self, symbol: str, start: str, end: str, frequency: str) -> DataFrame: ...
    def fetch_fundamentals(self, symbols: list[str], fields: list[str], date: str) -> DataFrame: ...
    def fetch_calendar(self, market: str, start: str, end: str) -> list[str]: ...

class DataSourceService:
    def register_source(self, tenant_id: str, source_type: str, credentials: dict) -> DataSourceDTO: ...
    def test_connection(self, source_id: str) -> ConnectionTestResult: ...
    def sync_data(self, source_id: str, sync_config: SyncConfig) -> SyncJobDTO: ...
```

### 3.5 风控模块

职责：在策略回测与模拟交易中增加硬约束，避免客户把平台误用为无边界高风险工具。

```python
class RiskService:
    def validate_strategy(self, strategy_id: str, rules: list[RiskRule]) -> RiskValidationResult: ...
    def apply_pre_trade_check(self, order: OrderIntent, portfolio: PortfolioState) -> RiskDecision: ...
    def calculate_exposure(self, portfolio_id: str) -> ExposureReport: ...
```

风控规则包括：单标的最大仓位、行业集中度、最大杠杆、最大回撤熔断、单日亏损限制、交易频率限制、黑名单资产限制。

### 3.6 报告生成模块

职责：将回测结果、策略参数、风险指标、收益曲线、交易明细生成标准化 PDF / HTML 报告，用于 B 端客户内部汇报。

```python
class ReportService:
    def generate_backtest_report(self, backtest_id: str, template: str) -> ReportDTO: ...
    def export_pdf(self, report_id: str) -> bytes: ...
    def share_report(self, report_id: str, expire_hours: int) -> ShareLinkDTO: ...
```

### 3.7 计费与套餐模块

职责：支持订阅套餐、席位数量、数据额度、回测次数、私有化授权。

```python
class BillingService:
    def create_subscription(self, tenant_id: str, plan_code: str, seats: int) -> SubscriptionDTO: ...
    def check_quota(self, tenant_id: str, quota_key: str) -> bool: ...
    def consume_quota(self, tenant_id: str, quota_key: str, amount: int) -> None: ...
```

---

## 4. 内置策略库

内置策略的目的不是承诺收益，而是作为客户学习、二次开发、快速验证的模板。每个策略必须标注适用市场、参数、风险提示和回测区间限制。

### 4.1 双均线趋势跟随策略

条件：

- 计算短期均线 MA20 与长期均线 MA60；
- 当 MA20 上穿 MA60，且收盘价高于 MA60 时买入；
- 当 MA20 下穿 MA60 或收盘价跌破 MA60 时卖出。

止盈止损：

- 固定止损：买入价下跌 8% 止损；
- 移动止盈：最高价回撤 10% 止盈；
- 最大持仓周期：120 个交易日。

适用：趋势明显的指数、ETF、大盘股。

### 4.2 RSI 均值回归策略

条件：

- 计算 RSI14；
- RSI14 低于 30，且价格高于 200 日均线时买入；
- RSI14 高于 70 时卖出。

止盈止损：

- 固定止损：下跌 6% 止损；
- 固定止盈：上涨 10% 止盈；
- 若买入后 20 个交易日未触发止盈止损，则强制退出。

适用：震荡市场、流动性较好的标的。

### 4.3 布林带突破策略

条件：

- 计算 20 日布林带；
- 收盘价突破上轨，成交量大于过去 20 日均量 1.5 倍时买入；
- 收盘价跌回中轨以下时卖出。

止盈止损：

- 固定止损：跌破买入价 7%；
- 移动止盈：最高收益超过 15% 后，回撤 8% 卖出；
- 单标的最大仓位不超过组合 20%。

适用：强势突破行情，但假突破风险较高。

### 4.4 动量轮动策略

条件：

- 标的池为行业 ETF 或指数 ETF；
- 每月最后一个交易日计算过去 60 日收益率；
- 选择排名前 3 的标的等权持有；
- 若所有标的 60 日收益为负，则切换至货币基金或空仓模拟。

止盈止损：

- 单标的月度跌幅超过 10% 移除；
- 组合最大回撤超过 12% 降低仓位至 50%；
- 每月调仓一次，避免过度交易。

适用：ETF 组合、资产配置客户。

### 4.5 多因子打分策略

条件：

- 因子包括动量、波动率、估值、质量、成长；
- 对股票池进行标准化打分；
- 剔除 ST、停牌、低流动性、财务异常标的；
- 每月选择综合得分前 20 名等权买入。

止盈止损：

- 单标的止损 10%；
- 单标的盈利超过 25% 后启用 12% 移动止盈；
- 组合最大回撤超过 15% 触发风控降仓。

适用：专业 B 端客户，需要结合财务数据源。

### 4.6 网格交易策略模板

条件：

- 用户选择震荡型标的；
- 设置基准价、网格间距、上下边界；
- 价格下跌一个网格买入一份，价格上涨一个网格卖出一份。

止盈止损：

- 价格跌破下边界 5% 停止补仓；
- 价格突破上边界 5% 全部止盈；
- 最大资金占用不超过账户模拟资金 40%。

适用：震荡市场。需明确提示趋势下跌中网格可能持续亏损。

---

## 5. 数据源接入

### 5.1 MVP 推荐数据源

MVP 阶段不建议接入过多数据源，优先保证稳定性与合规授权。

可选方案：

1. **Tushare Pro**：适合 A 股日线、基础财务、指数数据；
2. **AkShare**：适合原型验证，但商业化需关注数据授权与稳定性；
3. **JoinQuant / RiceQuant 数据服务**：适合量化客户，但成本较高；
4. **Polygon.io / Alpha Vantage / Yahoo Finance**：适合美股、加密或海外市场原型；
5. **交易所或授权供应商数据**：适合企业客户私有化部署。

### 5.2 数据接入流程

- 客户在后台配置数据源 API Key；
- 系统进行连通性测试；
- 用户选择市场、标的池、频率、历史区间；
- 后台 Celery 异步同步数据；
- 数据落库到 TimescaleDB；
- 回测时优先读取本地缓存，降低 API 成本。

### 5.3 数据表设计要点

核心表包括：

- market_bars：OHLCV K 线数据；
- securities：证券基础信息；
- trading_calendar：交易日历；
- fundamentals：财务因子；
- factor_values：因子值；
- data_sync_jobs：同步任务记录。

每条行情数据必须包含 source_id、symbol、market、frequency、timestamp，避免多数据源混淆。

---

## 6. MVP 范围

### P0：必须上线

P0 目标是 8 到 10 周内做出可售卖、可演示、可试点的版本。

- 多租户账号体系；
- 登录、组织、角色权限；
- 数据源配置与日线行情同步；
- 内置 5 个以上策略模板；
- 策略参数可视化配置；
- 单策略回测；
- 收益曲线、最大回撤、夏普比率、交易明细；
- PDF / HTML 回测报告；
- 套餐额度控制：回测次数、策略数量、席位数；
- 审计日志；
- 基础风控规则。

### P1：增强商业化

P1 目标是提升客单价与续费率。

- Python SDK 自定义策略；
- 策略版本管理；
- 策略组合回测；
- 多因子选股模块；
- 企业报告模板自定义；
- 团队协作与审批流；
- API 开放平台；
- 数据源增值包；
- 企业微信、飞书通知；
- 白标部署能力。

### P2：规模化与壁垒

P2 目标是形成更高门槛和更强续费。

- 策略市场，但必须严格合规审核；
- AI 策略解释与参数建议；
- 自动因子挖掘；
- 压力测试与情景分析；
- 私有化 Helm 部署；
- SSO / LDAP；
- 多区域灾备；
- 更细粒度审计与合规报表；
- 模拟交易与券商接口沙盒，实盘能力需在牌照与合规允许下谨慎开放。

---

## 7. 启动步骤与命令

### 7.1 环境要求

- Node.js 20+
- Python 3.11+
- Poetry 1.7+
- Docker 24+
- PostgreSQL 15+
- Redis 7+

### 7.2 初始化

```bash
git clone https://example.com/quant-strategy-saas.git
cd quant-strategy-saas
cp .env.example .env
```

### 7.3 启动基础设施

```bash
docker compose up -d postgres redis minio
```

### 7.4 后端安装与数据库迁移

```bash
cd apps/api
poetry install
poetry run alembic upgrade head
poetry run python scripts/init_db.py
poetry run python scripts/seed_builtin_strategies.py
```

### 7.5 启动后端 API

```bash
poetry run uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

### 7.6 启动异步任务

```bash
poetry run celery -A app.workers.celery_app worker -l info
poetry run celery -A app.workers.celery_app beat -l info
```

### 7.7 前端安装与启动

```bash
cd apps/web
pnpm install
pnpm dev
```

访问：

```text
前端：http://localhost:3000
后端：http://localhost:8000/docs
```

### 7.8 测试命令

```bash
cd apps/api
poetry run pytest
poetry run ruff check .
poetry run mypy app

cd ../web
pnpm lint
pnpm test
```

---

## 8. 风控合规要点

### 8.1 明确产品边界，不承诺收益

所有页面、报告、合同、销售材料必须明确：平台提供策略研发、回测、模拟分析与投研工具服务，不构成投资建议，不承诺收益，不保证回测结果在未来复现。禁止使用“稳赚”“躺赚”“保本”“无风险收益”等表述。

### 8.2 实盘交易能力谨慎开放

MVP 阶段建议不接实盘交易，只做回测、研究、模拟组合和报告。若未来接入券商交易、自动下单、代客理财相关功能，必须评估所在地监管要求、牌照要求、客户适当性要求和数据合规要求。没有合规资质前，不应提供自动实盘跟单和代客执行。

### 8.3 数据授权与版权合规

商业化产品必须使用可商用、授权明确的数据源。对于 AkShare、网页抓取、第三方非正式接口等数据，不建议直接用于收费 SaaS 的核心数据服务。应在客户合同中明确数据来源、延迟、准确性、可用性责任边界。

### 8.4 策略审核与内容合规

如果后续开放策略市场或客户分享策略，必须建立审核机制。禁止客户在平台公开发布收益承诺、诱导交易、夸大宣传内容。策略展示应以风险指标、回测条件、样本区间、参数说明为主，而不是单纯展示高收益。

### 8.5 租户隔离与审计

B 端客户非常重视数据安全。系统必须保证租户级数据隔离，所有核心操作记录审计日志，包括登录、数据源配置、策略修改、回测执行、报告导出、权限变更。企业版应支持私有化部署、日志留存周期配置、IP 白名单和 SSO。

---

## 9. 推荐交付路线

建议第一阶段用 8 到 10 周完成 P0，直接找 3 到 5 个种子客户试点。不要先做大而全的量化平台，应围绕“策略模板 + 回测报告 + B 端协作 + 合规边界”打穿一个可收费场景。

首批目标客户建议选择：

- 财经教育机构：需要课程配套工具和策略演示报告；
- 量化工作室：需要快速搭建策略研究与客户展示系统；
- 私域投研团队：需要标准化报告与会员服务工具；
- 中小型资产研究团队：需要内部投研工具但不想自建系统。

定价建议：

- 标准版：每年 1.98 万到 4.98 万，含 3 到 5 个席位；
- 专业版：每年 6.98 万到 12.8 万，含更多回测额度、数据源和报告模板；
- 私有化版：首年 20 万起，另收部署、维护、数据适配费用。

最终落地重点不是“策略多炫”，而是“客户能否持续使用、能否复用报告、能否沉淀策略资产、能否让企业愿意续费”。因此 MVP 必须优先打磨回测可信度、报告专业度、权限安全和数据合规，这四点决定 B 端成交率与续费率。
