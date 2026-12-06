/*
 * Периферія ПЛІС плати DE1-SoC за мостом Lightweight HPS-to-FPGA (0xFF200000).
 *
 * Регістри й поведінка — як у системі DE1-SoC Computer (Intel FPGA University
 * Program, DE1-SoC_Computer_ARM.pdf, розділи 2.9 і 3.4):
 *   0x00  LEDR       10 біт, читання й запис
 *   0x20  HEX3..HEX0 по 7 біт сегментів на цифру (біти 6-0, 14-8, 22-16, 30-24)
 *   0x30  HEX5..HEX4 біти 6-0 і 14-8
 *   0x40  SW         10 біт, лише читання
 *   0x50  KEY        4 біти, 1 — кнопку натиснуто, лише читання
 *   0x58  KEY Interruptmask — дозвіл переривання для кожної кнопки
 *   0x5C  KEY Edgecapture   — біт стає 1, коли кнопку натиснули (перехід 0->1);
 *                             будь-який запис скидає всі біти й знімає переривання
 * Інші адреси в межах мосту читаються як 0, запис у них ігнорується.
 * Лінія переривання = OR(Edgecapture & Interruptmask) — у DE1-SoC це ID 73.
 *
 * Зв'язок із панеллю (вікном плати на комп'ютері) — текстові рядки через
 * chardev "fpga":
 *   до панелі:  "LEDR 3ff", "HEX 3f065b4f 6d66", "IRQ 1", "KEYS 1 EDGE 1 MASK f"
 *   від панелі: "KEY 1"  (маска натиснутих кнопок),  "SW 200",  "STATE"
 * Рядок, довший за 63 символи, відкидається цілком з відповіддю "ERR задовгий рядок".
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#include "qemu/osdep.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "hw/sysbus.h"
#include "hw/irq.h"
#include "hw/qdev-properties.h"
#include "hw/qdev-properties-system.h"
#include "hw/misc/de1soc_fpga.h"
#include "chardev/char-fe.h"
#include "migration/vmstate.h"

#define REG_LEDR      0x00
#define REG_HEX3_0    0x20
#define REG_HEX5_4    0x30
#define REG_SW        0x40
#define REG_KEY_DATA  0x50
#define REG_KEY_MASK  0x58
#define REG_KEY_EDGE  0x5C

#define LEDR_BITS     0x3FFu
#define SW_BITS       0x3FFu
#define KEY_BITS      0xFu
#define HEX3_0_BITS   0x7F7F7F7Fu
#define HEX5_4_BITS   0x00007F7Fu

static void fpga_send(DE1SoCFpgaState *s, const char *fmt, ...) G_GNUC_PRINTF(2, 3);

static void fpga_send(DE1SoCFpgaState *s, const char *fmt, ...)
{
    char buf[96];
    va_list ap;
    int n;

    if (!qemu_chr_fe_backend_connected(&s->chr)) {
        return;
    }
    va_start(ap, fmt);
    n = vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);
    if (n > 0 && n < (int)sizeof(buf)) {
        qemu_chr_fe_write_all(&s->chr, (const uint8_t *)buf, n);
    }
}

static void fpga_update_irq(DE1SoCFpgaState *s)
{
    bool level = (s->key_edge & s->key_mask & KEY_BITS) != 0;

    if (level != s->irq_level) {
        s->irq_level = level;
        fpga_send(s, "IRQ %d\n", level);
    }
    qemu_set_irq(s->irq, level);
}

static void fpga_send_keys(DE1SoCFpgaState *s)
{
    fpga_send(s, "KEYS %x EDGE %x MASK %x\n", s->key_data, s->key_edge, s->key_mask);
}

static void fpga_send_state(DE1SoCFpgaState *s)
{
    fpga_send(s, "LEDR %03x\n", s->ledr);
    fpga_send(s, "HEX %08x %04x\n", s->hex3_0, s->hex5_4);
    fpga_send(s, "SW %03x\n", s->sw);
    fpga_send_keys(s);
    fpga_send(s, "IRQ %d\n", s->irq_level);
}

static uint64_t fpga_read(void *opaque, hwaddr offset, unsigned size)
{
    DE1SoCFpgaState *s = opaque;

    switch (offset & ~3) {
    case REG_LEDR:      return s->ledr;
    case REG_HEX3_0:    return s->hex3_0;
    case REG_HEX5_4:    return s->hex5_4;
    case REG_SW:        return s->sw;
    case REG_KEY_DATA:  return s->key_data;
    case REG_KEY_MASK:  return s->key_mask;
    case REG_KEY_EDGE:  return s->key_edge;
    default:
        qemu_log_mask(LOG_UNIMP, "de1soc-fpga: читання 0x%" HWADDR_PRIx
                      " — пристрою за цією адресою в емуляторі немає\n", offset);
        return 0;
    }
}

static void fpga_write(void *opaque, hwaddr offset, uint64_t value, unsigned size)
{
    DE1SoCFpgaState *s = opaque;
    uint32_t v = value;

    switch (offset & ~3) {
    case REG_LEDR:
        v &= LEDR_BITS;
        if (v != s->ledr || !s->ledr_sent) {
            s->ledr = v;
            s->ledr_sent = true;
            fpga_send(s, "LEDR %03x\n", v);
        }
        break;
    case REG_HEX3_0:
        v &= HEX3_0_BITS;
        if (v != s->hex3_0) {
            s->hex3_0 = v;
            fpga_send(s, "HEX %08x %04x\n", s->hex3_0, s->hex5_4);
        }
        break;
    case REG_HEX5_4:
        v &= HEX5_4_BITS;
        if (v != s->hex5_4) {
            s->hex5_4 = v;
            fpga_send(s, "HEX %08x %04x\n", s->hex3_0, s->hex5_4);
        }
        break;
    case REG_KEY_MASK:
        s->key_mask = v & KEY_BITS;
        fpga_send_keys(s);
        fpga_update_irq(s);
        break;
    case REG_KEY_EDGE:
        /* будь-який запис скидає всі біти Edgecapture (DE1-SoC Computer, 3.4) */
        s->key_edge = 0;
        fpga_send_keys(s);
        fpga_update_irq(s);
        break;
    case REG_SW:
    case REG_KEY_DATA:
        break;      /* порти лише для читання */
    default:
        qemu_log_mask(LOG_UNIMP, "de1soc-fpga: запис 0x%x за адресою 0x%" HWADDR_PRIx
                      " — пристрою за цією адресою в емуляторі немає\n", v, offset);
        break;
    }
}

static const MemoryRegionOps fpga_ops = {
    .read = fpga_read,
    .write = fpga_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = {
        .min_access_size = 1,
        .max_access_size = 4,
    },
    .impl = {
        .min_access_size = 4,
        .max_access_size = 4,
    },
};

/* Натискання з панелі: нові біти 0->1 потрапляють у Edgecapture */
static void fpga_set_keys(DE1SoCFpgaState *s, uint32_t pressed)
{
    uint32_t rising;

    pressed &= KEY_BITS;
    rising = pressed & ~s->key_data;
    s->key_data = pressed;
    s->key_edge |= rising;
    fpga_send_keys(s);
    fpga_update_irq(s);
}

static void fpga_command(DE1SoCFpgaState *s, const char *line)
{
    unsigned int v;

    if (sscanf(line, "KEY %x", &v) == 1) {
        fpga_set_keys(s, v);
    } else if (sscanf(line, "SW %x", &v) == 1) {
        s->sw = v & SW_BITS;
        fpga_send(s, "SW %03x\n", s->sw);
    } else if (strncmp(line, "STATE", 5) == 0) {
        fpga_send_state(s);
    } else if (line[0]) {
        fpga_send(s, "ERR невідома команда\n");
    }
}

/*
 * Приймання завжди дозволене: якби тут повертався залишок місця в буфері,
 * рядок без '\n', довший за буфер, назавжди зупинив би приймання.
 */
static int fpga_can_receive(void *opaque)
{
    return 64;
}

static void fpga_receive(void *opaque, const uint8_t *buf, int size)
{
    DE1SoCFpgaState *s = opaque;

    for (int i = 0; i < size; i++) {
        char c = buf[i];

        if (c == '\n' || c == '\r') {
            if (s->line_overflow) {
                /* задовгий рядок відкинуто цілком, далі приймання триває */
                fpga_send(s, "ERR задовгий рядок\n");
                s->line_overflow = false;
            } else {
                s->line[s->line_len] = 0;
                fpga_command(s, s->line);
            }
            s->line_len = 0;
        } else if (s->line_overflow) {
            continue;                       /* решта задовгого рядка */
        } else if (s->line_len < sizeof(s->line) - 1) {
            s->line[s->line_len++] = c;
        } else {
            s->line_overflow = true;
            s->line_len = 0;
        }
    }
}

static void fpga_event(void *opaque, QEMUChrEvent event)
{
    DE1SoCFpgaState *s = opaque;

    if (event == CHR_EVENT_OPENED) {
        s->line_len = 0;
        s->line_overflow = false;
        fpga_send_state(s);
    } else if (event == CHR_EVENT_CLOSED) {
        /* панель закрили з натиснутою кнопкою — відпускаємо */
        if (s->key_data) {
            fpga_set_keys(s, 0);
        }
    }
}

static void fpga_reset(DeviceState *dev)
{
    DE1SoCFpgaState *s = DE1SOC_FPGA(dev);

    s->ledr = 0;
    s->ledr_sent = false;
    s->hex3_0 = 0;
    s->hex5_4 = 0;
    s->key_mask = 0;
    s->key_edge = 0;
    s->irq_level = false;
    qemu_set_irq(s->irq, 0);
    fpga_send_state(s);
}

static void fpga_realize(DeviceState *dev, Error **errp)
{
    DE1SoCFpgaState *s = DE1SOC_FPGA(dev);
    SysBusDevice *sbd = SYS_BUS_DEVICE(dev);

    memory_region_init_io(&s->iomem, OBJECT(dev), &fpga_ops, s,
                          TYPE_DE1SOC_FPGA, DE1SOC_FPGA_SPAN);
    sysbus_init_mmio(sbd, &s->iomem);
    sysbus_init_irq(sbd, &s->irq);
    qemu_chr_fe_set_handlers(&s->chr, fpga_can_receive, fpga_receive,
                             fpga_event, NULL, s, NULL, true);
}

static const VMStateDescription vmstate_fpga = {
    .name = TYPE_DE1SOC_FPGA,
    .version_id = 1,
    .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(ledr, DE1SoCFpgaState),
        VMSTATE_UINT32(hex3_0, DE1SoCFpgaState),
        VMSTATE_UINT32(hex5_4, DE1SoCFpgaState),
        VMSTATE_UINT32(sw, DE1SoCFpgaState),
        VMSTATE_UINT32(key_data, DE1SoCFpgaState),
        VMSTATE_UINT32(key_mask, DE1SoCFpgaState),
        VMSTATE_UINT32(key_edge, DE1SoCFpgaState),
        VMSTATE_BOOL(irq_level, DE1SoCFpgaState),
        VMSTATE_END_OF_LIST()
    }
};

static Property fpga_properties[] = {
    DEFINE_PROP_CHR("chardev", DE1SoCFpgaState, chr),
    DEFINE_PROP_END_OF_LIST(),
};

static void fpga_class_init(ObjectClass *klass, void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->realize = fpga_realize;
    dc->vmsd = &vmstate_fpga;
    dc->desc = "DE1-SoC FPGA peripherals behind the lightweight bridge";
    device_class_set_legacy_reset(dc, fpga_reset);
    device_class_set_props(dc, fpga_properties);
}

static const TypeInfo fpga_info = {
    .name = TYPE_DE1SOC_FPGA,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(DE1SoCFpgaState),
    .class_init = fpga_class_init,
};

static void fpga_register_types(void)
{
    type_register_static(&fpga_info);
}

type_init(fpga_register_types)
