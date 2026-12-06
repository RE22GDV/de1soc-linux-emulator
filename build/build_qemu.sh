#!/bin/bash
# Збирає QEMU 9.2 з периферією DE1-SoC (лише arm-softmmu) у /build/out/qemu.
# Запуск: docker run --rm -v lr7build:/build -v <репозиторій>:/src:ro lr7-build bash /src/build/build_qemu.sh
set -euo pipefail
Q=$(cat /build/dl/QEMU_TARBALL)
rm -rf /build/qemu-src && mkdir -p /build/qemu-src
tar -xJf "/build/dl/$Q" -C /build/qemu-src --strip-components=1
python3 /src/qemu/patch_qemu.py /build/qemu-src

cd /build/qemu-src
mkdir -p build && cd build
../configure --target-list=arm-softmmu --prefix=/opt/de1soc-qemu \
    --enable-slirp --enable-fdt=internal \
    --disable-docs --disable-gtk --disable-sdl --disable-vnc --disable-opengl \
    --disable-tools --disable-guest-agent --disable-werror --disable-xen \
    --disable-spice --disable-curses --disable-libusb --disable-usb-redir \
    --disable-rust 2>&1 | tail -5
make -j"$(nproc)" 2>&1 | tail -3

# Набір для WSL: бінарник + бібліотеки, яких там немає (libslirp), з rpath на ../lib
OUT=/build/out/qemu
rm -rf "$OUT" && mkdir -p "$OUT/bin" "$OUT/lib"
cp qemu-system-arm "$OUT/bin/"
strip "$OUT/bin/qemu-system-arm"
for lib in libslirp.so.0; do
    cp -L "$(ldconfig -p | awk -v l="$lib" '$1==l {print $NF; exit}')" "$OUT/lib/"
done
patchelf --set-rpath '$ORIGIN/../lib' "$OUT/bin/qemu-system-arm"
"$OUT/bin/qemu-system-arm" --version | head -1
strings "$OUT/bin/qemu-system-arm" | grep -c "de1soc-fpga" | sed 's/^/рядків de1soc-fpga у бінарнику: /'
ls -la "$OUT/bin" "$OUT/lib"

# Якщо пакет для WSL уже зібрано (make_sd_image.sh), оновити в ньому QEMU,
# щоб далі вистачило кроку install
if [ -d /build/out/runtime ]; then
    rm -rf /build/out/runtime/qemu && cp -a "$OUT" /build/out/runtime/qemu
    rm -f /build/out/de1soc-emu-runtime.tar /build/out/de1soc-emu-runtime.tar.gz
    tar -C /build/out -cSf /build/out/de1soc-emu-runtime.tar runtime
    gzip -1 /build/out/de1soc-emu-runtime.tar
    ls -la /build/out/de1soc-emu-runtime.tar.gz
fi
