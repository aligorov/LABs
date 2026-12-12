"""One interactive client per QEMU serial socket, independent of RouterOS networking."""

import base64
import secrets
import socket
import threading
import time


class SerialSession:
    def __init__(self, path):
        self.token = secrets.token_urlsafe(24)
        self.used = time.monotonic()
        self.lock = threading.Lock()
        self.socket = socket.socket(socket.AF_UNIX)
        self.socket.settimeout(0.35)
        self.closed = False
        try:
            self.socket.connect(str(path))
        except OSError:
            self.socket.close()
            raise

    def exchange(self, incoming):
        with self.lock:
            self.used = time.monotonic()
            if self.closed:
                return {'output': '', 'closed': True}
            try:
                if incoming:
                    self.socket.sendall(incoming)
                output = self.socket.recv(32768)
                if not output:
                    self.close()
            except TimeoutError:
                output = b''
            except OSError:
                self.close()
                output = b''
            return {'output': base64.b64encode(output).decode('ascii'), 'closed': self.closed}

    def close(self):
        if not self.closed:
            self.closed = True
            try:
                self.socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.socket.close()
