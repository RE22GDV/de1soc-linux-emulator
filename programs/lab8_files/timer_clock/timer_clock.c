// SPDX-License-Identifier: GPL-2.0
/*
 * Самостійна робота ЛР8, завдання 2: драйвер ядра Linux — годинник реального
 * часу на апаратному таймері FPGA Timer0 (Interval Timer, 0xFF202000, 100 МГц).
 *
 * Таймер працює безперервно (CONT) з періодом 10 мс і дає переривання (ITO).
 * Період — 1 000 000 тактів, тому в регістри початкового значення записано
 * 999 999: лічба від N до 0 займає N + 1 тактів. Обробник переривання
 * INTERVAL_TIMER_IRQ (72) спершу скидає TO, як вимагає методичка, далі додає
 * одну соту секунди й показує час MM:SS:DD на HEX5..HEX0: HEX5-4 — хвилини,
 * HEX3-2 — секунди, HEX1-0 — соті частки. Після 59:59:99 іде 00:00:00.
 *
 * Символьний пристрій /dev/clock:
 *   cat /dev/clock               час рядком «MM:SS:DD»
 *   echo 12:34:56 > /dev/clock   встановити час (MM:SS:DD або MM:SS)
 * Кількість оброблених переривань від завантаження:
 *   cat /sys/module/timer_clock/parameters/ticks
 *
 *   make;  insmod timer_clock.ko;  grep timer /proc/interrupts;  rmmod timer_clock
 * Під час rmmod таймер зупиняється, індикатори гаснуть.
 */
#include <linux/cdev.h>
#include <linux/device.h>
#include <linux/fs.h>
#include <linux/init.h>
#include <linux/interrupt.h>
#include <linux/io.h>
#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/moduleparam.h>
#include <linux/spinlock.h>
#include <linux/uaccess.h>
#include "../address_map_arm.h"
#include "../interrupt_ID.h"

#define DEVICE_NAME     "clock"

#define TMR_STATUS      0x0     /* регістри Interval Timer (зміщення від TIMER_BASE) */
#define TMR_CONTROL     0x4
#define TMR_PERIODL     0x8
#define TMR_PERIODH     0xC
#define TMR_TO          0x1     /* Status: кінець лічби */
#define TMR_ITO         0x1     /* Control */
#define TMR_CONT        0x2
#define TMR_START       0x4
#define TMR_STOP        0x8

#define TIMER_HZ        100000000u              /* 100 МГц */
#define TICK_HZ         100u                    /* соті частки секунди */
#define TIMER_LOAD      (TIMER_HZ / TICK_HZ - 1) /* 999 999 */
#define CENTIS_WRAP     (60u * 60u * 100u)       /* 60 хв */

static const u8 seg7[10] = { 0x3F, 0x06, 0x5B, 0x4F, 0x66, 0x6D, 0x7D, 0x07, 0x7F, 0x6F };

static void __iomem *lw_virtual;
static void __iomem *timer;
static void __iomem *hex3_hex0;
static void __iomem *hex5_hex4;

static DEFINE_SPINLOCK(clock_lock);
static unsigned int centis;             /* час у сотих частках секунди */

static unsigned long ticks;
module_param(ticks, ulong, 0444);
MODULE_PARM_DESC(ticks, "кількість переривань таймера від завантаження модуля");

static dev_t dev_no;
static struct cdev clock_cdev;
static struct class *clock_class;

/* MM:SS:DD -> шість індикаторів, по дві цифри на поле */
static void show_time(unsigned int t)
{
	unsigned int mm = t / 6000, ss = t / 100 % 60, dd = t % 100;

	iowrite32(seg7[ss / 10] << 24 | seg7[ss % 10] << 16 | seg7[dd / 10] << 8 | seg7[dd % 10],
		  hex3_hex0);
	iowrite32(seg7[mm / 10] << 8 | seg7[mm % 10], hex5_hex4);
}

static irqreturn_t timer_irq_handler(int irq, void *dev_id)
{
	if (!(ioread32(timer + TMR_STATUS) & TMR_TO))
		return IRQ_NONE;                /* лінія спільна: переривання не від таймера */
	iowrite32(0, timer + TMR_STATUS);       /* спершу скинути TO */

	spin_lock(&clock_lock);
	centis = (centis + 1) % CENTIS_WRAP;
	ticks++;
	show_time(centis);
	spin_unlock(&clock_lock);
	return IRQ_HANDLED;
}

static ssize_t clock_read(struct file *filp, char __user *buf, size_t len, loff_t *ppos)
{
	char text[16];
	unsigned int t = READ_ONCE(centis);
	int n = scnprintf(text, sizeof(text), "%02u:%02u:%02u\n", t / 6000, t / 100 % 60, t % 100);

	/* на відміну від прикладу chardev, зміщення росте: cat отримує рядок, потім кінець файлу */
	return simple_read_from_buffer(buf, len, ppos, text, n);
}

static ssize_t clock_write(struct file *filp, const char __user *buf, size_t len, loff_t *ppos)
{
	char text[16];
	unsigned int mm, ss, dd = 0;
	unsigned long flags;
	int fields;

	if (len == 0 || len >= sizeof(text))
		return -EINVAL;
	if (copy_from_user(text, buf, len))
		return -EFAULT;
	text[len] = '\0';
	fields = sscanf(text, "%u:%u:%u", &mm, &ss, &dd);
	if (fields < 2 || mm > 59 || ss > 59 || dd > 99)
		return -EINVAL;

	spin_lock_irqsave(&clock_lock, flags);
	centis = mm * 6000 + ss * 100 + dd;
	show_time(centis);
	spin_unlock_irqrestore(&clock_lock, flags);
	return len;
}

static const struct file_operations clock_fops = {
	.owner = THIS_MODULE,
	.read = clock_read,
	.write = clock_write,
};

static int __init timer_clock_init(void)
{
	struct device *dev;
	int err;

	lw_virtual = ioremap(LW_BRIDGE_BASE, LW_BRIDGE_SPAN);
	if (!lw_virtual)
		return -ENOMEM;
	timer = lw_virtual + TIMER_BASE;
	hex3_hex0 = lw_virtual + HEX3_HEX0_BASE;
	hex5_hex4 = lw_virtual + HEX5_HEX4_BASE;

	/* таймер зупинено, TO скинуто, період 10 мс; лічба почнеться після request_irq */
	iowrite32(TMR_STOP, timer + TMR_CONTROL);
	iowrite32(0, timer + TMR_STATUS);
	iowrite32(TIMER_LOAD & 0xFFFF, timer + TMR_PERIODL);
	iowrite32(TIMER_LOAD >> 16, timer + TMR_PERIODH);
	show_time(0);

	err = alloc_chrdev_region(&dev_no, 0, 1, DEVICE_NAME);
	if (err)
		goto err_unmap;
	cdev_init(&clock_cdev, &clock_fops);
	clock_cdev.owner = THIS_MODULE;
	err = cdev_add(&clock_cdev, dev_no, 1);
	if (err)
		goto err_region;
	clock_class = class_create(THIS_MODULE, DEVICE_NAME);
	if (IS_ERR(clock_class)) {
		err = PTR_ERR(clock_class);
		goto err_cdev;
	}
	dev = device_create(clock_class, NULL, dev_no, NULL, DEVICE_NAME);
	if (IS_ERR(dev)) {
		err = PTR_ERR(dev);
		goto err_class;
	}

	err = request_irq(INTERVAL_TIMER_IRQ, timer_irq_handler, IRQF_SHARED,
			  "timer irq handler", &centis);
	if (err) {
		pr_err("timer_clock: request_irq(%d) повернув %d\n", INTERVAL_TIMER_IRQ, err);
		goto err_device;
	}
	iowrite32(TMR_ITO | TMR_CONT | TMR_START, timer + TMR_CONTROL);
	pr_info("timer_clock: таймер запущено, період %u тактів, /dev/%s\n",
		TIMER_LOAD + 1, DEVICE_NAME);
	return 0;

err_device:
	device_destroy(clock_class, dev_no);
err_class:
	class_destroy(clock_class);
err_cdev:
	cdev_del(&clock_cdev);
err_region:
	unregister_chrdev_region(dev_no, 1);
err_unmap:
	iowrite32(0, hex3_hex0);
	iowrite32(0, hex5_hex4);
	iounmap(lw_virtual);
	return err;
}

static void __exit timer_clock_exit(void)
{
	iowrite32(TMR_STOP, timer + TMR_CONTROL);       /* ITO = 0, лічба зупинена */
	iowrite32(0, timer + TMR_STATUS);
	free_irq(INTERVAL_TIMER_IRQ, &centis);
	device_destroy(clock_class, dev_no);
	class_destroy(clock_class);
	cdev_del(&clock_cdev);
	unregister_chrdev_region(dev_no, 1);
	iowrite32(0, hex3_hex0);
	iowrite32(0, hex5_hex4);
	iounmap(lw_virtual);
	pr_info("timer_clock: вивантажено, переривань: %lu\n", ticks);
}

module_init(timer_clock_init);
module_exit(timer_clock_exit);

MODULE_LICENSE("GPL");
MODULE_AUTHOR("Гандзюк Дмитро, РС-61мн");
MODULE_DESCRIPTION("DE1-SoC: годинник MM:SS:DD на апаратному таймері FPGA Timer0 і HEX");
