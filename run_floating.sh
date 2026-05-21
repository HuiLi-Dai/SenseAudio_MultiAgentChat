#!/usr/bin/env bash
# 启动悬浮按钮（独立进程，常驻屏幕最上层）
set -e
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_PY="$SCRIPT_DIR/.venv/bin/python3"
LOG_DIR="$SCRIPT_DIR/logs"
PID_FILE="$LOG_DIR/floating.pid"
LOG_FILE="$LOG_DIR/floating.log"

mkdir -p "$LOG_DIR"

floating_pids() {
    pgrep -f "[f]loating_window\.py" 2>/dev/null || true
}

is_running() {
    [ -f "$PID_FILE" ] || return 1
    local pid
    pid=$(cat "$PID_FILE" 2>/dev/null || echo "")
    [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null
}

cmd="${1:-start}"

case "$cmd" in
    start)
        if [ ! -x "$VENV_PY" ]; then
            echo "[floating] venv 未安装，先 bash install.sh" >&2
            exit 1
        fi
        if is_running; then
            echo "[floating] 已经在运行 (PID=$(cat $PID_FILE))"
            exit 0
        fi
        existing_pids=$(floating_pids)
        if [ -n "$existing_pids" ]; then
            first_pid=$(echo "$existing_pids" | head -n 1)
            echo "$first_pid" > "$PID_FILE"
            echo "[floating] 已经在运行 (PID=$(echo $existing_pids | tr ' ' ','))"
            exit 0
        fi
        nohup "$VENV_PY" "$SCRIPT_DIR/scripts/floating_window.py" \
            >"$LOG_FILE" 2>&1 &
        bg_pid=$!
        echo "$bg_pid" > "$PID_FILE"
        disown "$bg_pid" 2>/dev/null || true
        sleep 0.4
        if kill -0 "$bg_pid" 2>/dev/null; then
            echo "[floating] 已启动 (PID=$bg_pid) — 屏幕右下角应出现悬浮按钮"
        else
            echo "[floating][error] 启动失败，最近日志:" >&2
            tail -n 20 "$LOG_FILE" >&2
            rm -f "$PID_FILE"
            exit 1
        fi
        ;;
    stop)
        target_pids=$(floating_pids)
        if [ -z "$target_pids" ] && ! is_running; then
            echo "[floating] 未运行"
            rm -f "$PID_FILE"
            exit 0
        fi
        if [ -z "$target_pids" ]; then
            target_pids=$(cat "$PID_FILE" 2>/dev/null || true)
        fi
        echo "[floating] 停止 $(echo $target_pids | tr ' ' ',')"
        echo "$target_pids" | xargs kill 2>/dev/null || true
        for i in 1 2 3 4 5; do
            target_pids=$(floating_pids)
            [ -z "$target_pids" ] && break
            sleep 0.2
        done
        target_pids=$(floating_pids)
        [ -n "$target_pids" ] && echo "$target_pids" | xargs kill -9 2>/dev/null || true
        rm -f "$PID_FILE"
        echo "[floating] 已停止"
        ;;
    restart)
        bash "$0" stop || true
        sleep 0.3
        bash "$0" start
        ;;
    status)
        real_pids=$(floating_pids)
        if [ -n "$real_pids" ]; then
            echo "[floating] 运行中 PID=$(echo $real_pids | tr ' ' ',')"
        elif is_running; then
            echo "[floating] 运行中 PID=$(cat $PID_FILE)"
        else
            echo "[floating] 未运行"
        fi
        ;;
    *)
        echo "用法: bash run_floating.sh {start|stop|restart|status}" >&2
        exit 1
        ;;
esac
