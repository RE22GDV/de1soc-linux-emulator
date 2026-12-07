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
 *   0x2000 Interval Timer (FPGA Timer0), 16-бітні регістри, лічба 100 МГц:
 *     +0x00 Status   біт 0 TO (кінець лічби, будь-який запис скидає), біт 1 RUN
 *     +0x04 Control  біт 0 ITO (дозвіл переривання), 1 CONT (безперервно),
 *                    2 START (запис 1 запускає), 3 STOP (запис 1 зупиняє)
 *     +0x08/+0x0C    початкове значення лічильника, молодші й старші 16 біт;
 *                    запис зупиняє лічильник і завантажує в нього нове значення
 *     +0x10/+0x14    знімок лічильника: запис у будь-який фіксує поточне значення
 *     Лічильник іде від початкового значення N до 0, ще за такт — TO = 1 і
 *     знову N, тож період становить N + 1 тактів (як в ядрі Interval Timer).
 *     Без CONT після кінця лічби лічильник зупиняється зі значенням N.
 * Інші адреси в межах мосту читаються як 0, запис у них ігнорується.
 * Лінії переривань: кнопки — OR(Edgecapture & Interruptmask), у DE1-SoC це ID 73;
 * таймер — TO & ITO, ID 72.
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

#define REG_TMR_STATUS  0x2000
#define REG_TMR_CONTROL 0x2004
#define REG_TMR_PERIODL 0x2008
#define REG_TMR_PERIODH 0x200C
#define REG_TMR_SNAPL   0x2010
#define REG_TMR_SNAPH   0x2014

#define LEDR_BITS     0x3FFu
#define SW_BITS       0x3FFu
#define KEY_BITS      0xFu
#define HEX3_0_BITS   0x7F7F7F7Fu
#define HEX5_4_BITS   0x00007F7Fu

#define TMR_TO        0x1u      /* Status */
#define TMR_RUN       0x2u
#define TMR_ITO       0x1u      /* Control */
#define TMR_CONT      0x2u
#define TMR_START     0x4u
#define TMR_STOP      0x8u
#define TMR_TICK_NS   10        /* 100 МГц */
/* Частіше за раз на 10 мкс QEMU таймер не будить: кінці лічби, що припали
 * між пробудженнями, обробляються разом (TO однаково лишається 1 до скидання). */
#define TMR_MIN_WAKE_NS 10000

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

/* ---------------- Interval Timer ---------------- */

static void tmr_update_irq(DE1SoCFpgaState *s)
{
    s->tmr_irq_level = s->tmr_to && (s->tmr_control & TMR_ITO);
    qemu_set_irq(s->timer_irq, s->tmr_irq_level);
}

/* Час від значення лічильника v до кінця лічби (TO): v + 1 тактів */
static int64_t tmr_span_ns(uint32_t v)
{
    return ((int64_t)v + 1) * TMR_TICK_NS;
}

/* Доводить стан таймера до моменту now: обробляє кінці лічби, що вже настали */
static void tmr_sync(DE1SoCFpgaState *s, int64_t now)
{
    int64_t deadline, period;

    if (!s->tmr_running) {
        return;
    }
    deadline = s->tmr_start_ns + tmr_span_ns(s->tmr_counter);
    if (now < deadline) {
        return;
    }
    s->tmr_to = true;
    s->tmr_counter = s->tmr_period;
    if (s->tmr_control & TMR_CONT) {
        /* цілі періоди, що минули після першого кінця лічби, пропускаються разом */
        period = tmr_span_ns(s->tmr_period);
        s->tmr_start_ns = deadline + (now - deadline) / period * period;
    } else {
        s->tmr_running = false;
    }
    tmr_update_irq(s);
}

static void tmr_schedule(DE1SoCFpgaState *s, int64_t now)
{
    int64_t deadline;

    if (!s->tmr_running) {
        timer_del(s->tmr);
        return;
    }
    deadline = s->tmr_start_ns + tmr_span_ns(s->tmr_counter);
    timer_mod(s->tmr, MAX(deadline, now + TMR_MIN_WAKE_NS));
}

/* Поточне значення лічильника (після tmr_sync лічба ще не дійшла до кінця) */
static uint32_t tmr_value(DE1SoCFpgaState *s, int64_t now)
{
    tmr_sync(s, now);
    if (!s->tmr_running) {
        return s->tmr_counter;
    }
    return s->tmr_counter - (uint32_t)((now - s->tmr_start_ns) / TMR_TICK_NS);
}

static void tmr_expire(void *opaque)
{
    DE1SoCFpgaState *s = opaque;
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);

    tmr_sync(s, now);
    tmr_schedule(s, now);
}

static uint64_t tmr_read(DE1SoCFpgaState *s, hwaddr reg)
{
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    uint64_t v;

    tmr_sync(s, now);
    switch (reg) {
    case REG_TMR_STATUS:
        v = (s->tmr_to ? TMR_TO : 0) | (s->tmr_running ? TMR_RUN : 0);
        break;
    case REG_TMR_CONTROL: v = s->tmr_control; break;
    case REG_TMR_PERIODL: v = s->tmr_period & 0xFFFF; break;
    case REG_TMR_PERIODH: v = s->tmr_period >> 16; break;
    case REG_TMR_SNAPL:   v = s->tmr_snap & 0xFFFF; break;
    default:              v = s->tmr_snap >> 16; break;     /* REG_TMR_SNAPH */
    }
    tmr_schedule(s, now);
    return v;
}

static void tmr_write(DE1SoCFpgaState *s, hwaddr reg, uint32_t v)
{
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);

    tmr_sync(s, now);
    switch (reg) {
    case REG_TMR_STATUS:
        s->tmr_to = false;          /* будь-який запис скидає TO */
        break;
    case REG_TMR_CONTROL:
        s->tmr_control = v & (TMR_ITO | TMR_CONT);
        if ((v & TMR_STOP) && s->tmr_running) {
            s->tmr_counter = tmr_value(s, now);
            s->tmr_running = false;
        }
        if ((v & TMR_START) && !s->tmr_running) {
            s->tmr_start_ns = now;  /* лічба триває від поточного значення */
            s->tmr_running = true;
        }
        break;
    case REG_TMR_PERIODL:
    case REG_TMR_PERIODH:
        if (reg == REG_TMR_PERIODL) {
            s->tmr_period = (s->tmr_period & 0xFFFF0000u) | (v & 0xFFFF);
        } else {
            s->tmr_period = (s->tmr_period & 0xFFFFu) | ((v & 0xFFFF) << 16);
        }
        s->tmr_running = false;     /* запис зупиняє лічильник і завантажує N */
        s->tmr_counter = s->tmr_period;
        break;
    default:                        /* REG_TMR_SNAPL, REG_TMR_SNAPH */
        s->tmr_snap = tmr_value(s, now);
        break;
    }
    tmr_update_irq(s);
    tmr_schedule(s, now);
}

static uint64_t fpga_read(void *opaque, hwaddr offset, unsigned size)
{
    DE1SoCFpgaState *s = opaque;

    if ((offset & ~3) >= REG_TMR_STATUS && (offset & ~3) <= REG_TMR_SNAPH) {
        return tmr_read(s, offset & ~3);
    }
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

    if ((offset & ~3) >= REG_TMR_STATUS && (offset & ~3) <= REG_TMR_SNAPH) {
        tmr_write(s, offset & ~3, v);
        return;
    }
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

    /* таймер: зупинений, усі регістри 0 — період задає програма */
    timer_del(s->tmr);
    s->tmr_period = 0;
    s->tmr_counter = 0;
    s->tmr_control = 0;
    s->tmr_snap = 0;
    s->tmr_start_ns = 0;
    s->tmr_running = false;
    s->tmr_to = false;
    tmr_update_irq(s);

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
    sysbus_init_irq(sbd, &s->timer_irq);
    s->tmr = timer_new_ns(QEMU_CLOCK_VIRTUAL, tmr_expire, s);
    qemu_chr_fe_set_handlers(&s->chr, fpga_can_receive, fpga_receive,
                             fpga_event, NULL, s, NULL, true);
}

static const VMStateDescription vmstate_fpga = {
    .name = TYPE_DE1SOC_FPGA,
    .version_id = 2,
    .minimum_version_id = 2,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(ledr, DE1SoCFpgaState),
        VMSTATE_UINT32(hex3_0, DE1SoCFpgaState),
        VMSTATE_UINT32(hex5_4, DE1SoCFpgaState),
        VMSTATE_UINT32(sw, DE1SoCFpgaState),
        VMSTATE_UINT32(key_data, DE1SoCFpgaState),
        VMSTATE_UINT32(key_mask, DE1SoCFpgaState),
        VMSTATE_UINT32(key_edge, DE1SoCFpgaState),
        VMSTATE_BOOL(irq_level, DE1SoCFpgaState),
        VMSTATE_TIMER_PTR(tmr, DE1SoCFpgaState),
        VMSTATE_UINT32(tmr_period, DE1SoCFpgaState),
        VMSTATE_UINT32(tmr_counter, DE1SoCFpgaState),
        VMSTATE_UINT32(tmr_control, DE1SoCFpgaState),
        VMSTATE_UINT32(tmr_snap, DE1SoCFpgaState),
        VMSTATE_INT64(tmr_start_ns, DE1SoCFpgaState),
        VMSTATE_BOOL(tmr_running, DE1SoCFpgaState),
        VMSTATE_BOOL(tmr_to, DE1SoCFpgaState),
        VMSTATE_BOOL(tmr_irq_level, DE1SoCFpgaState),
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
