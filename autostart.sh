#!/usr/bin/env bash
# 注册 / 取消 macOS 开机自启悬浮按钮
# 用法:
#   bash autostart.sh enable     # 注册（开机自动启动悬浮按钮）
#   bash autostart.sh disable    # 取消注册
#   bash autostart.sh status     # 查看状态
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LABEL="com.senseaudio.multiagentchat.floating"
PLIST_PATH="$HOME/Library/LaunchAgents/${LABEL}.plist"
LOG_FILE="$SCRIPT_DIR/logs/floating.log"

if [ "$(uname)" != "Darwin" ]; then
    echo "[autostart] 仅支持 macOS"
    exit 1
fi

cmd="${1:-status}"

write_plist() {
    mkdir -p "$(dirname "$PLIST_PATH")"
    mkdir -p "$SCRIPT_DIR/logs"
    # launchd 要求前台进程，所以直接 exec venv python，不走 run_floating.sh 的 fork-and-exit
    VENV_PY="$SCRIPT_DIR/.venv/bin/python3"
    cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>${LABEL}</string>
    <key>ProgramArguments</key>
    <array>
        <string>${VENV_PY}</string>
        <string>${SCRIPT_DIR}/scripts/floating_button.py</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <dict>
        <key>SuccessfulExit</key>
        <false/>
        <key>Crashed</key>
        <true/>
    </dict>
    <key>StandardOutPath</key>
    <string>${LOG_FILE}</string>
    <key>StandardErrorPath</key>
    <string>${LOG_FILE}</string>
    <key>WorkingDirectory</key>
    <string>${SCRIPT_DIR}</string>
    <!-- 关键：标记为 GUI 会话，允许访问 WindowServer 创建 NSPanel -->
    <key>LimitLoadToSessionType</key>
    <string>Aqua</string>
    <key>ProcessType</key>
    <string>Interactive</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    </dict>
</dict>
</plist>
EOF
}

case "$cmd" in
    enable)
        write_plist
        # 先卸载（允许旧版本）再装载
        launchctl unload "$PLIST_PATH" 2>/dev/null || true
        if launchctl load "$PLIST_PATH" 2>/dev/null; then
            echo "[autostart] ✓ 已注册开机自启: $PLIST_PATH"
            echo "[autostart] 重启后悬浮按钮将自动出现在屏幕右下角"
            echo "[autostart] 现在也已经启动了一次"
        else
            echo "[autostart][warn] launchctl load 失败（可能是 macOS 沙箱限制），plist 已写入但未生效"
            echo "[autostart][warn] 请手动执行: launchctl load $PLIST_PATH"
        fi
        ;;
    disable)
        if [ -f "$PLIST_PATH" ]; then
            launchctl unload "$PLIST_PATH" 2>/dev/null || true
            rm -f "$PLIST_PATH"
            echo "[autostart] ✓ 已取消开机自启"
        else
            echo "[autostart] 未注册过，无需取消"
        fi
        ;;
    status)
        if [ -f "$PLIST_PATH" ]; then
            echo "[autostart] 已注册: $PLIST_PATH"
            launchctl list 2>/dev/null | grep "$LABEL" || echo "(launchctl 未列出，可能未加载)"
        else
            echo "[autostart] 未注册"
        fi
        ;;
    *)
        echo "用法: bash autostart.sh {enable|disable|status}" >&2
        exit 1
        ;;
esac
