#!/bin/bash
# Запуск емулятора DE1-SoC у WSL. Порти на комп'ютері (localhost):
#   5555  консоль UART (PuTTY: Telnet, 127.0.0.1, порт 5555) — замість COM-порту
#   5556  панель плати (LEDR, HEX, SW, KEY)
#   5557  монітор VGA (зображення відеовиходу DE1-SoC)
#   2222  SSH/SFTP (FileZilla: sftp://127.0.0.1, порт 2222, root / password)
#   5901  VNC (VNC Viewer: 127.0.0.1:5901, пароль password)
# Мережа емулятора: 192.168.0.0/24, «плата» — 192.168.0.123, комп'ютер — 192.168.0.1.
set -euo pipefail
D="$(cd "$(dirname "$0")" && pwd)/runtime"
LOG="$(dirname "$D")/uart.log"
SMP="${DE1SOC_SMP:-2}"

exec "$D/qemu/bin/qemu-system-arm" \
    -M vexpress-a9 -smp "$SMP" -m 1G \
    -kernel "$D/zImage" -dtb "$D/vexpress-v2p-ca9.dtb" \
    -append "console=ttyAMA0,115200 root=/dev/mmcblk0 rw rootwait net.ifnames=0" \
    -drive if=sd,format=raw,file="$D/de1soc-sd.img" \
    -nic user,model=lan9118,net=192.168.0.0/24,host=192.168.0.1,dns=192.168.0.3,hostfwd=tcp::2222-192.168.0.123:22,hostfwd=tcp::5901-192.168.0.123:5901 \
    -chardev socket,id=uart,host=0.0.0.0,port=5555,server=on,wait=off,telnet=on,logfile="$LOG" \
    -serial chardev:uart \
    -chardev socket,id=fpga,host=0.0.0.0,port=5556,server=on,wait=off \
    -chardev socket,id=vga,host=0.0.0.0,port=5557,server=on,wait=off \
    -display none -monitor none "$@"
