# Windows daemon 管理脚本
# 启动/停止后端服务和悬浮窗服务
#
# 用法:
#   powershell -ExecutionPolicy Bypass -File run_daemon.ps1 -Command start
#   powershell -ExecutionPolicy Bypass -File run_daemon.ps1 -Command stop
#   powershell -ExecutionPolicy Bypass -File run_daemon.ps1 -Command status

param(
    [string]$Command = "start"
)

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$VenvPy = Join-Path $ScriptDir ".venv\Scripts\python.exe"
$LogDir = Join-Path $ScriptDir "logs"
$RuntimePidFile = Join-Path $LogDir "runtime.pid"
$FloatingPidFile = Join-Path $LogDir "floating.pid"
$RuntimeLogFile = Join-Path $LogDir "runtime.log"
$FloatingLogFile = Join-Path $LogDir "floating.log"
$BackendScript = Join-Path $ScriptDir "scripts\agent_chat.py"
$FloatingScript = Join-Path $ScriptDir "scripts\floating_window.py"

if (-not (Test-Path $LogDir)) {
    New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
}

function Test-ProcessRunning {
    param([int]$Pid)
    try {
        Get-Process -Id $Pid -ErrorAction Stop | Out-Null
        return $true
    } catch {
        return $false
    }
}

function Start-Daemon {
    Write-Host "[daemon] 启动后端服务和悬浮窗..."

    if (-not (Test-Path $VenvPy)) {
        Write-Host "[daemon][error] Python 虚拟环境不存在，请先运行 install.sh" -ForegroundColor Red
        Write-Host "[daemon][error] 找不到: $VenvPy"
        return $false
    }

    # 启动后端
    Write-Host "[daemon] 启动 Python 后端服务..."
    try {
        if (Test-Path $RuntimePidFile) {
            $pid = Get-Content $RuntimePidFile -ErrorAction SilentlyContinue
            if ($pid -and (Test-ProcessRunning $pid)) {
                Write-Host "[daemon] 后端已运行 (PID=$pid)"
                goto StartFloating
            } else {
                Remove-Item $RuntimePidFile -Force -ErrorAction SilentlyContinue
            }
        }

        $process = Start-Process -FilePath $VenvPy -ArgumentList $BackendScript `
            -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput $RuntimeLogFile `
            -RedirectStandardError $RuntimeLogFile

        if ($process) {
            $process.Id | Out-File $RuntimePidFile -NoNewline
            Write-Host "[daemon] ✓ 后端已启动 (PID=$($process.Id))"
            Start-Sleep -Milliseconds 1000
        } else {
            Write-Host "[daemon][error] 后端启动失败"
            return $false
        }
    } catch {
        Write-Host "[daemon][error] 启动后端异常: $_"
        return $false
    }

StartFloating:
    # 启动浮窗
    Write-Host "[daemon] 启动悬浮窗服务..."
    try {
        if (Test-Path $FloatingPidFile) {
            $pid = Get-Content $FloatingPidFile -ErrorAction SilentlyContinue
            if ($pid -and (Test-ProcessRunning $pid)) {
                Write-Host "[daemon] ✓ 悬浮窗已运行 (PID=$pid)"
                return $true
            } else {
                Remove-Item $FloatingPidFile -Force -ErrorAction SilentlyContinue
            }
        }

        $floatingProcess = Start-Process -FilePath $VenvPy -ArgumentList $FloatingScript `
            -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput $FloatingLogFile `
            -RedirectStandardError $FloatingLogFile

        if ($floatingProcess) {
            $floatingProcess.Id | Out-File $FloatingPidFile -NoNewline
            Write-Host "[daemon] ✓ 悬浮窗已启动 (PID=$($floatingProcess.Id))"
            Start-Sleep -Milliseconds 500
            Write-Host "[daemon] 💜 屏幕应该已出现紫色悬浮球，点击即可打开群聊服务"
            return $true
        } else {
            Write-Host "[daemon][error] 悬浮窗启动失败，检查日志: $FloatingLogFile"
            if (Test-Path $FloatingLogFile) {
                Write-Host ""
                Get-Content $FloatingLogFile -Tail 20 | ForEach-Object { Write-Host "  $_" }
            }
            return $false
        }
    } catch {
        Write-Host "[daemon][error] 启动悬浮窗异常: $_"
        return $false
    }
}

function Stop-Daemon {
    Write-Host "[daemon] 停止所有服务..."

    # 停止后端
    if (Test-Path $RuntimePidFile) {
        $pid = Get-Content $RuntimePidFile -ErrorAction SilentlyContinue
        if ($pid) {
            try {
                Stop-Process -Id $pid -Force -ErrorAction SilentlyContinue
                Write-Host "[daemon] ✓ 后端已停止"
            } catch {
                Write-Host "[daemon] 后端停止失败（可能已退出）"
            }
        }
        Remove-Item $RuntimePidFile -Force -ErrorAction SilentlyContinue
    }

    # 停止浮窗
    if (Test-Path $FloatingPidFile) {
        $pid = Get-Content $FloatingPidFile -ErrorAction SilentlyContinue
        if ($pid) {
            try {
                Stop-Process -Id $pid -Force -ErrorAction SilentlyContinue
                Write-Host "[daemon] ✓ 悬浮窗已停止"
            } catch {
                Write-Host "[daemon] 悬浮窗停止失败（可能已退出）"
            }
        }
        Remove-Item $FloatingPidFile -Force -ErrorAction SilentlyContinue
    }

    Write-Host "[daemon] 已停止"
}

function Show-Status {
    Write-Host ""
    Write-Host "=== 后端服务 ==="
    if (Test-Path $RuntimePidFile) {
        $pid = Get-Content $RuntimePidFile -ErrorAction SilentlyContinue
        if ($pid -and (Test-ProcessRunning $pid)) {
            Write-Host "[daemon] ✓ 运行中 (PID=$pid)"
        } else {
            Write-Host "[daemon] ✗ 未运行"
        }
    } else {
        Write-Host "[daemon] ✗ 未运行"
    }

    Write-Host ""
    Write-Host "=== 悬浮窗服务 ==="
    if (Test-Path $FloatingPidFile) {
        $pid = Get-Content $FloatingPidFile -ErrorAction SilentlyContinue
        if ($pid -and (Test-ProcessRunning $pid)) {
            Write-Host "[daemon] ✓ 运行中 (PID=$pid)"
        } else {
            Write-Host "[daemon] ✗ 未运行"
        }
    } else {
        Write-Host "[daemon] ✗ 未运行"
    }
    Write-Host ""
}

function Show-Logs {
    if (Test-Path $RuntimeLogFile) {
        Write-Host "=== 后端日志 ==="
        Get-Content $RuntimeLogFile -Tail 50
    }
    if (Test-Path $FloatingLogFile) {
        Write-Host ""
        Write-Host "=== 悬浮窗日志 ==="
        Get-Content $FloatingLogFile -Tail 50
    }
}

switch ($Command) {
    "start" {
        if (-not (Start-Daemon)) {
            exit 1
        }
    }
    "stop" {
        Stop-Daemon
    }
    "status" {
        Show-Status
    }
    "logs" {
        Show-Logs
    }
    default {
        Write-Host "用法: powershell -ExecutionPolicy Bypass -File run_daemon.ps1 -Command {start|stop|status|logs}"
        exit 1
    }
}
