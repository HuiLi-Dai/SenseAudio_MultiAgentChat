"""可选模型清单 — 群聊里 per-agent / 主C 的模型路由都从这里取。

为什么要这个 registry：
  audioclaw 网关是"统一 baseUrl + 按 model 字段路由"模式。同一个
  apiKey 可以路到不同推理家族（DeepSeek / Kimi / SenseAudio…）。
  一个 model 字符串 = 一种推理底座 = 群聊多元化的来源。

清单怎么定的：
  之前用 staging 网关扫了一批常见模型名，HTTP 200 的就是网关认的。
  目前 staging 上是这 4 个：
    - senseaudio-s2                  SenseAudio 自家文本模型(快、稳)
    - senseaudio-vl-1.0-260319       SenseAudio 多模态(图+文)
    - deepseek-v4-flash              DeepSeek 家族,推理路径独立
    - kimi-k2.6                      Moonshot Kimi,长上下文 + 中文偏好
  audioclaw 客户端模型下拉里的也是这套。
  生产网关支持更多模型(Claude / GPT / Qwen 等)时,把它们加进来即可,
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


# 注:列表顺序 = 默认"自动分配多模型"轮询顺序。把异质家族交错排在前面,
# 保证小群聊(3-5 人)也能拿到家族多样性。
MODELS: List[ModelInfo] = [
    ModelInfo(
        id='senseaudio-s2',
        name='SenseAudio S2',
        family='senseaudio',
        badge='S',
        description='SenseAudio 自家文本模型,快、稳。主C 默认',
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
        id='senseaudio-vl-1.0-260319',
        name='SenseAudio VL 1.0',
        family='senseaudio',
        badge='V',
        description='SenseAudio 多模态(图+文)。图片相关任务用',
    ),
]

# 主C 默认模型 — 在首席秘书 onboarding / 设置弹窗里可改
DEFAULT_MODERATOR_MODEL = 'senseaudio-s2'


def list_models() -> List[ModelInfo]:
    return list(MODELS)


def get_model(model_id: str) -> Optional[ModelInfo]:
    for m in MODELS:
        if m.id == model_id:
            return m
    return None


def is_known(model_id: str) -> bool:
    return get_model(model_id) is not None


def assign_models_round_robin(n: int, exclude_first_family: Optional[str] = None) -> List[str]:
    """给 n 个 agent 自动分配模型,尽量让相邻 agent 来自不同家族。

    exclude_first_family: 第一个分配位置避开这个 family(主C 通常是 senseaudio,
    第一个专家如果也是 senseaudio 就显得没多样性,这种场景给个排除提示)。

    返回 n 个 model_id 字符串,长度 = n。
    """
    if n <= 0:
        return []

    # 按家族分桶,然后交错抽
    by_family: dict[str, List[ModelInfo]] = {}
    for m in MODELS:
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
