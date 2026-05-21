# Windows 入口脚本：Claw 在 Windows 上调用此脚本启动 skill
#
# 关键职责：
#   1) 首次进入：检测 .venv 缺失 → 自动跑 install.sh（Windows 用 bash，WSL/Git Bash）
#   2) 已安装：后台启动 daemon（包括悬浮窗）
#   3) 不阻塞 Claw，fire-and-forget
#
# 用法：
#   powershell -ExecutionPolicy Bypass -File skill_entry.ps1 start
#   powershell -ExecutionPolicy Bypass -File skill_entry.ps1 stop
#   powershell -ExecutionPolicy Bypass -File skill_entry.ps1 status

param(
    [string]$Command = "start"
)

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$VenvPy = Join-Path $ScriptDir ".venv\Scripts\python.exe"
$InstallSh = Join-Path $ScriptDir "install.sh"
$RunDaemonPs1 = Join-Path $ScriptDir "run_daemon.ps1"

function Test-VenvExists {
    return Test-Path $VenvPy
}

function Bootstrap-Install {
    Write-Host ""
    Write-Host "╔════════════════════════════════════════════════════════════╗"
    Write-Host "║  SenseAudio · 智囊团 · 首次运行 (Windows)                  ║"
    Write-Host "║                                                            ║"
    Write-Host "║  正在为这个 skill 安装独立 Python 环境与依赖（约 30-60 秒）║"
    Write-Host "║  这一步只在第一次运行时发生。完成后悬浮窗会自动出现。      ║"
    Write-Host "╚════════════════════════════════════════════════════════════╝"
    Write-Host ""

    # 尝试用 bash（WSL/Git Bash）运行 install.sh
    $bashPath = ""
    if (Get-Command bash -ErrorAction SilentlyContinue) {
        $bashPath = (Get-Command bash).Source
    } elseif (Test-Path "C:\Program Files\Git\bin\bash.exe") {
        $bashPath = "C:\Program Files\Git\bin\bash.exe"
    } elseif (Test-Path "C:\msys64\usr\bin\bash.exe") {
        $bashPath = "C:\msys64\usr\bin\bash.exe"
    }

    if ($bashPath) {
        & $bashPath $InstallSh
        if ($LASTEXITCODE -eq 0) {
            Write-Host ""
            Write-Host "✓ 安装完成。悬浮窗应该已经启动了，屏幕右下角应该能看到。"
            return $true
        } else {
            Write-Host ""
            Write-Host "[skill_entry][error] 安装失败"
            Write-Host "  常见原因："
            Write-Host "  - 缺 python3 (需 3.9+)：安装 Python 3.9+ for Windows"
            Write-Host "  - 缺 bash：安装 Git for Windows 或 WSL"
            Write-Host "  - 网络不通"
            return $false
        }
    } else {
        Write-Host "[skill_entry][error] 找不到 bash —— 需要 Git for Windows 或 WSL"
        return $false
    }
}

function Ensure-DaemonRunning {
    if (-not (Test-Path $RunDaemonPs1)) {
        Write-Host "[skill_entry][error] 找不到 run_daemon.ps1"
        exit 1
    }
    try {
        & powershell -ExecutionPolicy Bypass -File $RunDaemonPs1 -Command "start" -ErrorAction Stop
    } catch {
        Write-Host "[skill_entry][error] daemon 启动失败: $_"
        return $false
    }
    return $true
}

switch ($Command) {
    "start" {
        if (-not (Test-VenvExists)) {
            if (-not (Bootstrap-Install)) {
                exit 1
            }
        }
        Ensure-DaemonRunning
        Write-Host "[skill_entry] ✓ skill 已启动"
    }
    "stop" {
        if (Test-Path $RunDaemonPs1) {
            & powershell -ExecutionPolicy Bypass -File $RunDaemonPs1 -Command "stop"
        }
    }
    "status" {
        if (-not (Test-VenvExists)) {
            Write-Host "[skill_entry] 尚未安装（缺 .venv）— 跑一下 install.sh"
            exit 0
        }
        if (Test-Path $RunDaemonPs1) {
            & powershell -ExecutionPolicy Bypass -File $RunDaemonPs1 -Command "status"
        }
    }
    default {
        Write-Host "用法: powershell -ExecutionPolicy Bypass -File skill_entry.ps1 {start|stop|status}"
        exit 1
    }
}
