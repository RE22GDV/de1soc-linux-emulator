// SPDX-License-Identifier: GPL-2.0
/*
 * Самостійна робота, завдання 2: модуль ядра Linux рахує натискання кнопок
 * KEY3..KEY0 і виводить число на семисегментні індикатори HEX5..HEX0
 * (десяткове, без провідних нулів, після 999999 — знову 0).
 *
 * Кнопки дають переривання KEYS_IRQ (ID 73), як у pushbutton_irq_handler.c.
 * Регістр Edgecapture порту KEY (зміщення 0xC) має біт 1 для кожної кнопки,
 * натиснутої з часу останнього скидання, тож обробник додає кількість
 * одиничних бітів: кілька кнопок в одному перериванні — кілька натискань.
 * Запис у Edgecapture скидає всі його біти й знімає переривання.
 *
 * Завантаження:  insmod key_counter.ko [count=N]    почати з N (0..999999)
 * Поточне число: cat /sys/module/key_counter/parameters/count
 * Вивантаження:  rmmod key_counter                  індикатори гаснуть
 *
 * Не завантажувати разом з pushbutton_irq_handler: обидва модулі скидають
 * Edgecapture, і натискання дістанеться тому, чий обробник викликано першим.
 */
#include <linux/bitops.h>
#include <linux/init.h>
#include <linux/interrupt.h>
#include <linux/io.h>
#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/moduleparam.h>
#include "../address_map_arm.h"
#include "../interrupt_ID.h"

#define KEY_DATA        0x0     /* зміщення регістрів порту KEY */
#define KEY_INTMASK     0x8
#define KEY_EDGE        0xC
#define KEY_ALL         0xF     /* чотири кнопки */
#define HEX_DIGITS      6
#define COUNT_MAX       999999

/* Сегменти g..a для цифр 0-9 (біт 0 — сегмент a, біт 6 — сегмент g) */
static const u8 seg7[10] = { 0x3F, 0x06, 0x5B, 0x4F, 0x66, 0x6D, 0x7D, 0x07, 0x7F, 0x6F };

static void __iomem *lw_virtual;
static void __iomem *key_port;
static void __iomem *hex3_hex0;
static void __iomem *hex5_hex4;

static unsigned int count;
module_param(count, uint, 0444);
MODULE_PARM_DESC(count, "кількість натискань (при insmod — початкове значення, далі лише читання)");

/* Число -> сегменти шести індикаторів, старші нулі не світяться */
static void show_number(unsigned int n)
{
	u32 low = 0, high = 0;
	int digit;

	for (digit = 0; digit < HEX_DIGITS; digit++) {
		u32 seg = seg7[n % 10];

		if (digit < 4)
			low |= seg << (8 * digit);
		else
			high |= seg << (8 * (digit - 4));
		n /= 10;
		if (n == 0)
			break;
	}
	iowrite32(low, hex3_hex0);
	iowrite32(high, hex5_hex4);
}

static irqreturn_t key_irq_handler(int irq, void *dev_id)
{
	u32 edge = ioread32(key_port + KEY_EDGE) & KEY_ALL;

	if (!edge)
		return IRQ_NONE;        /* переривання не від кнопок */
	iowrite32(edge, key_port + KEY_EDGE);
	WRITE_ONCE(count, (count + hweight32(edge)) % (COUNT_MAX + 1));
	show_number(count);
	return IRQ_HANDLED;
}

static int __init key_counter_init(void)
{
	int ret;

	if (count > COUNT_MAX) {
		pr_err("key_counter: count має бути від 0 до %d\n", COUNT_MAX);
		return -EINVAL;
	}
	lw_virtual = ioremap(LW_BRIDGE_BASE, LW_BRIDGE_SPAN);
	if (!lw_virtual) {
		pr_err("key_counter: не вдалося відобразити міст Lightweight HPS-to-FPGA\n");
		return -ENOMEM;
	}
	key_port = lw_virtual + KEY_BASE;
	hex3_hex0 = lw_virtual + HEX3_HEX0_BASE;
	hex5_hex4 = lw_virtual + HEX5_HEX4_BASE;

	show_number(count);
	iowrite32(KEY_ALL, key_port + KEY_EDGE);        /* старі натискання не рахуємо */
	ret = request_irq(KEYS_IRQ, key_irq_handler, IRQF_SHARED, "key_counter", &count);
	if (ret) {
		pr_err("key_counter: request_irq(%d) повернув %d\n", KEYS_IRQ, ret);
		iowrite32(0, hex3_hex0);
		iowrite32(0, hex5_hex4);
		iounmap(lw_virtual);
		return ret;
	}
	iowrite32(KEY_ALL, key_port + KEY_INTMASK);     /* дозволити переривання кнопок */
	pr_info("key_counter: завантажено, лічильник %u\n", count);
	return 0;
}

static void __exit key_counter_exit(void)
{
	iowrite32(0, key_port + KEY_INTMASK);
	free_irq(KEYS_IRQ, &count);
	iowrite32(0, hex3_hex0);
	iowrite32(0, hex5_hex4);
	iounmap(lw_virtual);
	pr_info("key_counter: вивантажено, натискань: %u\n", count);
}

module_init(key_counter_init);
module_exit(key_counter_exit);

MODULE_LICENSE("GPL");
MODULE_AUTHOR("Гандзюк Дмитро, РС-61мн");
MODULE_DESCRIPTION("DE1-SoC: лічильник натискань KEY на індикаторах HEX");
