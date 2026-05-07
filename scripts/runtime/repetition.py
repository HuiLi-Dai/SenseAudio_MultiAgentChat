"""简易重复观点检测：连续 N 条消息的语义相似度"""
from __future__ import annotations

import re
from collections import deque
from typing import Deque


def _normalize(s: str) -> str:
    s = re.sub(r'\s+', ' ', s).strip().lower()
    return s


def _jaccard(a: str, b: str) -> float:
    """简易 Jaccard 相似度（token 级）"""
    aw = set(re.findall(r'\w+', a))
    bw = set(re.findall(r'\w+', b))
    if not aw or not bw:
        return 0.0
    return len(aw & bw) / len(aw | bw)


class RepetitionDetector:
    def __init__(self, window: int = 6, similarity_threshold: float = 0.7, repeat_count: int = 3):
        self.window = window
        self.similarity_threshold = similarity_threshold
        self.repeat_count = repeat_count
        self._recent: Deque[str] = deque(maxlen=window)

    def reset(self) -> None:
        self._recent.clear()

    def add(self, text: str) -> bool:
        """加入一条新消息。返回是否检测到"重复观点"。"""
        norm = _normalize(text)
        if not norm:
            return False
        # 与历史比较
        similar = sum(1 for old in self._recent if _jaccard(norm, old) >= self.similarity_threshold)
        self._recent.append(norm)
        return similar + 1 >= self.repeat_count
