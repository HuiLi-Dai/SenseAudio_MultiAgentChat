#!/usr/bin/env bash
# 统一入口：Claw 调 skill 时执行此脚本。
#
# 关键职责：
#   1) 首次进入：检测 .venv 缺失 → 自动跑 install.sh（输出实时回显到调用方/Claw 聊天）
#   2) 已安装：把悬浮按钮拉起来，不用户操心
#   3) 默认 fire-and-forget，不阻塞 Claw
#
# 用法：
#   bash skill_entry.sh start      # 默认。首次会装依赖；之后只确保悬浮按钮在跑
#   bash skill_entry.sh stop
#   bash skill_entry.sh open       # 直接打开 Web UI（必要时拉起 daemon）
#   bash skill_entry.sh status
#   bash skill_entry.sh logs
set -e
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

VENV_PY="$SCRIPT_DIR/.venv/bin/python3"

# ----- 首次安装：自我引导 -----
needs_install() { [ ! -x "$VENV_PY" ]; }

bootstrap_install() {
    cat <<'BANNER'
╔══════════════════════════════════════════════════════════════╗
║  SenseAudio · 智囊团  ·  首次运行                            ║
║                                                              ║
║  正在为这个 skill 安装独立 Python 环境与依赖（约 30-60 秒）  ║
║  这一步只在第一次运行时发生。完成后悬浮按钮会自动出现。      ║
╚══════════════════════════════════════════════════════════════╝
BANNER
    if ! bash "$SCRIPT_DIR/install.sh"; then
        echo ""
        echo "[skill_entry][error] 安装失败 — 上方有具体日志。常见原因："
        echo "  - 缺 python3 (需 3.9+)：到 python.org 装一个，或 brew install python@3.11"
        echo "  - 网络不通：pip 拿不到包，开下代理重试"
        echo "  - 磁盘没空间"
        return 1
    fi
    echo ""
    echo "✓ 安装完成。屏幕右下角应该已经出现悬浮按钮，点它进工作室。"
    return 0
}

# ----- 确保悬浮按钮在跑（已安装时） -----
ensure_floating_running() {
    if [ "$(uname)" != "Darwin" ]; then
        # 非 macOS 没悬浮按钮，直接起 daemon
        bash "$SCRIPT_DIR/run_daemon.sh" start
        return $?
    fi
    # autostart enable 是幂等的：unload+load 一次性把按钮拉起来
    if bash "$SCRIPT_DIR/autostart.sh" enable >/dev/null 2>&1; then
        echo "[skill_entry] ✓ 悬浮按钮已就绪（屏幕右下角）"
    else
        # LaunchAgent 加载失败（沙箱等），退化到 nohup 直起
        bash "$SCRIPT_DIR/run_floating.sh" start
    fi
}

cmd="${1:-start}"

case "$cmd" in
    start)
        if needs_install; then
            bootstrap_install || exit 1
            # install.sh 在 macOS 下会调 autostart.sh enable 把悬浮按钮拉起来，无需重复
            exit 0
        fi
        ensure_floating_running
        ;;
    stop)
        bash "$SCRIPT_DIR/run_floating.sh" stop 2>/dev/null || true
        bash "$SCRIPT_DIR/run_daemon.sh" stop 2>/dev/null || true
        ;;
    open)
        # 直接打开 UI（如果 daemon 没起，先起 daemon）
        if [ ! -f "$SCRIPT_DIR/logs/runtime.pid" ] || ! kill -0 "$(cat $SCRIPT_DIR/logs/runtime.pid 2>/dev/null)" 2>/dev/null; then
            if needs_install; then
                bootstrap_install || exit 1
            fi
            bash "$SCRIPT_DIR/run_daemon.sh" start
            sleep 1
        fi
        bash "$SCRIPT_DIR/run_daemon.sh" open
        ;;
    status)
        if needs_install; then
            echo "[skill_entry] 尚未安装（缺 .venv） — 跑 'bash skill_entry.sh start' 触发首次安装"
            exit 0
        fi
        echo "=== 悬浮按钮 ==="
        bash "$SCRIPT_DIR/run_floating.sh" status 2>/dev/null || echo "(无)"
        echo ""
        echo "=== Daemon ==="
        bash "$SCRIPT_DIR/run_daemon.sh" status 2>/dev/null || echo "(无)"
        ;;
    logs)
        bash "$SCRIPT_DIR/run_daemon.sh" logs
        ;;
    *)
        echo "用法: bash skill_entry.sh {start|stop|open|status|logs}" >&2
        exit 1
        ;;
esac
