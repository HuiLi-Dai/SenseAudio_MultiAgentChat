#!/usr/bin/env bash
# Bootstrap for SenseAudio_MultiAgentChat
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo "[install] SenseAudio_MultiAgentChat — setup"
echo "[install] working dir: $SCRIPT_DIR"

if ! command -v python3 >/dev/null 2>&1; then
    echo "[install][error] python3 not found. Please install Python 3.9+."
    exit 1
fi
PY_VER=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")')
echo "[install] system python3: $PY_VER"
python3 - <<'PY'
import sys
if sys.version_info < (3, 9):
    print(f"[install][error] Python 3.9+ required, got {sys.version_info.major}.{sys.version_info.minor}")
    sys.exit(1)
PY

VENV_DIR="$SCRIPT_DIR/.venv"
if [ ! -d "$VENV_DIR" ]; then
    echo "[install] 创建独立 Python 虚拟环境: .venv/"
    python3 -m venv "$VENV_DIR"
else
    echo "[install] 复用已有 venv: .venv/"
fi

VENV_PY="$VENV_DIR/bin/python3"
VENV_PIP="$VENV_DIR/bin/pip"
[ -x "$VENV_PY" ] || { echo "[install][error] venv 创建失败"; exit 1; }

echo "[install] 升级 pip / wheel / setuptools..."
"$VENV_PIP" install --quiet --upgrade pip wheel setuptools

echo "[install] 安装 Python 依赖..."
"$VENV_PIP" install --quiet -r requirements.txt

echo "[install] 验证依赖..."
"$VENV_PY" - <<'PY'
import sys
required = [('yaml', 'YAML 配置')]
if sys.platform == 'darwin':
    required.extend([
        ('AppKit', 'macOS 悬浮按钮 (PyObjC)'),
        ('tkinter', 'Tkinter (通常随 Python 自带)')
    ])
elif sys.platform == 'win32':
    required.extend([
        ('tkinter', '悬浮窗'),
        ('pystray', '系统托盘支持'),
        ('PIL', 'Pillow 图像库')
    ])
for mod, purpose in required:
    try:
        __import__(mod)
        print(f"[install] ✓ {mod} ({purpose})")
    except ImportError as e:
        print(f"[install][error] ✗ {mod}: {e}")
        sys.exit(1)
PY

chmod +x install.sh run.sh run_daemon.sh run_floating.sh skill_entry.sh autostart.sh 2>/dev/null || true

echo ""
echo "[install] 启动悬浮窗服务..."

# macOS: 注册开机自启 + 立即启动浮窗
if [ "$(uname)" = "Darwin" ]; then
    bash "$SCRIPT_DIR/autostart.sh" enable 2>&1 | sed 's/^/  /'
fi

# 跨平台立即启动浮窗
bash "$SCRIPT_DIR/run_floating.sh" start 2>&1 | sed 's/^/  /'

echo ""
echo "[install] ✓ 安装完成"
echo "[install]"
echo "[install] 🎉 悬浮窗已启动！屏幕右下角应该看到紫色悬浮球"
echo "[install]"
echo "[install] 点击悬浮球可以："
echo "[install]   • 启动多 Agent 群聊"
echo "[install]   • 查看讨论历史"
echo "[install]   • 配置 Agent"
echo "[install]"
