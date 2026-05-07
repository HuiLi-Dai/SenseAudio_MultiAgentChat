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
    required.append(('AppKit', 'macOS 悬浮按钮 (PyObjC)'))
for mod, purpose in required:
    try:
        __import__(mod)
        print(f"[install] ✓ {mod} ({purpose})")
    except ImportError as e:
        print(f"[install][error] ✗ {mod}: {e}")
        sys.exit(1)
PY

chmod +x install.sh run.sh run_daemon.sh run_floating.sh skill_entry.sh autostart.sh 2>/dev/null || true

# macOS 自动注册 LaunchAgent，使悬浮按钮开机自启
if [ "$(uname)" = "Darwin" ]; then
    echo ""
    echo "[install] 注册 macOS 开机自启（悬浮按钮）..."
    bash "$SCRIPT_DIR/autostart.sh" enable 2>&1 | sed 's/^/  /'
fi

echo ""
echo "[install] ✓ 安装完成"
echo "[install] 屏幕右下角的紫色悬浮球已就位 — 点它即可启动并打开 Web UI"
