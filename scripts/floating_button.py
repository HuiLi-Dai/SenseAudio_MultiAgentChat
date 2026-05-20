#!/usr/bin/env python3
"""macOS 悬浮启动按钮 — SenseAudio 智囊团的桌面入口

设计参考：Linear（深紫渐变）+ Stripe（金属质感）+ Liquid Glass

功能：
- 圆形按钮，64×64，渐变背景（#6366f1 → #ec4899）
- 三种状态：
  · 待命（脉冲呼吸光晕，紫色）— "启动智囊团"
  · 启动中（旋转环，金色）— "正在启动..."
  · 运行中（绿色脉冲）— "进入智囊团工作室"
- 单击：daemon 未运行 → 启动 + 打开浏览器；已运行 → 直接打开浏览器
- 鼠标悬停：tooltip 提示"启动智囊团 · 多专家协作工作室"
- 右键：菜单（启动 / 停止 / 打开工作室 / 查看日志 / 退出按钮）
- 拖动：默认在屏幕右下角；用户拖动后位置持久化

依赖：PyObjC（install.sh 自动装）
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

# PyObjC
import objc
from AppKit import (
    NSApp, NSApplication, NSPanel,
    NSWindow, NSWindowStyleMaskBorderless, NSWindowStyleMaskNonactivatingPanel,
    NSBackingStoreBuffered, NSColor, NSBezierPath,
    NSGradient, NSPoint, NSRect, NSSize,
    NSView, NSEvent, NSImage, NSImageView,
    NSStatusBar, NSMenu, NSMenuItem,
    NSScreen, NSTimer, NSObject,
    NSEventMaskLeftMouseDown, NSEventMaskRightMouseDown,
    NSShadow, NSTrackingArea,
    NSTrackingMouseEnteredAndExited, NSTrackingActiveAlways,
    NSCursor, NSFont, NSAttributedString,
    NSForegroundColorAttributeName, NSFontAttributeName,
    NSAlert,
)
from Foundation import NSMakeRect, NSMakePoint, NSMakeSize


SKILL_ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = SKILL_ROOT / 'logs'
PORT_FILE = LOG_DIR / 'web.port'
PID_FILE = LOG_DIR / 'runtime.pid'
RUN_DAEMON = SKILL_ROOT / 'run_daemon.sh'
INSTALL_SCRIPT = SKILL_ROOT / 'install.sh'
VENV_PY = SKILL_ROOT / '.venv' / 'bin' / 'python3'
POSITION_FILE = Path.home() / '.audioclaws' / 'multiagentchat' / 'floating_button.json'

BUTTON_DIAMETER = 64
PADDING = 14  # halo 余量

# 贴边收纳参数
EDGE_SNAP_PX = 12          # mouseUp 后离屏幕边缘多近触发吸附
TUCK_VISIBLE_PX = 14       # 收起后还露在屏幕里的可见量
HOVER_REVEAL_PX = 90       # 鼠标进入这个距离 → 弹出
RETUCK_DELAY_S = 0.5       # 鼠标离开多久 → 收回去
ANIM_DURATION = 0.18       # 弹出/收纳动画时长（NSWindow 自带过渡）

# Tooltip
TOOLTIP_PADDING_X = 12
TOOLTIP_PADDING_Y = 8
TOOLTIP_GAP = 10           # 与球的间距
TOOLTIP_DELAY_S = 0.25     # 悬停多久才显示

# 颜色（参考 Linear / Stripe）
COLOR_IDLE_FROM = (0x63 / 255, 0x66 / 255, 0xf1 / 255, 1.0)   # 紫蓝
COLOR_IDLE_TO = (0xec / 255, 0x48 / 255, 0x99 / 255, 1.0)     # 粉紫
COLOR_RUNNING_FROM = (0x10 / 255, 0xb9 / 255, 0x81 / 255, 1.0)  # 绿
COLOR_RUNNING_TO = (0x06 / 255, 0xa3 / 255, 0xb9 / 255, 1.0)    # 青
COLOR_LOADING_FROM = (0xfb / 255, 0xbf / 255, 0x24 / 255, 1.0)  # 金
COLOR_LOADING_TO = (0xf9 / 255, 0x73 / 255, 0x16 / 255, 1.0)    # 橙
COLOR_INSTALLING_FROM = (0x8b / 255, 0x5c / 255, 0xf6 / 255, 1.0)  # 浅紫
COLOR_INSTALLING_TO = (0x6d / 255, 0x28 / 255, 0xd9 / 255, 1.0)    # 深紫


def load_saved_position():
    if POSITION_FILE.exists():
        try:
            data = json.loads(POSITION_FILE.read_text())
            return data.get('x'), data.get('y')
        except Exception:
            pass
    return None, None


def save_position(x, y):
    try:
        POSITION_FILE.parent.mkdir(parents=True, exist_ok=True)
        POSITION_FILE.write_text(json.dumps({'x': x, 'y': y}))
    except Exception:
        pass


def get_default_position(panel_size):
    """默认右下角，距边缘 24px。"""
    screen = NSScreen.mainScreen()
    if screen is None:
        return 100, 100
    frame = screen.visibleFrame()
    x = frame.origin.x + frame.size.width - panel_size.width - 24
    y = frame.origin.y + 24
    return x, y


def _rect_intersection_area(a, b) -> float:
    ax1, ay1 = a.origin.x, a.origin.y
    ax2, ay2 = ax1 + a.size.width, ay1 + a.size.height
    bx1, by1 = b.origin.x, b.origin.y
    bx2, by2 = bx1 + b.size.width, by1 + b.size.height
    iw = max(0, min(ax2, bx2) - max(ax1, bx1))
    ih = max(0, min(ay2, by2) - max(ay1, by1))
    return iw * ih


def _best_visible_screen_for_rect(rect):
    """返回 rect 最适合归属的当前屏幕。

    多屏断开后,保存的坐标可能还在旧扩展屏区域。此时不能用中心点 fallback
    到旧侧边吸附逻辑,要选与当前可见区域重叠最多的屏幕;完全无重叠则回主屏。
    """
    screens = NSScreen.screens() or []
    best = None
    best_area = 0
    for s in screens:
        area = _rect_intersection_area(rect, s.visibleFrame())
        if area > best_area:
            best = s
            best_area = area
    if best is not None and best_area > 0:
        return best
    return NSScreen.mainScreen()


def clamp_rect_to_visible_screen(rect, margin=8):
    """把窗口完整推回当前屏幕可见区域内。"""
    screen = _best_visible_screen_for_rect(rect)
    if screen is None:
        return rect.origin.x, rect.origin.y, None
    sf = screen.visibleFrame()
    min_x = sf.origin.x + margin
    max_x = sf.origin.x + sf.size.width - rect.size.width - margin
    min_y = sf.origin.y + margin
    max_y = sf.origin.y + sf.size.height - rect.size.height - margin
    if max_x < min_x:
        min_x = max_x = sf.origin.x + max(0, (sf.size.width - rect.size.width) / 2)
    if max_y < min_y:
        min_y = max_y = sf.origin.y + max(0, (sf.size.height - rect.size.height) / 2)
    x = min(max(rect.origin.x, min_x), max_x)
    y = min(max(rect.origin.y, min_y), max_y)
    return x, y, screen


def _screen_containing_rect(rect):
    """找出包含给定 rect 中心点的屏幕。多屏扩展时返回球真正所在的屏。
    没找到(球在屏幕外)→ 返回主屏 fallback。"""
    cx = rect.origin.x + rect.size.width / 2
    cy = rect.origin.y + rect.size.height / 2
    screens = NSScreen.screens() or []
    for s in screens:
        f = s.frame()
        if (f.origin.x <= cx < f.origin.x + f.size.width
                and f.origin.y <= cy < f.origin.y + f.size.height):
            return s
    return _best_visible_screen_for_rect(rect)


def _screen_containing_point(x, y):
    """找出包含给定坐标点的屏幕(用于鼠标位置判定)。"""
    screens = NSScreen.screens() or []
    for s in screens:
        f = s.frame()
        if (f.origin.x <= x < f.origin.x + f.size.width
                and f.origin.y <= y < f.origin.y + f.size.height):
            return s
    return NSScreen.mainScreen()


def _screen_has_neighbor_on(side: str, self_frame, screens) -> bool:
    """检查 self_frame 的指定 side 外面是否有另一块屏与之相邻(贴近且有共同范围)。
    用于:tuck 时只吸附到"屏幕组合外缘",屏与屏之间的内边不允许吸附,
    否则球被吸到内边后实际上被相邻屏挡住,无法 hover 唤出。"""
    if self_frame is None:
        return False
    sx, sy = self_frame.origin.x, self_frame.origin.y
    sw, sh = self_frame.size.width, self_frame.size.height
    GAP_TOL = 4  # 屏间像素容差(macOS 多屏布局有时会有微小 gap)
    for s in (screens or []):
        f = s.frame()
        if (f.origin.x == sx and f.origin.y == sy
                and f.size.width == sw and f.size.height == sh):
            continue  # 自己跳过
        fx, fy = f.origin.x, f.origin.y
        fw, fh = f.size.width, f.size.height
        # 判断 f 是否覆盖 self 在指定方向上的"投影"(纵/横向有重叠)
        if side in ('left', 'right'):
            y_overlap = (fy < sy + sh) and (fy + fh > sy)
            if not y_overlap:
                continue
            if side == 'left' and abs((fx + fw) - sx) <= GAP_TOL:
                return True
            if side == 'right' and abs(fx - (sx + sw)) <= GAP_TOL:
                return True
        else:  # top / bottom
            x_overlap = (fx < sx + sw) and (fx + fw > sx)
            if not x_overlap:
                continue
            if side == 'bottom' and abs((fy + fh) - sy) <= GAP_TOL:
                return True
            if side == 'top' and abs(fy - (sy + sh)) <= GAP_TOL:
                return True
    return False


def is_daemon_running():
    if not PID_FILE.exists():
        return False
    try:
        pid = int(PID_FILE.read_text().strip())
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def get_web_url():
    if PORT_FILE.exists():
        try:
            port = int(PORT_FILE.read_text().strip())
            return f'http://127.0.0.1:{port}'
        except Exception:
            pass
    return None


# ============== 自定义 View（绘圆形按钮 + 处理鼠标）==============

class FloatingButtonView(NSView):
    state_text: str = 'idle'  # idle / loading / running

    def initWithFrame_(self, frame):
        self = objc.super(FloatingButtonView, self).initWithFrame_(frame)
        if self is None:
            return None
        self._state = 'idle'
        self._hover = False
        self._anim_phase = 0.0
        self._mouse_down_at = None
        self._drag_origin = None
        # 进入悬停区域追踪
        self._setupTracking()
        return self

    def _setupTracking(self):
        opts = NSTrackingMouseEnteredAndExited | NSTrackingActiveAlways
        ta = NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
            self.bounds(), opts, self, None,
        )
        self.addTrackingArea_(ta)

    def mouseEntered_(self, event):
        self._hover = True
        NSCursor.pointingHandCursor().push()
        self.setNeedsDisplay_(True)
        ctrl = self.window().delegate() if self.window() else None
        if ctrl and hasattr(ctrl, 'onHoverEnter'):
            ctrl.onHoverEnter()

    def mouseExited_(self, event):
        self._hover = False
        NSCursor.pop()
        self.setNeedsDisplay_(True)
        ctrl = self.window().delegate() if self.window() else None
        if ctrl and hasattr(ctrl, 'onHoverExit'):
            ctrl.onHoverExit()

    def setState_(self, s):
        self._state = s
        self.setNeedsDisplay_(True)

    def tickAnim_(self, _timer):
        self._anim_phase = (self._anim_phase + 0.03) % 1.0
        self.setNeedsDisplay_(True)

    def mouseDown_(self, event):
        self._mouse_down_at = time.time()
        self._drag_origin = NSEvent.mouseLocation()
        win = self.window()
        win_frame = win.frame()
        self._drag_window_origin = (win_frame.origin.x, win_frame.origin.y)
        # 按下立即收掉 tooltip，避免气泡跟着球到处跑
        ctrl = win.delegate() if win else None
        if ctrl and hasattr(ctrl, 'onHoverExit'):
            ctrl.onHoverExit()

    def mouseDragged_(self, event):
        if self._drag_origin is None:
            return
        cur = NSEvent.mouseLocation()
        dx = cur.x - self._drag_origin.x
        dy = cur.y - self._drag_origin.y
        win = self.window()
        new_x = self._drag_window_origin[0] + dx
        new_y = self._drag_window_origin[1] + dy
        win.setFrameOrigin_(NSMakePoint(new_x, new_y))

    def mouseUp_(self, event):
        # 点击 vs 拖拽：移动距离 < 4px && 时长 < 250ms
        if self._mouse_down_at is None or self._drag_origin is None:
            return
        dt = time.time() - self._mouse_down_at
        cur = NSEvent.mouseLocation()
        dist = abs(cur.x - self._drag_origin.x) + abs(cur.y - self._drag_origin.y)
        moved = dist >= 4
        if moved:
            # 拖动结束 — 让 controller 决定要不要贴边收纳（顺便保存位置）
            controller = self.window().delegate()
            if controller and hasattr(controller, '_maybeSnapAfterDrag'):
                controller._maybeSnapAfterDrag()
            else:
                wf = self.window().frame()
                save_position(wf.origin.x, wf.origin.y)
        elif dt < 0.6:
            # 当作单击
            controller = self.window().delegate()
            if controller and hasattr(controller, 'handleClick_'):
                controller.handleClick_(self)
        self._mouse_down_at = None
        self._drag_origin = None

    def rightMouseDown_(self, event):
        controller = self.window().delegate()
        if controller and hasattr(controller, 'showContextMenu_'):
            controller.showContextMenu_(event)

    def drawRect_(self, _rect):
        bounds = self.bounds()
        cx = bounds.size.width / 2
        cy = bounds.size.height / 2
        radius = BUTTON_DIAMETER / 2

        # 配色按状态
        if self._state == 'running':
            c1, c2 = COLOR_RUNNING_FROM, COLOR_RUNNING_TO
        elif self._state == 'loading':
            c1, c2 = COLOR_LOADING_FROM, COLOR_LOADING_TO
        elif self._state == 'installing':
            c1, c2 = COLOR_INSTALLING_FROM, COLOR_INSTALLING_TO
        else:
            c1, c2 = COLOR_IDLE_FROM, COLOR_IDLE_TO

        # 1) 外圈光晕（呼吸）
        breath = (1 + (0.5 + 0.5 * (1 if self._state != 'idle' else _sin(self._anim_phase * 6.28)))) / 2
        halo_r = radius + 6 + 4 * breath
        halo_color = NSColor.colorWithCalibratedRed_green_blue_alpha_(
            c1[0], c1[1], c1[2], 0.18 + 0.12 * breath,
        )
        halo_color.set()
        halo_path = NSBezierPath.bezierPathWithOvalInRect_(
            NSMakeRect(cx - halo_r, cy - halo_r, halo_r * 2, halo_r * 2)
        )
        halo_path.fill()

        # 2) 主圆 — 渐变
        button_rect = NSMakeRect(cx - radius, cy - radius, radius * 2, radius * 2)
        button_path = NSBezierPath.bezierPathWithOvalInRect_(button_rect)

        from_color = NSColor.colorWithCalibratedRed_green_blue_alpha_(*c1)
        to_color = NSColor.colorWithCalibratedRed_green_blue_alpha_(*c2)
        gradient = NSGradient.alloc().initWithStartingColor_endingColor_(from_color, to_color)
        gradient.drawInBezierPath_angle_(button_path, 135.0)

        # 3) Hover 高光
        if self._hover:
            hl = NSColor.colorWithCalibratedRed_green_blue_alpha_(1, 1, 1, 0.10)
            hl.set()
            button_path.fill()

        # 4) 内圈微光（顶部）— 玻璃质感
        inner_r = radius * 0.9
        gloss_rect = NSMakeRect(cx - inner_r, cy - inner_r * 0.2,
                                inner_r * 2, inner_r * 1.0)
        gloss_path = NSBezierPath.bezierPathWithOvalInRect_(gloss_rect)
        gloss_color = NSColor.colorWithCalibratedRed_green_blue_alpha_(1, 1, 1, 0.18)
        gloss_color.set()
        gloss_path.fill()

        # 5) 中心 emoji/glyph
        if self._state == 'installing':
            glyph = '⬇'
        elif self._state == 'loading':
            glyph = '⚡'
        elif self._state == 'running':
            glyph = '✓'
        else:
            glyph = '💬'
        from AppKit import NSAttributedString, NSFont
        from Foundation import NSDictionary
        attrs = {
            'NSFont': NSFont.systemFontOfSize_(26),
        }
        astr = NSAttributedString.alloc().initWithString_attributes_(glyph, attrs)
        size = astr.size()
        astr.drawAtPoint_(NSMakePoint(cx - size.width / 2, cy - size.height / 2 + 1))


def _sin(x):
    import math
    return math.sin(x * 2 * 3.14159) * 0.5 + 0.5


# ============== 提示气泡 ==============

class TooltipView(NSView):
    """深底白字圆角小气泡，drawRect 自绘。"""

    def initWithFrame_(self, frame):
        self = objc.super(TooltipView, self).initWithFrame_(frame)
        if self is None:
            return None
        self._text = ''
        return self

    @objc.python_method
    def setText(self, text):
        self._text = text or ''
        self.setNeedsDisplay_(True)

    @objc.python_method
    def measureSize(self, text):
        """测量文本能撑多大，返回 (w, h)。"""
        font = NSFont.systemFontOfSize_(12)
        attrs = {NSFontAttributeName: font}
        astr = NSAttributedString.alloc().initWithString_attributes_(text or '', attrs)
        sz = astr.size()
        return (sz.width + TOOLTIP_PADDING_X * 2, sz.height + TOOLTIP_PADDING_Y * 2)

    def drawRect_(self, _rect):
        # 圆角深色底
        bg = NSColor.colorWithCalibratedRed_green_blue_alpha_(0.10, 0.10, 0.12, 0.96)
        bg.set()
        path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            self.bounds(), 7, 7,
        )
        path.fill()
        # 文本
        if not self._text:
            return
        font = NSFont.systemFontOfSize_(12)
        attrs = {
            NSFontAttributeName: font,
            NSForegroundColorAttributeName: NSColor.whiteColor(),
        }
        astr = NSAttributedString.alloc().initWithString_attributes_(self._text, attrs)
        astr.drawAtPoint_(NSMakePoint(TOOLTIP_PADDING_X, TOOLTIP_PADDING_Y))


# ============== 控制器 ==============

class FloatingButtonController(NSObject):

    def initWithApp_(self, app):
        self = objc.super(FloatingButtonController, self).init()
        if self is None:
            return None
        self._app = app
        self._panel = None
        self._view = None
        self._timer = None
        self._status_timer = None
        # tuck 状态机
        self._tucked_side = None        # None / 'left' / 'right' / 'top' / 'bottom'
        self._full_origin = None        # 收纳前的完整位置 (x, y)
        self._is_revealed = False       # 当前是否已弹回完整可见
        self._mouse_left_at = None      # 鼠标离开时间，用于 retuck 防抖
        self._tuck_timer = None
        # tooltip
        self._tooltip_panel = None
        self._tooltip_view = None
        self._tooltip_show_timer = None
        self._setup()
        return self

    def _setup(self):
        size = NSMakeSize(BUTTON_DIAMETER + PADDING * 2, BUTTON_DIAMETER + PADDING * 2)

        sx, sy = load_saved_position()
        if sx is None:
            sx, sy = get_default_position(size)

        rect = NSMakeRect(sx, sy, size.width, size.height)
        cx, cy, _ = clamp_rect_to_visible_screen(rect)
        rect = NSMakeRect(cx, cy, size.width, size.height)

        # 用 NSPanel + NonactivatingPanel：点击不抢焦点
        style_mask = NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel
        panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            rect, style_mask, NSBackingStoreBuffered, False,
        )
        panel.setBackgroundColor_(NSColor.clearColor())
        panel.setOpaque_(False)
        panel.setHasShadow_(False)  # 关掉 macOS 系统阴影：之前那圈"黑边"就是它
        panel.setLevel_(25)  # NSStatusWindowLevel — 浮在最上层
        panel.setMovableByWindowBackground_(False)  # 由 view 自己处理拖拽
        panel.setIgnoresMouseEvents_(False)
        panel.setHidesOnDeactivate_(False)

        view = FloatingButtonView.alloc().initWithFrame_(NSMakeRect(0, 0, size.width, size.height))
        # 不用系统 setToolTip_：borderless NonactivatingPanel 上不稳定。改用自绘 tooltip 面板。
        panel.setContentView_(view)
        panel.setDelegate_(self)
        panel.makeKeyAndOrderFront_(None)
        panel.orderFrontRegardless()
        # 在所有 spaces 都显示
        try:
            from AppKit import NSWindowCollectionBehaviorCanJoinAllSpaces, NSWindowCollectionBehaviorStationary
            panel.setCollectionBehavior_(
                NSWindowCollectionBehaviorCanJoinAllSpaces | NSWindowCollectionBehaviorStationary,
            )
        except Exception:
            pass

        self._panel = panel
        self._view = view
        self._ensurePanelVisible(save=True)

        # 动画 timer（呼吸效果）
        self._timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            1.0 / 30, view, 'tickAnim:', None, True,
        )

        # 状态轮询 timer（每 1.5s 检查 daemon 状态）
        self._status_timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            1.5, self, 'pollStatus:', None, True,
        )
        self.pollStatus_(None)

        # tuck 检测 timer（每 80ms 检查鼠标位置；只在已 tuck 状态下做事）
        self._tuck_timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            0.08, self, 'pollTuck:', None, True,
        )

        # 启动时如果保存的位置已贴边，恢复 tuck 状态
        self._maybeSnapAfterDrag(animate=False)

    # ------- 贴边收纳 -------

    @objc.python_method
    def _ensurePanelVisible(self, save=False):
        """多屏切换/断开后,保证悬浮窗仍在当前可见屏幕里。"""
        if self._panel is None:
            return None
        wf = self._panel.frame()
        x, y, screen = clamp_rect_to_visible_screen(wf)
        moved = abs(x - wf.origin.x) > 0.5 or abs(y - wf.origin.y) > 0.5
        if moved:
            self._tucked_side = None
            self._is_revealed = False
            self._mouse_left_at = None
            self._full_origin = (x, y)
            self._panel.setFrame_display_animate_(
                NSMakeRect(x, y, wf.size.width, wf.size.height),
                True, False,
            )
            if save:
                save_position(x, y)
        return screen

    @objc.python_method
    def _maybeSnapAfterDrag(self, animate=True):
        """drag 结束时调用：检查是否离屏幕边缘足够近，是 → 进入 tuck 态。

        判定基准是 panel 的可见 frame（含 padding）。
        多屏扩展:用球所在屏做边缘判定,且**屏之间的内边不参与吸附**
        (避免球被 tuck 到两屏交界处,实际被相邻屏挡住、无法 hover 唤出)。"""
        if self._panel is None:
            return
        self._ensurePanelVisible(save=True)
        wf = self._panel.frame()
        screen = _screen_containing_rect(wf)
        if screen is None:
            return
        sf = screen.visibleFrame()
        all_screens = NSScreen.screens() or []
        sframe = screen.frame()  # 注意:邻接判定用 frame 不用 visibleFrame

        d_left = wf.origin.x - sf.origin.x
        d_right = (sf.origin.x + sf.size.width) - (wf.origin.x + wf.size.width)
        d_bottom = wf.origin.y - sf.origin.y
        d_top = (sf.origin.y + sf.size.height) - (wf.origin.y + wf.size.height)

        # 过滤候选边:跳过外侧有相邻屏的边(那是屏间内边,不该吸附)
        candidates = []
        for dist, side_name in [(d_left, 'left'), (d_right, 'right'),
                                  (d_bottom, 'bottom'), (d_top, 'top')]:
            if _screen_has_neighbor_on(side_name, sframe, all_screens):
                continue
            candidates.append((dist, side_name))

        if not candidates:
            # 极端情况:球所在屏四面都有相邻屏 → 不吸附,按当前位置存盘
            self._tucked_side = None
            self._is_revealed = False
            self._full_origin = (wf.origin.x, wf.origin.y)
            save_position(wf.origin.x, wf.origin.y)
            return

        nearest = min(candidates, key=lambda t: t[0])
        if nearest[0] > EDGE_SNAP_PX:
            # 不靠边 → 退出 tuck，按当前位置存盘
            self._tucked_side = None
            self._is_revealed = False
            self._full_origin = (wf.origin.x, wf.origin.y)
            save_position(wf.origin.x, wf.origin.y)
            return

        side = nearest[1]
        # 记录"完整可见"位置（向内推一点，免得吸附无视用户的精修）
        full = self._snapFullPosition(side, sf, wf)
        self._full_origin = full
        self._tucked_side = side
        self._is_revealed = False
        target = self._tuckedPosition(side, sf, wf)
        self._panel.setFrame_display_animate_(
            NSMakeRect(target[0], target[1], wf.size.width, wf.size.height),
            True, animate,
        )
        # 持久化时保存"完整位置"，下次启动直接进 tuck 态
        save_position(full[0], full[1])

    @objc.python_method
    def _snapFullPosition(self, side, sf, wf):
        x, y = wf.origin.x, wf.origin.y
        if side == 'left':
            x = sf.origin.x  # 紧贴左
        elif side == 'right':
            x = sf.origin.x + sf.size.width - wf.size.width
        elif side == 'bottom':
            y = sf.origin.y
        elif side == 'top':
            y = sf.origin.y + sf.size.height - wf.size.height
        rect = NSMakeRect(x, y, wf.size.width, wf.size.height)
        cx, cy, _ = clamp_rect_to_visible_screen(rect, margin=0)
        return (cx, cy)

    @objc.python_method
    def _tuckedPosition(self, side, sf, wf):
        full_rect = NSMakeRect(self._full_origin[0], self._full_origin[1], wf.size.width, wf.size.height)
        x, y, _ = clamp_rect_to_visible_screen(full_rect, margin=0)
        if side == 'left':
            x = sf.origin.x - wf.size.width + TUCK_VISIBLE_PX
        elif side == 'right':
            x = sf.origin.x + sf.size.width - TUCK_VISIBLE_PX
        elif side == 'bottom':
            y = sf.origin.y - wf.size.height + TUCK_VISIBLE_PX
        elif side == 'top':
            y = sf.origin.y + sf.size.height - TUCK_VISIBLE_PX
        return (x, y)

    def pollTuck_(self, _t):
        if self._tucked_side is None or self._panel is None or self._full_origin is None:
            # 处理扩展屏断开/布局变化:普通态直接把窗体拉回当前任一可见屏幕。
            self._ensurePanelVisible(save=True)
            return
        # 收纳态不能 clamp 当前半隐藏 frame,否则会破坏贴边收纳。只校正收纳前的完整位置。
        wf0 = self._panel.frame()
        full_rect = NSMakeRect(self._full_origin[0], self._full_origin[1], wf0.size.width, wf0.size.height)
        fx, fy, _ = clamp_rect_to_visible_screen(full_rect)
        if abs(fx - self._full_origin[0]) > 0.5 or abs(fy - self._full_origin[1]) > 0.5:
            self._tucked_side = None
            self._is_revealed = False
            self._mouse_left_at = None
            self._full_origin = (fx, fy)
            self._panel.setFrame_display_animate_(
                NSMakeRect(fx, fy, wf0.size.width, wf0.size.height),
                True, False,
            )
            save_position(fx, fy)
            return
        # 拖动中不 retuck（让用户能从 tuck 态拽出来）
        if self._view and self._view._mouse_down_at is not None:
            return

        wf = self._panel.frame()
        screen = _screen_containing_rect(wf)
        if screen is None:
            return
        sf = screen.visibleFrame()

        # 球当前的中心在屏幕坐标
        cx = wf.origin.x + wf.size.width / 2
        cy = wf.origin.y + wf.size.height / 2

        m = NSEvent.mouseLocation()
        # 多屏:只有鼠标跟球在同一块屏幕时,才考虑 hover reveal
        # (鼠标在主屏,球在副屏 → 鼠标位置不该触发副屏球的 reveal)
        mouse_screen = _screen_containing_point(m.x, m.y)
        if mouse_screen is not None and screen is not None:
            try:
                if mouse_screen.frame() != screen.frame():
                    # 鼠标不在球的屏幕上 → 直接判定不 near
                    self._mouse_left_at = None
                    if self._is_revealed:
                        tx, ty = self._tuckedPosition(self._tucked_side, sf, wf)
                        self._panel.setFrame_display_animate_(
                            NSMakeRect(tx, ty, wf.size.width, wf.size.height),
                            True, True,
                        )
                        self._is_revealed = False
                    return
            except Exception:
                pass

        # 距离判定按"球应该露出来的那条边"度量：
        # 比如左侧 tucked，鼠标 x 越靠近屏幕左边越算"接近"
        side = self._tucked_side
        if side == 'left':
            near = m.x <= sf.origin.x + HOVER_REVEAL_PX and abs(m.y - cy) < wf.size.height
        elif side == 'right':
            near = m.x >= sf.origin.x + sf.size.width - HOVER_REVEAL_PX and abs(m.y - cy) < wf.size.height
        elif side == 'bottom':
            near = m.y <= sf.origin.y + HOVER_REVEAL_PX and abs(m.x - cx) < wf.size.width
        elif side == 'top':
            near = m.y >= sf.origin.y + sf.size.height - HOVER_REVEAL_PX and abs(m.x - cx) < wf.size.width
        else:
            near = False

        now = time.time()
        if near:
            self._mouse_left_at = None
            if not self._is_revealed:
                fx, fy = self._full_origin
                self._panel.setFrame_display_animate_(
                    NSMakeRect(fx, fy, wf.size.width, wf.size.height),
                    True, True,
                )
                self._is_revealed = True
        else:
            if self._is_revealed:
                if self._mouse_left_at is None:
                    self._mouse_left_at = now
                elif now - self._mouse_left_at >= RETUCK_DELAY_S:
                    tx, ty = self._tuckedPosition(side, sf, wf)
                    self._panel.setFrame_display_animate_(
                        NSMakeRect(tx, ty, wf.size.width, wf.size.height),
                        True, True,
                    )
                    self._is_revealed = False
                    self._mouse_left_at = None

    # ------- 悬停提示气泡 -------

    @objc.python_method
    def _ensureTooltipPanel(self):
        if self._tooltip_panel is not None:
            return
        rect = NSMakeRect(0, 0, 200, 40)
        style_mask = NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel
        panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            rect, style_mask, NSBackingStoreBuffered, False,
        )
        panel.setBackgroundColor_(NSColor.clearColor())
        panel.setOpaque_(False)
        panel.setHasShadow_(False)
        panel.setLevel_(26)  # 比球（25）高一层
        panel.setIgnoresMouseEvents_(True)
        panel.setHidesOnDeactivate_(False)
        try:
            from AppKit import NSWindowCollectionBehaviorCanJoinAllSpaces, NSWindowCollectionBehaviorStationary
            panel.setCollectionBehavior_(
                NSWindowCollectionBehaviorCanJoinAllSpaces | NSWindowCollectionBehaviorStationary,
            )
        except Exception:
            pass
        view = TooltipView.alloc().initWithFrame_(rect)
        panel.setContentView_(view)
        self._tooltip_panel = panel
        self._tooltip_view = view

    @objc.python_method
    def _currentTooltipText(self):
        s = self._view._state if self._view else 'idle'
        if s == 'installing':
            return '智囊团 · 正在安装依赖（约 30-60 秒）\n这一步只做一次，装完自动进入待命态'
        if s == 'loading':
            return '智囊团 · 启动中…'
        if s == 'running':
            return '智囊团已就绪 · 点击进入工作室\n右键: 更多操作 / 拖到边缘自动收纳'
        return '智囊团 · 多专家协作工作室\n点击启动 · 右键更多 · 拖到边缘自动收纳'

    def showTooltipDelayed_(self, _t):
        # 延时触发——避免一闪而过的悬停弹出气泡
        if self._view is None or not self._view._hover:
            return
        self._showTooltipNow()

    @objc.python_method
    def _showTooltipNow(self):
        if self._panel is None:
            return
        self._ensureTooltipPanel()
        text = self._currentTooltipText()
        # 测量并 resize
        w, h = self._tooltip_view.measureSize(text)
        self._tooltip_view.setFrameSize_(NSMakeSize(w, h))
        self._tooltip_panel.setContentSize_(NSMakeSize(w, h))
        self._tooltip_view.setText(text)
        # 定位：默认在球上方居中；上方放不下则改下方
        wf = self._panel.frame()
        ball_cx = wf.origin.x + wf.size.width / 2
        ball_top = wf.origin.y + wf.size.height
        ball_bottom = wf.origin.y
        # 多屏:tooltip 防越界按球所在屏来算
        screen = _screen_containing_rect(wf)
        sf = screen.visibleFrame() if screen else None
        tx = ball_cx - w / 2
        ty = ball_top + TOOLTIP_GAP - PADDING  # 减 PADDING 是因为球本体并不占满 panel
        if sf is not None:
            # 防越界：左右
            tx = max(sf.origin.x + 8, min(sf.origin.x + sf.size.width - w - 8, tx))
            # 顶部放不下 → 改放下方
            if ty + h > sf.origin.y + sf.size.height - 4:
                ty = ball_bottom - h - TOOLTIP_GAP + PADDING
        self._tooltip_panel.setFrameOrigin_(NSMakePoint(tx, ty))
        self._tooltip_panel.orderFrontRegardless()

    @objc.python_method
    def _hideTooltip(self):
        if self._tooltip_show_timer is not None:
            try: self._tooltip_show_timer.invalidate()
            except Exception: pass
            self._tooltip_show_timer = None
        if self._tooltip_panel is not None:
            self._tooltip_panel.orderOut_(None)

    @objc.python_method
    def onHoverEnter(self):
        # 取消上一个 hide，再排一个 delayed show
        if self._tooltip_show_timer is not None:
            try: self._tooltip_show_timer.invalidate()
            except Exception: pass
        self._tooltip_show_timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            TOOLTIP_DELAY_S, self, 'showTooltipDelayed:', None, False,
        )

    @objc.python_method
    def onHoverExit(self):
        self._hideTooltip()

    def pollStatus_(self, _t):
        running = is_daemon_running()
        new_state = 'running' if running else 'idle'
        # loading / installing 是用户主动触发的瞬时态，pollStatus 不要覆盖
        if self._view._state in ('loading', 'installing'):
            return
        if self._view._state != new_state:
            self._view.setState_(new_state)
            # 状态变了，如果 tooltip 正在显示，刷新文本
            if self._tooltip_panel is not None and self._tooltip_panel.isVisible():
                self._showTooltipNow()

    def handleClick_(self, _sender):
        running = is_daemon_running()
        if running:
            url = get_web_url()
            if url:
                subprocess.Popen(['open', url])
            return
        # 启动前先看依赖在不在；不在就先安装（罕见，主要兜底用户手贱删了 .venv 的情况）
        if not VENV_PY.exists():
            self._view.setState_('installing')
            threading.Thread(target=self._do_install_then_start, daemon=True).start()
            return
        # 启动
        self._view.setState_('loading')
        threading.Thread(target=self._do_start, daemon=True).start()

    @objc.python_method
    def _do_install_then_start(self):
        """venv 缺失 → 跑 install.sh，装完直接 _do_start。"""
        try:
            # tooltip 跟着新状态刷新
            if self._tooltip_panel is not None and self._tooltip_panel.isVisible():
                self._showTooltipNow()
            proc = subprocess.run(
                ['bash', str(INSTALL_SCRIPT)],
                cwd=str(SKILL_ROOT),
                capture_output=True, text=True, timeout=300, check=False,
            )
            if proc.returncode != 0 or not VENV_PY.exists():
                # 装败了 → 回到 idle，并打开日志方便用户排查
                self._view.setState_('idle')
                fail_log = LOG_DIR / 'install.fail.log'
                try:
                    fail_log.parent.mkdir(parents=True, exist_ok=True)
                    fail_log.write_text(
                        f'[install rc={proc.returncode}]\n\n'
                        f'--- stdout ---\n{proc.stdout}\n\n'
                        f'--- stderr ---\n{proc.stderr}\n'
                    )
                    subprocess.Popen(['open', str(fail_log)])
                except Exception:
                    pass
                return
        except Exception:
            self._view.setState_('idle')
            return
        # 装完了，紧接着跑常规启动流程
        self._view.setState_('loading')
        self._do_start()

    @objc.python_method
    def _do_start(self):
        try:
            subprocess.run(['bash', str(RUN_DAEMON), 'start'],
                           cwd=str(SKILL_ROOT),
                           capture_output=True, timeout=20)
            # 等 1 秒让端口写入
            for _ in range(20):
                if is_daemon_running() and PORT_FILE.exists():
                    break
                time.sleep(0.2)
            url = get_web_url()
            if url:
                subprocess.Popen(['open', url])
        except Exception:
            pass
        finally:
            # 状态由 pollStatus 自动更新，但先把 loading 解除
            self._view.setState_('running' if is_daemon_running() else 'idle')

    def showContextMenu_(self, event):
        menu = NSMenu.alloc().init()
        running = is_daemon_running()
        # 顶部一行说明（disabled 显示）
        title_item = NSMenuItem.alloc().init()
        title_item.setTitle_('SenseAudio · 智囊团')
        title_item.setEnabled_(False)
        menu.addItem_(title_item)
        menu.addItem_(NSMenuItem.separatorItem())
        if running:
            menu.addItemWithTitle_action_keyEquivalent_('进入工作室（打开浏览器）', 'menuOpen:', '').setTarget_(self)
            menu.addItemWithTitle_action_keyEquivalent_('停止服务', 'menuStop:', '').setTarget_(self)
        else:
            menu.addItemWithTitle_action_keyEquivalent_('启动智囊团', 'menuStart:', '').setTarget_(self)
        menu.addItem_(NSMenuItem.separatorItem())
        menu.addItemWithTitle_action_keyEquivalent_('查看日志', 'menuLogs:', '').setTarget_(self)
        menu.addItemWithTitle_action_keyEquivalent_('重置悬浮窗位置', 'menuResetPos:', '').setTarget_(self)
        menu.addItem_(NSMenuItem.separatorItem())
        menu.addItemWithTitle_action_keyEquivalent_('退出', 'menuQuit:', '').setTarget_(self)
        NSMenu.popUpContextMenu_withEvent_forView_(menu, event, self._view)

    def menuStart_(self, _s):
        self.handleClick_(None)

    def menuOpen_(self, _s):
        url = get_web_url()
        if url:
            subprocess.Popen(['open', url])

    def menuStop_(self, _s):
        threading.Thread(
            target=lambda: subprocess.run(['bash', str(RUN_DAEMON), 'stop'],
                                          cwd=str(SKILL_ROOT)),
            daemon=True,
        ).start()

    def menuLogs_(self, _s):
        log_path = LOG_DIR / 'runtime.log'
        if log_path.exists():
            subprocess.Popen(['open', '-a', 'Console', str(log_path)])

    def menuResetPos_(self, _s):
        size = self._panel.frame().size
        x, y = get_default_position(size)
        rect = NSMakeRect(x, y, size.width, size.height)
        x, y, _ = clamp_rect_to_visible_screen(rect)
        self._tucked_side = None
        self._is_revealed = False
        self._full_origin = (x, y)
        self._panel.setFrameOrigin_(NSMakePoint(x, y))
        save_position(x, y)

    def menuQuit_(self, _s):
        # 退出前先确认；告诉用户怎么找回，避免一不小心点了就再也不知道怎么回来
        alert = NSAlert.alloc().init()
        alert.setMessageText_('确认退出悬浮球？')
        alert.setInformativeText_(
            '退出后悬浮球不再显示。\n\n'
            '想找回时，在 audioclaw 主聊天里重新调用一次「智囊团」skill 即可恢复。'
        )
        alert.addButtonWithTitle_('确认退出')
        alert.addButtonWithTitle_('取消')
        # NSAlertFirstButtonReturn = 1000（"确认退出"）；用户点取消 → 1001，啥也不做
        if alert.runModal() == 1000:
            self._app.terminate_(self)


def main():
    app = NSApplication.sharedApplication()
    # LSUIElement: 不显示 Dock 图标
    from AppKit import NSApplicationActivationPolicyAccessory
    app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    controller = FloatingButtonController.alloc().initWithApp_(app)
    app.run()


if __name__ == '__main__':
    main()
