# -*- coding: utf-8 -*-
"""Проходить сценарій відео (LR7/docs/02_video_captions.md, кроки 2.3–5.8) у тому самому
порядку й звіряє те, що має бути на екрані. Друкує OK/НІ для кожного кроку.
    python tests/verify_video_script.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import emu  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
PROGRAMS = os.path.join(os.path.dirname(HERE), 'programs', 'tutorial_files')
results = []


def res(step, ok, text):
    results.append(ok)
    print('%s  %s %s' % ('OK' if ok else 'НІ', step, text), flush=True)


def leds(fpga):
    return fpga.ledr()


def main():
    e = emu.Emulator(snapshot=True)
    e.start()
    con = emu.Console()
    fpga = emu.Fpga()
    try:
        con.wait_prompt(300)
        res('2.2', 'de1soclinux login: root (automatic login)' in con.text and '6.6.163-de1soc-emu' in con.text,
            'автоматичний вхід root, ядро 6.6.163-de1soc-emu')
        con.run('dmesg -n 1')
        _, out = con.run('ifconfig eth0')
        res('2.3', 'inet 192.168.0.123  netmask 255.255.255.0' in out, 'ifconfig eth0: 192.168.0.123/255.255.255.0')
        emu.wait_ssh(180)
        n = emu.upload(PROGRAMS, '/root/tutorial_files')
        res('2.7', n == 9, 'SFTP: передано %d файлів' % n)
        _, out = con.run('cd ~/tutorial_files && ls')
        names = set(out.split())
        res('2.8', names == {'address_map_arm.h', 'helloworld', 'increment_leds', 'interrupt_ID.h', 'key_counter',
                             'pushbutton_irq_handler', 'running_leds'}, 'ls: %s' % ' '.join(sorted(names)))

        _, out = con.run('cd helloworld && gcc helloworld.c -o helloworld && ./helloworld')
        res('3.1', out.strip() == 'Hello World!', 'helloworld -> %s' % out.strip())
        con.run('cd ../increment_leds && gcc increment_leds.c -o increment_leds')
        seq = []
        for i in range(3):
            con.run('./increment_leds')
            fpga.wait_for(lambda: leds(fpga) == i + 1, 3)
            seq.append(leds(fpga))
        res('3.3', seq == [1, 2, 3], 'LEDR після трьох запусків: %s' % seq)
        code, out = con.run('cd ../pushbutton_irq_handler && make', 600)
        res('3.4', code == 0 and 'pushbutton_irq_handler.ko' in out and out.count('warning') == 2,
            'make: .ko зібрано, попереджень %d' % out.count('warning'))
        con.run('insmod pushbutton_irq_handler.ko')
        res('3.5', fpga.wait_for(lambda: leds(fpga) == 0x200, 3), 'insmod: LEDR = 0x%03X' % leds(fpga))
        seq = []
        for mask in (0x1, 0x8, 0x2):
            before = leds(fpga)
            fpga.press(mask)
            fpga.wait_for(lambda: leds(fpga) != before, 2)
            seq.append(leds(fpga))
        res('3.6', seq == [0x201, 0x202, 0x203], 'KEY0, KEY3, KEY1 по черзі: %s' % ['0x%03X' % v for v in seq])
        _, out = con.run('cat /proc/interrupts | grep pushbutton')
        res('3.7', out.split()[:3] == ['73:', '3', '0'], '/proc/interrupts: %s' % ' '.join(out.split()))
        con.run('rmmod pushbutton_irq_handler')
        res('3.8', fpga.wait_for(lambda: leds(fpga) == 0, 2), 'rmmod: LEDR = 0x%03X' % leds(fpga))

        code, out = con.run('cd ../running_leds && gcc -Wall running_leds.c -o running_leds')
        res('4.1', code == 0 and 'warning' not in out, 'gcc -Wall без попереджень')
        for delay, secs, step in ((200, 8.0, '4.2–4.4'), (100, 4.0, '4.5')):
            mark = fpga.mark()
            con.send('./running_leds' + ('' if delay == 200 else ' %d' % delay))
            con.wait('крок %d мс' % delay, 10)
            time.sleep(secs)
            con.sock.sendall(b'\x03')
            m = con.wait(r'Зупинено після (\d+) кроків, світлодіоди вимкнено', 10)
            con.wait(emu.PROMPT, 10)
            vals = [int(l.split()[1], 16) for _, l in fpga.events_since(mark, 'LEDR')]
            pos = [v.bit_length() - 1 for v in vals[:-1]]
            res(step, vals[-1] == 0 and 9 in pos and pos[:3] == [0, 1, 2],
                'крок %d мс: %s кроків, позиції %s…, після Ctrl+C LEDR = 0' % (delay, m.group(1), pos[:12]))

        code, out = con.run('cd ../key_counter && make', 600)
        res('5.1', code == 0 and 'key_counter.ko' in out and out.count('warning') == 1,
            'make key_counter: .ko зібрано, попереджень %d (лише про інший gcc)' % out.count('warning'))
        con.run('insmod key_counter.ko')
        res('5.2', fpga.wait_for(lambda: fpga.hex_text() == '     0', 3), 'HEX «%s»' % fpga.hex_text())
        for i, mask in enumerate([1, 2, 4, 8] * 3, 1):
            fpga.press(mask)
            fpga.wait_for(lambda: fpga.hex_text().strip() == str(i), 2)
        res('5.3', fpga.hex_text().strip() == '12', '12 натискань: HEX «%s»' % fpga.hex_text().strip())
        # клавіші 0 і 1 «разом» — так їх надсилає панель: двома повідомленнями поспіль
        for msg, pause in ((b'KEY 1\n', 0.03), (b'KEY 3\n', 0.15), (b'KEY 2\n', 0.03), (b'KEY 0\n', 0.2)):
            fpga.sock.sendall(msg)
            time.sleep(pause)
        fpga.wait_for(lambda: fpga.hex_text().strip() == '14', 2)
        res('5.4', fpga.hex_text().strip() == '14', 'KEY0 і KEY1 разом: HEX «%s»' % fpga.hex_text().strip())
        _, out = con.run('cat /sys/module/key_counter/parameters/count')
        res('5.5', out.strip() == '14', 'sysfs count = %s' % out.strip())
        con.run('rmmod key_counter')
        res('5.6', fpga.wait_for(lambda: fpga.hex_text() == '      ', 2), 'rmmod: HEX погашено')
        con.run('insmod key_counter.ko count=999998')
        fpga.wait_for(lambda: fpga.hex_text() == '999998', 2)
        seq = [fpga.hex_text().strip()]
        for want in ('999999', '0'):
            fpga.press(1)
            fpga.wait_for(lambda: fpga.hex_text().strip() == want, 2)
            seq.append(fpga.hex_text().strip())
        res('5.7', seq == ['999998', '999999', '0'], 'count=999998: %s' % ' -> '.join(seq))
        con.run('rmmod key_counter')
        _, out = con.run('dmesg | grep key_counter | tail -2')
        lines = [l.split('] ', 1)[-1] for l in out.strip().split('\n')]
        res('5.8', lines == ['key_counter: завантажено, лічильник 999998', 'key_counter: вивантажено, натискань: 0'],
            'dmesg: %s' % lines)
    finally:
        con.close()
        fpga.close()
        e.stop()
    print('\nПідсумок: %d з %d кроків сценарію збігаються' % (sum(results), len(results)))
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main())
