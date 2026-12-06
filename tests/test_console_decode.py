# -*- coding: utf-8 -*-
"""Консоль має правильно збирати текст, хоч би як UART порізав потік байтів."""
import codecs
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import emu  # noqa: E402

STREAM = ('\xff\xfb\x01'.encode('latin-1')                     # telnet: IAC WILL ECHO
          + 'a\x1b[?2004hroot@x# Зупинено після 64 кроків \x1b]8;;https://gcc\x1b\\-Wcast'
            '\x1b]8;;\x1b\\ ok\r\n'.encode('utf-8'))
EXPECT = 'aroot@x# Зупинено після 64 кроків -Wcast ok\n'


class FakeSock:
    def __init__(self, data, n):
        self.parts = [data[i:i + n] for i in range(0, len(data), n)]

    def recv(self, _):
        return self.parts.pop(0)


def feed(n):
    c = emu.Console.__new__(emu.Console)
    c.sock = FakeSock(STREAM, n)
    c.text, c.pending, c.esc_tail, c.transcript = '', b'', '', None
    c.decoder = codecs.getincrementaldecoder('utf-8')('replace')
    for _ in range(len(c.sock.parts)):
        c._pump()
    return c.text


class ConsoleDecode(unittest.TestCase):
    def test_any_chunk_size(self):
        for n in range(1, 12):
            with self.subTest(chunk=n):
                self.assertEqual(feed(n), EXPECT)

    def test_whole(self):
        self.assertEqual(feed(len(STREAM)), EXPECT)


if __name__ == '__main__':
    unittest.main()
