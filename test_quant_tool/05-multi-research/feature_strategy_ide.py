"""Chat 5 多-研讨 → C4 合规量化 IDE 工作台
特色:策略 IDE 沙箱 — 用户写 Python 策略代码,在受限沙箱里编译运行。
合规要点:纯工具,不代客理财,不承诺收益。
"""
from __future__ import annotations

import ast
import builtins
from dataclasses import dataclass
from typing import Callable, Optional

import numpy as np
import pandas as pd


# 沙箱允许的内置:基础类型 + 数学,不允许 IO/import/exec
_SAFE_BUILTINS = {
    'abs': abs, 'all': all, 'any': any, 'bool': bool, 'dict': dict,
    'enumerate': enumerate, 'filter': filter, 'float': float, 'int': int,
    'isinstance': isinstance, 'len': len, 'list': list, 'map': map,
    'max': max, 'min': min, 'range': range, 'reversed': reversed, 'round': round,
    'set': set, 'sorted': sorted, 'str': str, 'sum': sum, 'tuple': tuple, 'zip': zip,
    'print': print,
}

# 沙箱允许的库子集
_SAFE_GLOBALS = {
    '__builtins__': _SAFE_BUILTINS,
    'np': np,
    'pd': pd,
}


# AST 校验 — 禁止 import / 危险操作
_BANNED_NODES = (ast.Import, ast.ImportFrom)
_BANNED_NAMES = {'eval', 'exec', 'compile', 'open', '__import__',
                 '__builtins__', '__class__', '__bases__', '__subclasses__',
                 'globals', 'locals', 'getattr', 'setattr', 'delattr',
                 'os', 'sys', 'subprocess'}


def validate_strategy_code(code: str) -> tuple[bool, Optional[str]]:
    """静态校验策略代码。"""
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return False, f'语法错误: {e}'
    for node in ast.walk(tree):
        if isinstance(node, _BANNED_NODES):
            return False, '禁止 import — 沙箱不允许外部模块'
        if isinstance(node, ast.Name) and node.id in _BANNED_NAMES:
            return False, f'禁止使用 {node.id} — 安全限制'
        if isinstance(node, ast.Attribute):
            if node.attr in _BANNED_NAMES:
                return False, f'禁止访问 .{node.attr}'
    # 必须定义 generate_signal(df) 函数
    has_fn = any(
        isinstance(n, ast.FunctionDef) and n.name == 'generate_signal'
        for n in tree.body
    )
    if not has_fn:
        return False, '必须定义函数 generate_signal(df) -> pd.Series'
    return True, None


def compile_user_strategy(code: str) -> Optional[Callable]:
    """编译用户写的策略代码 → 可调用 fn(df) -> Series。"""
    ok, err = validate_strategy_code(code)
    if not ok:
        print(f'  [ide] 编译失败: {err}')
        return None
    local_ns = {}
    try:
        exec(compile(code, '<strategy>', 'exec'), dict(_SAFE_GLOBALS), local_ns)
    except Exception as e:
        print(f'  [ide] 运行时错误: {e}')
        return None
    fn = local_ns.get('generate_signal')
    if not callable(fn):
        print('  [ide] 编译完成但 generate_signal 不是可调用')
        return None
    return fn


@dataclass
class StrategySnippet:
    name: str
    author: str
    code: str


# 示例用户代码片段 — 简单的 RSI<25 买入策略
EXAMPLE_USER_STRATEGY = '''
def generate_signal(df):
    """用户自定义:RSI < 25 时持有 1,否则 0(不做空)。"""
    delta = df['close'].diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = (-delta.clip(upper=0)).rolling(14).mean()
    rs = gain / loss
    rsi = 100 - 100 / (1 + rs)
    sig = pd.Series(0, index=df.index, dtype=int)
    sig[rsi < 25] = 1
    return sig
'''


def demo(market: dict):
    print('\n── 特色模块:策略 IDE 沙箱(C4 合规量化 IDE 工作台) ──')
    print('  合规要点:纯工具 + 用户代码沙箱化 + 不承诺收益 + 不代客理财')
    print('  → 校验示例用户策略代码...')
    ok, err = validate_strategy_code(EXAMPLE_USER_STRATEGY)
    print(f'    校验结果: {"✓ 通过" if ok else f"✗ {err}"}')
    fn = compile_user_strategy(EXAMPLE_USER_STRATEGY)
    if fn:
        print('  → 编译完成,在 BTC 数据上运行...')
        df = market['BTC']
        sig = fn(df)
        in_position_days = (sig == 1).sum()
        print(f'    用户策略在 {len(df)} 天中持仓 {in_position_days} 天')
    # 演示恶意代码拦截
    print('  → 测试恶意代码拦截:')
    for malicious, expect_fail_reason in [
        ('import os\ndef generate_signal(df):\n    return df["close"]', 'import'),
        ('def generate_signal(df):\n    eval("1+1")\n    return df["close"]', 'eval'),
        ('def generate_signal(df):\n    open("/etc/passwd").read()\n    return df["close"]', 'open'),
    ]:
        ok, err = validate_strategy_code(malicious)
        print(f'    [{expect_fail_reason}] {"✗ 拦截" if not ok else "⚠ 漏放"}: {err}')
