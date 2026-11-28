@echo off
REM Stop every Strata engine / server started by the 1-start scripts.
echo --- killing strata.exe / strata-vision.exe ---
taskkill /F /IM strata.exe 2>nul
taskkill /F /IM strata-vision.exe 2>nul
echo --- killing serve\server.py ---
for /f "tokens=2 delims=," %%p in ('tasklist /FI "IMAGENAME eq python.exe" /FO CSV /NH 2^>nul') do (
  wmic process where "ProcessId=%%~p" get CommandLine 2>nul | find /i "serve\server.py" >nul && taskkill /F /PID %%~p
)
echo done.
timeout /t 2 >nul
