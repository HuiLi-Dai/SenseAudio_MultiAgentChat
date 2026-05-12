"""可选模型清单 — 群聊里 per-agent / 首席秘书的模型路由都从这里取。

为什么要这个 registry：
  audioclaw 网关是"统一 baseUrl + 按 model 字段路由"模式。同一个
  apiKey 可以路到不同推理家族（DeepSeek / Kimi / SenseAudio…）。
  一个 model 字符串 = 一种推理底座 = 群聊多元化的来源。

清单怎么定的：
  用 staging 网关 (https://staging.platform.senseaudio.cn/v1) 直接探,
  POST /chat/completions 拿 200 的 model id 才进来。目前 10 个,跨 6 个推理家族:
    senseaudio  - senseaudio-s2 / -s2-flash / -s2-lite / -vl-1.0-260319
    deepseek    - deepseek-v4-flash
    moonshot    - kimi-k2.6
    alibaba     - qwen3.6-35b-a3b / qwen3.6-27b
    minimax     - minimax-m2.7
    zhipu       - glm-5.1
  audioclaw 客户端下拉里有些名字(Doubao 等)staging 没接,加了会 400,
  所以以"网关实测命中"为准,不照搬 audioclaw UI。
  网关后续接入更多模型时,probe 一遍把新 id 补进 MODELS 即可,
  不需要改其它代码。

family 标签的用途：
  - 自动分配多模型时按 family 轮询(同 family 不连续给两个 agent),
    保证 8 人群里至少 3 个独立家族
  - UI 上 chip 旁边可以小字显示 "K · Kimi" 之类的家族缩写,直观
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional


@dataclass(frozen=True)
class ModelInfo:
    id: str           # 发给网关的 model 字段值
    name: str         # UI 显示名
    family: str       # 推理家族(同 family 视为同一推理底座,自动分配时去重)
    badge: str        # 单字符家族缩写,UI 小标签
    description: str  # tooltip / 长说明


# 注:列表顺序 = UI 下拉的展示顺序;assign_models_round_robin 是按 family 桶
# 轮询的,不依赖此顺序。但前 6 个特意排成 6 个不同家族,即使有人手挑前几个
# 也天然多样化。同 family 的变体(senseaudio / qwen)排在末尾。
MODELS: List[ModelInfo] = [
    # === 6 个独立家族打头,保证小群聊也家族多样 ===
    ModelInfo(
        id='senseaudio-s2',
        name='SenseAudio S2',
        family='senseaudio',
        badge='S',
        description='SenseAudio 自家文本模型,快、稳。首席秘书默认',
    ),
    ModelInfo(
        id='deepseek-v4-flash',
        name='DeepSeek V4 Flash',
        family='deepseek',
        badge='D',
        description='DeepSeek 家族,推理路径独立于 SenseAudio',
    ),
    ModelInfo(
        id='kimi-k2.6',
        name='Kimi K2.6',
        family='moonshot',
        badge='K',
        description='Moonshot Kimi,长上下文 + 中文偏好',
    ),
    ModelInfo(
        id='qwen3.6-35b-a3b',
        name='Qwen3.6 35B-A3B',
        family='alibaba',
        badge='Q',
        description='通义千问 3.6 MoE 大版,代码 / 工具调用强项',
    ),
    ModelInfo(
        id='minimax-m2.7',
        name='MiniMax M2.7',
        family='minimax',
        badge='M',
        description='MiniMax 推理模型,中文长文与情境拿捏好',
    ),
    ModelInfo(
        id='glm-5.1',
        name='GLM 5.1',
        family='zhipu',
        badge='G',
        description='智谱 GLM 5.1,逻辑 / 数学题表现稳',
    ),
    # === 同家族变体,排在后面;UI 下拉里看得到,也能手选 ===
    ModelInfo(
        id='senseaudio-s2-flash',
        name='SenseAudio S2 Flash',
        family='senseaudio',
        badge='SF',
        description='SenseAudio S2 极速版,延迟低适合短回合',
    ),
    ModelInfo(
        id='senseaudio-s2-lite',
        name='SenseAudio S2 Lite',
        family='senseaudio',
        badge='SL',
        description='SenseAudio S2 轻量版,资源消耗小',
    ),
    ModelInfo(
        id='senseaudio-vl-1.0-260319',
        name='SenseAudio VL 1.0',
        family='senseaudio',
        badge='V',
        description='SenseAudio 多模态(图+文)。图片相关任务用',
    ),
    ModelInfo(
        id='qwen3.6-27b',
        name='Qwen3.6 27B',
        family='alibaba',
        badge='q',
        description='通义千问 3.6 中等规模,综合性价比',
    ),
]

# 首席秘书默认模型 — 在首席秘书onboarding / 设置弹窗里可改
DEFAULT_MODERATOR_MODEL = 'senseaudio-s2'


def list_models() -> List[ModelInfo]:
    """运行时模型清单。

    优先用 model_discovery 提供的"已验证可用"id(从 cache 或后台 probe 得出),
    fallback 到本文件硬编码的 MODELS。

    DISPLAY_MAP 是单一信源:无论 id 来自 cache 还是 fallback,展示文案都从那里查。
    discovery 探到了 fallback 里没列的新 id?自动补一条 ModelInfo(描述从
    DISPLAY_MAP 取,DISPLAY_MAP 也没有就给个最小占位)。
    """
    try:
        from .model_discovery import get_valid_ids, DISPLAY_MAP
    except ImportError:
        return list(MODELS)

    valid_ids = get_valid_ids(fallback=[m.id for m in MODELS])
    by_id = {m.id: m for m in MODELS}  # fallback 用,DISPLAY_MAP 没登记时才查这里
    out: List[ModelInfo] = []
    for mid in valid_ids:
        # 优先用 DISPLAY_MAP — 它是命名风格的"单一信源"(跟 audioclaw UI 一致),
        # MODELS 是兜底值,命名可能旧。两者只有 mid 重叠时,采纳 DISPLAY_MAP。
        info = DISPLAY_MAP.get(mid)
        if info:
            name, family, badge, desc = info
            out.append(ModelInfo(id=mid, name=name, family=family, badge=badge, description=desc))
        elif mid in by_id:
            out.append(by_id[mid])
        else:
            # discovery 命中了但 DISPLAY_MAP 也没登记 — 给个能用的占位
            out.append(ModelInfo(id=mid, name=mid, family='unknown', badge='?',
                                 description='动态发现的新模型(未登记显示信息)'))
    return out or list(MODELS)


def get_model(model_id: str) -> Optional[ModelInfo]:
    for m in list_models():
        if m.id == model_id:
            return m
    return None


def is_known(model_id: str) -> bool:
    return get_model(model_id) is not None


def assign_models_round_robin(n: int, exclude_first_family: Optional[str] = None) -> List[str]:
    """给 n 个 agent 自动分配模型,尽量让相邻 agent 来自不同家族。

    exclude_first_family: 第一个分配位置避开这个 family(首席秘书通常是 senseaudio,
    第一个专家如果也是 senseaudio 就显得没多样性,这种场景给个排除提示)。

    返回 n 个 model_id 字符串,长度 = n。基于 list_models() 的动态结果,
    所以 discovery 新发现的模型也会自动参与分配。
    """
    if n <= 0:
        return []

    # 按家族分桶,然后交错抽
    by_family: dict[str, List[ModelInfo]] = {}
    for m in list_models():
        by_family.setdefault(m.family, []).append(m)

    # 家族出场顺序:把 deepseek/kimi 这种与 senseaudio 异源的排前
    family_order = sorted(
        by_family.keys(),
        key=lambda f: (f == exclude_first_family, f == 'senseaudio', f),
    )

    out: List[str] = []
    cursors = {f: 0 for f in family_order}
    while len(out) < n:
        for f in family_order:
            bucket = by_family[f]
            m = bucket[cursors[f] % len(bucket)]
            cursors[f] += 1
            out.append(m.id)
            if len(out) >= n:
                break
    return out


if __name__ == '__main__':
    # 自检
    print('Models:')
    for m in list_models():
        print(f'  {m.badge}  {m.id:30s}  {m.name}  ({m.family})')
    print(f'\nDefault moderator: {DEFAULT_MODERATOR_MODEL}')
    print(f'\nRound-robin 7 agents:')
    for i, mid in enumerate(assign_models_round_robin(7, exclude_first_family='senseaudio'), 1):
        info = get_model(mid)
        print(f'  agent#{i}: {mid}  ({info.family if info else "?"})')
