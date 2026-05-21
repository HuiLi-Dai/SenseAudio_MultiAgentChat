#!/usr/bin/env python3
"""
Windows/Linux tkinter 悬浮窗实现
紫色小圆球，支持拖拽、右键菜单、位置保存
"""
import tkinter as tk
from tkinter import font as tkfont
import json
import os
import sys
import subprocess
import threading
from pathlib import Path

class FloatingWindow:
    def __init__(self):
        self.root = tk.Tk()
        self.root.attributes('-topmost', True)
        self.root.attributes('-toolwindow', True)  # 不显示在任务栏，支持 Windows
        self.root.geometry('80x80+100+100')
        self.root.resizable(False, False)

        # 无边框
        self.root.overrideredirect(True)

        # 背景透明（尽可能）
        self.root.attributes('-transparentcolor', '#f0f0f0')
        self.root.config(bg='#f0f0f0')

        # 创建圆球 canvas（增大尺寸，改进抗锯齿）
        self.canvas = tk.Canvas(
            self.root,
            width=80,
            height=80,
            bg='#f0f0f0',
            highlightthickness=0,
            relief='flat',
            bd=0
        )
        self.canvas.pack(fill='both', expand=True)

        # 绘制紫色圆球
        self._draw_circle()

        # 绑定事件（改为 ButtonRelease 以支持拖拽和点击区分）
        self.canvas.bind('<Button-1>', self._on_press)
        self.canvas.bind('<Button-3>', self._on_right_click)
        self.canvas.bind('<B1-Motion>', self._on_drag)
        self.canvas.bind('<ButtonRelease-1>', self._on_release)

        self.dragging = False
        self.drag_start_x = 0
        self.drag_start_y = 0
        self.window_start_x = 0
        self.window_start_y = 0
        self.mouse_moved = False  # 记录鼠标是否移动过

        # 配置文件位置
        self.config_dir = Path.home() / '.audioclaws' / 'skills' / 'SenseAudio_MultiAgentChat'
        self.config_file = self.config_dir / 'floating_pos.json'
        self.config_dir.mkdir(parents=True, exist_ok=True)

        # 加载保存的位置
        self._load_position()

        # Web 服务地址
        self.web_url = 'http://127.0.0.1:50519'

    def _draw_circle(self):
        """绘制紫色圆球（高质量渲染）"""
        self.canvas.delete('all')
        # 主圆球（减小线宽使边缘更平滑）
        self.canvas.create_oval(
            2, 2, 78, 78,
            fill='#8B5CF6',  # 紫色 (#8B5CF6)
            outline='#7C3AED',  # 深紫色边框
            width=1
        )
        # 内部渐变效果（用椭圆模拟深度）
        self.canvas.create_oval(
            8, 8, 72, 72,
            fill='#A78BFA',  # 浅紫色
            outline='',
        )
        # 高亮点（模拟光泽，左上）
        self.canvas.create_oval(
            12, 12, 28, 28,
            fill='#C4B5FD',  # 更浅的紫色
            outline='',
        )

    def _on_press(self, event):
        """鼠标按下 → 记录初始状态"""
        self.mouse_moved = False

    def _on_right_click(self, event):
        """右键菜单"""
        menu = tk.Menu(
            self.root,
            tearoff=0,
            bg='#f3f4f6',
            fg='#111827',
            activebackground='#8B5CF6',
            activeforeground='#ffffff',
            relief='flat',
            bd=0,
            font=('System', 11)
        )
        menu.add_command(label='打开 Web UI', command=self._open_web_ui)
        menu.add_command(label='显示日志', command=self._show_logs)
        menu.add_separator()
        menu.add_command(label='退出', command=self._exit)

        # 菜单位置（相对于鼠标）
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _open_web_ui(self):
        """打开浏览器访问 Web UI"""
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
        else:
            print("[floating] 日志文件不存在")

    def _on_drag(self, event):
        """拖拽窗口"""
        self.mouse_moved = True

        if not self.dragging:
            self.dragging = True
            self.drag_start_x = event.x_root
            self.drag_start_y = event.y_root
            # 获取窗口当前位置
            geom = self.root.geometry()
            self.window_start_x = int(geom.split('+')[1])
            self.window_start_y = int(geom.split('+')[2])

        # 计算新位置
        dx = event.x_root - self.drag_start_x
        dy = event.y_root - self.drag_start_y
        new_x = self.window_start_x + dx
        new_y = self.window_start_y + dy

        self.root.geometry(f'80x80+{new_x}+{new_y}')

    def _on_release(self, event):
        """鼠标松手 → 如果是纯点击（没有拖拽）则打开 Web UI"""
        if self.dragging:
            # 拖拽结束，保存位置
            self.dragging = False
            self._save_position()
        elif not self.mouse_moved:
            # 纯点击（没有移动鼠标），打开 Web UI
            self._open_web_ui()

    def _load_position(self):
        """从配置文件加载窗口位置"""
        if self.config_file.exists():
            try:
                with open(self.config_file) as f:
                    config = json.load(f)
                    x = config.get('x', 100)
                    y = config.get('y', 100)
                    self.root.geometry(f'80x80+{x}+{y}')
            except Exception as e:
                print(f"[floating] 加载位置失败: {e}")

    def _save_position(self):
        """保存窗口位置到配置文件"""
        try:
            geom = self.root.geometry()
            parts = geom.split('+')
            x = int(parts[1])
            y = int(parts[2])
            config = {'x': x, 'y': y}
            with open(self.config_file, 'w') as f:
                json.dump(config, f)
        except Exception as e:
            print(f"[floating] 保存位置失败: {e}")

    def _exit(self):
        """退出"""
        self.root.quit()

    def run(self):
        """启动窗口"""
        self.root.mainloop()

if __name__ == '__main__':
    window = FloatingWindow()
    window.run()
