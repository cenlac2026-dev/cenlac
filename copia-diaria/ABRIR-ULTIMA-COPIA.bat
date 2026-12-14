@echo off
rem CENLAC: abre en esta PC la ultima copia diaria (solo si la aplicacion de internet no funciona).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0abrir-copia.ps1"
pause
