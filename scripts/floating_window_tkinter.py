#!/usr/bin/env python3
"""
Windows/Linux tkinter 悬浮窗实现
紫色圆球，支持拖拽、右键菜单、位置保存、防抖
"""
import tkinter as tk
import json
import os
import sys
import subprocess
import threading
import time
from pathlib import Path

class FloatingWindow:
    def __init__(self):
        self.root = tk.Tk()
        self.root.attributes('-topmost', True)
        self.root.attributes('-toolwindow', True)
        self.root.geometry('80x80+100+100')
        self.root.resizable(False, False)
        self.root.overrideredirect(True)

        # 背景透明
        self.root.attributes('-transparentcolor', '#f0f0f0')
        self.root.config(bg='#f0f0f0')

        # 圆球 canvas（bd=0 消除边框，highlightthickness=0 消除高亮）
        self.canvas = tk.Canvas(
            self.root,
            width=80,
            height=80,
            bg='#f0f0f0',
            highlightthickness=0,
            bd=0
        )
        self.canvas.pack()

        self._draw_circle()

        # 事件绑定（关键：ButtonRelease-1 而不是 Button-1，防止按下时就打开）
        self.canvas.bind('<Button-1>', self._on_button_press)
        self.canvas.bind('<ButtonRelease-1>', self._on_left_click)
        self.canvas.bind('<Button-3>', self._on_right_click)
        self.canvas.bind('<B1-Motion>', self._on_drag)

        self.dragging = False
        self.drag_start_x = 0
        self.drag_start_y = 0
        self.window_start_x = 0
        self.window_start_y = 0
        self.last_click_time = 0
        self.click_debounce = 0.5  # 防抖：500ms

        # 配置文件
        self.config_dir = Path.home() / '.audioclaws' / 'skills' / 'SenseAudio_MultiAgentChat'
        self.config_file = self.config_dir / 'floating_pos.json'
        self.config_dir.mkdir(parents=True, exist_ok=True)

        self._load_position()
        self.web_url = 'http://127.0.0.1:50519'

    def _draw_circle(self):
        """绘制紫色圆球（光滑无毛刺）"""
        self.canvas.delete('all')

        # 主圆球（无边框）
        self.canvas.create_oval(
            2, 2, 78, 78,
            fill='#8B5CF6',
            outline='#8B5CF6'
        )

        # 深紫色边界（细线，模拟阴影）
        self.canvas.create_oval(
            1, 1, 79, 79,
            fill='',
            outline='#6D28D9',
            width=1
        )

        # 高亮点（左上，浅紫色）
        self.canvas.create_oval(
            12, 12, 32, 32,
            fill='#C4B5FD',
            outline=''
        )

    def _on_button_press(self, event):
        """按钮按下（记录拖拽起点）"""
        self.drag_start_x = event.x_root
        self.drag_start_y = event.y_root
        geom = self.root.geometry()
        self.window_start_x = int(geom.split('+')[1])
        self.window_start_y = int(geom.split('+')[2])
        self.dragging = False

    def _on_left_click(self, event):
        """左键松手（防抖打开）"""
        # 如果拖拽了超过 5 像素，就不打开
        dx = event.x_root - self.drag_start_x
        dy = event.y_root - self.drag_start_y
        if abs(dx) > 5 or abs(dy) > 5:
            self._save_position()
            return

        # 防抖：500ms 内只响应一次
        now = time.time()
        if now - self.last_click_time > self.click_debounce:
            self.last_click_time = now
            self._open_web_ui()

    def _on_right_click(self, event):
        """右键菜单"""
        menu = tk.Menu(self.root, tearoff=0, font=('Arial', 10))
        menu.add_command(label='打开 Web UI', command=self._open_web_ui)
        menu.add_command(label='显示日志', command=self._show_logs)
        menu.add_separator()
        menu.add_command(label='退出', command=self._exit)

        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _open_web_ui(self):
        """打开浏览器"""
        def open_browser():
            try:
                if sys.platform == 'win32':
                    os.startfile(self.web_url)
                else:
                    subprocess.run(['open', self.web_url])
            except Exception as e:
                print(f"[floating] 打开浏览器失败: {e}")

        threading.Thread(target=open_browser, daemon=True).start()

    def _show_logs(self):
        """显示日志"""
        log_file = Path.home() / '.audioclaws' / 'skills' / 'SenseAudio_MultiAgentChat' / 'logs' / 'floating.log'
        if log_file.exists():
            if sys.platform == 'win32':
                os.startfile(str(log_file.parent))
            else:
                subprocess.run(['open', str(log_file.parent)])

    def _on_drag(self, event):
        """拖拽窗口"""
        dx = event.x_root - self.drag_start_x
        dy = event.y_root - self.drag_start_y

        # 移动超过 5 像素才视为拖拽
        if abs(dx) > 5 or abs(dy) > 5:
            self.dragging = True
            new_x = self.window_start_x + dx
            new_y = self.window_start_y + dy
            self.root.geometry(f'80x80+{new_x}+{new_y}')

    def _load_position(self):
        """加载窗口位置"""
        if self.config_file.exists():
            try:
                with open(self.config_file) as f:
                    config = json.load(f)
                    x = config.get('x', 100)
                    y = config.get('y', 100)
                    self.root.geometry(f'80x80+{x}+{y}')
            except Exception:
                pass

    def _save_position(self):
        """保存窗口位置"""
        try:
            geom = self.root.geometry()
            parts = geom.split('+')
            x = int(parts[1])
            y = int(parts[2])
            with open(self.config_file, 'w') as f:
                json.dump({'x': x, 'y': y}, f)
        except Exception:
            pass

    def _exit(self):
        """退出"""
        self._save_position()
        self.root.quit()

    def run(self):
        """启动窗口"""
        self.root.mainloop()

if __name__ == '__main__':
    window = FloatingWindow()
    window.run()
