# -*- coding: utf-8 -*-
"""Монітор VGA плати DE1-SoC для емулятора QEMU.

Показує те, що виводить відеовихід системи DE1-SoC Computer: передній буфер
пікселів 320 x 240 (RGB 5-6-5), розтягнутий до 640 x 480, і поверх нього
символьний буфер 80 x 60 (клітинка 8 x 8 пікселів екрана, пробіл прозорий).

З'єднання — TCP 127.0.0.1:5557 (chardev «vga» у QEMU), двійкові записи:
    'R' y:u16 n:u16 + n рядків по 640 байтів   рядки пікселів, що змінилися
    'T' y:u8 + 80 байтів                        рядок символьного буфера
    'E'                                         кінець кадру
Запуск: python vga_monitor.py [порт]
"""
import socket
import struct
import sys
import threading
import time
import tkinter as tk
from array import array

HOST = '127.0.0.1'
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 5557
RECONNECT_S = 1.0
POLL_MS = 30
W, H = 320, 240                 # буфер пікселів
SCALE = 2                       # на екрані 640 x 480
TEXT_W, TEXT_H, CELL = 80, 60, 8
ROW_BYTES = W * 2

BG = '#0b2740'
TEXT = '#e8eef5'
MUTED = '#8fa6bd'


def make_lut():
    """RGB 5-6-5 -> три байти RGB 8-8-8 (старші біти повторюються в молодших)."""
    lut = []
    for v in range(65536):
        r, g, b = (v >> 11) & 31, (v >> 5) & 63, v & 31
        lut.append(bytes(((r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2))))
    return lut


class Frame:
    """Стан екрана, який наповнює потік прийому."""

    def __init__(self):
        self.lock = threading.Lock()
        self.rgb = bytearray(W * H * 3)
        self.text = [b' ' * TEXT_W for _ in range(TEXT_H)]
        self.text_dirty = set()
        self.pixels_dirty = False
        self.frames = 0
        self.link = False


class Receiver:
    def __init__(self, frame):
        self.frame = frame
        self.lut = make_lut()
        threading.Thread(target=self._run, daemon=True).start()

    def _recv_exact(self, s, n):
        data = bytearray()
        while len(data) < n:
            chunk = s.recv(n - len(data))
            if not chunk:
                raise ConnectionError
            data += chunk
        return bytes(data)

    def _rows(self, y, n, data):
        lut = self.lut
        f = self.frame
        with f.lock:
            for i in range(n):
                px = array('H')
                px.frombytes(data[i * ROW_BYTES:(i + 1) * ROW_BYTES])
                if sys.byteorder != 'little':
                    px.byteswap()
                start = (y + i) * W * 3
                f.rgb[start:start + W * 3] = b''.join([lut[v] for v in px])
            f.pixels_dirty = True

    def _session(self, s):
        while True:
            kind = self._recv_exact(s, 1)
            if kind == b'R':
                y, n = struct.unpack('<HH', self._recv_exact(s, 4))
                if y + n > H:
                    raise ConnectionError('рядки поза кадром')
                self._rows(y, n, self._recv_exact(s, n * ROW_BYTES))
            elif kind == b'T':
                y = self._recv_exact(s, 1)[0]
                row = self._recv_exact(s, TEXT_W)
                if y < TEXT_H:
                    with self.frame.lock:
                        self.frame.text[y] = row
                        self.frame.text_dirty.add(y)
            elif kind == b'E':
                with self.frame.lock:
                    self.frame.frames += 1
            else:
                raise ConnectionError('невідомий запис %r' % kind)

    def _run(self):
        while True:
            try:
                s = socket.create_connection((HOST, PORT), timeout=2)
                s.settimeout(None)
            except OSError:
                time.sleep(RECONNECT_S)
                continue
            self.frame.link = True
            try:
                self._session(s)
            except (OSError, ConnectionError):
                pass
            s.close()
            self.frame.link = False
            time.sleep(RECONNECT_S)


class Monitor:
    def __init__(self, root, frame):
        self.root = root
        self.frame = frame
        root.title('DE1-SoC — монітор VGA')
        root.configure(bg=BG)
        root.resizable(False, False)
        self.canvas = tk.Canvas(root, width=W * SCALE, height=H * SCALE, bg='black',
                                highlightthickness=0)
        self.canvas.pack(padx=10, pady=(10, 4))
        self.image_item = self.canvas.create_image(0, 0, anchor='nw')
        self.photo = None
        self.text_items = {y: [] for y in range(TEXT_H)}
        self.status = tk.Label(root, bg=BG, fg=MUTED, font=('Segoe UI', 9), anchor='w')
        self.status.pack(fill='x', padx=10, pady=(0, 8))
        self.font = ('Consolas', -10, 'bold')
        root.after(POLL_MS, self.poll)

    def _draw_text_row(self, y, row):
        for item in self.text_items[y]:
            self.canvas.delete(item)
        items = []
        for x, code in enumerate(row):
            if code in (0, 32):
                continue                        # пробіл і 0 — прозорі
            ch = chr(code) if 32 < code < 127 else '?'
            items.append(self.canvas.create_text(x * CELL + CELL // 2, y * CELL + CELL // 2,
                                                 text=ch, fill='white', font=self.font))
        self.text_items[y] = items

    def poll(self):
        f = self.frame
        with f.lock:
            ppm = None
            if f.pixels_dirty:
                ppm = b'P6 %d %d 255\n' % (W, H) + bytes(f.rgb)
                f.pixels_dirty = False
            rows = {y: f.text[y] for y in f.text_dirty}
            f.text_dirty.clear()
            frames, link = f.frames, f.link
        if ppm is not None:
            small = tk.PhotoImage(data=ppm, format='PPM')
            self.photo = small.zoom(SCALE, SCALE)
            self.canvas.itemconfigure(self.image_item, image=self.photo)
        for y, row in rows.items():
            self._draw_text_row(y, row)
        self.status.configure(
            text='VGA 640 x 480 (буфер пікселів 320 x 240, символи 80 x 60)   %s:%d — %s   кадрів: %d'
                 % (HOST, PORT, 'під’єднано' if link else 'чекаю на емулятор…', frames))
        self.root.after(POLL_MS, self.poll)


def main():
    frame = Frame()
    Receiver(frame)
    root = tk.Tk()
    Monitor(root, frame)
    root.mainloop()


if __name__ == '__main__':
    main()
