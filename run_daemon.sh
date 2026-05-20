#!/usr/bin/env bash
# Daemon 控制脚本：fire-and-forget 启动后台服务，避开 Claw 60s subprocess 超时。
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

VENV_PY="$SCRIPT_DIR/.venv/bin/python3"
LOG_DIR="$SCRIPT_DIR/logs"
LOG_FILE="$LOG_DIR/runtime.log"
PID_FILE="$LOG_DIR/runtime.pid"
PORT_FILE="$LOG_DIR/web.port"
LAUNCHD_LABEL="com.senseaudio.multiagentchat.daemon"
LAUNCHD_PLIST="$LOG_DIR/${LAUNCHD_LABEL}.plist"

mkdir -p "$LOG_DIR"

daemon_pids() {
    pgrep -f "[a]gent_chat\.py serve" 2>/dev/null || true
}

is_running() {
    [ -f "$PID_FILE" ] || return 1
    local pid
    pid=$(cat "$PID_FILE" 2>/dev/null || echo "")
    [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null
}

xml_escape() {
    printf '%s' "$1" \
        | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g' -e 's/"/\&quot;/g'
}

launchd_domain() {
    echo "gui/$(id -u)"
}

launchd_target() {
    echo "$(launchd_domain)/$LAUNCHD_LABEL"
}

write_launchd_plist() {
    {
        cat <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>${LAUNCHD_LABEL}</string>
    <key>ProgramArguments</key>
    <array>
        <string>$(xml_escape "$VENV_PY")</string>
        <string>$(xml_escape "$SCRIPT_DIR/scripts/agent_chat.py")</string>
        <string>serve</string>
EOF
        for arg in "$@"; do
            printf '        <string>%s</string>\n' "$(xml_escape "$arg")"
        done
        cat <<EOF
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>WorkingDirectory</key>
    <string>$(xml_escape "$SCRIPT_DIR")</string>
    <key>StandardOutPath</key>
    <string>$(xml_escape "$LOG_FILE")</string>
    <key>StandardErrorPath</key>
    <string>$(xml_escape "$LOG_FILE")</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    </dict>
</dict>
</plist>
EOF
    } > "$LAUNCHD_PLIST"
}

stop_launchd_job() {
    [ "$(uname)" = "Darwin" ] || return 0
    launchctl bootout "$(launchd_target)" >/dev/null 2>&1 || true
    [ -f "$LAUNCHD_PLIST" ] && launchctl bootout "$(launchd_domain)" "$LAUNCHD_PLIST" >/dev/null 2>&1 || true
}

start_with_launchd() {
    [ "$(uname)" = "Darwin" ] || return 1
    write_launchd_plist "$@"
    stop_launchd_job
    launchctl bootstrap "$(launchd_domain)" "$LAUNCHD_PLIST" >/dev/null 2>&1
}

cmd="${1:-start}"
shift || true

case "$cmd" in
    start)
        [ -x "$VENV_PY" ] || { echo "[run_daemon] venv 缺失，先 bash install.sh" >&2; exit 1; }
        if is_running; then
            pid=$(cat "$PID_FILE")
            echo "[run_daemon] 已经在运行 (PID=$pid)"
            if [ -f "$PORT_FILE" ]; then
                port=$(cat "$PORT_FILE")
                echo "[run_daemon] Web UI: http://127.0.0.1:$port"
            fi
            exit 0
        fi
        # v2.1.1 Bug #4: 即使 PID 文件没有,也要确保没有其它 agent_chat.py serve 进程残留(双 daemon 隐患)
        stale_pids=$(daemon_pids)
        if [ -n "$stale_pids" ]; then
            echo "[run_daemon] 检测到残留进程 $(echo $stale_pids | tr ' ' ',') ,先清理"
            echo "$stale_pids" | xargs kill 2>/dev/null || true
            sleep 0.5
            stale_pids=$(daemon_pids)
            [ -n "$stale_pids" ] && echo "$stale_pids" | xargs kill -9 2>/dev/null || true
            rm -f "$PORT_FILE"
        fi
        if start_with_launchd "$@"; then
            sleep 1.0
            bg_pid=$(daemon_pids | head -n 1)
            [ -n "$bg_pid" ] && echo "$bg_pid" > "$PID_FILE"
        else
            nohup "$VENV_PY" "$SCRIPT_DIR/scripts/agent_chat.py" serve "$@" \
                >"$LOG_FILE" 2>&1 &
            bg_pid=$!
            echo "$bg_pid" > "$PID_FILE"
            disown "$bg_pid" 2>/dev/null || true
            sleep 0.8
        fi
        if [ -n "${bg_pid:-}" ] && kill -0 "$bg_pid" 2>/dev/null; then
            echo "[run_daemon] 已启动 (PID=$bg_pid)"
            sleep 0.5
            if [ -f "$PORT_FILE" ]; then
                port=$(cat "$PORT_FILE")
                echo "[run_daemon] Web UI: http://127.0.0.1:$port"
                # macOS 下尝试自动打开浏览器
                if [ "$(uname)" = "Darwin" ]; then
                    open "http://127.0.0.1:$port" 2>/dev/null || true
                fi
            fi
            echo "[run_daemon] 日志: $LOG_FILE"
            echo "[run_daemon] 停止: bash run_daemon.sh stop"
        else
            echo "[run_daemon][error] 启动后立刻退出，最近 30 行日志:" >&2
            tail -n 30 "$LOG_FILE" >&2
            rm -f "$PID_FILE"
            exit 1
        fi
        ;;

    stop)
        # v2.1.1 Bug #4: PID 文件可能丢/写错,改成 pkill 兜底,确保所有 agent_chat.py serve 进程都死
        stop_launchd_job
        target_pids=$(daemon_pids)
        if [ -z "$target_pids" ]; then
            echo "[run_daemon] 未运行"
            rm -f "$PID_FILE" "$PORT_FILE"
            exit 0
        fi
        echo "[run_daemon] 停止 $(echo $target_pids | tr ' ' ',')"
        # 先 SIGTERM
        echo "$target_pids" | xargs kill 2>/dev/null || true
        # 等最多 1.5s
        for i in 1 2 3 4 5; do
            target_pids=$(daemon_pids)
            [ -z "$target_pids" ] && break
            sleep 0.3
        done
        # 仍有残留 → SIGKILL
        target_pids=$(daemon_pids)
        if [ -n "$target_pids" ]; then
            echo "[run_daemon] 强杀 $(echo $target_pids | tr ' ' ',')"
            echo "$target_pids" | xargs kill -9 2>/dev/null || true
        fi
        rm -f "$PID_FILE" "$PORT_FILE"
        echo "[run_daemon] 已停止"
        ;;

    restart)
        bash "$0" stop || true
        sleep 0.4
        bash "$0" start "$@"
        ;;

    status)
        real_pids=$(daemon_pids)
        if [ -n "$real_pids" ]; then
            echo "[run_daemon] 运行中 PID=$(echo $real_pids | tr ' ' ',')"
            ps -p "$(echo "$real_pids" | head -n 1)" -o pid,stat,etime,command 2>/dev/null || true
            if [ -f "$PORT_FILE" ]; then
                echo "[run_daemon] Web UI: http://127.0.0.1:$(cat "$PORT_FILE")"
            fi
        elif is_running; then
            pid=$(cat "$PID_FILE")
            echo "[run_daemon] 运行中 PID=$pid"
            ps -p "$pid" -o pid,stat,etime,command 2>/dev/null || true
            if [ -f "$PORT_FILE" ]; then
                echo "[run_daemon] Web UI: http://127.0.0.1:$(cat "$PORT_FILE")"
            fi
        else
            echo "[run_daemon] 未运行"
            rm -f "$PID_FILE" "$PORT_FILE" 2>/dev/null || true
        fi
        ;;

    logs)
        if [ -f "$LOG_FILE" ]; then
            tail -n "${1:-100}" "$LOG_FILE"
        else
            echo "[run_daemon] 还没有日志: $LOG_FILE"
        fi
        ;;

    open)
        if [ -f "$PORT_FILE" ]; then
            port=$(cat "$PORT_FILE")
            url="http://127.0.0.1:$port"
            echo "$url"
            if [ "$(uname)" = "Darwin" ]; then
                open "$url"
            elif command -v xdg-open >/dev/null 2>&1; then
                xdg-open "$url"
            fi
        else
            echo "[run_daemon] 服务未启动" >&2
            exit 1
        fi
        ;;

    *)
        echo "用法: bash run_daemon.sh {start|stop|restart|status|logs|open}" >&2
        exit 1
        ;;
esac
