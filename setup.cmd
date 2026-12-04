@echo off
setlocal
cd /d "%~dp0"
python -m pip install --upgrade --target ".runtime\python" -r requirements.txt
if errorlevel 1 goto failed
call npm.cmd install --prefix ".runtime\qwen" --no-audit --no-fund @qwen-code/qwen-code@0.29.3
if errorlevel 1 goto failed
echo Setup complete. Double-click Start.cmd to open the studio.
pause
exit /b 0
:failed
echo Setup failed. Check that Python 3.10+ and Node.js 22+ are installed, then retry.
pause
exit /b 1
