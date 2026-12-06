# -*- coding: utf-8 -*-
"""Сеанс на емуляторі для рисунків звіту й відео.

Проходить кроки методички так, як їх виконує людина в PuTTY, і зберігає:
  console_<крок>.txt  — запрошення, команди й вивід (без службових міток тесту);
  panel_<крок>.txt    — стан панелі (LEDR, HEX, KEY) у потрібний момент;
  running_events.json — часові мітки кожної зміни LEDR «біжучого вогника»;
  vnc_desktop.png     — робочий стіл, отриманий через VNC.

    python tests/capture_session.py <тека для результатів>
"""
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import emu  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
PROGRAMS = os.path.join(os.path.dirname(HERE), 'programs', 'tutorial_files')
OUT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, 'output', 'capture'))
# python tests/capture_session.py <тека> vnc  — лише завантаження і знімок робочого столу
RUN_DELAY_MS = 200
RUN_SECONDS = 8.0


class Shot:
    """Набирає «екран» консолі: справжнє запрошення + команда + вивід."""

    def __init__(self, con):
        self.con = con
        self.lines = []

    def cmd(self, command, timeout=600, keep=None):
        start = len(self.con.text)
        code, out = self.con.run(command, timeout)
        # запрошення, після якого набрано команду, уже є в тексті до її відправлення
        prompts = list(re.finditer(r'root@de1soclinux:[^\n#]*# ', self.con.text[:start]))
        prompt = prompts[-1].group(0) if prompts else 'root@de1soclinux:~# '
        out_lines = out.split('\n') if out else []
        if keep and len(out_lines) > keep:
            out_lines = out_lines[:keep // 2] + ['…'] + out_lines[-(keep - keep // 2):]
        self.lines.append(prompt + command)
        self.lines.extend(out_lines)
        return code, out

    def save(self, name):
        prompts = re.findall(r'root@de1soclinux:[^\n#]*# $', self.con.text)
        tail = prompts[-1] if prompts else 'root@de1soclinux:~# '
        with open(os.path.join(OUT, 'console_%s.txt' % name), 'w', encoding='utf-8') as f:
            f.write('\n'.join(self.lines + [tail]) + '\n')
        self.lines = []


def save_panel(fpga, name):
    with fpga.lock:
        st = dict(fpga.state)
    lo, hi = st['HEX']
    text = 'LEDR %03x|HEX %08x %04x|SW 000|KEYS 0 EDGE %x MASK %x|IRQ %d' % (
        st['LEDR'], lo, hi, st['EDGE'], st['MASK'], st['IRQ'])
    with open(os.path.join(OUT, 'panel_%s.txt' % name), 'w', encoding='ascii') as f:
        f.write(text + '\n')


def capture_vnc(path, min_lit=0.05, timeout=300):
    """Знімає екран VNC, коли засвічено хоча б min_lit пікселів (робочий стіл уже намальовано).

    Під програмною емуляцією LXDE стартує близько хвилини, тож знімок повторюється."""
    from PIL import Image
    from vncdotool import api
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            client = api.connect('%s::%d' % (emu.HOST, emu.VNC_PORT), password='password', timeout=20)
            client.captureScreen(path)
            client.disconnect()
            img = Image.open(path).convert('L')
            lit = sum(1 for p in img.getdata() if p > 30) / (img.width * img.height)
            if lit >= min_lit:
                return lit
        except Exception:
            pass
        time.sleep(8)
    return 0.0


def vnc_only(con):
    """Знімок робочого столу: дочекатися LXDE, відкрити в ньому термінал і зняти екран."""
    path = os.path.join(OUT, 'vnc_desktop.png')
    lit = capture_vnc(path)
    print('VNC: робочий стіл %s (світлих пікселів %.0f %%)' % ('є' if lit else 'не з’явився', 100 * lit))
    con.run("(DISPLAY=:1 lxterminal --geometry=80x16 -e \"bash -c 'uname -a; echo; ifconfig eth0 | head -2; "
            "exec bash'\" >/dev/null 2>&1 &)")
    time.sleep(25)
    lit = capture_vnc(path)
    print('VNC: знімок із терміналом, світлих пікселів %.0f %%' % (100 * lit))


def main():
    os.makedirs(OUT, exist_ok=True)
    e = emu.Emulator(snapshot=True)
    e.start()
    con = emu.Console(os.path.join(OUT, 'console_vnc.txt' if 'vnc' in sys.argv else 'console_full.txt'))
    fpga = emu.Fpga()
    try:
        con.wait_prompt(timeout=300)
        if 'vnc' in sys.argv:
            con.run('dmesg -n 1')
            vnc_only(con)
            return
        boot = con.text[:con.pos]
        with open(os.path.join(OUT, 'console_boot.txt'), 'w', encoding='utf-8') as f:
            f.write(boot)
        con.run('dmesg -n 1')
        s = Shot(con)

        s.cmd('ifconfig eth0')
        s.save('ifconfig')

        emu.wait_ssh(180)
        n = emu.upload(PROGRAMS, '/root/tutorial_files')
        print('SFTP: %d файлів' % n)
        s.cmd('cd ~/tutorial_files')
        s.cmd('ls')
        s.save('ls')

        s.cmd('cd helloworld')
        s.cmd('gcc helloworld.c -o helloworld')
        s.cmd('ls')
        s.cmd('./helloworld')
        s.save('helloworld')

        s.cmd('cd ../increment_leds')
        s.cmd('gcc increment_leds.c -o increment_leds')
        for i in range(3):
            s.cmd('./increment_leds')
            fpga.wait_for(lambda: fpga.ledr() == i + 1, 3)
        save_panel(fpga, 'increment')
        s.save('increment')

        s.cmd('cd ../pushbutton_irq_handler')
        s.cmd('make', keep=8)
        s.cmd('insmod pushbutton_irq_handler.ko')
        fpga.wait_for(lambda: fpga.ledr() == 0x200, 3)
        save_panel(fpga, 'pushbutton_insmod')
        for mask in (1, 2, 4):
            fpga.press(mask)
        fpga.wait_for(lambda: fpga.ledr() == 0x203, 3)
        save_panel(fpga, 'pushbutton_keys')
        s.cmd('cat /proc/interrupts | grep pushbutton')
        s.cmd('rmmod pushbutton_irq_handler')
        s.save('pushbutton')

        s.cmd('cd ../running_leds')
        s.cmd('gcc -Wall running_leds.c -o running_leds')
        mark = fpga.mark()
        con.send('./running_leds %d' % RUN_DELAY_MS)
        con.wait('крок %d мс' % RUN_DELAY_MS, 10)
        t0 = time.time()
        frames = []
        while time.time() - t0 < RUN_SECONDS:
            frames.append(fpga.ledr())
            time.sleep(RUN_DELAY_MS / 1000 / 2)
        con.sock.sendall(b'\x03')
        m = con.wait(r'Зупинено після (\d+) кроків[^\n]*', 10)
        con.wait(emu.PROMPT, 10)
        ev = fpga.events_since(mark, 'LEDR')
        with open(os.path.join(OUT, 'running_events.json'), 'w', encoding='utf-8') as f:
            json.dump({'delay_ms': RUN_DELAY_MS, 'steps_reported': int(m.group(1)),
                       'events': [[t, int(l.split()[1], 16)] for t, l in ev]}, f, indent=0)
        s.lines += ['root@de1soclinux:~/tutorial_files/running_leds# ./running_leds %d' % RUN_DELAY_MS,
                    'Біжучий вогник LEDR0 -> LEDR9 -> LEDR0, крок %d мс. Ctrl+C — зупинка' % RUN_DELAY_MS,
                    '^C', m.group(0)]
        s.save('running')

        s.cmd('cd ../key_counter')
        s.cmd('make', keep=8)
        s.cmd('insmod key_counter.ko')
        fpga.wait_for(lambda: fpga.hex_text() == '     0', 3)
        save_panel(fpga, 'counter_zero')
        for i, mask in enumerate([1, 2, 4, 8, 1, 1, 2, 2, 4, 8, 1, 2], 1):
            fpga.press(mask)
            fpga.wait_for(lambda: fpga.hex_text().strip() == str(i), 2)
        save_panel(fpga, 'counter_12')
        s.cmd('cat /sys/module/key_counter/parameters/count')
        s.cmd('cat /proc/interrupts | grep key_counter')
        s.cmd('rmmod key_counter')
        s.cmd('dmesg | grep key_counter')
        s.save('counter')

        if 'novnc' not in sys.argv:
            vnc_only(con)
    finally:
        con.close()
        fpga.close()
        e.stop()
    print('готово:', OUT)


if __name__ == '__main__':
    main()
