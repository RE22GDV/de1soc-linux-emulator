// SPDX-License-Identifier: GPL-2.0
/*
 * Емулятор DE1-SoC: номер переривання Linux 73 = вхід GIC ID 73 (SPI 41).
 *
 * У прикладах Intel для DE1-SoC (interrupt_ID.h) кнопки KEY мають
 * KEYS_IRQ 73, і модуль ядра викликає request_irq(73, ...) з цим числом.
 * Сучасне ядро роздає номери переривань динамічно, тому без цієї вставки
 * номер 73 вказував би на випадкове переривання або на жодне.
 * Тут, ще до створення пристроїв, номер 73 закріплюється за ID 73 GIC
 * з рівнем «високий», як у лінії переривання пристрою de1soc-fpga в QEMU.
 */
#include <linux/init.h>
#include <linux/irq.h>
#include <linux/irqdomain.h>
#include <linux/of.h>
#include <linux/printk.h>
#include <dt-bindings/interrupt-controller/arm-gic.h>

#define DE1SOC_KEYS_IRQ 73

static int __init de1soc_irq_compat_init(void)
{
	struct irq_fwspec fwspec = {
		.param_count = 3,
		.param = { GIC_SPI, DE1SOC_KEYS_IRQ - 32, IRQ_TYPE_LEVEL_HIGH },
	};
	struct device_node *np;
	struct irq_domain *gic;
	int virq;

	np = of_find_compatible_node(NULL, NULL, "arm,cortex-a9-gic");
	if (!np)
		return 0;
	gic = irq_find_host(np);
	of_node_put(np);
	if (!gic) {
		pr_warn("de1soc-emu: GIC не знайдено, номер 73 не закріплено\n");
		return 0;
	}
	fwspec.fwnode = gic->fwnode;
	virq = __irq_domain_alloc_irqs(gic, DE1SOC_KEYS_IRQ, 1, NUMA_NO_NODE,
				       &fwspec, false, NULL);
	if (virq != DE1SOC_KEYS_IRQ) {
		pr_warn("de1soc-emu: не вдалося закріпити номер 73 (%d)\n", virq);
		return 0;
	}
	irq_set_irq_type(virq, IRQ_TYPE_LEVEL_HIGH);
	pr_info("de1soc-emu: переривання 73 = GIC ID 73 (KEY за мостом LW)\n");
	return 0;
}
arch_initcall(de1soc_irq_compat_init);
