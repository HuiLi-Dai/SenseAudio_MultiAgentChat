# Version

## v2.0.0 — 2026-05-12 — UI 全交互回归 + 3 项关键修复 + 收口为正式版

主分支自 v1.5.0 后累计了 v1.5.1 / v1.6.0 / v1.6.1 三段未发布的工作,本版一次性收口为 v2.0.0:模型清单扩到 10 家、流式逐条揭示、首席秘书 panel 改 meta 视图、模型动态发现、6 mode × 7 button 全 UI 回归 + 3 项根因修复(P0/P1/P2)。各分段细节见下面 v1.5.1 / v1.6.0 历史章节。

### 本版新增的 3 项修复(原计划 v1.6.1,合并进 v2.0.0)

R8 跑了 6 mode × 7 button = 42 验证点的全 UI 自动化(邀请/插话/强制投票/等 final/推翻/采纳/删除)。整体 35/42 ✅,挖出 3 个评委必踩的坑,本版逐个根治。

### P0:推翻 + 采纳 race condition

**现象**:R8 测试期间 5 个 mode 的"推翻 → 立即采纳"组合 PARTIAL — 推翻 API 返回 200 但 chat 看不到新流程。

**根因**:`request_overturn` push `phase_proposal` 到队列,`request_force_close` 立即从 history 倒序找最近 pipeline(看到的还是被推翻的旧 proposal/analysis/vote) → 直接出 final 把刚清空的 final_summary 重新填回。

**改法**:`chat_session.py` 加 `OVERTURN_LOCKOUT_S=30.0` 常量 + `self._overturn_at` 时间戳。`request_overturn` 记录时刻,`request_force_close` 在 30s 内被调用直接返回 + 推一条 system_notice 让前端看到"刚刚推翻了上一轮,请等约 N 秒"。

### P1:单模型 + ≥6 agents 单 chat > 5 分钟

**现象**:R8-04 单/快(7 agents)final 超时 300s;其他 5 个 mode 33-270s 都到了。

**根因**:`_safe_concurrency` 为防 LLM 网关限流,单/双模型一律返 `(2 并发, 0.8s stagger)`。7 agents × 5 阶段 × (`ceil(7/2)×10s + 7×0.8s`) ≈ 200-250s,加 LLM 慢点 / 重试就 > 300s。

**改法**:分级 — `agents ≥ 6` 时返 `(3, 0.5)`,单阶段从 ~40s 降到 ~25s,5 阶段 chat 从 200-250s 降到 ~130s。`llm_bridge.py` 已有 429/400015 退避兜底,3 并发碰到限流也安全。

### P2:邀请池单 li 整体不可点

**现象**:用户(以及 Playwright 脚本)点 li 整行无反应,必须精准点右侧"邀请"按钮。

**根因**:`app.js` 的 invite-row li 没有 onclick,handler 只挂在内部 `inviteBtn`。

**改法**:给 li 加 `onclick`,委托给 inviteBtn.click();点模型下拉 / 按钮自身时不重入(避免误邀请 + 重复触发)。CSS cursor:pointer 给视觉反馈。

### 验收

- 已重测 P0:推翻后 2s 内点采纳被拒,system_notice 推到前端"约 28 秒后可再次采纳",30s 后正常可采纳
- 已重测 P2:点 li 任意空白处触发邀请,点模型下拉不触发邀请
- P1 待 R9 复跑单/快 7 agents,期待 < 200s final

### 未改的部分

- "强制投票"按钮在 proposal 早期点击效果不明显(后端 vote flag 不会跳过中间阶段) — 这是产品设计选择,要前端 toast 反馈,放下一版
- R8 step_delete 把测试 chat 真删了的副作用(导致只剩 R8-01/04 final 可查) — 是测试脚本设计,不是产品

---

## v1.6.0 — 2026-05-08 — 流式逐条揭示 + 首席秘书panel 改 meta 视图 + 模型动态发现

针对真实使用反馈的 3 个体感问题做了对症改造,**信息密度 + 流体验大改**。

### 痛点 1:并行阶段 8 条 bubble 一次性蹦出,用户来不及看

**根因**:`_run_parallel` 用 `executor.map` 等所有 future 完成才 return,然后 caller 一次性循环 publish。

**改法**:`_run_parallel` 加 `on_each` 回调,基于 `as_completed` 实现"完成一个 emit 一个"。4 个 phase handler(proposal/review/analysis/vote) 全部改用 `on_each` 流式发布,自然形成 0.5–3s 错峰。同时前端加 **sticky-bottom 滚动** + "⬇ N 条新消息"提示按钮(Telegram 风格):用户上滑回看时不抢焦点,新消息进来累计计数,点按钮跳到底重置。

### 痛点 2:每个阶段 agent 单条 bubble + 首席秘书panel 完整复述,内容冗余

排查全部 4 个对应阶段:
| 阶段 | 复述方式 | v1.6 改造 |
|---|---|---|
| `proposal_panel` | 复述 8 份完整 raw_text | meta:统计条 + 角色分布 + 速览 + 折叠原文 |
| `merge_review_panel` | 复述 8 份审查原文 | meta:接受/异议数 + **只展开异议焦点** + 接受方名字 + 折叠原文 |
| `analysis_panel` | 复述 8 份偏好+5 项优劣 | meta:**偏好分布(投票预热直方图)** + 争议焦点 + 折叠原文 |
| `vote_panel` | 复述每条投票理由 | meta:tally 直方图(保留) + **改投洞察(被说服事件)** + 投票一览(只 cid→人名) + 折叠原文 |

`consolidated_panel`(首席秘书独立产出)和 `final_summary` 不重复,不动。

**实现要点**:meta 视图全部从已有 `extra` 字段 derive(前端 JS 算),**没有新增 LLM 调用**。原文进 `<details>` 可选展开,默认收起。

### 痛点 3:模型清单硬编码,跟 audioclaw 客户端 UI 不一致 + 不动态

新增 `model_discovery.py`:启动时后台 probe staging 网关 `/chat/completions`,200 命中的 id 入"已验证可用"清单,落 cache(`~/.audioclaws/multiagentchat/cache/models.json`,TTL 24h)。`list_models()` 优先读 cache,过期/缺失走硬编码 fallback,后台异步 refresh 不阻塞 UI。

**display_name 改成跟 audioclaw 客户端 UI 命名一致**:`DeepSeek-V4-Flash` / `Kimi-K2.6` / `Qwen3.6-35B-A3B` 等,降低用户心智歧义。`DISPLAY_MAP` 是命名风格的单一信源,候选 id 池新增不需要发版,只要 staging 网关加了新模型,probe 就能自动发现。

候选池目前 13 个 id(audioclaw UI 看到的全部命名 + 变体),实测 staging 命中 10 个;`Doubao-*` 系 staging 暂未接入,会被 probe 自动剔除,UI 不暴露 → 避免"看到能选但点了报错"。

### 没改的部分

- `consolidated_panel` / `final_summary` 不在重复名单 — 是首席秘书的独立产出,保持完整
- 单 agent 的 bubble 内容不变(完整保留差异化输出 — 这是多 agent 群聊的卖点)
- 各 phase 开头的 `system_notice` 已经起到阶段 divider 作用,暂未额外强化

### 兼容性

- 历史 chat 的 `proposal_panel` / `merge_review_panel` / `analysis_panel` / `vote_panel` 消息照常显示新版 meta 视图(extra 字段格式向后兼容)
- 旧 cache 文件不存在时,首次启动自动 probe 后写入

---

## v1.5.1 — 2026-05-05 — model_registry 扩容 4→10,跨 6 个推理家族

audioclaw 客户端模型下拉里能看到 11+ 个模型,但我们 `model_registry.py` 只列了 4 个 —— 群聊家族多样性受限。

**改动**

- 用 staging 网关 `/chat/completions` 直接 probe 一遍候选 id,把命中的全部加进 `MODELS`
- 现在 10 个模型 / 6 个独立推理家族:
  - **senseaudio**(4): senseaudio-s2 / s2-flash / s2-lite / vl-1.0-260319
  - **deepseek**(1): deepseek-v4-flash
  - **moonshot**(1): kimi-k2.6
  - **alibaba**(2): qwen3.6-35b-a3b / qwen3.6-27b
  - **minimax**(1): minimax-m2.7
  - **zhipu**(1): glm-5.1
- Doubao 系列在 staging 网关上未接入(probe 全 400),先不收;后续接入再补
- `assign_models_round_robin` 在 7 人群组下能拿到 6 个独立家族,完美打破家族同质

**为什么没动其他文件**

`is_known()` 用列表查表,新增模型自动通过校验。前端 `/api/models` 自动暴露全部 10 个,UI dropdown 立刻可选。`bridge_discovery.py` / `secretary_store.py` 里硬编码的默认值都还是 senseaudio-s2 / vl-1.0-260319,合理保留。

---

## v1.5.0 — 2026-05-09 — 合并 + 审查 + 修订三段式 + 去 position-lock = 真客观判断

v1.3 的 5 阶段流水线骨架对，但缺两件事：
- 阶段间没有"合并同源方案"环节，导致同一个想法被不同 agent 用不同行话说出来，系统当成多个独立方案，投票被假分散
- cross-analysis / vote 阶段的 position-lock prompt 太刚性，agent 默认坚持自己阵营，**变成"防被说服"** —— 即使别人方案客观更好也不肯改投

v1.4 加了 phase_consolidate（首席秘书合并），但 prompt 设计只允许 agent "选最近 cid" 作为兜底，没有真正"质疑合并"的机制。
v1.5 把这两个根因都修了。

**新协议**

```
classify → phase_proposal → phase_consolidate(v1) → phase_review →
  ↓ (有异议) phase_consolidate_v2 →
  ↓ (无异议或修订完) phase_analysis → phase_vote → phase_summary
```

**v1.5 核心改动**

1. **新增 `phase_review` 阶段（沉默并发）**：首席秘书合并完，所有 agent **独立**审查这次合并是否合理，输出"接受/异议+具体诉求"的自由文本反馈
2. **条件性 `phase_consolidate_v2`**：只在有异议时触发，首席秘书综合所有异议**重新合并**——拆分/重分/再合或解释驳回。每条异议的处理 + 理由都记到 `review_decisions`，对用户透明
3. **`run_consolidate_round` v1 prompt 改保守**："宁保守不合也不要错合"——错合的代价 > 漏合
4. **`run_cross_analysis_round` prompt 重写**：去掉"默认支持你的合并阵营"强制，明确两类偏见都要避（社交锚定 + 自我维护偏见），允许"承认别人方案更好就改投"
5. **`run_silent_vote_round` prompt 同样去 position-lock**：基于客观最优判断,不基于阵营划线

**实测效果**（拿"低成本可持续盈利项目"8 人议题重跑）

- 合并保守化：v1.4 的 4 个 cid → v1.5 的 5 个 cid（不强行合）
- 审查阶段：8 位 agent 全员接受 v1（合并合理无异议），未触发 v2
- 投票分布：**C2 涵盖 2 位提案者却拿到 4 票** —— 至少 2 位 agent **从其他阵营改投到 C2**
  - 这正是去 position-lock 想要的效果：基于客观判断，承认别人方案更好就改投
  - 对比 v1.4 / v1.3 时代的"全员投自己阵营"假分歧，v1.5 真正打破了死循环
- 首席秘书final_summary 给出 "C2+C3 融合"建议（不止 stat 投票结果，做了真判断）

**新 ChatMessage kind**

- `review`（单 agent 的审查回应）+ `merge_review_panel`（汇总）
- `consolidated_panel` 加 `extra.revision: 'initial' | 'revised'` 区分 v1/v2
- v2 时附带 `extra.review_decisions: [{agent_name, decision, explanation}]` 让用户看到首席秘书怎么处理每条异议

**新文件 + 改动**

- `sealed_rounds.py`: `MergeReview` 数据结构 + `run_merge_review_round` + `run_consolidate_v2_round` + 重写 analysis/vote 两个 prompt
- `chat_session.py`: 新增 `_handle_phase_review` + `_handle_phase_consolidate_v2`，串入任务链；`_render_review_panel` 渲染审查汇总；`_render_consolidated_panel` 加 v1/v2 区分
- 前端：`renderReviewBody` / `renderMergeReviewPanelBody` 渲染审查；`renderConsolidatedPanelBody` 加 revision 标记 + review_decisions 渲染；CSS 加绿色基调（接受）/红色基调（异议）

**回退**: `git checkout v1.3.0`（v1.4 没单独 tag,工作树直接覆盖到 v1.5）

## v1.3.0 — 2026-05-08 — 决策协议重写：废 dispatcher，立 judge，走 4 阶段沉默并发流水线

v1.1（per-agent 模型路由）+ v1.2（silent round + adversarial roles）跑下来还是同质化严重——投票仍向多数派靠拢、首席秘书还在串行 routing。这版从根上重写讨论引擎：**砍掉"首席秘书当 dispatcher 串行点名"这条路径，改为结构化的 4 阶段沉默并发协议**。每个阶段所有 agent 独立产出、彼此不看，首席秘书角色变成 judge（用户代理决策者）+ 阶段切换处的汇总者。

**新决策协议（每条值得多专家讨论的用户消息会触发）**

```
classify (首席秘书判定: 重决策 vs 直答)
  ↓ start_protocol
phase_proposal (沉默并发) — 每位"假如是你来做你会怎么做"
  ↓
phase_analysis (沉默并发) — 每位看完所有方案后独立评估"哪个最佳/其他为什么不行"
  ↓
phase_vote (沉默并发) — 每位独立投票,看不到他人的票
  ↓
phase_summary (首席秘书高阶判断) — 唱票 + 判断 + @用户裁决
```

每阶段输出格式严格约束（≤40 字段段），防止 LLM 写论文式收敛。

**首席秘书语义重写**

旧首席秘书= dispatcher：决定下一发言者、@ 谁、写过场白。每个 agent 看到首席秘书的暖场词后才发言，首席秘书控制了讨论基调，所有人都在"按首席秘书路径走"。

新首席秘书= judge：只在两个时刻出场——
- **classify**：用户消息进来时，判定是 `start_protocol`（动用全员决策协议）/ `direct_answer`（首席秘书以用户代理身份直接回答闲聊）。不再做单 agent routing
- **phase_summary**：阶段3 投票结束后，首席秘书站在用户立意上做唱票 + 高阶判断 + @用户裁决。"票数最高 ≠ 答案"，首席秘书可以挑战投票结果

**自由讨论入口废除**：之前用户消息后首席秘书暖场→点名→agent发言→首席秘书总结这条线砍掉。用户直接 @ 单个专家走 `relay` 旁路（`_handle_relay`）。

**实测效果**

3 人议题（usage-based vs seat-based 定价）跑下来 1:1:1 真平票——每位坚持自己 phase_proposal 时的方案，position-lock + sealed parallel 双重作用让趋同消失。首席秘书的 final_summary 给出"得票最高 ≠ 最优"的判断，挑出"用量制 + 阶梯封顶"的混合方案抛回给用户裁决。

**实现细节**

- 新文件 `scripts/runtime/sealed_rounds.py` — 通用 sealed parallel round 基础设施 + 三个具体 runner（`run_proposal_round`/`run_cross_analysis_round`/`run_silent_vote_round`）+ tally helper
- `moderator.py` 新增 `classify_user_message()` 和 `generate_final_summary()`，前者输出 `start_protocol`/`direct_answer` 二选一，后者站在用户立意上做高阶判断
- `chat_session._loop` 重写为 6 个 task 类型分发：`classify` / `phase_proposal` / `phase_analysis` / `phase_vote` / `phase_summary` / `relay`
- 6 个 phase handler 自动链接（每个阶段完成时把数据 push 给下一阶段任务）
- ChatMessage 新 kind：`proposal` / `proposal_panel` / `analysis` / `analysis_panel` / `vote_ballot` / `vote_panel`，前端按 extra 结构化渲染（票数横向条形图等）
- 用户直接 @ 单个专家时,`submit_user_message._detect_direct_relay_target` 旁路首席秘书,直接 stream 那一位

**清理（删了什么）**

- `scripts/runtime/silent_round.py` 整文件删（被 sealed_rounds.py 取代）
- `chat_session._handle_silent_round` / `_schedule_next_turn` / `_handle_route` / `_handle_vote_request` / `_handle_final_summary` 全删
- `_VoteBallotDecision` 类删（不再需要给串行投票包装伪 decision）
- `_silent_round_done` chat 级 flag 删（每条消息都走 classify）

回退路径：`git checkout v1.2.0`（含 silent round + adversarial role 但还是 dispatcher 模式）。

## v1.1.0 — 2026-05-07 — 群聊每个 agent 走不同模型（破同质化）

audioclaw 切模型是全局的，群里所有 agent 共用同一推理底座，结果"persona 涂鸦但同一大脑"——投票几乎不出分歧、共识只是套娃。这一版让每个 agent 在群聊维度独立路由模型，从架构上换掉同质化的根因。

**新特性**

- **群聊创建时给每个专家分配模型**：新建群聊弹窗顶上多了"自动分配多模型（推荐）"复选框；勾上时按 [DeepSeek-V4-Flash, Kimi-K2.6, SenseAudio-S2] 三家族 round-robin 分配（保证 8 人群里至少 3 个独立推理底座）；不勾或手动改某行就用用户指定的
- **邀请新 agent 时也能挑模型**：邀请弹窗每行带模型下拉 + 邀请按钮
- **主聊天每个 member chip 旁有模型徽章**：点徽章弹小 popover 实时改模型，立即生效
- **首席秘书设置 + onboarding 加"默认模型"项**：首席秘书默认用 senseaudio-s2（稳定、快、品牌一致），用户可改

**架构判断（提前明确，便于回顾）**

- audioclaw 网关是"统一 baseUrl + 按 model 字段路由"模式：同一 token，同一 URL，body 里 `model` 不同就路到不同供应商。这是 per-agent 模型路由的工程基础，**切换模型完全不需要重启网关 / 重建连接 / 换 key**
- staging 当前认 4 个 model：senseaudio-s2 / senseaudio-vl-1.0-260319 / deepseek-v4-flash / kimi-k2.6（其中 3 个独立家族）。生产网关支持更多模型时只需要在 model_registry.py 里加一行
- chat 模式按 agent 路由模型；execute 模式保持走 openclaw CLI（统一 senseaudio-vl 系），保证执行能力一致——形成"讨论多元、执行收敛"的体感

**实现细节**

- 新文件 `scripts/runtime/model_registry.py`：可选模型清单 + 家族标签 + round-robin 分配算法
- `bridge_discovery.AgentEndpoint` 改为 `frozen=True` 并加 `with_model(model_id)` 不可变克隆方法
- `chat_store.ChatMember` 加 `model_override` 字段（前向兼容，老数据缺字段不炸）；新增 `set_member_model()` helper
- `secretary_store.Secretary` 加 `model_id` + `effective_model` property（空 → 回退到 DEFAULT_MODEL = senseaudio-s2）
- `chat_session._moderator_endpoint() / _expert_endpoint()`：调 LLM 前按角色构造合适的 endpoint，base/key 共享、model 各自分流
- 三个 API：
  - `GET /api/models` 列出可选模型 + 默认首席秘书模型
  - `POST /api/secretary` 接受 `model_id`（含合法性校验）
  - `POST /api/chats/<id>/members/<agent_id>/model` 改单成员 model_override
  - `POST /api/chats` 接受 `member_models` 字典 + `auto_assign_models` 布尔
  - `POST /api/chats/<id>/invite` 接受 `model_id`
- `_member_to_dict` 把每个成员的 `model_info` (id/name/family/badge) 一起返回，前端不需要 join

**没做的（v2 候选）**

- 模型清单还是写死的常量（生产网关如果暴露 /models 列表 endpoint，可改成动态拉）
- 没做"投票时按家族分组分析"等高级数据视图（可以基于 ChatMember.model_override 做）
- voice 版的同步还没做（VoiceMultiAgentChat 那边也要 fork 这套改动，跟踪在隔壁项目）

**回退**

`git checkout v1.0.3` 立刻回到上一稳定版（main 分支保留 v1.0.3 commit）；本版工作在 `feat/per-agent-model` 分支，merge 到 main 后会打 v1.1.0 tag。

## v1.0.3 — 2026-05-06 — 悬浮球右键"退出"行为诚实化

- 右键菜单项 `隐藏悬浮窗` → `退出`。原来的文案误导：实际执行 `NSApp.terminate`，进程直接结束，且 LaunchAgent 的 `KeepAlive.SuccessfulExit: false` 不会自动拉起，看起来像"隐藏了找不回来"
- 点击"退出"时弹 `NSAlert` 二次确认：消息体说明「想找回时在 audioclaw 主聊天里重新调用一次智囊团 skill 即可恢复」，按钮是 `确认退出` / `取消`。点确认才真退出，取消啥也不做

## v1.0.2 — 2026-05-06 — agent 第一句被旧 cancel 信号打断的 bug 修复 + ChatMember 字段前向兼容

- **`(无输出)（已被用户打断）` 误打断修复**：`_schedule_next_turn()` 顶部只清了 `_user_just_spoke`，没清 `_cancel_current`。如果用户在没有 stream 在跑时调过 cancel（讨论刚收口、stream 已结束等），`_cancel_current.set()` 之后没人去 clear 它（只有 `_stream_agent_response` 走"打断分支"才会 clear）。下次再发消息触发新一轮调度时，首席秘书路由的 agent 第一个 token 一到就被这个**残留的旧 cancel 标志**打断，输出变成 `(无输出)（已被用户打断）`。修复：在 `_schedule_next_turn` 顶部把 `_user_just_spoke` 和 `_cancel_current` 一起清掉（这是新一轮调度，旧 cancel 信号天然作废）。
- **ChatMember 反序列化容错**：`list_chats()` 之前用 `ChatMember(**m)` 直接展开，遇到 dataclass 没声明的字段会 `unexpected keyword argument` 直接 500。改成 `_member_from_dict()` 显式只取已知字段，未知字段忽略。这层防御让未来给 ChatMember 加字段（或与 fork 的姊妹 skill 共享 STORE_ROOT 时碰到对方写入的新字段）不会再炸。

## v1.0.1 — 2026-05-05 — audioclaw 导入测试反馈修复

- **SSL CERTIFICATE_VERIFY_FAILED 修复**：通过 audioclaw/python.org 装出来的 venv 默认没部署 CA bundle，`urllib.request.urlopen` 调 https 直接 fail。新增 `certifi` 依赖，`llm_bridge.py` 显式构造 `ssl.create_default_context(cafile=certifi.where())` 并传给 urlopen。无 certifi 时降级到 Python 默认 context（已部署证书的环境也能跑）
- **install.sh 末尾不再建议 bash 命令**：之前末尾打印 "推荐启动方式：bash run_floating.sh start / 也可手动 bash run_daemon.sh ..."，audioclaw 主聊天的 AI 看到这个会"贴心"地教用户跑 bash，但其实悬浮球已经在跑、点一下就行。改成单行 "屏幕右下角的紫色悬浮球已就位 — 点它即可启动并打开 Web UI"
- **首席秘书onboarding 文案**：从"右上角 ⚙ 进入设置"改成"左下角 ⚙ 进入设置"（设置按钮的实际位置是左下角 sidebar-footer）

## v1.0.0 — 2026-05-05 — 初版冻结

第一版功能完整、自用稳定。后续不再向这个项目加新特性；语音化等新方向另起项目（见同级 `SenseAudio_VoiceMultiAgentChat/`）。

**已交付**
- 多 agent 群聊 + 首席秘书路由（仅首席秘书拥有 @ 权）
- 单轮投票 / 强制收口 / 推翻重议 / 归档结论
- 讨论 vs 执行混合模式（chat 直调 LLM；execute 走 openclaw CLI）
- 自我保护（讨论上限、重复检测、超时降级）
- Web UI（HTTP + SSE 流式，零构建）
- macOS 桌面悬浮球（PyObjC NSPanel；贴边收纳；自定义 tooltip）
- 一键打包（`bash package.sh` 出 ~92 KB zip）
- skill_entry.sh 自检 .venv 缺失 → 自动 install.sh，audioclaw 导入即用

**已修复的几个真实坑**（避免后人重踩）
- openclaw CLI 读 `~/.openclaw/openclaw.json`（非 `~/.audioclaws/`），里面的 `senseaudio` provider 默认指向错域名+过期 sk-key，每次 execute 前自我修复
- PyObjC `NSObject` 子类里的多参数辅助方法必须 `@objc.python_method`，否则被当成 ObjC selector 解析参数数量
- macOS 借 NSPanel 系统阴影会显示出一圈"黑边"，setHasShadow_(False) 解决
- LaunchAgent 必须 `LimitLoadToSessionType=Aqua` + `ProcessType=Interactive` 才能拿到 WindowServer
- chat_session 用 `RLock` 不是 `Lock`，否则 POST /api/chats 会死锁

**分发**
- `dist/SenseAudio_MultiAgentChat-1.0.0.zip`（92 KB）
- 目标用户解压到 `~/.audioclaws/skills/SenseAudio_MultiAgentChat/` 即用
