@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

if /i "%~1"=="stop"   goto stop
if /i "%~1"=="--stop" goto stop
if /i "%~1"=="status" goto status
if /i "%~1"=="pause"  goto pause
if /i "%~1"=="resume" goto resume

rem 常驻启动：pythonw 无窗口，关掉这个黑框也不影响
start "" "%~dp0python\pythonw.exe" "%~dp0strata_guard.py" %*
echo.
echo   显存让路守护已启动（后台无窗口）
echo     - 开无界工作台 / ComfyUI 时，自动 POST /v1/unload 让出显卡（约 3 秒）
echo     - 有对话在生成时不会打断，等它跑完再让
echo     - 日志：logs\guard.log
echo     - 状态：8-guard-auto-yield.bat status
echo     - 暂停：8-guard-auto-yield.bat pause    （画布开着也想一直用文本）
echo     - 恢复：8-guard-auto-yield.bat resume
echo     - 停止：8-guard-auto-yield.bat stop
echo.
ping -n 5 127.0.0.1 >nul 2>&1
goto :eof

:pause
if not exist "%~dp0logs" mkdir "%~dp0logs"
type nul > "%~dp0logs\guard.pause"
echo.
echo   已暂停：守护进程继续跑，但不再自动让出显存。
echo   画布 / ComfyUI 开着也能一直用文本（代价：ComfyUI 会和 Strata 抢显卡）
echo   画完回来说一声，或运行：8-guard-auto-yield.bat resume
echo.
ping -n 4 127.0.0.1 >nul 2>&1
goto :eof

:resume
del /q "%~dp0logs\guard.pause" 2>nul
echo.
echo   已恢复：ComfyUI 一起来就会自动让出显存。
echo.
ping -n 4 127.0.0.1 >nul 2>&1
goto :eof

:stop
"%~dp0python\python.exe" "%~dp0strata_guard.py" --stop
ping -n 4 127.0.0.1 >nul 2>&1
goto :eof

:status
if exist "%~dp0logs\guard.pid" (
  set /p PID=<"%~dp0logs\guard.pid"
  echo 守护进程 PID = !PID!
  tasklist /FI "PID eq !PID!" /NH
) else (
  echo 守护进程未运行
)
if exist "%~dp0logs\guard.pause" (
  echo 状态：已暂停（不会自动让路）
) else (
  echo 状态：监控中（ComfyUI 一起来就让路）
)
echo.
echo --- 最近 10 行日志 ---
powershell -NoProfile -Command "Set-Location '%~dp0'; if (Test-Path 'logs\guard.log') { Get-Content 'logs\guard.log' -Tail 10 } else { 'no log yet' }"
ping -n 7 127.0.0.1 >nul 2>&1
goto :eof
