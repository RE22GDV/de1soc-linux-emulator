# -*- coding: utf-8 -*-
"""Годинник «плати», годинник WSL і годинник Windows в одному сеансі разом із кроком вогника.

На початку й наприкінці інтервалу (WAIT_S) читаються: date +%s.%N у «платі»,
date +%s.%N у WSL і time.time() у Windows (середина інтервалу «запит — відповідь»).
Між ними у фоні працює running_leds з кроком 200 мс, а зміни LEDR збираються з
порту панелі. Так видно, чий годинник з чиїм розходиться.
    python tests/measure_clock.py
"""
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import emu  # noqa: E402

WAIT_S = 150
DELAY_MS = 200
HERE = os.path.dirname(os.path.abspath(__file__))
PROGRAMS = os.path.join(os.path.dirname(HERE), 'programs', 'tutorial_files')
OUT = os.path.join(HERE, 'output', 'clock.json')


def wsl_now():
    t0 = time.time()
    out = subprocess.run(['wsl', '-d', emu.WSL_DISTRO, '--', 'date', '+%s.%N'],
                         capture_output=True, text=True).stdout
    t1 = time.time()
    return (t0 + t1) / 2, float(out.strip()), t1 - t0


def guest_now(con):
    """Годинник «плати» (date +%s.%N, наносекунди) і момент Windows посередині обміну з консоллю."""
    t0 = time.time()
    _, out = con.run('date +%s.%N')
    t1 = time.time()
    m = re.search(r'(\d{9,}\.\d+)', out)
    if not m:
        raise RuntimeError('не розібрано date: %r' % out)
    return (t0 + t1) / 2, float(m.group(1)), t1 - t0


def slope(ts):
    n = len(ts)
    mx, my = (n - 1) / 2, sum(ts) / n
    return sum((i - mx) * (t - my) for i, t in enumerate(ts)) / sum((i - mx) ** 2 for i in range(n))


def put_file(local, remote):
    import paramiko
    t = paramiko.Transport((emu.HOST, emu.SSH_PORT))
    t.connect(username='root', password='password')
    sftp = paramiko.SFTPClient.from_transport(t)
    sftp.put(local, remote)
    sftp.close()
    t.close()


def run_variant(con, fpga, binary):
    """Запускає варіант у фоні на WAIT_S і повертає годинники й крок."""
    g1, w1 = guest_now(con), wsl_now()
    mark = fpga.mark()
    con.run('./%s %d > /dev/null & true' % (binary, DELAY_MS))
    time.sleep(WAIT_S)
    con.run('kill -INT $(pidof %s); sleep 1' % binary)
    g2, w2 = guest_now(con), wsl_now()
    ts = [t for t, l in fpga.events_since(mark, 'LEDR') if int(l.split()[1], 16)]
    res = {
        'host_s': g2[0] - g1[0],
        'guest_s': g2[1] - g1[1],
        'guest_per_host': (g2[1] - g1[1]) / (g2[0] - g1[0]),
        'wsl_per_host': (w2[1] - w1[1]) / (w2[0] - w1[0]),
        'steps': len(ts),
        'step_host_ms': 1000 * slope(ts),
        'rtt_s': [g1[2], g2[2], w1[2], w2[2]],
    }
    res['step_guest_ms'] = res['step_host_ms'] * res['guest_per_host']
    print(binary, json.dumps(res), flush=True)
    return res


def main():
    e = emu.Emulator(snapshot=True)
    e.start()
    con = emu.Console()
    fpga = emu.Fpga()
    try:
        con.wait_prompt(300)
        con.run('dmesg -n 1')
        _, src = con.run('cat /sys/devices/system/clocksource/clocksource0/current_clocksource')
        emu.wait_ssh(180)
        emu.upload(PROGRAMS, '/root/tutorial_files')
        put_file(os.path.join(HERE, 'variants', 'running_leds_relative.c'),
                 '/root/tutorial_files/running_leds/running_leds_relative.c')
        con.run('cd ~/tutorial_files/running_leds && gcc running_leds.c -o running_leds && '
                'gcc running_leds_relative.c -o running_leds_relative')
        res = {'clocksource': src.strip(), 'delay_ms': DELAY_MS, 'window_s': WAIT_S,
               'relative': run_variant(con, fpga, 'running_leds_relative'),
               'absolute': run_variant(con, fpga, 'running_leds')}
    finally:
        con.close()
        fpga.close()
        e.stop()
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump(res, f, indent=1)
    print(json.dumps(res, indent=1))


if __name__ == '__main__':
    main()
