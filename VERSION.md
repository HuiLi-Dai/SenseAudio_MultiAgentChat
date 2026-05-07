# Version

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
