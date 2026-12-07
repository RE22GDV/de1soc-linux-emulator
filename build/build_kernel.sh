#!/bin/bash
# Збирає ядро Linux 6.6 LTS для емулятора (vexpress-a9 + периферія DE1-SoC):
#   /build/out/kernel/zImage, vexpress-v2p-ca9.dtb і пакети .deb (образ, заголовки).
# Запуск: docker run --rm -v lr7build:/build -v <репозиторій>:/src:ro lr7-build bash /src/build/build_kernel.sh
set -euo pipefail
K=$(cat /build/dl/KERNEL_VERSION)
export ARCH=arm CROSS_COMPILE=arm-linux-gnueabihf- KBUILD_DEBARCH=armhf
export KBUILD_BUILD_USER=lr7 KBUILD_BUILD_HOST=de1soc-emu KDEB_PKGVERSION=1

rm -rf /build/linux /build/*.deb /build/*.buildinfo /build/*.changes
mkdir -p /build/linux
tar -xJf "/build/dl/linux-$K.tar.xz" -C /build/linux --strip-components=1
cd /build/linux

cp /src/kernel/de1soc_irq_compat.c drivers/misc/
echo 'obj-y += de1soc_irq_compat.o' >> drivers/misc/Makefile
# Приклади Intel для DE1-SoC (ядро 4.x) викликають ioremap_nocache, яку вилучено
# з Linux 5.6; на ARM це той самий ioremap — повертаємо старе ім'я
cat >> include/linux/io.h <<'EOF'

/* Емулятор DE1-SoC: ім'я з ядер до 5.6, ним користуються приклади Intel */
#ifndef ioremap_nocache
#define ioremap_nocache(addr, size) ioremap(addr, size)
#endif
EOF
# Приклад символьного пристрою з методички ЛР8 (ядро 4.x) викликає
# class_create(THIS_MODULE, ім'я); з Linux 6.4 параметр owner вилучено.
# Повертаємо й стару форму: обидві викликають ту саму функцію class_create(ім'я)
python3 - <<'EOF'
p = 'include/linux/device/class.h'
s = open(p).read()
decl = 'struct class * __must_check class_create(const char *name);\n'
assert s.count(decl) == 1, 'оголошення class_create не знайдено'
s = s.replace(decl, decl + '''
/* Емулятор DE1-SoC: форма class_create(THIS_MODULE, name) з ядер до 6.4,
 * нею користується приклад символьного пристрою з методички ЛР8 */
#define __de1soc_class_create_1(name)        class_create(name)
#define __de1soc_class_create_2(owner, name) class_create(name)
#define __de1soc_class_create_pick(_1, _2, f, ...) f
#define class_create(...) \\
	__de1soc_class_create_pick(__VA_ARGS__, __de1soc_class_create_2, \\
				   __de1soc_class_create_1)(__VA_ARGS__)
''')
open(p, 'w').write(s)
EOF

make vexpress_defconfig >/dev/null
scripts/kconfig/merge_config.sh -m .config /src/kernel/de1soc_emu.config >/dev/null
make olddefconfig >/dev/null
for opt in DEVMEM MODULES SMSC911X MMC_ARMMMCI CGROUPS FHANDLE VFPv3 NEON; do
    grep -q "^CONFIG_$opt=y" .config || { echo "не ввімкнено CONFIG_$opt"; exit 1; }
done

make -j"$(nproc)" zImage modules dtbs 2>&1 | grep -E "warning|error|Kernel:" | tail -5
make -j"$(nproc)" bindeb-pkg 2>&1 | tail -3

OUT=/build/out/kernel
rm -rf "$OUT" && mkdir -p "$OUT"
cp arch/arm/boot/zImage "$OUT/"
cp "$(find arch/arm/boot/dts -name vexpress-v2p-ca9.dtb | head -1)" "$OUT/"
cp /build/linux-image-*.deb /build/linux-headers-*.deb "$OUT/"
make -s kernelrelease > "$OUT/KERNEL_RELEASE"

# Пакет заголовків містить службові програми, зібрані для x86-64 (на ньому йшло
# збирання). Щоб make модуля працював просто на «платі», fixdep і modpost
# перезбираються крос-компілятором під ARM, і пакет пакується заново.
HDR=/tmp/hdrpkg
rm -rf "$HDR" && dpkg-deb -R "$OUT"/linux-headers-*.deb "$HDR"
D=$(echo "$HDR"/usr/src/linux-headers-*)
CC=arm-linux-gnueabihf-gcc
$CC -O2 -std=gnu11 -o "$D/scripts/basic/fixdep" scripts/basic/fixdep.c
$CC -O2 -std=gnu11 -o "$D/scripts/mod/modpost" \
    scripts/mod/modpost.c scripts/mod/file2alias.c scripts/mod/sumversion.c scripts/mod/symsearch.c
echo "Програми x86-64, що лишились у пакеті заголовків (для make модуля не потрібні):"
find "$D" -type f -exec file {} + | grep -i 'x86-64' | sed "s|$D/||; s|:.*||" || true
DEB=$(ls "$OUT"/linux-headers-*.deb)
rm -f "$DEB" && dpkg-deb -b "$HDR" "$DEB" >/dev/null
ls -la "$OUT"; cat "$OUT/KERNEL_RELEASE"
mkdir -p /tmp/hdr && dpkg-deb -x "$DEB" /tmp/hdr
file /tmp/hdr/usr/src/linux-headers-*/scripts/basic/fixdep /tmp/hdr/usr/src/linux-headers-*/scripts/mod/modpost | sed 's/, BuildID.*//'
grep -n "ioremap_nocache" /tmp/hdr/usr/src/linux-headers-*/include/linux/io.h
grep -n "define class_create" /tmp/hdr/usr/src/linux-headers-*/include/linux/device/class.h
