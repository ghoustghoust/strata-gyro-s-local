@echo off
REM ============================================================
REM  Give the graphics card back to ComfyUI (or any other
REM  program) WITHOUT stopping the Strata server.
REM ------------------------------------------------------------
REM  POST /v1/unload asks the server to drop the model now.
REM  Measured on this PC: 3.3 seconds.
REM
REM    before : VRAM 6975 / 8151 MiB used   RAM used 27.5 GiB
REM    after  : VRAM 1140 / 8151 MiB used   RAM used  4.9 GiB
REM
REM  The server stays up and auto_load stays true: the next
REM  chat request loads the model again in ~95 s.  You can also
REM  run 7-reload-strata-model.bat to load it ahead of time.
REM
REM  The config also sets "min_free_vram_mib": 6000, so Strata
REM  refuses to load while ComfyUI still holds the card (it
REM  answers 503) instead of fighting it and OOM-ing both.
REM ============================================================
setlocal
set "URL=http://127.0.0.1:18180"

echo Asking the Strata server to unload the model ...
curl -s -X POST -H "Content-Type: application/json" -d "{}" --max-time 180 %URL%/v1/unload
echo.
echo.

for /f "tokens=*" %%i in ('nvidia-smi --query-gpu^=memory.used,memory.free --format^=csv^,noheader') do echo GPU now (used, free MiB): %%i
echo.
echo ComfyUI can start now.  Close this window and open ComfyUI.
echo Remember: the first Strata chat afterwards waits ~95 s.
echo.
pause
