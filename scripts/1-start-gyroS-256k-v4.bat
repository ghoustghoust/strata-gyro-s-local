@echo off
REM ============================================================
REM  Strata 0.2.10 / control 0.1.56 / engine 0.1.56 (cuda13)
REM  Gyro-S abliterated  --  256K, KV = k8v4, VISION ON,
REM  1152 expert slots, pcie 0.6, stats ON,
REM  ** CONVERSATION CACHE ON **
REM ------------------------------------------------------------
REM  WHAT CHANGED vs 1-start-gyroS-256k-v3.bat  (3 flags only)
REM    + --conversation-cache-mib 2048
REM    + --conversation-cache-min-free-mib 512
REM    + --prompt-cache 2          (was the default 6)
REM
REM  WHY: in 45 old logs the engine never once printed a park or
REM  borrow line.  It said:
REM    conversation cache off: not enough free RAM to park
REM    conversations (--conversation-cache-mib N asks for one anyway)
REM  So switching between two long-system-prompt agents in Cherry
REM  always paid a full cold prefill.  Measured on this box,
REM  same 79,421-token prompt, sequence A -> B -> A:
REM
REM    default      A 152.3 s   B 147.0 s   A 147.3 s   (no reuse)
REM    this config  A 156.4 s   B 164.7 s   A   2.5 s   <-- 59x
REM
REM  A 79K conversation now restores in 1.0-1.6 s instead of 145 s.
REM  Total for A->B->A drops 446.6 s -> 323.6 s (-27.5%); every
REM  extra switch back saves another ~145 s.
REM
REM  WHY 2048 AND NOT MORE (counter-intuitive, measured):
REM    4096 -> startup eats more RAM, at park time only 16 MiB was
REM    left, and NOT ONE of four requests could park.  2048 is the
REM    smallest budget that fits one 1196 MiB snapshot.
REM
REM  WHY --prompt-cache 2: the snapshot is mostly prompt-cache
REM  checkpoints, not K/V.  6 checkpoints -> 1648 MiB snapshot and
REM  first request degraded to 175 s; 2 checkpoints -> 1196 MiB
REM  snapshot, first request back to 156 s, parking 874 ms.
REM
REM  HONEST LIMITS
REM    - Only ONE conversation is parked at a time (2048 holds one
REM      1196 MiB snapshot + 852 MiB spare).  A third agent
REM      evicts the second.
REM    - First park costs ~12% on that one request (164.7 vs 147.0),
REM      which is at the edge of the +/-8% prefill noise here.
REM    - With other apps eating RAM (96-98% used), parking is
REM      SKIPPED automatically by the RAM floor and behaviour falls
REM      back to v3 exactly.  That is the engine protecting you,
REM      not a bug -- but note prefill itself then hits the page
REM      file: one measured 660 s in that state.
REM ------------------------------------------------------------
REM  ROLLBACK: 1-start-gyroS-256k-v3.bat
REM  --kv stays k8v4.  Never touch it.
REM ============================================================
title Strata 0.2.10 - gyroS 256K v4 (conv cache on)
cd /d "D:/agent/strata/Strata-0210"
set "STRATA_DATA_DIR=D:/agent/strata/Strata-0210"
set "NO_PROXY=127.0.0.1,localhost"
set "no_proxy=127.0.0.1,localhost"
set "PYTHONUTF8=1"
REM a foreign PYTHONPATH (tool shims) kills serve\server.py at start
set "PYTHONPATH="
REM NOTE: this env WINS over --ram-keep-gib (engine help says so).
set "STRATA_RESIDENT_HEADROOM_GIB=0.5"
set "STRATA_ROUTE_PRIOR=0.5"

if not exist "D:/agent/strata/Strata-0210/logs" mkdir "D:/agent/strata/Strata-0210/logs"

set "PY=D:/agent/strata/Strata-0210/python/python.exe"
set "SRV=D:/agent/strata/Strata-0210/serve/server.py"
set "CFG=D:/agent/strata/Strata-0210/strata-gyro-s-256k-v4.json"

if not exist "%CFG%" (
  echo [ERROR] Config not found: %CFG%
  pause
  exit /b 1
)

echo Loading takes 90-120 s: ~23 GiB of experts go into RAM,
echo the picture reader takes ~0.9 GiB more.
echo.
echo Model id : gyro-s-vision-256k   (256K, k8v4, 1152 slots, pcie 0.6)
echo Conv cache: ON, 2048 MiB, one 79K conversation restores in ~1.5 s
echo Health   : http://127.0.0.1:18180/health   must say "images": true
echo.
echo TIP: keep ~2 GiB of RAM free.  If other apps fill it, the
echo      engine skips parking on purpose and behaves like v3.
echo.

"%PY%" -u "%SRV%" --engine strata --config "%CFG%" --port 18180

echo.
echo ============================================================
echo  Stopped.
echo ============================================================
pause
