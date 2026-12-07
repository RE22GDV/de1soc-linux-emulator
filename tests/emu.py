# -*- coding: utf-8 -*-
"""Керування емулятором DE1-SoC з Windows для автоматичних перевірок.

Emulator — запуск QEMU у WSL (з -snapshot: зміни образу SD-картки не зберігаються);
Console   — консоль UART через telnet (127.0.0.1:5555), як PuTTY;
Fpga      — порт панелі (127.0.0.1:5556): стан LEDR/HEX і «натискання» KEY;
Vga       — порт монітора VGA (127.0.0.1:5557): кадри буфера пікселів і символів;
upload    — передача файлів через SFTP (127.0.0.1:2222), як FileZilla.
"""
import codecs
import os
import re
import socket
import stat
import struct
import subprocess
import threading
import time
from array import array

HOST = '127.0.0.1'
UART_PORT, FPGA_PORT, SSH_PORT, VNC_PORT = 5555, 5556, 2222, 5901
VGA_PORT = 5557
WSL_DISTRO = 'Ubuntu-22.04'
PROMPT = re.compile(r'root@de1soclinux:[^\n#]*# $')
SEG7 = {0x3F: '0', 0x06: '1', 0x5B: '2', 0x4F: '3', 0x66: '4',
        0x6D: '5', 0x7D: '6', 0x07: '7', 0x7F: '8', 0x6F: '9', 0x00: ' '}


def port_open(port, timeout=0.5):
    try:
        with socket.create_connection((HOST, port), timeout=timeout):
            return True
    except OSError:
        return False


class Emulator:
    def __init__(self, snapshot=True, log_path=None):
        self.args = ['-snapshot'] if snapshot else []
        self.log_path = log_path
        self.proc = None

    def start(self, timeout=60):
        if port_open(UART_PORT):
            raise RuntimeError('порт 5555 уже зайнятий — емулятор запущено раніше?')
        log = open(self.log_path, 'w', encoding='utf-8') if self.log_path else subprocess.DEVNULL
        cmd = ['wsl', '-d', WSL_DISTRO, '--', 'bash', '-c',
               '~/de1soc-emu/start_emu.sh ' + ' '.join(self.args)]
        self.proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT)
        t0 = time.time()
        while not (port_open(UART_PORT) and port_open(FPGA_PORT)):
            if self.proc.poll() is not None:
                raise RuntimeError('QEMU завершився з кодом %s' % self.proc.returncode)
            if time.time() - t0 > timeout:
                raise RuntimeError('порти емулятора не відкрилися за %d с' % timeout)
            time.sleep(0.3)
        return time.time() - t0

    def stop(self):
        subprocess.run(['wsl', '-d', WSL_DISTRO, '--', 'pkill', '-f', 'qemu-system-arm'],
                       capture_output=True)
        if self.proc:
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()


# керівні послідовності термінала: CSI (ESC[?2004h) і OSC-посилання gcc (ESC]8;;url ESC\)
ANSI = re.compile(r'\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)')


def _strip_telnet(data):
    """Прибирає службові послідовності telnet (IAC ...).

    Повертає (дані, залишок): незавершену послідовність у кінці буфера
    залишає до наступного прийому, бо UART віддає байти дрібними порціями.
    """
    out, i = bytearray(), 0
    while i < len(data):
        b = data[i]
        if b != 0xFF:
            out.append(b)
            i += 1
            continue
        if i + 1 >= len(data):
            break
        cmd = data[i + 1]
        if cmd == 0xFF:
            out.append(0xFF)
            i += 2
        elif cmd == 0xFA:                                    # SB ... IAC SE
            end = data.find(b'\xff\xf0', i + 2)
            if end < 0:
                break
            i = end + 2
        elif 0xFB <= cmd <= 0xFE:                            # WILL/WONT/DO/DONT опція
            if i + 2 >= len(data):
                break
            i += 3
        else:
            i += 2
    return bytes(out), data[i:]


class Console:
    """Консоль UART: надсилає команди й чекає на результат."""

    def __init__(self, transcript_path=None):
        self.sock = socket.create_connection((HOST, UART_PORT), timeout=5)
        self.sock.settimeout(0.2)
        self.text = ''
        self.pos = 0
        self.n = 0
        self.pending = b''
        self.esc_tail = ''
        # UTF-8 декодується потоком: кирилична літера може прийти двома порціями
        self.decoder = codecs.getincrementaldecoder('utf-8')('replace')
        self.transcript = open(transcript_path, 'w', encoding='utf-8') if transcript_path else None

    def _pump(self):
        try:
            data = self.sock.recv(65536)
        except socket.timeout:
            return
        if not data:
            raise RuntimeError('консоль закрилася')
        clean, self.pending = _strip_telnet(self.pending + data)
        chunk = self.esc_tail + self.decoder.decode(clean)
        # незавершену керівну послідовність (ESC[?2004 без літери) притримуємо до наступної порції
        last_end = 0
        for m in ANSI.finditer(chunk):
            last_end = m.end()
        esc = chunk.find('\x1b', last_end)    # ESC після останньої повної послідовності
        if esc >= 0:
            chunk, self.esc_tail = chunk[:esc], chunk[esc:]
        else:
            self.esc_tail = ''
        chunk = ANSI.sub('', chunk).replace('\r\n', '\n').replace('\r', '')
        self.text += chunk
        if self.transcript:
            self.transcript.write(chunk)
            self.transcript.flush()

    def send(self, line):
        self.sock.sendall(line.encode('utf-8') + b'\r')

    def wait(self, pattern, timeout):
        rx = re.compile(pattern) if isinstance(pattern, str) else pattern
        t0 = time.time()
        while True:
            m = rx.search(self.text, self.pos)
            if m:
                self.pos = m.end()
                return m
            if time.time() - t0 > timeout:
                raise TimeoutError('не дочекалися «%s» за %d с; кінець виводу:\n%s'
                                   % (rx.pattern, timeout, self.text[-600:]))
            self._pump()

    def wait_prompt(self, timeout=180):
        """Чекає запрошення root@de1soclinux, раз на кілька секунд натискаючи Enter."""
        t0 = time.time()
        while time.time() - t0 < timeout:
            self.send('')
            try:
                return self.wait(PROMPT, 4)
            except TimeoutError:
                continue
        raise TimeoutError('запрошення оболонки не з’явилося за %d с' % timeout)

    def run(self, cmd, timeout=120):
        """Виконує команду; повертає (код завершення, вивід без рядка команди)."""
        self.n += 1
        mark = '__RC%d__' % self.n
        self.send('%s; echo %s$?' % (cmd, mark))
        m = self.wait(re.escape(mark) + r'(\d+)', timeout)
        out = self.text[:m.start()]
        echo = out.rfind(mark + '$?')
        out = out[echo + len(mark) + 2:] if echo >= 0 else out
        self.wait(PROMPT, 10)
        return int(m.group(1)), out.strip('\n')

    def close(self):
        self.sock.close()
        if self.transcript:
            self.transcript.close()


class Fpga:
    """Порт панелі: журнал змін LEDR/HEX з часом приходу й натискання кнопок."""

    def __init__(self):
        self.sock = socket.create_connection((HOST, FPGA_PORT), timeout=5)
        self.sock.settimeout(None)      # поки Linux вантажиться, порт мовчить довше за 5 с
        self.events = []
        self.state = {'LEDR': 0, 'HEX': (0, 0), 'IRQ': 0, 'EDGE': 0, 'MASK': 0}
        self.lock = threading.Lock()
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        buf = b''
        while True:
            try:
                data = self.sock.recv(4096)
            except OSError:
                return
            if not data:
                return
            buf += data
            while b'\n' in buf:
                line, buf = buf.split(b'\n', 1)
                self._apply(line.decode('ascii', 'replace').strip(), time.time())

    def _apply(self, line, t):
        p = line.split()
        with self.lock:
            if p[:1] == ['LEDR']:
                self.state['LEDR'] = int(p[1], 16)
            elif p[:1] == ['HEX']:
                self.state['HEX'] = (int(p[1], 16), int(p[2], 16))
            elif p[:1] == ['IRQ']:
                self.state['IRQ'] = int(p[1])
            elif p[:1] == ['KEYS']:
                self.state['EDGE'], self.state['MASK'] = int(p[3], 16), int(p[5], 16)
            self.events.append((t, line))

    def mark(self):
        with self.lock:
            return len(self.events)

    def events_since(self, mark, kind=None):
        with self.lock:
            ev = self.events[mark:]
        return [(t, l) for t, l in ev if kind is None or l.startswith(kind + ' ')]

    def ledr(self):
        with self.lock:
            return self.state['LEDR']

    def hex_text(self):
        """Що видно на HEX5..HEX0 (пробіл — погашена цифра, ? — не цифра)."""
        with self.lock:
            lo, hi = self.state['HEX']
        digits = [(lo >> (8 * i)) & 0x7F for i in range(4)] + [(hi >> (8 * i)) & 0x7F for i in range(2)]
        return ''.join(SEG7.get(d, '?') for d in reversed(digits))

    def press(self, mask, hold=0.15, gap=0.25):
        self.sock.sendall(b'KEY %x\n' % mask)
        time.sleep(hold)
        self.sock.sendall(b'KEY 0\n')
        time.sleep(gap)

    def wait_for(self, predicate, timeout=5.0):
        t0 = time.time()
        while time.time() - t0 < timeout:
            if predicate():
                return True
            time.sleep(0.02)
        return predicate()

    def close(self):
        self.sock.close()


def _is_elf(path):
    with open(path, 'rb') as f:
        return f.read(4) == b'\x7fELF'


class Vga:
    """Порт монітора VGA (127.0.0.1:5557): кадри буфера пікселів і символьного буфера."""

    W, H, TEXT_W, TEXT_H = 320, 240, 80, 60

    def __init__(self):
        self.sock = socket.create_connection((HOST, VGA_PORT), timeout=5)
        self.sock.settimeout(None)
        self.lock = threading.Lock()
        self.pixels = bytearray(self.W * self.H * 2)
        self.text = [b' ' * self.TEXT_W for _ in range(self.TEXT_H)]
        self.frames = 0
        self.done = (bytes(self.pixels), list(self.text), 0)
        threading.Thread(target=self._reader, daemon=True).start()

    def _exact(self, n):
        data = bytearray()
        while len(data) < n:
            chunk = self.sock.recv(n - len(data))
            if not chunk:
                raise ConnectionError
            data += chunk
        return bytes(data)

    def _reader(self):
        try:
            while True:
                kind = self._exact(1)
                if kind == b'R':
                    y, n = struct.unpack('<HH', self._exact(4))
                    data = self._exact(n * self.W * 2)
                    with self.lock:
                        self.pixels[y * self.W * 2:(y + n) * self.W * 2] = data
                elif kind == b'T':
                    y = self._exact(1)[0]
                    row = self._exact(self.TEXT_W)
                    with self.lock:
                        self.text[y] = row
                elif kind == b'E':
                    with self.lock:
                        self.frames += 1
                        self.done = (bytes(self.pixels), list(self.text), self.frames)
                else:
                    return
        except (OSError, ConnectionError):
            return

    def snapshot(self):
        """Останній повний кадр: (пікселі RGB565 little-endian, рядки символів, номер кадру)"""
        with self.lock:
            pixels, text, n = self.done
        return pixels, [r.decode('ascii', 'replace') for r in text], n

    def wait_frames(self, n=1, timeout=5.0):
        with self.lock:
            target = self.frames + n
        t0 = time.time()
        while time.time() - t0 < timeout:
            with self.lock:
                if self.frames >= target:
                    return True
            time.sleep(0.02)
        return False

    @staticmethod
    def count(pixels, color):
        px = array('H')
        px.frombytes(pixels)
        return px.count(color)

    @classmethod
    def to_image(cls, pixels, text, scale=2):
        """Кадр як на моніторі: 640 x 480, символи 8 x 8 поверх зображення (потрібен Pillow)."""
        from PIL import Image, ImageDraw, ImageFont
        px = array('H')
        px.frombytes(pixels)
        rgb = bytearray()
        for v in px:
            r, g, b = (v >> 11) & 31, (v >> 5) & 63, v & 31
            rgb += bytes(((r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)))
        img = Image.frombytes('RGB', (cls.W, cls.H), bytes(rgb)).resize(
            (cls.W * scale, cls.H * scale), Image.NEAREST)
        draw = ImageDraw.Draw(img)
        try:
            font = ImageFont.truetype('consolab.ttf', 10)
        except OSError:
            font = ImageFont.load_default()
        for y, row in enumerate(text):
            for x, ch in enumerate(row):
                if ch not in ' \x00':
                    draw.text((x * 8 + 4, y * 8 + 4), ch, fill='white', font=font, anchor='mm')
        return img

    def close(self):
        self.sock.close()


def upload(local_dir, remote_dir, password='password'):
    """Копіює теку на «плату» через SFTP (як FileZilla). Повертає кількість файлів."""
    import paramiko
    t = paramiko.Transport((HOST, SSH_PORT))
    t.connect(username='root', password=password)
    sftp = paramiko.SFTPClient.from_transport(t)
    count = 0
    for root, dirs, files in os.walk(local_dir):
        rel = os.path.relpath(root, local_dir).replace('\\', '/')
        rdir = remote_dir if rel == '.' else remote_dir + '/' + rel
        try:
            sftp.stat(rdir)
        except IOError:
            sftp.mkdir(rdir)
        for f in files:
            if f.endswith(('.ko', '.o', '.cmd', '.symvers', '.order', '.mod', '.mod.c')) or _is_elf(os.path.join(root, f)):
                continue                    # зібране на «платі» не передаємо назад
            sftp.put(os.path.join(root, f), rdir + '/' + f)
            count += 1
    sftp.close()
    t.close()
    return count


def wait_ssh(timeout=120):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if port_open(SSH_PORT):
            try:
                import paramiko
                t = paramiko.Transport((HOST, SSH_PORT))
                t.banner_timeout = 5
                t.connect(username='root', password='password')
                t.close()
                return time.time() - t0
            except Exception:
                pass
        time.sleep(1)
    raise TimeoutError('SSH не відповів за %d с' % timeout)
