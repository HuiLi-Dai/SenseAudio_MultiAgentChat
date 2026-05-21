#!/usr/bin/env python3
"""
跨平台悬浮窗分发层
- macOS: 使用 floating_button.py（PyObjC + Cocoa）
- Windows/Linux: 使用 floating_window_tkinter.py（tkinter）
"""
import sys
import os

# 脚本所在目录
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

if sys.platform == 'darwin':
    # macOS: 导入并运行 floating_button.py
    sys.path.insert(0, SCRIPT_DIR)
    from floating_button import main
    if __name__ == '__main__':
        main()
else:
    # Windows/Linux: 导入并运行 floating_window_tkinter.py
    sys.path.insert(0, SCRIPT_DIR)
    from floating_window_tkinter import FloatingWindow
    if __name__ == '__main__':
        window = FloatingWindow()
        window.run()
