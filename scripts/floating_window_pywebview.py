#!/usr/bin/env python3
"""
PyWebView 跨平台悬浮窗实现
用 Web 技术（HTML/CSS/JS）实现悬浮窗，样式和功能与 macOS 一致
"""
import json
import os
import sys
import subprocess
import threading
from pathlib import Path

try:
    import webview
except ImportError:
    print("[floating] PyWebView not installed. Please run: pip install pywebview")
    sys.exit(1)


class FloatingWindowAPI:
    """悬浮窗后端 API"""

    def __init__(self):
        self.config_dir = Path.home() / '.audioclaws' / 'skills' / 'SenseAudio_MultiAgentChat'
        self.config_file = self.config_dir / 'floating_pos.json'
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.web_url = 'http://127.0.0.1:50519'

    def get_user_info(self):
        """获取当前用户信息"""
        try:
            # 从系统获取用户名
            username = os.getenv('USER') or os.getenv('USERNAME') or 'User'
            return {
                'name': username,
                'status': '已激活'
            }
        except Exception as e:
            print(f"[floating] Failed to get user info: {e}")
            return {'name': 'User', 'status': '已激活'}

    def open_web_ui(self):
        """打开 Web UI 浏览器"""
        def open_browser():
            try:
                if sys.platform == 'win32':
                    os.startfile(self.web_url)
                else:
                    subprocess.run(['open', self.web_url])
            except Exception as e:
                print(f"[floating] Failed to open browser: {e}")

        threading.Thread(target=open_browser, daemon=True).start()

    def show_logs(self):
        """显示日志目录"""
        log_dir = self.config_dir / 'logs'
        if log_dir.exists():
            try:
                if sys.platform == 'win32':
                    os.startfile(str(log_dir))
                else:
                    subprocess.run(['open', str(log_dir)])
            except Exception as e:
                print(f"[floating] Failed to show logs: {e}")

    def load_position(self):
        """加载保存的窗口位置"""
        if self.config_file.exists():
            try:
                with open(self.config_file) as f:
                    return json.load(f)
            except Exception as e:
                print(f"[floating] Failed to load position: {e}")
        return {'right': 20, 'bottom': 20}

    def save_position(self, right, bottom):
        """保存窗口位置"""
        try:
            with open(self.config_file, 'w') as f:
                json.dump({'right': right, 'bottom': bottom}, f)
        except Exception as e:
            print(f"[floating] Failed to save position: {e}")

    def exit_app(self):
        """退出应用"""
        webview.windows[0].destroy()


def main():
    """启动 PyWebView 悬浮窗"""
    api = FloatingWindowAPI()

    # 获取 HTML 文件路径
    script_dir = Path(__file__).parent
    html_file = script_dir / 'floating_window_ui.html'

    if not html_file.exists():
        print(f"[floating] HTML file not found: {html_file}")
        sys.exit(1)

    # 加载保存的位置
    pos = api.load_position()

    # 创建 PyWebView 窗口
    window = webview.create_window(
        title='SenseAudio 智囊团',
        url=f'file://{html_file}',
        js_api=api,
        width=100,
        height=100,
        x=None,  # 让系统自动计算位置
        y=None,
        resizable=False,
        frameless=True,
        background_color='#00000000',  # 透明背景
        transparent=True,
        easy_drag=False,  # 禁用默认拖拽，用 JS 实现
    )

    # 显示窗口
    webview.start(debug=False)


if __name__ == '__main__':
    main()
