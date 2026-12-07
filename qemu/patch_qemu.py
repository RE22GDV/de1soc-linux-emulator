# -*- coding: utf-8 -*-
"""Додає до плати vexpress-a9 у QEMU 9.2 периферію ПЛІС DE1-SoC.

Що змінюється:
  * hw/misc/de1soc_fpga.c, include/hw/misc/de1soc_fpga.h — порти ПЛІС;
  * hw/misc/de1soc_vga.c, include/hw/misc/de1soc_vga.h — відеовихід VGA;
  * hw/misc/meson.build — збирати їх разом із vexpress;
  * hw/arm/vexpress.c — порти за адресою 0xFF200000, переривання KEY на
    SPI 41 (ID 73) і Interval Timer на SPI 40 (ID 72), як у DE1-SoC;
    відеопам'ять за 0xC0000000, 0xC8000000, 0xC9000000 і контролери VGA
    за 0xFF203020, 0xFF203030 (поверх області портів);
    транспорти virtio перенесено з SPI 40-43 на SPI 56-59, бо SPI 40-43
    у DE1-SoC належать ПЛІС (ID 72-75).
Кожна заміна має збігтися рівно один раз, інакше скрипт зупиняється.
"""
import os
import shutil
import sys

ROOT = sys.argv[1]
HERE = os.path.dirname(os.path.abspath(__file__))


def patch(rel, pairs):
    path = os.path.join(ROOT, rel)
    with open(path, encoding='utf-8') as f:
        text = f.read()
    for old, new in pairs:
        n = text.count(old)
        if n != 1:
            raise SystemExit('%s: «%s» знайдено %d разів' % (rel, old.splitlines()[0], n))
        text = text.replace(old, new)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)
    print('змінено', rel)


shutil.copy(os.path.join(HERE, 'de1soc_fpga.c'), os.path.join(ROOT, 'hw/misc/de1soc_fpga.c'))
shutil.copy(os.path.join(HERE, 'de1soc_fpga.h'), os.path.join(ROOT, 'include/hw/misc/de1soc_fpga.h'))
shutil.copy(os.path.join(HERE, 'de1soc_vga.c'), os.path.join(ROOT, 'hw/misc/de1soc_vga.c'))
shutil.copy(os.path.join(HERE, 'de1soc_vga.h'), os.path.join(ROOT, 'include/hw/misc/de1soc_vga.h'))

patch('hw/misc/meson.build', [(
    "system_ss.add(when: 'CONFIG_A9SCU', if_true: files('a9scu.c'))",
    "system_ss.add(when: 'CONFIG_A9SCU', if_true: files('a9scu.c'))\n"
    "system_ss.add(when: 'CONFIG_VEXPRESS', if_true: files('de1soc_fpga.c', 'de1soc_vga.c'))",
)])

patch('hw/arm/vexpress.c', [
    ('#include "hw/cpu/a9mpcore.h"',
     '#include "hw/cpu/a9mpcore.h"\n'
     '#include "hw/misc/de1soc_fpga.h"\n'
     '#include "hw/misc/de1soc_vga.h"\n'
     '#include "chardev/char.h"\n'
     '#include "hw/qdev-properties-system.h"\n'
     '\n'
     '/* Емулятор DE1-SoC: SPI 40-43 (ID 72-75) зайняті ПЛІС, virtio — на SPI 56-59 */\n'
     '#define VIRTIO_FIRST_SPI 56'),
    ('0x200, intc, 40 + i);', '0x200, intc, VIRTIO_FIRST_SPI + i);'),
    ('                             pic[40 + i]);', '                             pic[VIRTIO_FIRST_SPI + i]);'),
    ('    sysbus_create_varargs("l2x0", 0x1e00a000, NULL);\n}',
     '    sysbus_create_varargs("l2x0", 0x1e00a000, NULL);\n'
     '\n'
     '    /* 0xFF200000 DE1-SoC: LEDR, HEX, SW, KEY, Interval Timer за мостом Lightweight\n'
     '     * HPS-to-FPGA; переривання KEY — ID 73 (SPI 41), таймера — ID 72 (SPI 40).\n'
     '     * Панель під\'єднується через -chardev id=fpga.\n'
     '     */\n'
     '    {\n'
     '        Chardev *chr = qemu_chr_find("fpga");\n'
     '\n'
     '        dev = qdev_new(TYPE_DE1SOC_FPGA);\n'
     '        if (chr) {\n'
     '            qdev_prop_set_chr(dev, "chardev", chr);\n'
     '        }\n'
     '        sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);\n'
     '        sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, DE1SOC_LW_BRIDGE_BASE);\n'
     '        sysbus_connect_irq(SYS_BUS_DEVICE(dev), 0, pic[DE1SOC_KEYS_IRQ - 32]);\n'
     '        sysbus_connect_irq(SYS_BUS_DEVICE(dev), 1, pic[DE1SOC_TIMER_IRQ - 32]);\n'
     '    }\n'
     '\n'
     '    /* Відеовихід VGA DE1-SoC: буфер пікселів, символьний буфер, SDRAM ПЛІС;\n'
     '     * контролери лежать поверх області портів (пріоритет 1). Вікно VGA\n'
     '     * під\'єднується через -chardev id=vga.\n'
     '     */\n'
     '    {\n'
     '        Chardev *chr = qemu_chr_find("vga");\n'
     '        SysBusDevice *sbd;\n'
     '\n'
     '        dev = qdev_new(TYPE_DE1SOC_VGA);\n'
     '        if (chr) {\n'
     '            qdev_prop_set_chr(dev, "chardev", chr);\n'
     '        }\n'
     '        sbd = SYS_BUS_DEVICE(dev);\n'
     '        sysbus_realize_and_unref(sbd, &error_fatal);\n'
     '        sysbus_mmio_map(sbd, 0, DE1SOC_ONCHIP_BASE);\n'
     '        sysbus_mmio_map(sbd, 1, DE1SOC_CHAR_BASE);\n'
     '        sysbus_mmio_map(sbd, 2, DE1SOC_SDRAM_BASE);\n'
     '        sysbus_mmio_map_overlap(sbd, 3, DE1SOC_PIX_CTRL_BASE, 1);\n'
     '        sysbus_mmio_map_overlap(sbd, 4, DE1SOC_CHAR_CTRL_BASE, 1);\n'
     '    }\n'
     '}'),
])
