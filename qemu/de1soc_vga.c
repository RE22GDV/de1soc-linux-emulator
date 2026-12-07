/*
 * Відеовихід VGA плати DE1-SoC, як у системі DE1-SoC Computer (Intel FPGA
 * University Program, DE1-SoC_Computer_ARM.pdf, розділ «Video-out Port»):
 *
 *   0xC8000000  on-chip memory ПЛІС, 256 КіБ — буфер пікселів 320 x 240,
 *               16 біт RGB 5-6-5, адреса пікселя = база + (y << 10) + (x << 1)
 *   0xC0000000  SDRAM ПЛІС, 64 МіБ — туди можна покласти другий буфер
 *   0xC9000000  символьний буфер 80 x 60, адреса символу = база + (y << 7) + x;
 *               символи накладаються на зображення, клітинка 8 x 8 пікселів
 *               виходу 640 x 480
 *   0xFF203020  контролер буфера пікселів   +0 Buffer       адреса переднього буфера;
 *   0xFF203030  контролер символьного буфера  +4 Backbuffer   запис у Buffer просить обміну
 *                                            +8 Resolution   Y << 16 | X
 *                                            +C Status       біт 0 S — обмін ще не відбувся
 * Обмін переднього й заднього буферів відбувається на наступному кадровому
 * імпульсі (60 разів на секунду віртуального часу), доти S = 1.
 *
 * Зображення переднього буфера передається вікну «VGA» на комп'ютері через
 * chardev "vga", не частіше 30 разів на секунду і лише змінені рядки:
 *   'R' y:u16 n:u16, далі n рядків по 640 байтів (RGB 5-6-5, little-endian)
 *   'T' y:u8, далі 80 байтів рядка y символьного буфера
 *   'E' — кінець кадру
 * Поки вікно не прийняло попередній кадр, новий не формується: QEMU не чекає
 * на вікно, а пропускає кадри.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#include "qemu/osdep.h"
#include "qemu/units.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qapi/error.h"
#include "exec/address-spaces.h"
#include "hw/sysbus.h"
#include "hw/qdev-properties.h"
#include "hw/qdev-properties-system.h"
#include "hw/misc/de1soc_vga.h"
#include "chardev/char-fe.h"
#include "migration/vmstate.h"

#define PIX_W           320
#define PIX_H           240
#define PIX_ROW_BYTES   (PIX_W * 2)
#define PIX_ROW_SHIFT   10
#define TEXT_W          80
#define TEXT_H          60
#define TEXT_ROW_SHIFT  7

#define ONCHIP_SIZE     (256 * KiB)
#define CHARBUF_SIZE    (8 * KiB)
#define SDRAM_SIZE      (64 * MiB)

#define REG_BUFFER      0x0
#define REG_BACKBUFFER  0x4
#define REG_RESOLUTION  0x8
#define REG_STATUS      0xC
#define STATUS_S        0x1u

#define VSYNC_NS        (NANOSECONDS_PER_SECOND / 60)
#define FRAMES_PER_SEND 2               /* 30 кадрів на секунду до вікна */

/* ---------------- регістри контролерів ---------------- */

static uint64_t ctrl_read(DE1SoCVgaBuffers *b, hwaddr offset, uint32_t res, uint32_t mn)
{
    switch (offset & ~3) {
    case REG_BUFFER:     return b->front;
    case REG_BACKBUFFER: return b->back;
    case REG_RESOLUTION: return res;
    default:             return mn | (b->swap_pending ? STATUS_S : 0);   /* REG_STATUS */
    }
}

static void ctrl_write(DE1SoCVgaBuffers *b, hwaddr offset, uint32_t v)
{
    switch (offset & ~3) {
    case REG_BUFFER:
        b->swap_pending = true;         /* обмін — на найближчому кадровому імпульсі */
        break;
    case REG_BACKBUFFER:
        b->back = v;
        break;
    default:
        break;                          /* Resolution і Status лише для читання */
    }
}

/* Status: n (біти 31-24) і m (біти 23-16) — розрядність координат Y і X */
static uint64_t pix_ctrl_read(void *opaque, hwaddr offset, unsigned size)
{
    DE1SoCVgaState *s = opaque;

    return ctrl_read(&s->pix, offset, PIX_H << 16 | PIX_W, 8u << 24 | 9u << 16);
}

static void pix_ctrl_write(void *opaque, hwaddr offset, uint64_t v, unsigned size)
{
    DE1SoCVgaState *s = opaque;

    ctrl_write(&s->pix, offset, v);
}

static uint64_t char_ctrl_read(void *opaque, hwaddr offset, unsigned size)
{
    DE1SoCVgaState *s = opaque;

    return ctrl_read(&s->text, offset, TEXT_H << 16 | TEXT_W, 6u << 24 | 7u << 16);
}

static void char_ctrl_write(void *opaque, hwaddr offset, uint64_t v, unsigned size)
{
    DE1SoCVgaState *s = opaque;

    ctrl_write(&s->text, offset, v);
}

static const MemoryRegionOps pix_ctrl_ops = {
    .read = pix_ctrl_read,
    .write = pix_ctrl_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 4 },
    .impl = { .min_access_size = 4, .max_access_size = 4 },
};

static const MemoryRegionOps char_ctrl_ops = {
    .read = char_ctrl_read,
    .write = char_ctrl_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 4 },
    .impl = { .min_access_size = 4, .max_access_size = 4 },
};

/* ---------------- передача зображення вікну ---------------- */

static void vga_flush(DE1SoCVgaState *s);

static gboolean vga_writable(void *do_not_use, GIOCondition cond, void *opaque)
{
    DE1SoCVgaState *s = opaque;

    s->watch = 0;
    vga_flush(s);
    return G_SOURCE_REMOVE;
}

static void vga_drop_output(DE1SoCVgaState *s)
{
    if (s->watch) {
        g_source_remove(s->watch);
        s->watch = 0;
    }
    g_byte_array_set_size(s->out, 0);
    s->out_pos = 0;
}

/* Пише скільки приймає сокет; решту — коли він знову буде готовий */
static void vga_flush(DE1SoCVgaState *s)
{
    while (s->out_pos < s->out->len) {
        int n = qemu_chr_fe_write(&s->chr, s->out->data + s->out_pos,
                                  s->out->len - s->out_pos);
        if (n <= 0) {
            break;
        }
        s->out_pos += n;
    }
    if (s->out_pos >= s->out->len) {
        g_byte_array_set_size(s->out, 0);
        s->out_pos = 0;
    } else if (!s->watch) {
        s->watch = qemu_chr_fe_add_watch(&s->chr, G_IO_OUT | G_IO_HUP, vga_writable, s);
    }
}

static void put_u16(GByteArray *a, uint16_t v)
{
    uint8_t b[2] = { v & 0xFF, v >> 8 };

    g_byte_array_append(a, b, 2);
}

/* Рядки переднього буфера пікселів, що змінилися: суміжні — одним записом 'R' */
static bool vga_send_pixels(DE1SoCVgaState *s)
{
    uint8_t row[PIX_ROW_BYTES];
    int run_start = -1;
    bool any = false;

    for (int y = 0; y <= PIX_H; y++) {
        bool changed = false;

        if (y < PIX_H) {
            hwaddr a = (hwaddr)s->pix.front + ((hwaddr)y << PIX_ROW_SHIFT);

            if (address_space_read(&address_space_memory, a, MEMTXATTRS_UNSPECIFIED,
                                   row, sizeof(row)) != MEMTX_OK) {
                memset(row, 0, sizeof(row));        /* поза пам'яттю — чорний рядок */
            }
            uint8_t *sh = s->shadow_pix + y * PIX_ROW_BYTES;
            changed = !s->shadow_valid || memcmp(sh, row, sizeof(row)) != 0;
            if (changed) {
                memcpy(sh, row, sizeof(row));
            }
        }
        if (changed && run_start < 0) {
            run_start = y;
        } else if (!changed && run_start >= 0) {
            g_byte_array_append(s->out, (const uint8_t *)"R", 1);
            put_u16(s->out, run_start);
            put_u16(s->out, y - run_start);
            g_byte_array_append(s->out, s->shadow_pix + run_start * PIX_ROW_BYTES,
                                (y - run_start) * PIX_ROW_BYTES);
            run_start = -1;
            any = true;
        }
    }
    return any;
}

static bool vga_send_text(DE1SoCVgaState *s)
{
    uint8_t row[TEXT_W];
    bool any = false;

    for (int y = 0; y < TEXT_H; y++) {
        hwaddr a = (hwaddr)s->text.front + ((hwaddr)y << TEXT_ROW_SHIFT);
        uint8_t *sh = s->shadow_text + y * TEXT_W;
        uint8_t hdr[2] = { 'T', y };

        if (address_space_read(&address_space_memory, a, MEMTXATTRS_UNSPECIFIED,
                               row, sizeof(row)) != MEMTX_OK) {
            memset(row, ' ', sizeof(row));
        }
        if (s->shadow_valid && memcmp(sh, row, sizeof(row)) == 0) {
            continue;
        }
        memcpy(sh, row, sizeof(row));
        g_byte_array_append(s->out, hdr, 2);
        g_byte_array_append(s->out, row, sizeof(row));
        any = true;
    }
    return any;
}

static void vga_send_frame(DE1SoCVgaState *s)
{
    bool any;

    if (!s->client || s->out->len) {
        return;                 /* вікна немає або попередній кадр ще не прийнято */
    }
    any = vga_send_pixels(s);
    any |= vga_send_text(s);
    s->shadow_valid = true;
    if (any) {
        g_byte_array_append(s->out, (const uint8_t *)"E", 1);
        vga_flush(s);
    }
}

/* Кадровий імпульс: обміни буферів і, через кадр, передача зображення */
static void vga_vsync(void *opaque)
{
    DE1SoCVgaState *s = opaque;
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);

    for (DE1SoCVgaBuffers *b = &s->pix; b; b = (b == &s->pix) ? &s->text : NULL) {
        if (b->swap_pending) {
            uint32_t t = b->front;

            b->front = b->back;
            b->back = t;
            b->swap_pending = false;
        }
    }
    if (++s->frame % FRAMES_PER_SEND == 0) {
        vga_send_frame(s);
    }
    timer_mod(s->vsync, now + VSYNC_NS);
}

static int vga_can_receive(void *opaque)
{
    return 64;
}

static void vga_receive(void *opaque, const uint8_t *buf, int size)
{
    /* вікно нічого не надсилає; вхідні байти ігноруються */
}

static void vga_event(void *opaque, QEMUChrEvent event)
{
    DE1SoCVgaState *s = opaque;

    if (event == CHR_EVENT_OPENED) {
        vga_drop_output(s);
        s->client = true;
        s->shadow_valid = false;        /* новому вікну — увесь кадр */
    } else if (event == CHR_EVENT_CLOSED) {
        s->client = false;
        vga_drop_output(s);
    }
}

static void vga_reset(DeviceState *dev)
{
    DE1SoCVgaState *s = DE1SOC_VGA(dev);

    s->pix = (DE1SoCVgaBuffers) { DE1SOC_ONCHIP_BASE, DE1SOC_ONCHIP_BASE, false };
    s->text = (DE1SoCVgaBuffers) { DE1SOC_CHAR_BASE, DE1SOC_CHAR_BASE, false };
    s->shadow_valid = false;
    timer_mod(s->vsync, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + VSYNC_NS);
}

static void vga_realize(DeviceState *dev, Error **errp)
{
    DE1SoCVgaState *s = DE1SOC_VGA(dev);
    SysBusDevice *sbd = SYS_BUS_DEVICE(dev);

    if (!memory_region_init_ram(&s->onchip, OBJECT(dev), "de1soc.fpga-onchip",
                                ONCHIP_SIZE, errp) ||
        !memory_region_init_ram(&s->charbuf, OBJECT(dev), "de1soc.char-buffer",
                                CHARBUF_SIZE, errp) ||
        !memory_region_init_ram(&s->sdram, OBJECT(dev), "de1soc.fpga-sdram",
                                SDRAM_SIZE, errp)) {
        return;
    }
    memory_region_init_io(&s->pix_ctrl, OBJECT(dev), &pix_ctrl_ops, s,
                          "de1soc.pixel-buffer-ctrl", 0x10);
    memory_region_init_io(&s->char_ctrl, OBJECT(dev), &char_ctrl_ops, s,
                          "de1soc.char-buffer-ctrl", 0x10);
    sysbus_init_mmio(sbd, &s->onchip);      /* 0 */
    sysbus_init_mmio(sbd, &s->charbuf);     /* 1 */
    sysbus_init_mmio(sbd, &s->sdram);       /* 2 */
    sysbus_init_mmio(sbd, &s->pix_ctrl);    /* 3 */
    sysbus_init_mmio(sbd, &s->char_ctrl);   /* 4 */

    s->shadow_pix = g_malloc0(PIX_H * PIX_ROW_BYTES);
    s->shadow_text = g_malloc0(TEXT_H * TEXT_W);
    s->out = g_byte_array_new();
    s->vsync = timer_new_ns(QEMU_CLOCK_VIRTUAL, vga_vsync, s);
    qemu_chr_fe_set_handlers(&s->chr, vga_can_receive, vga_receive,
                             vga_event, NULL, s, NULL, true);
}

static const VMStateDescription vmstate_vga = {
    .name = TYPE_DE1SOC_VGA,
    .version_id = 1,
    .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(pix.front, DE1SoCVgaState),
        VMSTATE_UINT32(pix.back, DE1SoCVgaState),
        VMSTATE_BOOL(pix.swap_pending, DE1SoCVgaState),
        VMSTATE_UINT32(text.front, DE1SoCVgaState),
        VMSTATE_UINT32(text.back, DE1SoCVgaState),
        VMSTATE_BOOL(text.swap_pending, DE1SoCVgaState),
        VMSTATE_UINT32(frame, DE1SoCVgaState),
        VMSTATE_TIMER_PTR(vsync, DE1SoCVgaState),
        VMSTATE_END_OF_LIST()
    }
};

static Property vga_properties[] = {
    DEFINE_PROP_CHR("chardev", DE1SoCVgaState, chr),
    DEFINE_PROP_END_OF_LIST(),
};

static void vga_class_init(ObjectClass *klass, void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->realize = vga_realize;
    dc->vmsd = &vmstate_vga;
    dc->desc = "DE1-SoC VGA: pixel buffer, character buffer and their controllers";
    device_class_set_legacy_reset(dc, vga_reset);
    device_class_set_props(dc, vga_properties);
}

static const TypeInfo vga_info = {
    .name = TYPE_DE1SOC_VGA,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(DE1SoCVgaState),
    .class_init = vga_class_init,
};

static void vga_register_types(void)
{
    type_register_static(&vga_info);
}

type_init(vga_register_types)
