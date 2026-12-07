// SPDX-License-Identifier: GPL-2.0
/*
 * Емулятор DE1-SoC: номери переривань Linux 72 і 73 = входи GIC ID 72 і 73
 * (SPI 40 і 41).
 *
 * У прикладах Intel для DE1-SoC (interrupt_ID.h) Interval Timer має
 * INTERVAL_TIMER_IRQ 72, а кнопки KEY — KEYS_IRQ 73, і модулі ядра
 * викликають request_irq(72, ...) чи request_irq(73, ...) з цими числами.
 * Сучасне ядро роздає номери переривань динамічно, тому без цієї вставки
 * такий номер вказував би на випадкове переривання або на жодне.
 * Тут, ще до створення пристроїв, номери закріплюються за однойменними ID GIC
 * з рівнем «високий», як у ліній переривань пристрою de1soc-fpga в QEMU.
 */
#include <linux/init.h>
#include <linux/irq.h>
#include <linux/irqdomain.h>
#include <linux/of.h>
#include <linux/printk.h>
#include <dt-bindings/interrupt-controller/arm-gic.h>

#define DE1SOC_TIMER_IRQ 72
#define DE1SOC_KEYS_IRQ  73

static void __init de1soc_pin_irq(struct irq_domain *gic, unsigned int id, const char *what)
{
	struct irq_fwspec fwspec = {
		.fwnode = gic->fwnode,
		.param_count = 3,
		.param = { GIC_SPI, id - 32, IRQ_TYPE_LEVEL_HIGH },
	};
	int virq;

	virq = __irq_domain_alloc_irqs(gic, id, 1, NUMA_NO_NODE, &fwspec, false, NULL);
	if (virq != id) {
		pr_warn("de1soc-emu: не вдалося закріпити номер %u (%d)\n", id, virq);
		return;
	}
	irq_set_irq_type(virq, IRQ_TYPE_LEVEL_HIGH);
	pr_info("de1soc-emu: переривання %u = GIC ID %u (%s за мостом LW)\n", id, id, what);
}

static int __init de1soc_irq_compat_init(void)
{
	struct device_node *np;
	struct irq_domain *gic;

	np = of_find_compatible_node(NULL, NULL, "arm,cortex-a9-gic");
	if (!np)
		return 0;
	gic = irq_find_host(np);
	of_node_put(np);
	if (!gic) {
		pr_warn("de1soc-emu: GIC не знайдено, номери 72 і 73 не закріплено\n");
		return 0;
	}
	de1soc_pin_irq(gic, DE1SOC_TIMER_IRQ, "Interval Timer");
	de1soc_pin_irq(gic, DE1SOC_KEYS_IRQ, "KEY");
	return 0;
}
arch_initcall(de1soc_irq_compat_init);
