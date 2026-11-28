@echo off
REM ============================================================
REM  Strata 0.2.10 / control 0.1.56 / engine 0.1.56 (cuda13)
REM  Gyro-S abliterated  --  256K, KV = k8v4, VISION ON,
REM  expert slots 1152, --pcie-frac PINNED, --stats ON
REM ------------------------------------------------------------
REM  WHAT CHANGED vs 1-start-gyroS-256k-v2.bat
REM    + --pcie-frac 0.6   the engine's own converged value
REM    + --stats           per-stage report; without it the
REM                        "ple io:" line never prints at all
REM
REM  WHY --pcie-frac 0.6 (engine's own log lines, 45 of them):
REM    PCIe probe: 13.0 GB/s -> pcie_frac 0.36 (default 0.55)
REM    PCIe share: start 0.15 from 9 pool workers
REM                (assumed 36 GB/s of expert bytes)
REM    PCIe share: the CPU pool takes 226 us per missed expert
REM                (4.7 GB/s of expert bytes) -> pcie_frac 0.60
REM  i.e. it opens at 0.15 (a 36 GB/s assumption this CPU never
REM  hits), measures 4.4-5.7 GB/s, and climbs to 0.55-0.60.  Pinning
REM  0.6 skips the wrong phase.  Measured gain: +2% (23.17 vs
REM  22.28 tok/s) = AT THE NOISE FLOOR, so this is insurance
REM  against a known-wrong start value, NOT a proven speedup.
REM
REM  NOISE FLOOR on this box (2026-11-05, same session, same cfg):
REM    22.28 vs 22.02 = 1.2%   across sessions: 21.06 vs 22.28
REM    = 5.8%  =>  anything under ~3% is "not established".
REM ------------------------------------------------------------
REM  ROLLBACK: 1-start-gyroS-256k-v2.bat (no --pcie-frac/--stats)
REM  If decode collapses past ~80K context, drop --expert-cache
REM  from 1152 to 960 (measured -2%, inside the noise).
REM  COMFYUI: run 6-free-gpu-for-comfyui.bat first (3 s).
REM ============================================================
title Strata 0.2.10 - gyroS 256K v3 (1152 slots / pcie 0.6 / stats)
cd /d "D:/agent/strata/Strata-0210"
set "STRATA_DATA_DIR=D:/agent/strata/Strata-0210"
set "NO_PROXY=127.0.0.1,localhost"
set "no_proxy=127.0.0.1,localhost"
set "PYTHONUTF8=1"
REM a foreign PYTHONPATH (tool shims) kills serve\server.py at start
set "PYTHONPATH="
REM NOTE: this env WINS over --ram-keep-gib (engine help says so),
REM so the config's "--ram-keep-gib 3" is inert while this is set.
set "STRATA_RESIDENT_HEADROOM_GIB=0.5"
set "STRATA_ROUTE_PRIOR=0.5"

if not exist "D:/agent/strata/Strata-0210/logs" mkdir "D:/agent/strata/Strata-0210/logs"

set "PY=D:/agent/strata/Strata-0210/python/python.exe"
set "SRV=D:/agent/strata/Strata-0210/serve/server.py"
set "CFG=D:/agent/strata/Strata-0210/strata-gyro-s-256k-v3.json"

if not exist "%CFG%" (
  echo [ERROR] Config not found: %CFG%
  pause
  exit /b 1
)

echo Loading takes 90-120 s: ~23 GiB of experts go into RAM,
echo the picture reader takes ~0.9 GiB more.
echo.
echo Model id : gyro-s-vision-256k   (256K, KV k8v4, 1152 slots, pcie 0.6)
echo Health   : http://127.0.0.1:18180/health   must say "images": true
echo.

"%PY%" -u "%SRV%" --engine strata --config "%CFG%" --port 18180

echo.
echo ============================================================
echo  Stopped.
echo ============================================================
pause
