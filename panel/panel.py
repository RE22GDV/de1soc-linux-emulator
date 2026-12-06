# -*- coding: utf-8 -*-
"""Панель плати DE1-SoC для емулятора QEMU.

Показує те, що програма на «платі» записує в порти ПЛІС за мостом Lightweight
HPS-to-FPGA (LEDR, HEX5..HEX0), і передає в емулятор стан перемикачів SW і
кнопок KEY. Кнопка KEY натиснута, доки натиснута кнопка миші (або клавіша 0-3).

З'єднання — TCP 127.0.0.1:5556 (chardev «fpga» у QEMU), текстові рядки:
    від емулятора: LEDR 3ff | HEX 3f065b4f 6d66 | SW 200 | KEYS 1 EDGE 1 MASK f | IRQ 1
    до емулятора:  KEY 1 | SW 200 | STATE
Запуск: python panel.py [порт]
"""
import queue
import socket
import sys
import threading
import time
import tkinter as tk

HOST = '127.0.0.1'
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 5556
RECONNECT_S = 1.0
POLL_MS = 25

BOARD = '#123a5c'
BOARD_DARK = '#0b2740'
TEXT = '#e8eef5'
MUTED = '#8fa6bd'
SEG_ON = '#ff2a1a'
SEG_OFF = '#3a1d1d'
LED_ON = '#ff3b2f'
LED_OFF = '#4a2626'
KEY_UP = '#2f6fb5'
KEY_DOWN = '#173e69'

# Сегменти a..g: (x1, y1, x2, y2) у сітці цифри 36x60
SEGMENTS = [
    (6, 3, 30, 3), (31, 6, 31, 28), (31, 33, 31, 55), (6, 58, 30, 58),
    (5, 33, 5, 55), (5, 6, 5, 28), (6, 30.5, 30, 30.5),
]


class Link:
    """TCP-з'єднання з емулятором у фоновому потоці, з перепідключенням."""

    def __init__(self, inbox):
        self.inbox = inbox
        self.sock = None
        self.lock = threading.Lock()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            try:
                s = socket.create_connection((HOST, PORT), timeout=2)
                s.settimeout(None)
            except OSError:
                self.inbox.put(('link', False))
                time.sleep(RECONNECT_S)
                continue
            with self.lock:
                self.sock = s
            self.inbox.put(('link', True))
            buf = b''
            try:
                while True:
                    data = s.recv(4096)
                    if not data:
                        break
                    buf += data
                    while b'\n' in buf:
                        line, buf = buf.split(b'\n', 1)
                        self.inbox.put(('line', line.decode('utf-8', 'replace').strip()))
            except OSError:
                pass
            with self.lock:
                self.sock = None
            s.close()
            self.inbox.put(('link', False))
            time.sleep(RECONNECT_S)

    def send(self, text):
        with self.lock:
            if self.sock is None:
                return
            try:
                self.sock.sendall((text + '\n').encode('ascii'))
            except OSError:
                pass


class Panel:
    def __init__(self, root):
        self.root = root
        self.inbox = queue.Queue()
        self.link = Link(self.inbox)
        self.ledr = 0
        self.hex = [0] * 6
        self.sw = 0
        self.keys_down = 0
        self.edge = 0
        self.mask = 0
        self.irq = False

        root.title('DE1-SoC — панель емулятора')
        root.configure(bg=BOARD)
        root.resizable(False, False)
        self.c = tk.Canvas(root, width=860, height=430, bg=BOARD, highlightthickness=0)
        self.c.pack()
        self._draw_static()
        self._draw_hex()
        self._draw_leds()
        self._draw_switches()
        self._draw_keys()
        self._bind_keyboard()
        self.redraw()
        root.after(POLL_MS, self.poll)

    # --- побудова ---------------------------------------------------------
    def _draw_static(self):
        c = self.c
        c.create_rectangle(10, 10, 850, 420, outline='#2c5a85', width=2, fill=BOARD)
        c.create_text(30, 36, text='DE1-SoC', anchor='w', fill=TEXT, font=('Segoe UI', 20, 'bold'))
        c.create_text(170, 38, text='емулятор QEMU · міст LW 0xFF200000', anchor='w',
                      fill=MUTED, font=('Segoe UI', 11))
        self.status = c.create_text(830, 30, text='', anchor='e', fill=MUTED, font=('Segoe UI', 10))
        self.irq_lamp = c.create_oval(756, 45, 770, 59, outline='#000', fill=LED_OFF)
        c.create_text(776, 52, text='IRQ 73', anchor='w', fill=MUTED, font=('Segoe UI', 10))
        self.regs = c.create_text(30, 402, text='', anchor='w', fill=MUTED, font=('Consolas', 10))

    def _draw_hex(self):
        self.seg_items = []
        x0, y0 = 60, 80
        for i in range(6):                         # зліва HEX5, справа HEX0
            n = 5 - i
            x = x0 + i * 62
            self.c.create_rectangle(x - 8, y0 - 8, x + 44, y0 + 70, fill='#111', outline='#000')
            items = []
            for (a, b, cc, d) in SEGMENTS:
                items.append(self.c.create_line(x + a, y0 + b, x + cc, y0 + d, width=5,
                                                capstyle='round', fill=SEG_OFF))
            self.seg_items.append((n, items))
            self.c.create_text(x + 18, y0 + 84, text='HEX%d' % n, fill=MUTED, font=('Segoe UI', 9))

    def _draw_leds(self):
        self.led_items = []
        x0, y0 = 60, 205
        for i in range(10):                        # зліва LEDR9, справа LEDR0
            n = 9 - i
            x = x0 + i * 52
            item = self.c.create_rectangle(x, y0, x + 22, y0 + 12, fill=LED_OFF, outline='#000')
            self.led_items.append((n, item))
            self.c.create_text(x + 11, y0 + 26, text='LEDR%d' % n, fill=MUTED, font=('Segoe UI', 8))

    def _draw_switches(self):
        self.sw_items = []
        x0, y0 = 60, 275
        for i in range(10):
            n = 9 - i
            x = x0 + i * 52
            body = self.c.create_rectangle(x, y0, x + 22, y0 + 52, fill='#1b1b1b', outline='#000')
            knob = self.c.create_rectangle(x + 3, y0 + 28, x + 19, y0 + 49, fill='#c9c9c9', outline='#666')
            self.sw_items.append((n, knob, x, y0))
            for it in (body, knob):
                self.c.tag_bind(it, '<Button-1>', lambda e, n=n: self.toggle_sw(n))
            self.c.create_text(x + 11, y0 + 66, text='SW%d' % n, fill=MUTED, font=('Segoe UI', 8))

    def _draw_keys(self):
        self.key_items = []
        x0, y0 = 600, 280
        for i in range(4):                         # зліва KEY3, справа KEY0
            n = 3 - i
            x = x0 + i * 62
            self.c.create_rectangle(x - 4, y0 - 4, x + 44, y0 + 44, fill='#1b1b1b', outline='#000')
            btn = self.c.create_oval(x + 4, y0 + 4, x + 36, y0 + 36, fill=KEY_UP, outline='#0c2440', width=2)
            self.key_items.append((n, btn))
            self.c.tag_bind(btn, '<ButtonPress-1>', lambda e, n=n: self.set_key(n, True))
            self.c.tag_bind(btn, '<ButtonRelease-1>', lambda e, n=n: self.set_key(n, False))
            self.c.create_text(x + 20, y0 + 60, text='KEY%d' % n, fill=MUTED, font=('Segoe UI', 9))
        self.c.create_text(724, 365, text='клавіші 0-3 теж натискають KEY0-KEY3',
                           fill=MUTED, font=('Segoe UI', 8))

    def _bind_keyboard(self):
        for n in range(4):
            self.root.bind('<KeyPress-%d>' % n, lambda e, n=n: self.set_key(n, True))
            self.root.bind('<KeyRelease-%d>' % n, lambda e, n=n: self.set_key(n, False))

    # --- дії --------------------------------------------------------------
    def set_key(self, n, down):
        new = self.keys_down | (1 << n) if down else self.keys_down & ~(1 << n)
        if new != self.keys_down:
            self.keys_down = new
            self.link.send('KEY %x' % new)
            self.redraw()

    def toggle_sw(self, n):
        self.sw ^= 1 << n
        self.link.send('SW %x' % self.sw)
        self.redraw()

    # --- прийом -----------------------------------------------------------
    def poll(self):
        changed = False
        while True:
            try:
                kind, val = self.inbox.get_nowait()
            except queue.Empty:
                break
            changed = True
            if kind == 'link':
                self.c.itemconfigure(self.status,
                                     text='з’єднано з емулятором' if val else
                                     'очікування емулятора (127.0.0.1:%d)…' % PORT,
                                     fill='#7fd17f' if val else MUTED)
                if val:
                    self.link.send('STATE')
                    if self.sw:
                        self.link.send('SW %x' % self.sw)
            else:
                self._apply(val)
        if changed:
            self.redraw()
        self.root.after(POLL_MS, self.poll)

    def _apply(self, line):
        p = line.split()
        try:
            if p[0] == 'LEDR':
                self.ledr = int(p[1], 16)
            elif p[0] == 'HEX':
                lo, hi = int(p[1], 16), int(p[2], 16)
                self.hex = [(lo >> (8 * i)) & 0x7F for i in range(4)] + \
                           [(hi >> (8 * i)) & 0x7F for i in range(2)]
            elif p[0] == 'SW':
                self.sw = int(p[1], 16)
            elif p[0] == 'KEYS':
                self.edge, self.mask = int(p[3], 16), int(p[5], 16)
            elif p[0] == 'IRQ':
                self.irq = p[1] == '1'
        except (IndexError, ValueError):
            pass

    # --- малювання --------------------------------------------------------
    def redraw(self):
        c = self.c
        for n, items in self.seg_items:
            v = self.hex[n]
            for s, it in enumerate(items):
                c.itemconfigure(it, fill=SEG_ON if v >> s & 1 else SEG_OFF)
        for n, it in self.led_items:
            c.itemconfigure(it, fill=LED_ON if self.ledr >> n & 1 else LED_OFF)
        for n, knob, x, y0 in self.sw_items:
            up = self.sw >> n & 1
            c.coords(knob, x + 3, y0 + (3 if up else 28), x + 19, y0 + (24 if up else 49))
        for n, btn in self.key_items:
            c.itemconfigure(btn, fill=KEY_DOWN if self.keys_down >> n & 1 else KEY_UP)
        c.itemconfigure(self.irq_lamp, fill=LED_ON if self.irq else LED_OFF)
        hex30 = sum(self.hex[i] << (8 * i) for i in range(4))
        hex54 = sum(self.hex[4 + i] << (8 * i) for i in range(2))
        c.itemconfigure(self.regs, text=(
            'LEDR=0x%03X  HEX3-0=0x%08X  HEX5-4=0x%04X  SW=0x%03X  KEY=0x%X  '
            'Interruptmask=0x%X  Edgecapture=0x%X'
            % (self.ledr, hex30, hex54, self.sw, self.keys_down, self.mask, self.edge)))


def main():
    root = tk.Tk()
    Panel(root)
    root.mainloop()


if __name__ == '__main__':
    main()
