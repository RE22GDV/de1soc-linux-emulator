#!/bin/bash
# Перетворює архів кореневої системи на образ SD-картки (ext4, 4 ГіБ — розмір
# картки в QEMU має бути степенем двійки) і пакує його разом із ядром для WSL.
# Запуск: docker run --rm -v lr7build:/build -v <тека з rootfs.tar>:/in -v <репозиторій>:/src:ro lr7-build bash /src/build/make_sd_image.sh
set -euo pipefail
ROOT=/build/rootfs-dir
OUT=/build/out/sd
rm -rf "$ROOT" "$OUT" && mkdir -p "$ROOT" "$OUT"
tar -xpf /in/rootfs.tar -C "$ROOT" --numeric-owner
rm -f "$ROOT/.dockerenv"
# docker export не містить вмісту /etc/resolv.conf і /etc/hostname з provision.sh — повертаємо
echo de1soclinux > "$ROOT/etc/hostname"
echo 'nameserver 192.168.0.3' > "$ROOT/etc/resolv.conf"
printf '127.0.0.1\tlocalhost\n127.0.1.1\tde1soclinux\n' > "$ROOT/etc/hosts"
# Екрана в емуляторі немає: графічний вхід lightdm (його тягне lxde-core) не запускаємо,
# робочий стіл доступний лише через VNC
rm -f "$ROOT/etc/systemd/system/display-manager.service"
ln -sfn /lib/systemd/system/multi-user.target "$ROOT/etc/systemd/system/default.target"

mke2fs -q -t ext4 -L rootfs -d "$ROOT" "$OUT/de1soc-sd.img" 4G
e2fsck -fn "$OUT/de1soc-sd.img" | tail -2
du -h --apparent-size "$OUT/de1soc-sd.img"; du -h "$OUT/de1soc-sd.img"

# Пакет для WSL: QEMU + ядро + образ (tar -S зберігає «дірки» образу)
PKG=/build/out/de1soc-emu-runtime.tar
rm -f "$PKG" "$PKG.gz"
mkdir -p /build/out/runtime
rm -rf /build/out/runtime/* && cp -a /build/out/qemu /build/out/runtime/qemu
cp /build/out/kernel/zImage /build/out/kernel/vexpress-v2p-ca9.dtb /build/out/kernel/KERNEL_RELEASE /build/out/runtime/
cp --sparse=always "$OUT/de1soc-sd.img" /build/out/runtime/
tar -C /build/out -cSf "$PKG" runtime
gzip -1 "$PKG"
ls -la /build/out
