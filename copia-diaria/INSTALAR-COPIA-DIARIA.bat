@echo off
rem CENLAC: prepara esta PC para bajar sola, todos los dias, una copia completa de la base.
rem Se hace una sola vez. Ver COMO-FUNCIONA.txt.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0instalar.ps1"
pause
