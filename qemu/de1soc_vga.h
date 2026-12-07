/*
 * Відеовихід VGA плати DE1-SoC (див. de1soc_vga.c).
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#ifndef HW_MISC_DE1SOC_VGA_H
#define HW_MISC_DE1SOC_VGA_H

#include "hw/sysbus.h"
#include "chardev/char-fe.h"
#include "qemu/timer.h"
#include "qom/object.h"

#define TYPE_DE1SOC_VGA "de1soc-vga"
OBJECT_DECLARE_SIMPLE_TYPE(DE1SoCVgaState, DE1SOC_VGA)

#define DE1SOC_SDRAM_BASE       0xC0000000  /* SDRAM ПЛІС, 64 МіБ */
#define DE1SOC_ONCHIP_BASE      0xC8000000  /* on-chip memory: буфер пікселів */
#define DE1SOC_CHAR_BASE        0xC9000000  /* символьний буфер */
#define DE1SOC_PIX_CTRL_BASE    0xFF203020  /* контролер буфера пікселів */
#define DE1SOC_CHAR_CTRL_BASE   0xFF203030  /* контролер символьного буфера */

/* Буфер переднього плану й задній, обмін на кадровому імпульсі */
typedef struct DE1SoCVgaBuffers {
    uint32_t front;
    uint32_t back;
    bool swap_pending;
} DE1SoCVgaBuffers;

struct DE1SoCVgaState {
    SysBusDevice parent_obj;

    MemoryRegion onchip;
    MemoryRegion charbuf;
    MemoryRegion sdram;
    MemoryRegion pix_ctrl;
    MemoryRegion char_ctrl;
    CharBackend chr;
    QEMUTimer *vsync;

    DE1SoCVgaBuffers pix;
    DE1SoCVgaBuffers text;
    uint32_t frame;

    /* передача зображення вікну VGA */
    bool client;            /* вікно під'єднане */
    bool shadow_valid;      /* shadow_* збігаються з тим, що вже передано */
    uint8_t *shadow_pix;
    uint8_t *shadow_text;
    GByteArray *out;
    guint out_pos;
    guint watch;
};

#endif
