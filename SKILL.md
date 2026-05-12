---
name: SenseAudio_MultiAgentChat
description: 多 Agent 群聊与共识决策 skill。用户从自己的 AudioClaw agent 实例中召集若干 agent 入群，由内置首席秘书协调讨论、检测共识、单轮投票收口，形成最终推荐方案。支持 Web UI 与桌面端嵌入两种交付形态。
---

# SenseAudio MultiAgentChat

## 一句话定位

让用户用自己的 agent 实例组成"专家团"围绕一个问题讨论、辩论、投票，输出比单 agent 更可靠的最终方案。

## 安装（用户视角）

1. 把 `SenseAudio_MultiAgentChat-<version>.zip` 解压到 `~/.audioclaws/skills/SenseAudio_MultiAgentChat/`，或在 audioclaw 客户端用 skill 导入功能选择 zip。
2. 在 audioclaw 里调用这个 skill（任意一种触发短语，如 "启动多 agent 群聊"）。
3. 第一次调用会自动跑 `install.sh`：建独立 `.venv`、装依赖、注册悬浮按钮 LaunchAgent。约 30-60 秒，进度实时回显在 audioclaw 聊天窗里。
4. 安装结束后屏幕右下角会出现一个紫色悬浮球，点它启动 daemon 并打开 Web UI（`http://127.0.0.1:<port>`）。
5. 之后每次开机悬浮球自动出现；点一下就用。

> **依赖**: 系统装有 `python3 ≥ 3.9`（macOS 自带 / `brew install python@3.11` / python.org 安装包均可），且首次安装时能联网拉 PyPI 包。完成后所有依赖隔离在 skill 自己的 `.venv` 里，不污染系统环境。
>
> **打包**: 维护者跑 `bash package.sh` 生成可分发 zip（不含 `.venv`/logs，纯净 ~100KB）。

## 状态

> 设计已锁定，已实现并自用中。

## 核心设计（已锁）

### 决策机制：首席秘书模式
- 每场群聊**自动加入"首席秘书"角色**（skill 内置，用户无需创建/配置）
- 首席秘书启动时读取所有参与 agent 的 IDENTITY/SOUL，了解每位"专家"的能力
- 首席秘书是**唯一拥有 @ 路由权**的角色：所有发言由首席秘书决定下一个发言者
- 用户初始消息默认 @首席秘书，由首席秘书来分配
- 普通 agent 的输出**不带 @**，只回应被 @ 自己的内容

### Agent 来源
- **仅限用户自己的 AudioClaw agent 实例**（`~/.audioclaws/agents/<id>/`）
- 不召集 211 个预设角色（避免 persona 创建摩擦）
- 用户在 Web UI 起群聊时从已有实例中勾选

### 群聊纪律（隐式注入每个 agent 的 system prompt）
- 你正在多 agent 群聊中，首席秘书刚 @ 你
- 不要带 @，由首席秘书决定下一步
- 直接回应，简洁有力
- 不要复述 ID 或自报家门

### 投票机制
- **单轮投票**，少数服从多数
- 投票时机：首席秘书自主判断 + 用户手动按钮（双轨）
- 平票：首席秘书整理两个方案的优劣对比，抛给用户裁决
- 投票结果 → 首席秘书给最终汇总：
  - 列出讨论中产生的所有方案
  - 推荐方案 + 推荐理由
  - 未采纳方案 + 不采纳理由
  - 投票分布

### 用户操作权
- **强制收口**：UI 顶部按钮"采纳当前讨论"，首席秘书立即用最终汇总格式出结论
- **推翻投票**：用户点"重新讨论"，群聊回到讨论态
  - 重新讨论后**必须再投一次**
  - 新方案**方向上必须不同于已推翻的所有方案**
  - 首席秘书引导探索新方向，5 次 LLM 调用仍找不到 → @user 求助
- **群聊管理**：邀请新 agent / 踢出 agent / 解散群

### 上下文边界
- 群聊历史**不进 agent 的个人 memory**（保持人格干净）
- 提供"归档关键结论到指定 agent memory"按钮（手动）

### 用户标识
- 用户在群聊里的称呼读取 `~/.audioclaws/workspace/USER.md` 的 `What to call them` 字段
- 退化路径：`Name` 字段 → `$USER` 环境变量 → "User"

### 模式：讨论 vs 执行（混合架构）
- **默认讨论模式（chat）**：直调 SenseAudio LLM（快、流式、成本可控）
- **执行模式（execute）**：当 agent 需要真实创建文件、查资料、执行代码等动作时，首席秘书标记 `mode: execute`，路由走 `openclaw agent --agent X` CLI（带完整工具能力）
- **判定方**：首席秘书在每轮调度时输出 `mode` 标签
- **执行结果**作为特殊气泡回到讨论流，后续 agent 都能看到

### 自我保护
- **讨论模式**：累计 20 次 LLM 调用未投票/未收口 → 首席秘书主动 @user 提示
- **执行模式**：单次 120s 超时 + 单 agent 连续失败 2 次 + 自动重试 1 次仍失败 → @user
- **重复检测**：同一观点连续 3 次出现 → 首席秘书主动提示"陷入循环，建议进入投票或换角度"

### 失败兜底
- LLM API 错误：自动重试 1 次，仍失败 → @user
- Agent 不存在 / 被踢：首席秘书@user 提示
- OpenClaw 工具调用失败：自动重试 1 次，仍失败 → @user

## 交付形态

### Web UI（主推）
- 单文件 HTML + 原生 JS（零构建步骤）
- daemon 启动后自动起本地 HTTP + SSE 服务器
- 浏览器打开 `http://127.0.0.1:<port>`
- 功能：
  - 左侧：聊天列表（含未读、活跃状态）
  - 中间：当前群聊消息流（气泡视图，含头像、@ 高亮、时间戳）
  - 底部：消息编辑框（文本 + 粘贴图片 + 上传文件）
  - 右上：群聊操作（邀请新 agent / 踢人 / 解散 / 采纳当前讨论 / 重新讨论 / 归档结论）
  - 起群聊弹窗：左侧 agent 实例列表，勾选加入右侧"已加入"
  - 推送方式：SSE 流式（每 token 实时显示）

### 文件支持
- v1：图片（粘贴/上传）+ 纯文本/markdown 文件
- v2：PDF/docx/xlsx/pptx（依赖调用对应 skill 提取文本）

## 技术栈

| 层 | 选型 |
|----|------|
| 运行时 | Python 3.9+ |
| LLM bridge | bridge_discovery（env > AudioclawAdapter > SenseAudio 云端 fallback） |
| 执行 bridge | `openclaw agent --agent X --json -m "..."` 子进程 |
| 配置 | JSON |
| 持久化 | 本地 JSON 文件 (`~/.audioclaws/multiagentchat/`) |
| Web 服务 | Python `http.server` + SSE |
| Web UI | 单文件 HTML + 原生 JS（无构建） |
| 进程模型 | daemon + run_daemon.sh（fire-and-forget 启动） |
| 安装 | venv + install.sh |

## 项目结构

```
SenseAudio_MultiAgentChat/
├── SKILL.md
├── skill.yaml
├── tool.json
├── requirements.txt
├── install.sh
├── run.sh
├── run_daemon.sh
├── .gitignore
├── scripts/
│   ├── agent_chat.py              # CLI 入口
│   └── runtime/
│       ├── __init__.py
│       ├── agent_loader.py        # 加载用户的 AudioClaw agent 实例
│       ├── user_info.py           # 读 USER.md 获取用户称呼
│       ├── bridge_discovery.py    # LLM endpoint 自动发现
│       ├── llm_bridge.py          # 直调 LLM (chat 模式)
│       ├── openclaw_bridge.py     # openclaw CLI (execute 模式)
│       ├── host_caller.py         # 混合调度
│       ├── moderator.py           # 首席秘书角色与编排逻辑
│       ├── chat_session.py        # 群聊状态机
│       ├── chat_store.py          # 持久化
│       ├── repetition.py          # 重复检测
│       ├── web_server.py          # HTTP + SSE
│       └── static_ui/             # Web UI
│           ├── index.html
│           ├── style.css
│           └── app.js
└── assets/
    └── config.example.json
```

## 启动方式

```bash
bash install.sh                    # 装 venv + 依赖
bash run_daemon.sh start           # 后台启动
# 浏览器自动打开 http://127.0.0.1:<port>
bash run_daemon.sh logs            # 看日志
bash run_daemon.sh stop            # 停止
```
