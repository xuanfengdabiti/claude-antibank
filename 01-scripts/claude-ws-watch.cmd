@echo off
:loop
"C:\nvm4w\nodejs\node.exe" "<INSTALL_DIR>\01-scripts\claude-ws-watch.mjs"
timeout /t 2 /nobreak >nul
goto loop
