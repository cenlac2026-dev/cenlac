@echo off
rem CENLAC: baja ya mismo la copia completa (la tarea diaria lo hace sola; esto es para probar o adelantar).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0copia-diaria.ps1" -Ver
pause
