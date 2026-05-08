# Version

## v1.5.0 — 2026-05-09 — 合并 + 审查 + 修订三段式 + 去 position-lock = 真客观判断

v1.3 的 5 阶段流水线骨架对，但缺两件事：
- 阶段间没有"合并同源方案"环节，导致同一个想法被不同 agent 用不同行话说出来，系统当成多个独立方案，投票被假分散
- cross-analysis / vote 阶段的 position-lock prompt 太刚性，agent 默认坚持自己阵营，**变成"防被说服"** —— 即使别人方案客观更好也不肯改投

v1.4 加了 phase_consolidate（主C 合并），但 prompt 设计只允许 agent "选最近 cid" 作为兜底，没有真正"质疑合并"的机制。
v1.5 把这两个根因都修了。

**新协议**

```
classify → phase_proposal → phase_consolidate(v1) → phase_review →
  ↓ (有异议) phase_consolidate_v2 →
  ↓ (无异议或修订完) phase_analysis → phase_vote → phase_summary
```

**v1.5 核心改动**

1. **新增 `phase_review` 阶段（沉默并发）**：主C 合并完，所有 agent **独立**审查这次合并是否合理，输出"接受/异议+具体诉求"的自由文本反馈
2. **条件性 `phase_consolidate_v2`**：只在有异议时触发，主C 综合所有异议**重新合并**——拆分/重分/再合或解释驳回。每条异议的处理 + 理由都记到 `review_decisions`，对用户透明
3. **`run_consolidate_round` v1 prompt 改保守**："宁保守不合也不要错合"——错合的代价 > 漏合
4. **`run_cross_analysis_round` prompt 重写**：去掉"默认支持你的合并阵营"强制，明确两类偏见都要避（社交锚定 + 自我维护偏见），允许"承认别人方案更好就改投"
5. **`run_silent_vote_round` prompt 同样去 position-lock**：基于客观最优判断,不基于阵营划线

**实测效果**（拿"低成本可持续盈利项目"8 人议题重跑）

- 合并保守化：v1.4 的 4 个 cid → v1.5 的 5 个 cid（不强行合）
- 审查阶段：8 位 agent 全员接受 v1（合并合理无异议），未触发 v2
- 投票分布：**C2 涵盖 2 位提案者却拿到 4 票** —— 至少 2 位 agent **从其他阵营改投到 C2**
  - 这正是去 position-lock 想要的效果：基于客观判断，承认别人方案更好就改投
  - 对比 v1.4 / v1.3 时代的"全员投自己阵营"假分歧，v1.5 真正打破了死循环
- 主C final_summary 给出 "C2+C3 融合"建议（不止 stat 投票结果，做了真判断）

**新 ChatMessage kind**

- `review`（单 agent 的审查回应）+ `merge_review_panel`（汇总）
- `consolidated_panel` 加 `extra.revision: 'initial' | 'revised'` 区分 v1/v2
- v2 时附带 `extra.review_decisions: [{agent_name, decision, explanation}]` 让用户看到主C 怎么处理每条异议

**新文件 + 改动**

- `sealed_rounds.py`: `MergeReview` 数据结构 + `run_merge_review_round` + `run_consolidate_v2_round` + 重写 analysis/vote 两个 prompt
- `chat_session.py`: 新增 `_handle_phase_review` + `_handle_phase_consolidate_v2`，串入任务链；`_render_review_panel` 渲染审查汇总；`_render_consolidated_panel` 加 v1/v2 区分
- 前端：`renderReviewBody` / `renderMergeReviewPanelBody` 渲染审查；`renderConsolidatedPanelBody` 加 revision 标记 + review_decisions 渲染；CSS 加绿色基调（接受）/红色基调（异议）

**回退**: `git checkout v1.3.0`（v1.4 没单独 tag,工作树直接覆盖到 v1.5）

## v1.3.0 — 2026-05-08 — 决策协议重写：废 dispatcher，立 judge，走 4 阶段沉默并发流水线

v1.1（per-agent 模型路由）+ v1.2（silent round + adversarial roles）跑下来还是同质化严重——投票仍向多数派靠拢、主C 还在串行 routing。这版从根上重写讨论引擎：**砍掉"主C 当 dispatcher 串行点名"这条路径，改为结构化的 4 阶段沉默并发协议**。每个阶段所有 agent 独立产出、彼此不看，主C 角色变成 judge（用户代理决策者）+ 阶段切换处的汇总者。

**新决策协议（每条值得多专家讨论的用户消息会触发）**

```
classify (主C 判定: 重决策 vs 直答)
  ↓ start_protocol
phase_proposal (沉默并发) — 每位"假如是你来做你会怎么做"
  ↓
phase_analysis (沉默并发) — 每位看完所有方案后独立评估"哪个最佳/其他为什么不行"
  ↓
phase_vote (沉默并发) — 每位独立投票,看不到他人的票
  ↓
phase_summary (主C 高阶判断) — 唱票 + 判断 + @用户裁决
```

每阶段输出格式严格约束（≤40 字段段），防止 LLM 写论文式收敛。

**主C 语义重写**

旧主C = dispatcher：决定下一发言者、@ 谁、写过场白。每个 agent 看到主C 的暖场词后才发言，主C 控制了讨论基调，所有人都在"按主C 路径走"。

新主C = judge：只在两个时刻出场——
- **classify**：用户消息进来时，判定是 `start_protocol`（动用全员决策协议）/ `direct_answer`（主C 以用户代理身份直接回答闲聊）。不再做单 agent routing
- **phase_summary**：阶段3 投票结束后，主C 站在用户立意上做唱票 + 高阶判断 + @用户裁决。"票数最高 ≠ 答案"，主C 可以挑战投票结果

**自由讨论入口废除**：之前用户消息后主C 暖场→点名→agent发言→主C总结这条线砍掉。用户直接 @ 单个专家走 `relay` 旁路（`_handle_relay`）。

**实测效果**

3 人议题（usage-based vs seat-based 定价）跑下来 1:1:1 真平票——每位坚持自己 phase_proposal 时的方案，position-lock + sealed parallel 双重作用让趋同消失。主C 的 final_summary 给出"得票最高 ≠ 最优"的判断，挑出"用量制 + 阶梯封顶"的混合方案抛回给用户裁决。

**实现细节**

- 新文件 `scripts/runtime/sealed_rounds.py` — 通用 sealed parallel round 基础设施 + 三个具体 runner（`run_proposal_round`/`run_cross_analysis_round`/`run_silent_vote_round`）+ tally helper
- `moderator.py` 新增 `classify_user_message()` 和 `generate_final_summary()`，前者输出 `start_protocol`/`direct_answer` 二选一，后者站在用户立意上做高阶判断
- `chat_session._loop` 重写为 6 个 task 类型分发：`classify` / `phase_proposal` / `phase_analysis` / `phase_vote` / `phase_summary` / `relay`
- 6 个 phase handler 自动链接（每个阶段完成时把数据 push 给下一阶段任务）
- ChatMessage 新 kind：`proposal` / `proposal_panel` / `analysis` / `analysis_panel` / `vote_ballot` / `vote_panel`，前端按 extra 结构化渲染（票数横向条形图等）
- 用户直接 @ 单个专家时,`submit_user_message._detect_direct_relay_target` 旁路主C,直接 stream 那一位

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
- **首席秘书设置 + onboarding 加"默认模型"项**：主C 默认用 senseaudio-s2（稳定、快、品牌一致），用户可改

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
  - `GET /api/models` 列出可选模型 + 默认主C 模型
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

- **`(无输出)（已被用户打断）` 误打断修复**：`_schedule_next_turn()` 顶部只清了 `_user_just_spoke`，没清 `_cancel_current`。如果用户在没有 stream 在跑时调过 cancel（讨论刚收口、stream 已结束等），`_cancel_current.set()` 之后没人去 clear 它（只有 `_stream_agent_response` 走"打断分支"才会 clear）。下次再发消息触发新一轮调度时，主C 路由的 agent 第一个 token 一到就被这个**残留的旧 cancel 标志**打断，输出变成 `(无输出)（已被用户打断）`。修复：在 `_schedule_next_turn` 顶部把 `_user_just_spoke` 和 `_cancel_current` 一起清掉（这是新一轮调度，旧 cancel 信号天然作废）。
- **ChatMember 反序列化容错**：`list_chats()` 之前用 `ChatMember(**m)` 直接展开，遇到 dataclass 没声明的字段会 `unexpected keyword argument` 直接 500。改成 `_member_from_dict()` 显式只取已知字段，未知字段忽略。这层防御让未来给 ChatMember 加字段（或与 fork 的姊妹 skill 共享 STORE_ROOT 时碰到对方写入的新字段）不会再炸。

## v1.0.1 — 2026-05-05 — audioclaw 导入测试反馈修复

- **SSL CERTIFICATE_VERIFY_FAILED 修复**：通过 audioclaw/python.org 装出来的 venv 默认没部署 CA bundle，`urllib.request.urlopen` 调 https 直接 fail。新增 `certifi` 依赖，`llm_bridge.py` 显式构造 `ssl.create_default_context(cafile=certifi.where())` 并传给 urlopen。无 certifi 时降级到 Python 默认 context（已部署证书的环境也能跑）
- **install.sh 末尾不再建议 bash 命令**：之前末尾打印 "推荐启动方式：bash run_floating.sh start / 也可手动 bash run_daemon.sh ..."，audioclaw 主聊天的 AI 看到这个会"贴心"地教用户跑 bash，但其实悬浮球已经在跑、点一下就行。改成单行 "屏幕右下角的紫色悬浮球已就位 — 点它即可启动并打开 Web UI"
- **首席秘书 onboarding 文案**：从"右上角 ⚙ 进入设置"改成"左下角 ⚙ 进入设置"（设置按钮的实际位置是左下角 sidebar-footer）

## v1.0.0 — 2026-05-05 — 初版冻结

第一版功能完整、自用稳定。后续不再向这个项目加新特性；语音化等新方向另起项目（见同级 `SenseAudio_VoiceMultiAgentChat/`）。

**已交付**
- 多 agent 群聊 + 主C 路由（仅主C 拥有 @ 权）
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
