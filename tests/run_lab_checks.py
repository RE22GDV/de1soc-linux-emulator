# -*- coding: utf-8 -*-
"""Прогін лабораторної роботи на емуляторі DE1-SoC у тому порядку, що й у методичці.

Запускає емулятор (з -snapshot), чекає на Linux, передає tutorial_files через
SFTP, збирає й запускає програми просто на «платі», натискає кнопки через порт
панелі й звіряє, що з'являється на LEDR і HEX. Наприкінці — підсумок OK/НІ.
Вивід консолі, журнал QEMU й числа (results.json) — у tests/output.

    python tests/run_lab_checks.py
"""
import json
import os
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import emu  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
PROGRAMS = os.path.join(os.path.dirname(HERE), 'programs', 'tutorial_files')
OUT = os.path.join(HERE, 'output')
STEP_MS = 50                 # затримка «біжучого вогника» в перевірці
RUN_S = 3.2                  # скільки секунд дивимося на вогник

results, numbers = [], {}


def res(ok, text):
    results.append((bool(ok), text))
    print(('OK  ' if ok else 'НІ  ') + text, flush=True)
    return ok


def check_boot(con, fpga):
    t0 = time.time()
    con.wait_prompt(timeout=300)
    numbers['boot_s'] = round(time.time() - t0, 1)
    res(True, 'Linux завантажився: запрошення root@de1soclinux за %.0f с' % numbers['boot_s'])
    con.run('dmesg -n 1')
    _, out = con.run('uname -srm')
    numbers['uname'] = out.strip()
    res('armv7l' in out, 'uname: %s' % out.strip())
    _, out = con.run('dmesg | grep -m1 "de1soc-emu: переривання 73"')
    res('73' in out, 'ядро закріпило переривання 73 за кнопками KEY')
    _, out = con.run('ifconfig eth0 | grep "inet "')
    res('192.168.0.123' in out, 'ifconfig eth0: %s' % ' '.join(out.split()[:4]))


def check_panel_link(fpga):
    """Задовгий рядок до порту панелі не має зупиняти приймання команд."""
    mark = fpga.mark()
    fpga.sock.sendall(b'X' * 300)                 # без '\n', довше за буфер у 64 байти
    fpga.sock.sendall(b'\nSTATE\n')
    ok = fpga.wait_for(lambda: any(l.startswith('ERR') for _, l in fpga.events_since(mark)) and
                       any(l.startswith('LEDR') for _, l in fpga.events_since(mark)), 3)
    res(ok, 'порт панелі: рядок на 300 символів відкинуто з ERR, наступна команда STATE виконалась')


def check_transfer():
    t = emu.wait_ssh(timeout=180)
    n = emu.upload(PROGRAMS, '/root/tutorial_files')
    numbers['sftp_files'] = n
    res(n >= 9, 'SFTP (як FileZilla): передано %d файлів у /root/tutorial_files, SSH відповів за %.0f с' % (n, t))


def check_helloworld(con):
    code, out = con.run('cd ~/tutorial_files/helloworld && gcc helloworld.c -o helloworld && ./helloworld')
    res(code == 0 and 'Hello World!' in out, 'helloworld: gcc на «платі» і запуск -> «%s»' % out.strip())


def check_increment(con, fpga):
    code, _ = con.run('cd ~/tutorial_files/increment_leds && gcc increment_leds.c -o increment_leds')
    start = fpga.ledr()
    seen = []
    for _ in range(3):
        con.run('./increment_leds')
        fpga.wait_for(lambda: fpga.ledr() == (start + len(seen) + 1) & 0x3FF, 3)
        seen.append(fpga.ledr())
    expect = [(start + i) & 0x3FF for i in (1, 2, 3)]
    res(code == 0 and seen == expect,
        'increment_leds: три запуски, LEDR %s (очікувано %s)' % (
            ' -> '.join('0x%03X' % v for v in [start] + seen), ', '.join('0x%03X' % v for v in expect)))


def check_pushbutton(con, fpga):
    code, out = con.run('cd ~/tutorial_files/pushbutton_irq_handler && make', timeout=600)
    res(code == 0, 'pushbutton_irq_handler: make на «платі» -> pushbutton_irq_handler.ko')
    code, _ = con.run('insmod pushbutton_irq_handler.ko')
    ok = fpga.wait_for(lambda: fpga.ledr() == 0x200, 3)
    res(code == 0 and ok, 'insmod: LEDR = 0x%03X (засвічено LEDR9)' % fpga.ledr())
    _, out = con.run('grep pushbutton /proc/interrupts')
    res(out.strip().startswith('73:'), '/proc/interrupts: %s' % ' '.join(out.split()))
    values = []
    for mask in (0x1, 0x8, 0x3):
        before = fpga.ledr()
        fpga.press(mask)
        fpga.wait_for(lambda: fpga.ledr() != before, 2)
        values.append(fpga.ledr())
    res(values == [0x201, 0x202, 0x203],
        'KEY0, KEY3, KEY0+KEY1 разом: LEDR %s — одне переривання = +1' % ', '.join('0x%03X' % v for v in values))
    code, _ = con.run('rmmod pushbutton_irq_handler')
    res(code == 0 and fpga.wait_for(lambda: fpga.ledr() == 0, 2), 'rmmod: світлодіоди погасли')


def check_running(con, fpga):
    code, _ = con.run('cd ~/tutorial_files/running_leds && gcc -Wall running_leds.c -o running_leds')
    res(code == 0, 'running_leds: gcc без попереджень')
    mark = fpga.mark()
    con.send('./running_leds %d' % STEP_MS)
    con.wait('крок %d мс' % STEP_MS, 10)
    time.sleep(RUN_S)
    con.sock.sendall(b'\x03')                     # Ctrl+C
    m = con.wait(r'Зупинено після (\d+) кроків', 10)
    con.wait(emu.PROMPT, 10)
    ev = fpga.events_since(mark, 'LEDR')
    vals = [int(l.split()[1], 16) for _, l in ev]
    times = [t for t, _ in ev]
    run = vals[:-1]                               # останній — 0 після Ctrl+C
    one_hot = all(v and v & (v - 1) == 0 for v in run)
    pos = [v.bit_length() - 1 for v in run]
    expect, p, d = [], 0, 1
    for _ in pos:
        expect.append(p)
        d = -1 if p == 9 else (1 if p == 0 else d)
        p += d
    steps = [1000 * (b - a) for a, b in zip(times[:len(run) - 1], times[1:len(run)])]
    numbers['running'] = {
        'delay_ms': STEP_MS, 'steps_seen': len(run), 'steps_reported': int(m.group(1)),
        'sequence': pos[:24], 'step_ms_median': round(statistics.median(steps), 1),
        'step_ms_min': round(min(steps), 1), 'step_ms_max': round(max(steps), 1),
    }
    res(one_hot, 'вогник: завжди світиться рівно один світлодіод, кроків: %d' % len(run))
    res(pos == expect and max(pos) == 9 and pos.count(9) >= 1,
        'порядок LEDR: %s …' % ' '.join(map(str, pos[:22])))
    res(abs(statistics.median(steps) - STEP_MS) < 0.3 * STEP_MS,
        'крок %d мс: медіана %.1f мс, від %.1f до %.1f мс (за часом приходу на панель)' % (
            STEP_MS, statistics.median(steps), min(steps), max(steps)))
    res(vals[-1] == 0, 'Ctrl+C: програма вимкнула світлодіоди й звільнила /dev/mem')


def press_and_wait(fpga, mask, text):
    fpga.press(mask)
    fpga.wait_for(lambda: fpga.hex_text().strip() == text, 2)


def check_counter(con, fpga):
    code, _ = con.run('cd ~/tutorial_files/key_counter && make', timeout=600)
    res(code == 0, 'key_counter: make на «платі» -> key_counter.ko')
    code, _ = con.run('insmod key_counter.ko')
    res(code == 0 and fpga.wait_for(lambda: fpga.hex_text() == '     0', 2),
        'insmod key_counter.ko: HEX «%s»' % fpga.hex_text())
    for i, mask in enumerate((1, 1, 1, 8, 8), 1):
        press_and_wait(fpga, mask, str(i))
    _, out = con.run('cat /sys/module/key_counter/parameters/count')
    res(fpga.hex_text() == '     5' and out.strip() == '5',
        'KEY0 ×3, KEY3 ×2: HEX «%s», sysfs count = %s' % (fpga.hex_text().strip(), out.strip()))
    press_and_wait(fpga, 0x3, '7')
    res(fpga.hex_text() == '     7', 'KEY0 і KEY1 разом — два натискання: HEX «%s»' % fpga.hex_text().strip())
    for _ in range(5):
        fpga.press(0x2, hold=0.08, gap=0.08)
    fpga.wait_for(lambda: fpga.hex_text().strip() == '12', 2)
    res(fpga.hex_text() == '    12', 'ще 5 швидких натискань KEY1: HEX «%s»' % fpga.hex_text().strip())
    _, out = con.run('grep key_counter /proc/interrupts')
    res(out.strip().startswith('73:'), '/proc/interrupts: %s' % ' '.join(out.split()))
    code, _ = con.run('rmmod key_counter')
    res(code == 0 and fpga.wait_for(lambda: fpga.hex_text() == '      ', 2), 'rmmod: індикатори погасли')
    code, _ = con.run('insmod key_counter.ko count=999998')
    fpga.wait_for(lambda: fpga.hex_text() == '999998', 2)
    first = fpga.hex_text()
    press_and_wait(fpga, 1, '999999')
    press_and_wait(fpga, 1, '0')
    res(first == '999998' and fpga.hex_text() == '     0',
        'count=999998: «%s» -> 999999 -> «%s» (після 999999 — нуль)' % (first, fpga.hex_text().strip()))
    con.run('rmmod key_counter')
    code, out = con.run('insmod key_counter.ko count=1000000')
    _, msg = con.run('dmesg | grep key_counter | tail -1')
    res(code != 0 and 'від 0 до 999999' in msg, 'count=1000000 відхилено: %s' % msg.split('] ', 1)[-1])


def main():
    os.makedirs(OUT, exist_ok=True)
    e = emu.Emulator(snapshot=True, log_path=os.path.join(OUT, 'qemu.log'))
    t = e.start()
    print('емулятор запущено, порти відкрилися за %.1f с' % t, flush=True)
    con = fpga = None
    try:
        con = emu.Console(os.path.join(OUT, 'console.txt'))
        fpga = emu.Fpga()
        check_boot(con, fpga)
        check_panel_link(fpga)
        check_transfer()
        check_helloworld(con)
        check_increment(con, fpga)
        check_pushbutton(con, fpga)
        check_running(con, fpga)
        check_counter(con, fpga)
    except Exception as ex:                       # підсумок має бути навіть після збою
        res(False, 'перевірка зупинилася: %s' % ex)
    finally:
        if con:
            con.close()
        if fpga:
            fpga.close()
        e.stop()
    ok = sum(1 for g, _ in results if g)
    print('\nПідсумок: %d з %d перевірок пройдено' % (ok, len(results)))
    with open(os.path.join(OUT, 'results.json'), 'w', encoding='utf-8') as f:
        json.dump({'passed': ok, 'total': len(results), 'checks': results, 'numbers': numbers},
                  f, ensure_ascii=False, indent=1)
    return 0 if ok == len(results) else 1


if __name__ == '__main__':
    sys.exit(main())
