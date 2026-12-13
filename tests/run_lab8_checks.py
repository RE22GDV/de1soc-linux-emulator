# -*- coding: utf-8 -*-
"""Прогін ЛР8 «Таймер та простий символьний пристрій» на емуляторі DE1-SoC.

Запускає емулятор (з -snapshot), передає lab8_files через SFTP, збирає
й запускає на «платі» приклад chardev з методички, три самостійні завдання
і додаткове — гру «Змійка» на VGA. Звіряє те, що видно на HEX, LEDR і моніторі
VGA, з тим, що мало б бути. Наприкінці — підсумок OK/НІ.
Вивід консолі, уривки для рисунків, кадри VGA і числа — у tests/output_lab8.

    python tests/run_lab8_checks.py
"""
import json
import os
import re
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import emu  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
PROGRAMS = os.path.join(os.path.dirname(HERE), 'programs', 'lab8_files')
OUT = os.path.join(HERE, 'output_lab8')
REMOTE = '/root/lab8_files'

SCROLL_MS = 120             # крок рухомого напису в перевірці
SCROLL_RUN_S = 3.4          # 28 кроків — більше за повний оберт (20)
LONG_MS, LONG_RUN_S = 3000, 7.5     # крок понад 2147 мс: 3 кадри (0, 3, 6 с)
RATE_S = 20                 # скільки секунд рахуємо переривання таймера
P = '/sys/module/timer_clock/parameters/'
SNAP = ('echo "proc=$(awk \'/timer irq handler/ {print $2 + $3}\' /proc/interrupts) '
        'ticks=$(cat %sticks) misses=$(cat %smisses) t=$(date +%%s.%%N)"' % (P, P))
SNAKE_STEPS, SNAKE_MS, SNAKE_SEED = 300, 60, 7

C_BODY, C_HEAD, C_FOOD, C_DEAD = 0x07E0, 0xFFE0, 0xF800, 0xF81F
CELL_PX = 49                # клітинка змійки — 7 x 7 пікселів

# Стрічка напису, як у scroll_message.c: «i» — сегмент c, «G» — як 6
TAPE = [0x04, 0x54, 0x78, 0x79, 0x38, 0, 0x6D, 0x5C, 0x39, 0, 0x71, 0x73, 0x7D, 0x77, 0, 0, 0, 0, 0, 0]

results, numbers = [], {}
con = fpga = vga = None


def res(ok, text):
    results.append((bool(ok), text))
    print(('OK  ' if ok else 'НІ  ') + text, flush=True)
    return ok


class Segment:
    """Уривок консолі для рисунка звіту: усе, що з'явилося між start і save."""

    def __init__(self, name):
        self.name = name
        self.start = len(con.text)

    def save(self):
        text = con.text[self.start:]
        with open(os.path.join(OUT, 'console_%s.txt' % self.name), 'w', encoding='utf-8') as f:
            f.write(text.lstrip('\n'))
        return text


def save_hex(name):
    with fpga.lock:
        lo, hi = fpga.state['HEX']
        ledr = fpga.state['LEDR']
    with open(os.path.join(OUT, 'panel_%s.txt' % name), 'w', encoding='utf-8') as f:
        f.write('HEX %08x %04x\nLEDR %03x\n' % (lo, hi, ledr))


def hex_codes():
    """Коди сегментів HEX5..HEX0 (зліва направо)."""
    with fpga.lock:
        lo, hi = fpga.state['HEX']
    return [(hi >> 8) & 0x7F, hi & 0x7F] + [(lo >> (8 * i)) & 0x7F for i in (3, 2, 1, 0)]


def real_warnings(out):
    """Попередження компілятора, крім службового «the compiler differs …»: ядро зібрано
    крос-компілятором Ubuntu, а модулі на «платі» збирає gcc з Debian."""
    return [l for l in out.splitlines() if 'warning' in l and 'compiler differs' not in l]


# ---------------------------------------------------------------- підготовка

def check_boot():
    t0 = time.time()
    con.wait_prompt(timeout=300)
    numbers['boot_s'] = round(time.time() - t0, 1)
    res(True, 'Linux завантажився: запрошення root@de1soclinux за %.0f с' % numbers['boot_s'])
    con.run('dmesg -n 1')
    _, out = con.run('uname -srm')
    numbers['uname'] = out.strip()
    _, out = con.run('dmesg | grep "de1soc-emu: переривання"')
    res('72 = GIC ID 72' in out and '73 = GIC ID 73' in out,
        'ядро закріпило переривання 72 (таймер) і 73 (KEY): %s' % '; '.join(
            l.split('] ', 1)[-1] for l in out.splitlines()))


def check_transfer():
    t = emu.wait_ssh(timeout=180)
    n = emu.upload(PROGRAMS, REMOTE)
    numbers['sftp_files'] = n
    expect = sum(len(fs) for _r, _d, fs in os.walk(PROGRAMS))
    res(n == expect, 'SFTP (як FileZilla): передано %d файлів з %d у %s, SSH відповів за %.0f с' % (n, expect, REMOTE, t))


# ---------------------------------------------------------------- приклад методички

def check_chardev():
    seg = Segment('chardev')
    code, out = con.run('cd %s/chardev && make 2>&1 | grep -E "warning|error|LD"' % REMOTE, timeout=600)
    warns = re.findall(r"ignoring return value of [‘'](\w+)[’']", out)
    numbers['chardev_warnings'] = warns
    res(sorted(warns) == ['copy_from_user', 'copy_to_user'] and 'chardev.ko' in out,
        'chardev (рис. 2 методички): make без змін коду, попередження лише про результат %s' %
        ' і '.join(sorted(warns)))
    code, _ = con.run('insmod chardev.ko')
    _, out = con.run('ls -l /dev/chardev')
    res(code == 0 and out.startswith('c'), 'insmod: з’явився символьний пристрій %s' % ' '.join(out.split()[:1] + out.split()[4:6] + out.split()[-1:]))
    _, first = con.run('cat /dev/chardev')
    con.run('echo -n "Нове повідомлення" > /dev/chardev')
    _, second = con.run('cat /dev/chardev; echo')
    numbers['chardev_cat'] = [first, second]
    res(first == 'Hello from chardev' and second == 'Нове повідомлення',
        'cat -> «%s»; після echo -n -> «%s»' % (first, second))
    seg.save()

    # Читання дрібними порціями: *offset = bytes замість += повторює той самий шматок
    seg = Segment('chardev_dd')
    con.run('rmmod chardev && insmod chardev.ko')
    _, out = con.run('dd if=/dev/chardev bs=4 count=6 2>/dev/null; echo')
    numbers['chardev_dd'] = out
    res(out == 'Hell' + 'o fr' * 5,
        'dd bs=4 count=6 читає «%s» — зміщення не росте (*offset = bytes), кінця файлу немає' % out)
    seg.save()

    seg = Segment('chardev_test')
    code, _ = con.run('rmmod chardev && insmod chardev.ko && cd %s/chardev_test && gcc chardev_test.c -o chardev_test' % REMOTE)
    con.send('./chardev_test')
    con.wait('New message 2', 10)
    con.sock.sendall(b'\x03')
    con.wait(emu.PROMPT, 10)
    text = seg.save()
    lines = [l for l in text.splitlines() if l.startswith(('Hello', 'New message'))]
    numbers['chardev_test'] = lines[:5]
    res(code == 0 and lines[:4] == ['Hello from chardev', 'New message 0', 'New message 1', 'New message 2'],
        'chardev_test (рис. 3): %s …, Ctrl+C завершує' % ' | '.join(lines[:4]))
    code, _ = con.run('rmmod chardev')
    code2, _ = con.run('test -e /dev/chardev')
    res(code == 0 and code2 != 0, 'rmmod chardev: /dev/chardev зник')


# ---------------------------------------------------------------- завдання 1

def frames_from_events(events):
    """Стани HEX після кожного кроку: записи в HEX3_0 і HEX5_4 ідуть парою за мікросекунди,
    тож події, ближчі за 20 мс, — один кадр (береться останній стан)."""
    frames = []
    for t, line in events:
        p = line.split()
        lo, hi = int(p[1], 16), int(p[2], 16)
        codes = [(hi >> 8) & 0x7F, hi & 0x7F] + [(lo >> (8 * i)) & 0x7F for i in (3, 2, 1, 0)]
        if frames and t - frames[-1][0] < 0.02:
            frames[-1] = (frames[-1][0], codes)
        else:
            frames.append((t, codes))
    return frames


def expected_frame(step):
    """HEX5..HEX0 на кроці step: на HEXd — TAPE[(step - d) mod 20]."""
    return [TAPE[(step - d) % len(TAPE)] for d in (5, 4, 3, 2, 1, 0)]


def check_scroll():
    seg = Segment('scroll')
    code, out = con.run('cd %s/scroll_message && gcc -Wall scroll_message.c -o scroll_message' % REMOTE)
    res(code == 0 and not out.strip(), 'scroll_message: gcc -Wall без попереджень')
    mark = fpga.mark()
    con.send('./scroll_message %d' % SCROLL_MS)
    con.wait('крок %d мс' % SCROLL_MS, 10)
    time.sleep(SCROLL_RUN_S / 2)
    save_hex('scroll_mid')
    time.sleep(SCROLL_RUN_S / 2)
    con.sock.sendall(b'\x03')
    con.wait('індикатори погашено', 10)
    con.wait(emu.PROMPT, 10)
    seg.save()
    frames = frames_from_events(fpga.events_since(mark, 'HEX'))
    run = frames[:-1]                                   # останній — погашені індикатори
    ok_seq = all(codes == expected_frame(i) for i, (_, codes) in enumerate(run))
    steps = [1000 * (b[0] - a[0]) for a, b in zip(run, run[1:])]
    numbers['scroll'] = {
        'step_ms': SCROLL_MS, 'frames': len(run),
        'step_ms_median': round(statistics.median(steps), 1),
        'step_ms_min': round(min(steps), 1), 'step_ms_max': round(max(steps), 1),
        'first_frames': [expected_frame(i) for i in range(8)],
    }
    res(ok_seq and len(run) > len(TAPE),
        'напис «intEL SoC FPGA»: %d кадрів, кожен збігся з очікуваним, оберт — %d кроків' % (len(run), len(TAPE)))
    res(abs(statistics.median(steps) - SCROLL_MS) < 0.2 * SCROLL_MS,
        'крок %d мс: медіана %.1f мс, від %.1f до %.1f мс (за часом приходу на панель)' % (
            SCROLL_MS, statistics.median(steps), min(steps), max(steps)))
    res(frames[-1][1] == [0] * 6, 'Ctrl+C: індикатори погашено')

    # Крок понад 2147 мс: ms * 10^6 не вміщається в 32-розрядний long, тож момент
    # наступного кроку має рахуватися секундами й мілісекундами окремо
    seg = Segment('scroll_long')
    mark = fpga.mark()
    con.send('./scroll_message %d' % LONG_MS)
    con.wait('крок %d мс' % LONG_MS, 10)
    time.sleep(LONG_RUN_S)
    con.sock.sendall(b'\x03')
    con.wait('індикатори погашено', 10)
    con.wait(emu.PROMPT, 10)
    seg.save()
    frames = frames_from_events(fpga.events_since(mark, 'HEX'))[:-1]
    steps = [1000 * (b[0] - a[0]) for a, b in zip(frames, frames[1:])]
    numbers['scroll_long'] = {'step_ms': LONG_MS, 'frames': len(frames), 'steps_ms': [round(s) for s in steps]}
    res(len(frames) == 3 and all(abs(s - LONG_MS) < 0.05 * LONG_MS for s in steps)
        and all(codes == expected_frame(i) for i, (_, codes) in enumerate(frames)),
        'крок %d мс (понад 2^31 нс): за %.1f с %d кадри, проміжки %s мс' % (
            LONG_MS, LONG_RUN_S, len(frames), ', '.join('%.0f' % s for s in steps)))


# ---------------------------------------------------------------- завдання 2

def check_clock():
    seg = Segment('clock')
    code, out = con.run('cd %s/timer_clock && make 2>&1 | grep -E "warning|error|LD"' % REMOTE, timeout=600)
    res(code == 0 and 'timer_clock.ko' in out and not real_warnings(out), 'timer_clock: make без попереджень')
    code, _ = con.run('insmod timer_clock.ko')
    _, irq = con.run('grep "timer irq handler" /proc/interrupts')
    numbers['clock_irq_line'] = ' '.join(irq.split())
    res(code == 0 and irq.strip().startswith('72:'), '/proc/interrupts: %s' % ' '.join(irq.split()))
    _, out = con.run('cat /dev/clock')
    seg.save()

    # Знімки лічильників на початку й наприкінці інтервалу: рядок /proc/interrupts (сума
    # стовпців CPU0 і CPU1), параметри ticks і misses модуля, годинник «плати»; для довідки —
    # момент за годинником комп'ютера (середина обміну з консоллю)
    time.sleep(3)                                   # після make і insmod «плата» заспокоюється
    seg = Segment('clock_rate')
    snaps = []
    for k in range(2):
        if k:
            time.sleep(RATE_S)
        t_send = time.time()
        _, out = con.run(SNAP)
        t_recv = time.time()
        m = re.search(r'proc=(\d+) ticks=(\d+) misses=(\d+) t=([\d.]+)', out)
        snaps.append([int(m.group(1)), int(m.group(2)), int(m.group(3)), float(m.group(4)),
                      (t_send + t_recv) / 2, t_recv - t_send])
    seg.save()
    (p0, k0, m0, g0, h0, r0), (p1, k1, m1, g1, h1, r1) = snaps
    n, proc, miss, secs, host = k1 - k0, p1 - p0, m1 - m0, g1 - g0, h1 - h0
    rate = n / secs
    numbers['clock_rate'] = {'irqs': n, 'proc_irqs': proc, 'misses': miss, 'guest_s': round(secs, 3),
                             'rate_hz': round(rate, 2), 'host_s': round(host, 3),
                             'host_err_s': round((r0 + r1) / 2, 3), 'rate_host_hz': round(n / host, 2)}
    res(abs(rate - 100) < 1.0 and abs(proc - n - miss) <= 1,
        'частота переривань: %d за %.3f с «плати» = %.2f Гц (задано 100 Гц), /proc/interrupts +%d, '
        'викликів без TO %d; за годинником комп’ютера %.3f с, %.2f Гц'
        % (n, secs, rate, proc, miss, host, n / host))

    seg = Segment('clock_set')
    con.run('echo 12:34:56 > /dev/clock')
    fpga.wait_for(lambda: hex_digits_text().startswith('1234'), 2)
    shown = hex_digits_text()
    save_hex('clock_set')                                   # одразу після запису, до cat
    _, out = con.run('cat /dev/clock')
    numbers['clock_set'] = {'hex': shown, 'cat': out}
    res(out.startswith('12:34:') and shown.startswith('1234'),
        'echo 12:34:56 > /dev/clock: HEX «%s», потім cat -> %s' % (shown, out))
    rejected = []
    for bad in ('61:00', '12:34:56abc', '12:34hello', '12:34:xyz'):
        code, err = con.run('echo %s > /dev/clock' % bad)
        rejected.append(code != 0 and 'Invalid argument' in err)
    after = hex_digits_text()
    res(all(rejected) and after.startswith('1234'),
        'echo 61:00, 12:34:56abc, 12:34hello, 12:34:xyz відхилено (Invalid argument), годинник іде далі: HEX «%s»'
        % after)
    con.run('echo 59:59:90 > /dev/clock; sleep 0.5')
    _, out = con.run('cat /dev/clock')
    numbers['clock_wrap'] = out
    res(out.startswith('00:00:'), 'після 59:59:99 — 00:00:00 (через 0,5 с: %s)' % out)
    _, out = con.run('dd if=/dev/clock bs=3 2>/dev/null')
    res(re.fullmatch(r'\d\d:\d\d:\d\d', out.strip()) is not None,
        'dd bs=3: рядок прочитано частинами й до кінця файлу — «%s»' % out.strip())
    seg.save()

    seg = Segment('clock_rmmod')
    _, before = con.run('cat /sys/module/timer_clock/parameters/ticks')
    code, _ = con.run('rmmod timer_clock')
    _, cnt = con.run('grep -c "timer irq handler" /proc/interrupts')
    _, msg = con.run('dmesg | grep timer_clock | tail -1')
    seg.save()
    res(code == 0 and cnt.strip() == '0' and fpga.wait_for(lambda: hex_codes() == [0] * 6, 2),
        'rmmod: обробник знято з /proc/interrupts, індикатори погасли (%s)' % msg.split('] ', 1)[-1])




def hex_digits_text():
    return ''.join(emu.SEG7.get(c, '?') for c in hex_codes())


# ---------------------------------------------------------------- завдання 3

def check_hex():
    seg = Segment('hex')
    code, out = con.run('cd %s/hex_digits && make 2>&1 | grep -E "warning|error|LD"' % REMOTE, timeout=600)
    res(code == 0 and 'hex_digits.ko' in out and not real_warnings(out), 'hex_digits: make без попереджень')
    code, _ = con.run('insmod hex_digits.ko')
    shown = []
    for text, expect in (('2026', '  2026'), ('-n 123456', '123456'), ('"1 2"', '   1 2')):
        con.run('echo %s > /dev/hex' % text)
        fpga.wait_for(lambda: hex_digits_text() == expect, 2)
        shown.append(hex_digits_text())
        if expect == '   1 2':
            save_hex('hex_12')
        if expect == '  2026':
            save_hex('hex_2026')
    res(shown == ['  2026', '123456', '   1 2'],
        'echo 2026 / -n 123456 / "1 2" > /dev/hex: HEX «%s»' % '», «'.join(shown))
    bad = []
    for text in ('1234567', '12a', '-5'):
        code, err = con.run('echo %s > /dev/hex' % text)
        bad.append(code != 0 and 'Invalid argument' in err)
    res(all(bad) and hex_digits_text() == '   1 2',
        'echo 1234567, 12a, -5: Invalid argument, на індикаторах лишилося «   1 2»')
    _, out = con.run('cat /dev/hex')
    _, out2 = con.run('dd if=/dev/hex bs=2 2>/dev/null | od -c | head -2')
    res(out == '1 2', 'cat /dev/hex -> «%s»; dd bs=2: %s' % (out, ' '.join(out2.split()[1:6])))
    con.run('echo > /dev/hex')
    res(fpga.wait_for(lambda: hex_codes() == [0] * 6, 2), 'echo > /dev/hex: індикатори погасли')
    con.run('echo 42 > /dev/hex')
    fpga.wait_for(lambda: hex_digits_text() == '    42', 2)
    shown42 = hex_digits_text()
    code, _ = con.run('rmmod hex_digits')
    code2, _ = con.run('test -e /dev/hex')
    res(code == 0 and shown42 == '    42' and code2 != 0 and fpga.wait_for(lambda: hex_codes() == [0] * 6, 2),
        'echo 42 -> HEX «%s»; rmmod hex_digits: /dev/hex зник, індикатори погасли' % shown42)
    seg.save()


# ---------------------------------------------------------------- додаткове: змійка

def head_cell(pixels):
    """Клітинка (x, y) голови — перша жовта точка кадру."""
    px = emu.array('H')
    px.frombytes(pixels)
    i = px.index(C_HEAD)
    x, y = i % 320, i // 320
    return x // 8, (y - 16) // 8


def check_snake():
    seg = Segment('snake_build')
    code, out = con.run('cd %s/snake && gcc -Wall -O2 snake.c -o snake' % REMOTE, timeout=300)
    res(code == 0 and not out.strip(), 'snake: gcc -Wall -O2 без попереджень')
    seg.save()

    # автопілот: пауза посеред гри — кадр VGA звіряється до пікселя
    seg = Segment('snake_auto')
    con.send('time ./snake -a -n %d -t %d -s %d' % (SNAKE_STEPS, SNAKE_MS, SNAKE_SEED))
    con.wait('Автопілот', 15)
    time.sleep(6)
    con.sock.sendall(b'p')
    time.sleep(0.5)
    vga.wait_frames(2, 3)
    pixels, text, _ = vga.snapshot()
    m = re.search(r'SCORE\s+(\d+)\s+BEST\s+(\d+)\s+LENGTH\s+(\d+)', text[1])
    score, length = int(m.group(1)), int(m.group(3))
    counts = {name: emu.Vga.count(pixels, c) for name, c in
              (('head', C_HEAD), ('body', C_BODY), ('food', C_FOOD))}
    hex_score = hex_digits_text().strip()
    emu.Vga.to_image(pixels, text).save(os.path.join(OUT, 'vga_snake.png'))
    save_hex('snake')
    numbers['snake_pause'] = {'score': score, 'length': length, 'pixels': counts, 'hex': hex_score,
                              'header': text[1].strip(), 'paused_text': text[30].strip()}
    res('SNAKE on DE1-SoC' in text[1] and 'PAUSE' in text[30],
        'VGA: заголовок «%s», на паузі — «PAUSE»' % ' '.join(text[1].split()[:8]))
    res(counts == {'head': CELL_PX, 'body': (length - 1) * CELL_PX, 'food': CELL_PX},
        'кадр VGA: голова %d, тіло %d = (%d - 1) x 49, їжа %d пікселів' % (
            counts['head'], counts['body'], length, counts['food']))
    res(hex_score == str(score), 'рахунок на HEX «%s» = SCORE %d на екрані' % (hex_score, score))
    con.sock.sendall(b'p')
    m = con.wait(r'Підсумок: кроків (\d+), ігор (\d+), рахунок (\d+), довжина (\d+), найкращий (\d+)', 120)
    t = con.wait(r'real\s+(\d+)m([\d.]+)s', 10)
    con.wait(emu.PROMPT, 10)
    seg.save()
    steps, games, best = int(m.group(1)), int(m.group(2)), int(m.group(5))
    real = int(t.group(1)) * 60 + float(t.group(2))
    numbers['snake_auto'] = {'steps': steps, 'games': games, 'best': best, 'real_s': real,
                             'step_ms': SNAKE_MS, 'pause_s': 0.5}
    vga.wait_frames(2, 3)
    pixels, text, _ = vga.snapshot()
    blank = emu.Vga.count(pixels, 0) == 320 * 240 and all(not r.strip() for r in text)
    res(steps == SNAKE_STEPS, 'автопілот: %d кроків, ігор %d, найкращий рахунок %d' % (steps, games, best))
    res(blank and hex_codes() == [0] * 6 and fpga.ledr() == 0,
        'вихід: екран VGA чорний, символи стерто, HEX і LEDR погашено')

    # кермування кнопками панелі
    seg = Segment('snake_keys')
    con.send('./snake -t 200 -s 3')
    con.wait('KEY3/KEY2/KEY1/KEY0', 15)
    time.sleep(0.7)
    vga.wait_frames(1, 3)
    start = head_cell(vga.snapshot()[0])
    fpga.press(0x4, hold=0.05, gap=0.05)            # KEY2 — угору
    time.sleep(0.9)
    vga.wait_frames(1, 3)
    up = head_cell(vga.snapshot()[0])
    fpga.press(0x8, hold=0.05, gap=0.05)            # KEY3 — ліворуч
    time.sleep(0.9)
    vga.wait_frames(1, 3)
    left = head_cell(vga.snapshot()[0])
    numbers['snake_keys'] = {'start': start, 'after_key2': up, 'after_key3': left}
    res(up[0] - start[0] <= 1 and up[1] < start[1] and left[0] < up[0] and left[1] <= up[1],
        'KEY2 — угору, KEY3 — ліворуч: голова %s -> %s -> %s' % (start, up, left))
    # нехай урізається в рамку: GAME OVER
    t0 = time.time()
    while time.time() - t0 < 15:
        vga.wait_frames(1, 2)
        pixels, text, _ = vga.snapshot()
        if 'GAME OVER' in text[30]:
            break
    emu.Vga.to_image(pixels, text).save(os.path.join(OUT, 'vga_gameover.png'))
    res('GAME OVER' in text[30] and emu.Vga.count(pixels, C_DEAD) > 0 and fpga.ledr() == 0x3FF,
        'зіткнення з рамкою: «%s», змійка пурпурова, LEDR = 0x3FF' % ' '.join(text[30].split()[:4]))
    con.sock.sendall(b'q')
    con.wait('Підсумок', 10)
    con.wait(emu.PROMPT, 10)
    seg.save()

    # таймер зайнятий модулем timer_clock — гра не запускається
    seg = Segment('snake_busy')
    con.run('insmod %s/timer_clock/timer_clock.ko' % REMOTE)
    code, out = con.run('./snake')
    con.run('rmmod timer_clock')
    seg.save()
    res(code == 1 and 'rmmod timer_clock' in out, 'таймер зайнятий timer_clock: змійка не стартує — %s' % out.strip())


def main():
    global con, fpga, vga
    os.makedirs(OUT, exist_ok=True)
    e = emu.Emulator(snapshot=True, log_path=os.path.join(OUT, 'qemu.log'))
    t = e.start()
    print('емулятор запущено, порти відкрилися за %.1f с' % t, flush=True)
    try:
        con = emu.Console(os.path.join(OUT, 'console.txt'))
        fpga = emu.Fpga()
        vga = emu.Vga()
        check_boot()
        check_transfer()
        check_chardev()
        check_scroll()
        check_clock()
        check_hex()
        check_snake()
    except Exception as ex:                       # підсумок має бути навіть після збою
        import traceback
        traceback.print_exc()
        res(False, 'перевірка зупинилася: %s' % ex)
    finally:
        for x in (con, fpga, vga):
            if x:
                x.close()
        e.stop()
    ok = sum(1 for g, _ in results if g)
    print('\nПідсумок: %d з %d перевірок пройдено' % (ok, len(results)))
    with open(os.path.join(OUT, 'results.json'), 'w', encoding='utf-8') as f:
        json.dump({'passed': ok, 'total': len(results), 'checks': results, 'numbers': numbers},
                  f, ensure_ascii=False, indent=1)
    return 0 if ok == len(results) else 1


if __name__ == '__main__':
    sys.exit(main())
