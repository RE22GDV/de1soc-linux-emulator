/*
 * Периферія ПЛІС DE1-SoC за мостом Lightweight HPS-to-FPGA (див. de1soc_fpga.c).
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#ifndef HW_MISC_DE1SOC_FPGA_H
#define HW_MISC_DE1SOC_FPGA_H

#include "hw/sysbus.h"
#include "chardev/char-fe.h"
#include "qemu/timer.h"
#include "qom/object.h"

#define TYPE_DE1SOC_FPGA "de1soc-fpga"
OBJECT_DECLARE_SIMPLE_TYPE(DE1SoCFpgaState, DE1SOC_FPGA)

#define DE1SOC_LW_BRIDGE_BASE 0xFF200000
#define DE1SOC_FPGA_SPAN      0x5000      /* LW_BRIDGE_SPAN у прикладах Intel */
#define DE1SOC_TIMER_IRQ      72          /* Interval Timer: ID у GIC, тобто SPI 40 */
#define DE1SOC_KEYS_IRQ       73          /* ID у GIC, тобто SPI 41 */

struct DE1SoCFpgaState {
    SysBusDevice parent_obj;

    MemoryRegion iomem;
    qemu_irq irq;           /* вихід 0 — кнопки KEY, ID 73 */
    qemu_irq timer_irq;     /* вихід 1 — Interval Timer, ID 72 */
    CharBackend chr;

    /* Interval Timer (FPGA Timer0) за зміщенням 0x2000, лічба 100 МГц */
    QEMUTimer *tmr;
    uint32_t tmr_period;    /* periodh:periodl — початкове значення лічильника */
    uint32_t tmr_counter;   /* значення лічильника в момент tmr_start_ns (або зупиненого) */
    uint32_t tmr_control;   /* біти ITO (0) і CONT (1) */
    uint32_t tmr_snap;      /* snaph:snapl */
    int64_t tmr_start_ns;   /* віртуальний час, коли лічильник мав значення tmr_counter */
    bool tmr_running;
    bool tmr_to;
    bool tmr_irq_level;

    uint32_t ledr;
    uint32_t hex3_0;
    uint32_t hex5_4;
    uint32_t sw;
    uint32_t key_data;
    uint32_t key_mask;
    uint32_t key_edge;
    bool irq_level;
    bool ledr_sent;

    char line[64];
    uint32_t line_len;
    bool line_overflow;     /* рядок від панелі довший за line — відкидається до '\n' */
};

#endif
