@echo off
REM ============================================================
REM  Load the model again after 6-free-gpu-for-comfyui.bat,
REM  so the next chat does not have to wait.
REM ------------------------------------------------------------
REM  POST /v1/load returns when the engine is up: ~95 s measured
REM  (24 GiB of experts go back into RAM).
REM  If ComfyUI still holds more than 4000 MiB of VRAM the server
REM  answers 503 and nothing is loaded - close ComfyUI first.
REM ============================================================
setlocal
echo Loading the model (about 95 s, no output until it is done) ...
curl -s -X POST -H "Content-Type: application/json" -d "{}" --max-time 600 http://127.0.0.1:18180/v1/load
echo.
echo.
curl -s --max-time 5 http://127.0.0.1:18180/health
echo.
pause
