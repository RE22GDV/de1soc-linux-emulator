# -*- coding: utf-8 -*-
"""Перевірка емулятора справжніми клієнтами PuTTY: plink (Telnet, як вікно PuTTY)
і psftp (SFTP — на тому ж рушії працює FileZilla).
    python tests/check_real_clients.py
"""
import base64
import hashlib
import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import emu  # noqa: E402

PUTTY = r'C:\Program Files\PuTTY'


def host_key_fingerprint():
    import paramiko
    t = paramiko.Transport((emu.HOST, emu.SSH_PORT))
    t.start_client(timeout=10)
    key = t.get_remote_server_key()
    t.close()
    return '%s SHA256:%s' % (key.get_name(), base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip('='))


def main():
    e = emu.Emulator(snapshot=True)
    e.start()
    ok = True
    try:
        emu.wait_ssh(240)                       # SSH піднімається вже після входу root на консолі
        time.sleep(3)
        # plink у режимі Telnet — той самий протокол, що й вікно PuTTY з типом Telnet
        # сеанс Telnet сам не закінчується: надсилаємо команди, чекаємо й закриваємо plink
        p = subprocess.Popen([os.path.join(PUTTY, 'plink.exe'), '-telnet', '-P', str(emu.UART_PORT), emu.HOST],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        p.stdin.write(b'\r\nuname -srm\r\necho PLINK_OK_$((6*7))\r\n')
        p.stdin.flush()
        time.sleep(8)
        p.kill()
        out = p.communicate()[0].decode('utf-8', 'replace')
        tel = 'armv7l' in out and 'PLINK_OK_42' in out
        ok &= tel
        print('%s  PuTTY (plink -telnet 127.0.0.1:5555): %s' % ('OK' if tel else 'НІ',
              'uname і echo виконано' if tel else out[-300:]))

        fp = host_key_fingerprint()
        with tempfile.TemporaryDirectory() as d:
            local = os.path.join(d, 'hello_from_windows.txt')
            with open(local, 'w', encoding='ascii') as f:
                f.write('passed through psftp\n')
            script = os.path.join(d, 'cmds.txt')
            with open(script, 'w', encoding='ascii') as f:
                f.write('put "%s" /root/hello_from_windows.txt\nls /root\nquit\n' % local)
            p = subprocess.run([os.path.join(PUTTY, 'psftp.exe'), '-batch', '-hostkey', fp, '-P', str(emu.SSH_PORT),
                                '-l', 'root', '-pw', 'password', emu.HOST, '-b', script],
                               capture_output=True, timeout=60)
        out = (p.stdout + p.stderr).decode('utf-8', 'replace')
        sftp = p.returncode == 0 and 'hello_from_windows.txt' in out
        ok &= sftp
        print('%s  SFTP (psftp 127.0.0.1:2222, root / password): %s' % ('OK' if sftp else 'НІ',
              'файл передано й видно в /root' if sftp else out[-400:]))
    finally:
        e.stop()
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
