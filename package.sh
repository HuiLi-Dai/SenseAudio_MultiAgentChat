#!/usr/bin/env bash
# 把整个 skill 打成一个干净的 zip，给 audioclaw 导入用。
#
# 输出: dist/SenseAudio_MultiAgentChat-<version>.zip
#
# 排除规则（务必排除以避免污染目标机器）：
#   .venv/                     宿主机的 venv，目标平台/Python 版本可能不同
#   logs/                      运行时日志
#   __pycache__/  *.pyc *.pyo  Python 缓存
#   .git/  .gitignore          git 元数据
#   .claude/                   Claude Code session 数据
#   dist/                      老的产物
#   .DS_Store                  macOS 杂物
#   *.bak  *.tmp               备份/临时文件
#
# 用法:
#   bash package.sh                         # 默认从 skill.yaml 读 version
#   bash package.sh --version 1.2.0         # 强制版本
#   bash package.sh --output ~/Desktop      # 指定输出目录
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# ---- 解析参数 ----
VERSION=""
OUTPUT_DIR="$SCRIPT_DIR/dist"
while [ $# -gt 0 ]; do
    case "$1" in
        --version) VERSION="$2"; shift 2 ;;
        --output)  OUTPUT_DIR="$2"; shift 2 ;;
        -h|--help)
            head -n 22 "$0" | sed 's/^# \?//'
            exit 0 ;;
        *) echo "[package][error] 未知参数: $1" >&2; exit 1 ;;
    esac
done

# 从 skill.yaml 读 version（找不到就用 dev-时间戳）
if [ -z "$VERSION" ]; then
    VERSION=$(awk -F': *' '/^version:/{gsub(/[\"'\'' ]/,"",$2); print $2; exit}' skill.yaml 2>/dev/null || true)
    if [ -z "$VERSION" ]; then
        VERSION="dev-$(date +%Y%m%d-%H%M%S)"
    fi
fi

NAME="SenseAudio_MultiAgentChat"
STAGE="$OUTPUT_DIR/.stage-$NAME"
ZIP="$OUTPUT_DIR/${NAME}-${VERSION}.zip"

mkdir -p "$OUTPUT_DIR"
rm -rf "$STAGE" "$ZIP"
mkdir -p "$STAGE/$NAME"

echo "[package] 版本: $VERSION"
echo "[package] 暂存目录: $STAGE/$NAME"

# rsync 拷贝，按排除规则裁掉污染源
rsync -a \
    --exclude '.venv/' \
    --exclude 'logs/' \
    --exclude '__pycache__/' \
    --exclude '*.pyc' \
    --exclude '*.pyo' \
    --exclude '.git/' \
    --exclude '.gitignore' \
    --exclude '.claude/' \
    --exclude 'dist/' \
    --exclude 'test_reports/' \
    --exclude 'test_execution/' \
    --exclude 'test_quant_tool/' \
    --exclude '.DS_Store' \
    --exclude '*.bak' \
    --exclude '*.tmp' \
    --exclude 'package.sh' \
    ./ "$STAGE/$NAME/"

# 校验关键入口文件都在
for f in SKILL.md skill.yaml tool.json install.sh skill_entry.sh requirements.txt scripts/agent_chat.py; do
    if [ ! -e "$STAGE/$NAME/$f" ]; then
        echo "[package][error] 缺关键文件: $f" >&2
        exit 1
    fi
done

# 至少要有一个浮窗入口（macOS 或跨平台）
if [ ! -e "$STAGE/$NAME/scripts/floating_button.py" ] && [ ! -e "$STAGE/$NAME/scripts/floating_window.py" ]; then
    echo "[package][error] 缺浮窗入口 (需要 floating_button.py 或 floating_window.py)" >&2
    exit 1
fi

# 入口脚本统一加可执行位（rsync 通常会保留，但这里保险一下）
chmod +x "$STAGE/$NAME"/{install.sh,run.sh,run_daemon.sh,run_floating.sh,skill_entry.sh,autostart.sh} 2>/dev/null || true
chmod +x "$STAGE/$NAME"/{skill_entry.ps1,run_daemon.ps1} 2>/dev/null || true

# 打 zip
( cd "$STAGE" && zip -qr "$ZIP" "$NAME" )
SIZE=$(du -h "$ZIP" | awk '{print $1}')

# 清理 stage
rm -rf "$STAGE"

echo ""
echo "[package] ✓ 打包完成"
echo "  文件: $ZIP"
echo "  大小: $SIZE"
echo ""
echo "  导入方式（任选其一）："
echo "  1) 解压到 ~/.audioclaws/skills/$NAME/"
echo "  2) audioclaw 客户端 → skill 管理 → 导入这个 zip"
echo ""
echo "  目标用户首次跑 skill 会自动安装依赖（约 30-60s），完成后悬浮按钮自动出现。"
