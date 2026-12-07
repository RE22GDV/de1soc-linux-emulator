// SPDX-License-Identifier: GPL-2.0
/*
 * Самостійна робота ЛР8, завдання 3: драйвер символьного пристрою /dev/hex —
 * цифри, записані в нього, з'являються на семисегментних індикаторах HEX5..HEX0.
 *
 *   echo 2026 > /dev/hex       на індикаторах «  2026» (вирівнювання праворуч)
 *   echo -n 123456 > /dev/hex  усі шість індикаторів
 *   echo "1 2" > /dev/hex      пробіл — погашений індикатор
 *   echo > /dev/hex            індикатори гаснуть
 *   cat /dev/hex               те, що зараз показано, рядком
 *
 * Допускаються цифри 0-9 і пробіл, не більше шести символів; один кінцевий
 * '\n' (його додає echo) відкидається. Інший запис повертає EINVAL
 * («Invalid argument») і не змінює індикаторів.
 *
 *   make;  insmod hex_digits.ko;  rmmod hex_digits
 */
#include <linux/cdev.h>
#include <linux/device.h>
#include <linux/fs.h>
#include <linux/init.h>
#include <linux/io.h>
#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/uaccess.h>
#include "../address_map_arm.h"

#define DEVICE_NAME     "hex"
#define HEX_DIGITS      6

static const u8 seg7[10] = { 0x3F, 0x06, 0x5B, 0x4F, 0x66, 0x6D, 0x7D, 0x07, 0x7F, 0x6F };

static void __iomem *lw_virtual;
static void __iomem *hex3_hex0;
static void __iomem *hex5_hex4;

static DEFINE_MUTEX(hex_lock);
static char shown[HEX_DIGITS + 1];      /* показаний рядок, як його записали */

static dev_t dev_no;
static struct cdev hex_cdev;
static struct class *hex_class;

/* Рядок із цифр і пробілів -> індикатори; останній символ — на HEX0 */
static void show_text(const char *text, size_t n)
{
	u32 low = 0, high = 0;
	size_t i;

	for (i = 0; i < n; i++) {
		char c = text[n - 1 - i];               /* i — номер індикатора справа */
		u32 seg = (c == ' ') ? 0 : seg7[c - '0'];

		if (i < 4)
			low |= seg << (8 * i);
		else
			high |= seg << (8 * (i - 4));
	}
	iowrite32(low, hex3_hex0);
	iowrite32(high, hex5_hex4);
}

static ssize_t hex_read(struct file *filp, char __user *buf, size_t len, loff_t *ppos)
{
	char text[HEX_DIGITS + 2];
	int n;

	mutex_lock(&hex_lock);
	n = scnprintf(text, sizeof(text), "%s\n", shown);
	mutex_unlock(&hex_lock);
	return simple_read_from_buffer(buf, len, ppos, text, n);
}

static ssize_t hex_write(struct file *filp, const char __user *buf, size_t len, loff_t *ppos)
{
	char text[HEX_DIGITS + 2];
	size_t n = len, i;

	if (len > HEX_DIGITS + 1)
		return -EINVAL;
	if (copy_from_user(text, buf, len))
		return -EFAULT;
	if (n > 0 && text[n - 1] == '\n')
		n--;                                    /* кінцевий '\n' від echo */
	if (n > HEX_DIGITS)
		return -EINVAL;
	for (i = 0; i < n; i++)
		if (text[i] != ' ' && (text[i] < '0' || text[i] > '9'))
			return -EINVAL;

	mutex_lock(&hex_lock);
	memcpy(shown, text, n);
	shown[n] = '\0';
	show_text(shown, n);
	mutex_unlock(&hex_lock);
	return len;
}

static const struct file_operations hex_fops = {
	.owner = THIS_MODULE,
	.read = hex_read,
	.write = hex_write,
};

static int __init hex_digits_init(void)
{
	struct device *dev;
	int err;

	lw_virtual = ioremap(LW_BRIDGE_BASE, LW_BRIDGE_SPAN);
	if (!lw_virtual)
		return -ENOMEM;
	hex3_hex0 = lw_virtual + HEX3_HEX0_BASE;
	hex5_hex4 = lw_virtual + HEX5_HEX4_BASE;
	show_text("", 0);

	err = alloc_chrdev_region(&dev_no, 0, 1, DEVICE_NAME);
	if (err)
		goto err_unmap;
	cdev_init(&hex_cdev, &hex_fops);
	hex_cdev.owner = THIS_MODULE;
	err = cdev_add(&hex_cdev, dev_no, 1);
	if (err)
		goto err_region;
	hex_class = class_create(THIS_MODULE, DEVICE_NAME);
	if (IS_ERR(hex_class)) {
		err = PTR_ERR(hex_class);
		goto err_cdev;
	}
	dev = device_create(hex_class, NULL, dev_no, NULL, DEVICE_NAME);
	if (IS_ERR(dev)) {
		err = PTR_ERR(dev);
		goto err_class;
	}
	pr_info("hex_digits: /dev/%s готовий\n", DEVICE_NAME);
	return 0;

err_class:
	class_destroy(hex_class);
err_cdev:
	cdev_del(&hex_cdev);
err_region:
	unregister_chrdev_region(dev_no, 1);
err_unmap:
	iounmap(lw_virtual);
	return err;
}

static void __exit hex_digits_exit(void)
{
	device_destroy(hex_class, dev_no);
	class_destroy(hex_class);
	cdev_del(&hex_cdev);
	unregister_chrdev_region(dev_no, 1);
	show_text("", 0);
	iounmap(lw_virtual);
	pr_info("hex_digits: вивантажено\n");
}

module_init(hex_digits_init);
module_exit(hex_digits_exit);

MODULE_LICENSE("GPL");
MODULE_AUTHOR("Гандзюк Дмитро, РС-61мн");
MODULE_DESCRIPTION("DE1-SoC: символьний пристрій /dev/hex — записані цифри на HEX5..HEX0");
