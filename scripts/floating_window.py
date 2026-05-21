#!/usr/bin/env python3
"""
跨平台悬浮窗分发层
- macOS: 使用 floating_button.py（PyObjC + Cocoa）
- Windows: 使用 floating_window_pywebview.py（PyWebView）
"""
import sys
import os

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPT_DIR)

def main():
    if sys.platform == 'darwin':
        # macOS: PyObjC 实现
        from floating_button import main as macos_main
        macos_main()
    else:
        # Windows/Linux: PyWebView 实现
        from floating_window_pywebview import main as webview_main
        webview_main()

if __name__ == '__main__':
    main()
