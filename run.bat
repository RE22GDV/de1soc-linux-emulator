@echo off
rem Емулятор DE1-SoC: QEMU з Linux у WSL і панель плати (LEDR, HEX, SW, KEY).
chcp 65001 >nul
cd /d "%~dp0"

wsl -d Ubuntu-22.04 -- test -x ~/de1soc-emu/start_emu.sh
if errorlevel 1 (
    echo Емулятор ще не встановлено в WSL. Запустіть у PowerShell: .\build\build_all.ps1
    pause
    exit /b 1
)

start "DE1-SoC: QEMU (не закривати; вимкнути плату: poweroff у PuTTY)" wsl -d Ubuntu-22.04 -- bash -c "~/de1soc-emu/start_emu.sh"
start "" pythonw panel\panel.py

echo Плату ввімкнено. Linux завантажується близько хвилини.
echo.
echo   Консоль UART (замість COM-порту):  PuTTY, Telnet, 127.0.0.1, порт 5555
echo   Передача файлів:                   FileZilla, sftp://127.0.0.1, порт 2222, root / password
echo   Графічний робочий стіл:            VNC Viewer, 127.0.0.1:5901, пароль password
echo   Мережа всередині: плата 192.168.0.123, комп'ютер 192.168.0.1
echo   Вимкнути плату: команда poweroff у PuTTY (вікно QEMU закриється саме)
echo.
pause
