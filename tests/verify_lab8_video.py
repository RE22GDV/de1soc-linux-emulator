# -*- coding: utf-8 -*-
"""Проходить сценарій відео ЛР8 (LR8/docs/02_video_captions.md, кроки 1.5–7.9) у тому самому
порядку й з тими самими командами та звіряє те, що має бути на екрані: консоль, панель (HEX, LEDR)
і монітор VGA. Повідомлення ядра не приглушуються (без dmesg -n 1), як у PuTTY на записі.
Друкує OK/НІ для кожного кроку.
    python tests/verify_lab8_video.py
"""
import os
import re
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import emu  # noqa: E402

sys.stdout.reconfigure(encoding='utf-8')    # кирилиця й у перенаправленому виводі
HERE = os.path.dirname(os.path.abspath(__file__))
PROGRAMS = os.path.join(os.path.dirname(HERE), 'programs', 'lab8_files')
TAPE = [0x04, 0x54, 0x78, 0x79, 0x38, 0, 0x6D, 0x5C, 0x39, 0, 0x71, 0x73, 0x7D, 0x77, 0, 0, 0, 0, 0, 0]
C_BODY, C_HEAD, C_FOOD, C_DEAD = 0x07E0, 0xFFE0, 0xF800, 0xF81F
CELL_PX = 49                                # клітинка змійки — 7 x 7 пікселів
START_MS, SPEEDUP_MS, MIN_MS = 220, 8, 60
HEADER = r'SCORE\s+(\d+)\s+BEST\s+(\d+)\s+LENGTH\s+(\d+)\s+STEP\s+(\d+) ms'
results = []
con = fpga = vga = None


def res(step, ok, text):
    results.append(bool(ok))
    print('%s  %s %s' % ('OK' if ok else 'НІ', step, text), flush=True)


def run(cmd, timeout=120):
    return con.run(cmd, timeout)


def hex_text():
    return fpga.hex_text()


def kernel_msg(text, timeout=3):
    """Повідомлення ядра, що з'явилося в консолі (приходить окремо від виводу команди)."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        if text in con.text:
            return True
        con._pump()
    return text in con.text


def line(prefix, timeout=15):
    """Повний рядок консолі, що починається з prefix (чекає до кінця рядка)."""
    return con.wait(re.escape(prefix) + r'[^\n]*(?=\n)', timeout).group(0)


def speed_bar(step_ms):
    level = max(1, min(10, 1 + (START_MS - step_ms) // ((START_MS - MIN_MS) // 9)))
    return (1 << level) - 1


def parse_header(text):
    m = re.search(HEADER, text[1])
    return tuple(int(g) for g in m.groups()) if m else None


def header(wait=True):
    """Заголовок, рядки символів і пікселі одного й того самого кадру."""
    if wait:
        vga.wait_frames(2, 3)
    pixels, text, _ = vga.snapshot()
    return parse_header(text), text, pixels


def steady_state(tries=10):
    """Кадр і панель в одну мить: рахунок не змінився, поки читали HEX і LEDR."""
    for _ in range(tries):
        hdr, text, pixels = header()
        shown, ledr = hex_text(), fpga.ledr()
        if hdr and header(wait=False)[0] == hdr:
            return hdr, text, pixels, shown, ledr
    return hdr, text, pixels, shown, ledr


def first_header(timeout=15):
    """Перший кадр нової гри з заголовком і стан панелі в ту саму мить. Кадри йдуть до 30 разів
    на секунду, а перший крок змійки — через 220 мс, тож це стан до першого кроку."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        _, text, _ = vga.snapshot()
        hdr = parse_header(text)
        if hdr:
            return hdr, text, fpga.ledr(), hex_text()
        time.sleep(0.005)
    return None, None, fpga.ledr(), hex_text()


def part1():
    con.wait_prompt(300)
    banner = re.search(r'Linux de1soclinux 6\.6\.163-de1soc-emu [^\n]*armv7l', con.text)
    res('1.5', 'de1soclinux login: root (automatic login)' in con.text and banner is not None,
        'автоматичний вхід root, %s' % (banner.group(0)[:48] + ' … armv7l' if banner else 'рядка Linux … armv7l немає'))
    _, out = run('uname -srm')
    res('1.6', out.strip() == 'Linux 6.6.163-de1soc-emu armv7l', 'uname -srm -> %s' % out.strip())
    _, out = run('dmesg | grep "de1soc-emu: переривання"')
    lines = [l.split('] ', 1)[-1] for l in out.strip().splitlines()]
    res('1.7', lines == ['de1soc-emu: переривання 72 = GIC ID 72 (Interval Timer за мостом LW)',
                         'de1soc-emu: переривання 73 = GIC ID 73 (KEY за мостом LW)'], 'dmesg: %s' % lines)


def part2():
    emu.wait_ssh(180)
    for attempt in range(3):            # одразу після завантаження sshd інколи не встигає з входом
        try:
            n = emu.upload(PROGRAMS, '/root/lab8_files')
            break
        except Exception as ex:
            print('    SFTP: %s, повтор через 5 с' % ex, flush=True)
            time.sleep(5)
    else:
        raise RuntimeError('SFTP не вдалося за 3 спроби')
    res('2.2', n == 11, 'SFTP: передано %d файлів' % n)
    run('cd ~/lab8_files')
    _, out = run('ls')
    names = sorted(out.split())
    res('2.3', names == ['address_map_arm.h', 'chardev', 'chardev_test', 'hex_digits', 'interrupt_ID.h',
                         'scroll_message', 'snake', 'timer_clock'], 'ls: %s' % ' '.join(names))


def part3():
    run('cd chardev')
    code, out = run('make', 600)
    warns = sorted(re.findall(r"ignoring return value of [‘'](\w+)[’']", out))
    res('3.1', code == 0 and 'chardev.ko' in out and out.count('warning:') == 3
        and warns == ['copy_from_user', 'copy_to_user'] and 'compiler differs' in out,
        'make: .ko зібрано, попереджень %d (інший gcc, %s)' % (out.count('warning:'), ', '.join(warns)))
    run('insmod chardev.ko')
    _, out = run('ls -l /dev/chardev')
    f = out.split()
    res('3.2', f[0] == 'crw-------' and f[4:6] == ['248,', '0'] and f[-1] == '/dev/chardev', 'ls -l: %s' % out.strip())
    _, out = run('cat /dev/chardev')
    res('3.3', out == 'Hello from chardev', 'cat -> %s' % out)
    run('echo -n "Нове повідомлення" > /dev/chardev')
    _, out = run('cat /dev/chardev; echo')
    res('3.4', out == 'Нове повідомлення', 'після echo -n: cat -> %s' % out)
    run('rmmod chardev')
    run('insmod chardev.ko')
    _, out = run('dd if=/dev/chardev bs=4 count=6 2>/dev/null; echo')
    res('3.5', out == 'Hello fro fro fro fro fr', 'dd bs=4 count=6 -> %s' % out)
    run('rmmod chardev')
    run('insmod chardev.ko')
    run('cd ../chardev_test')
    code, out = run('gcc chardev_test.c -o chardev_test')
    start = len(con.text)
    con.send('./chardev_test')
    con.wait('New message 3', 10)
    lines = [l for l in con.text[start:].splitlines() if l.startswith(('Hello', 'New message'))]
    res('3.6', code == 0 and lines[:5] == ['Hello from chardev'] + ['New message %d' % i for i in range(4)],
        'chardev_test: %s' % ' | '.join(lines[:5]))
    con.sock.sendall(b'\x03')
    prompt = con.wait(emu.PROMPT, 10).group(0)
    code, _ = run('rmmod chardev')
    res('3.7', prompt.startswith('root@de1soclinux:~/lab8_files/chardev_test#') and code == 0,
        'після New message 3 Ctrl+C: «%s», rmmod chardev' % prompt.strip())


def frames_since(mark):
    frames = []
    for t, line in fpga.events_since(mark, 'HEX'):
        p = line.split()
        lo, hi = int(p[1], 16), int(p[2], 16)
        codes = [(hi >> 8) & 0x7F, hi & 0x7F] + [(lo >> (8 * i)) & 0x7F for i in (3, 2, 1, 0)]
        if frames and t - frames[-1][0] < 0.02:
            frames[-1] = (frames[-1][0], codes)
        else:
            frames.append((t, codes))
    return frames


def part4():
    run('cd ../scroll_message')
    code, out = run('gcc -Wall scroll_message.c -o scroll_message')
    res('4.1', code == 0 and not out.strip(), 'gcc -Wall без попереджень')
    mark = fpga.mark()
    con.send('./scroll_message 300')
    text = line('Рухомий напис', 10)
    res('4.2', text == 'Рухомий напис «intEL SoC FPGA», крок 300 мс, оберт 20 кроків. Ctrl+C — стоп.', text)
    time.sleep(7.0)                                     # повний оберт — 20 кроків по 300 мс
    con.sock.sendall(b'\x03')
    m = con.wait(r'Зупинено, індикатори погашено\.', 10)
    con.wait(emu.PROMPT, 10)
    frames = frames_since(mark)
    run_ = frames[:-1]
    ok = all(c == [TAPE[(i - d) % 20] for d in (5, 4, 3, 2, 1, 0)] for i, (_, c) in enumerate(run_))
    steps = [1000 * (b[0] - a[0]) for a, b in zip(run_, run_[1:])]
    res('4.3', ok and len(run_) > 20 and abs(statistics.median(steps) - 300) < 30,
        '%d кадрів збіглися зі стрічкою, оберт 20 кроків, медіана кроку %.0f мс' % (len(run_), statistics.median(steps)))
    res('4.4', frames[-1][1] == [0] * 6, 'Ctrl+C: «Зупинено, індикатори погашено.», HEX погашено')


def part5():
    run('cd ../timer_clock')
    code, out = run('make', 600)
    res('5.1', code == 0 and 'timer_clock.ko' in out and out.count('warning:') == 1 and 'compiler differs' in out,
        'make: .ko зібрано, попереджень %d (лише про інший gcc)' % out.count('warning:'))
    run('insmod timer_clock.ko')
    msg = kernel_msg('timer_clock: таймер запущено, період 1000000 тактів, /dev/clock')
    a = hex_text()
    time.sleep(0.5)
    b = hex_text()
    res('5.2', msg and a != b and re.fullmatch(r'000[0-5]\d\d', b) is not None,
        'повідомлення ядра в консолі, HEX біжить: «%s» -> «%s»' % (a, b))
    _, out1 = run('grep timer /proc/interrupts')
    time.sleep(5)
    _, out2 = run('grep timer /proc/interrupts')
    n1 = int(re.search(r'^\s*72:\s+(\d+)', out1, re.M).group(1))
    n2 = int(re.search(r'^\s*72:\s+(\d+)', out2, re.M).group(1))
    line = [' '.join(l.split()) for l in out2.splitlines() if l.strip().startswith('72:')][0]
    res('5.3', 'timer irq handler' in line and 450 <= n2 - n1 <= 650 and ' 24:' in ' ' + out2.replace('\n', ' '),
        'два рядки (24 — таймер ядра, 72 — наш), за паузу 5 с +%d: %s' % (n2 - n1, line))
    _, out = run('cat /dev/clock')
    res('5.4', re.fullmatch(r'00:[0-5]\d:\d\d', out.strip()) is not None, 'cat /dev/clock -> %s' % out.strip())
    run('echo 12:34:56 > /dev/clock')
    ok = fpga.wait_for(lambda: hex_text().startswith('1234'), 2)
    res('5.5', ok, 'HEX «%s»' % hex_text())
    code, err = run('echo 61:00 > /dev/clock')
    after = hex_text()
    going = fpga.wait_for(lambda: hex_text() != after, 1)
    res('5.6', code != 0 and '-bash: echo: write error: Invalid argument' in err and after.startswith('1234') and going,
        '%s, годинник іде далі: HEX «%s» -> «%s»' % (err.strip(), after, hex_text()))
    run('echo 59:59:90 > /dev/clock')
    ok = fpga.wait_for(lambda: hex_text().startswith('0000'), 2)
    res('5.7', ok, 'через мить після 59:59:90 HEX «%s»' % hex_text())
    run('rmmod timer_clock')
    m = None
    t0 = time.time()
    while time.time() - t0 < 3 and not m:
        m = re.search(r'timer_clock: вивантажено, переривань: (\d+)', con.text)
        con._pump()
    _, cnt = run('grep -c "timer irq handler" /proc/interrupts')
    res('5.8', m and cnt.strip() == '0' and fpga.wait_for(lambda: hex_text() == '      ', 2),
        '«%s», grep -c -> %s, HEX погашено' % (m.group(0) if m else '?', cnt.strip()))


def part6():
    run('cd ../hex_digits')
    code, out = run('make', 600)
    res('6.1', code == 0 and 'hex_digits.ko' in out and out.count('warning:') == 1,
        'make: .ko зібрано, попереджень %d (лише про інший gcc)' % out.count('warning:'))
    run('insmod hex_digits.ko')
    res('6.2', kernel_msg('hex_digits: /dev/hex готовий') and hex_text() == '      ',
        'повідомлення «hex_digits: /dev/hex готовий», HEX погашено')
    for step, cmd, want in (('6.3', 'echo 2026 > /dev/hex', '  2026'), ('6.4', 'echo -n 123456 > /dev/hex', '123456'),
                            ('6.5', 'echo "1 2" > /dev/hex', '   1 2')):
        run(cmd)
        res(step, fpga.wait_for(lambda: hex_text() == want, 2), '%s -> HEX «%s»' % (cmd, hex_text()))
    c1, e1 = run('echo 12a > /dev/hex')
    c2, e2 = run('echo 1234567 > /dev/hex')
    res('6.6', c1 and c2 and 'Invalid argument' in e1 and 'Invalid argument' in e2 and hex_text() == '   1 2',
        'обидва: Invalid argument, HEX «%s»' % hex_text())
    _, out = run('cat /dev/hex')
    res('6.7', out == '1 2', 'cat /dev/hex -> «%s»' % out)
    run('echo > /dev/hex')
    res('6.8', fpga.wait_for(lambda: hex_text() == '      ', 2), 'echo > /dev/hex: HEX погашено')
    run('echo 42 > /dev/hex')
    res('6.9', fpga.wait_for(lambda: hex_text() == '    42', 2), 'echo 42 -> HEX «%s»' % hex_text())
    run('rmmod hex_digits')
    msg = kernel_msg('hex_digits: вивантажено')
    _, out = run('ls /dev/hex')
    res('6.10', msg and fpga.wait_for(lambda: hex_text() == '      ', 2)
        and "ls: cannot access '/dev/hex': No such file or directory" in out,
        'rmmod: HEX погашено, «hex_digits: вивантажено», ls -> %s' % out.strip())


def part7():
    run('cd ../snake')
    code, out = run('gcc -Wall -O2 snake.c -o snake', 300)
    res('7.1', code == 0 and not out.strip(), 'gcc -Wall -O2 без попереджень')

    con.send('./snake -a')
    hdr, text, ledr, shown = first_header()
    first = line('Змійка на VGA')
    res('7.2', first == 'Змійка на VGA (вікно «DE1-SoC — монітор VGA»). Автопілот. Q або Ctrl+C — вихід.'
        and 'SNAKE on DE1-SoC' in text[1] and hdr == (0, 0, 4, START_MS) and ledr == 0x001 and shown == '     0',
        '%s | перший кадр: %s | LEDR 0x%03X, HEX «%s»' % (first, ' '.join(text[1].split()), ledr, shown))
    time.sleep(17)
    hdr, text, pixels, shown, ledr = steady_state()
    score, _best, length, step = hdr
    counts = [emu.Vga.count(pixels, c) for c in (C_HEAD, C_BODY, C_FOOD)]
    res('7.3', score > 0 and step == max(MIN_MS, START_MS - SPEEDUP_MS * score) and length == 4 + score
        and shown.strip() == str(score) and ledr == speed_bar(step)
        and counts == [CELL_PX, (length - 1) * CELL_PX, CELL_PX],
        'через 17 с: рахунок %d (HEX «%s»), довжина %d, крок %d мс, LEDR 0x%03X, '
        'пікселів голови/тіла/їжі %s' % (score, shown.strip(), length, step, ledr, counts))
    con.sock.sendall(b'p')
    time.sleep(0.6)
    _, text, still1 = header(wait=False)            # на паузі кадр не змінюється й нових кадрів немає
    time.sleep(0.6)                                 # понад два кроки змійки
    _, _, still2 = header(wait=False)
    con.sock.sendall(b'p')
    time.sleep(0.5)
    _, after, _ = header()
    res('7.4', 'PAUSE' in text[30] and still1 == still2 and 'PAUSE' not in after[30],
        'p: «%s», змійка стоїть; ще раз p — гра йде далі' % text[30].strip())
    con.sock.sendall(b'q')
    m = con.wait(r'Підсумок: кроків \d+, ігор \d+, рахунок \d+, довжина \d+, найкращий \d+', 10)
    con.wait(emu.PROMPT, 10)
    vga.wait_frames(2, 3)
    pixels, text, _ = vga.snapshot()
    blank = emu.Vga.count(pixels, 0) == 320 * 240 and all(not r.strip() for r in text)
    res('7.5', blank and hex_text() == '      ' and fpga.ledr() == 0,
        'p, q: %s, екран чорний, HEX і LEDR погашено' % m.group(0))

    con.send('./snake')
    hdr, text, ledr, shown = first_header()
    first = line('Змійка на VGA')
    res('7.6', first.endswith('KEY3/KEY2/KEY1/KEY0 або стрілки. Q або Ctrl+C — вихід.')
        and hdr == (0, 0, 4, START_MS) and ledr == 0x001 and shown == '     0',
        '%s | перший кадр: %s | LEDR 0x%03X, HEX «%s»' % (first, ' '.join(text[1].split()), ledr, shown))
    start = con.pos                                 # вивід цієї гри — після першого рядка ./snake
    fpga.press(0x4, hold=0.15, gap=0.25)            # KEY2 — угору
    time.sleep(1.0)
    _, before, _ = header(wait=False)
    con._pump()
    alive = 'GAME OVER' not in before[30] and 'Гра 1:' not in con.text[start:]  # KEY3 кермує, а не починає гру
    fpga.press(0x8, hold=0.15, gap=0.25)            # KEY3 — ліворуч
    t0 = time.time()
    while time.time() - t0 < 15:
        vga.wait_frames(1, 2)
        pixels, text, _ = vga.snapshot()
        if 'GAME OVER' in text[30]:
            break
    g = con.wait(r'Гра 1: зіткнення, рахунок \d+, довжина \d+', 5)
    res('7.7', alive and 'GAME OVER' in text[30] and emu.Vga.count(pixels, C_DEAD) > 0 and fpga.ledr() == 0x3FF,
        'KEY2, KEY3, зіткнення з рамкою: «%s», змійка пурпурова, LEDR 0x%03X, консоль: %s'
        % (' '.join(text[30].split()[:2]), fpga.ledr(), g.group(0)))
    fpga.press(0x1, hold=0.15, gap=0.25)            # будь-яка кнопка — нова гра
    time.sleep(0.5)
    hdr, text, _ = header()
    res('7.8', 'GAME OVER' not in text[30] and hdr and hdr[0] == 0 and hdr[3] == START_MS
        and fpga.ledr() == 0x001 and hex_text() == '     0',
        'KEY0: нова гра, рахунок %s, крок %s мс, LEDR 0x%03X' % (hdr[0] if hdr else '?', hdr[3] if hdr else '?',
                                                              fpga.ledr()))
    con.sock.sendall(b'q')
    m = con.wait(r'Підсумок: кроків \d+, ігор (\d+), рахунок \d+, довжина \d+, найкращий \d+', 10)
    con.wait(emu.PROMPT, 10)
    res('7.9', m.group(1) == '2' and fpga.wait_for(lambda: fpga.ledr() == 0 and hex_text() == '      ', 2),
        'q: %s, HEX і LEDR погашено' % m.group(0))


def main():
    global con, fpga, vga
    e = emu.Emulator(snapshot=True)
    try:
        e.start()
    except Exception:
        if e.proc:                                # QEMU запущено цим прогоном, але порти не відкрилися
            e.stop()
        raise
    try:
        con = emu.Console()
        fpga = emu.Fpga()
        vga = emu.Vga()
        for part in (part1, part2, part3, part4, part5, part6, part7):
            part()
    except Exception as ex:                       # підсумок має бути навіть після збою
        import traceback
        traceback.print_exc()
        res('—', False, 'перевірка зупинилася: %s' % ex)
    finally:
        for x in (con, fpga, vga):
            if x:
                x.close()
        e.stop()
    print('\nПідсумок: %d з %d кроків сценарію збігаються' % (sum(results), len(results)))
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main())
