#!/bin/bash
# Налаштування Debian 12 (armhf) як образу Linux для DE1-SoC.
# Виконується всередині контейнера arm32v7/debian:bookworm (див. build/build_rootfs.ps1).
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive

apt-get update
apt-get install -y --no-install-recommends \
    systemd-sysv udev kmod dbus \
    net-tools iproute2 iputils-ping openssh-server \
    gcc make libc6-dev \
    nano vim-tiny less procps psmisc file sudo ca-certificates bash-completion \
    tigervnc-standalone-server tigervnc-tools dbus-x11 \
    lxde-core lxterminal xfonts-base fonts-dejavu-core x11-xserver-utils

# Ядро емулятора: модулі та заголовки (з них make збирає модулі просто на «платі»)
dpkg -i /build/out/kernel/linux-image-*.deb /build/out/kernel/linux-headers-*.deb
REL=$(cat /build/out/kernel/KERNEL_RELEASE)
test -e "/lib/modules/$REL/build/Makefile"

# Пробне збирання на ARM тим самим gcc, що буде на «платі»: модулі й програми з методички
rm -rf /tmp/tf && cp -r /src/programs/tutorial_files /tmp/tf
for m in pushbutton_irq_handler key_counter; do
    make -C "/lib/modules/$REL/build" M="/tmp/tf/$m" modules 2>&1 | tail -3
    test -s "/tmp/tf/$m/$m.ko"
done
for p in helloworld increment_leds running_leds; do
    gcc -Wall -o "/tmp/tf/$p/$p" "/tmp/tf/$p/$p.c"
done
file /tmp/tf/*/*.ko /tmp/tf/helloworld/helloworld | sed 's/, BuildID.*//'
rm -rf /tmp/tf
# ЛР8: приклад chardev з методички, драйвери самостійних завдань і програми
rm -rf /tmp/l8 && cp -r /src/programs/lab8_files /tmp/l8
for m in chardev timer_clock hex_digits; do
    make -C "/lib/modules/$REL/build" M="/tmp/l8/$m" modules 2>&1 | tail -3
    test -s "/tmp/l8/$m/$m.ko"
done
for p in chardev_test scroll_message snake; do
    gcc -Wall -O2 -o "/tmp/l8/$p/$p" "/tmp/l8/$p/$p.c"
done
rm -rf /tmp/l8

# Ім'я, користувач і пароль — як в образі DE1-SoC з методички
echo de1soclinux > /etc/hostname
printf '127.0.0.1\tlocalhost\n127.0.1.1\tde1soclinux\n' > /etc/hosts
echo 'root:password' | chpasswd
echo 'LANG=C.UTF-8' > /etc/default/locale
printf '/dev/mmcblk0\t/\text4\tdefaults,noatime\t0\t1\n' > /etc/fstab

# Консоль UART (PuTTY): одразу root, як на платі
mkdir -p /etc/systemd/system/serial-getty@ttyAMA0.service.d
cat > /etc/systemd/system/serial-getty@ttyAMA0.service.d/autologin.conf <<'EOF'
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin root --keep-baud 115200,57600,38400,9600 %I $TERM
EOF

# Ethernet: 192.168.0.123, як у методичці (мережа емулятора — 192.168.0.0/24)
mkdir -p /etc/systemd/network
cat > /etc/systemd/network/10-eth0.network <<'EOF'
[Match]
Name=eth0

[Network]
Address=192.168.0.123/24
Gateway=192.168.0.1
EOF
echo 'nameserver 192.168.0.3' > /etc/resolv.conf
systemctl enable systemd-networkd

# SSH/SFTP для FileZilla: root / password, порт 22
sed -i 's/^#\?PermitRootLogin.*/PermitRootLogin yes/; s/^#\?PasswordAuthentication.*/PasswordAuthentication yes/' /etc/ssh/sshd_config
grep -q '^PermitRootLogin yes' /etc/ssh/sshd_config || echo 'PermitRootLogin yes' >> /etc/ssh/sshd_config

# VNC: робочий стіл LXDE на :1 (порт 5901), пароль password
mkdir -p /root/.vnc
echo password | vncpasswd -f > /root/.vnc/passwd
chmod 600 /root/.vnc/passwd
cat > /root/.vnc/config <<'EOF'
geometry=1024x768
localhost=no
session=LXDE
EOF
echo ':1=root' >> /etc/tigervnc/vncserver.users
systemctl enable tigervncserver@:1

# Екрана немає: без графічного входу lightdm, робочий стіл — лише через VNC
systemctl disable lightdm 2>/dev/null || true
systemctl set-default multi-user.target

# Менше зайвого при старті під емуляцією
systemctl mask apt-daily.timer apt-daily-upgrade.timer e2scrub_all.timer e2scrub_reap.service \
    systemd-timesyncd.service 2>/dev/null || true

cat > /etc/motd <<'EOF'

  DE1-SoC (емулятор QEMU): Cortex-A9, міст ПЛІС за 0xFF200000 — LEDR, HEX, SW, KEY (IRQ 73),
  Interval Timer за 0xFF202000 (IRQ 72), VGA: пікселі 0xC8000000, символи 0xC9000000.
  Панель плати: вікно «DE1-SoC» на комп'ютері.

EOF

apt-get clean
rm -rf /var/lib/apt/lists/* /tmp/* /var/tmp/*
echo "образ готовий: ядро $REL"
