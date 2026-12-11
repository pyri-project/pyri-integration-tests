"""A minimal Debug Adapter Protocol client (Content-Length framed JSON over TCP), for tests/test_plugin_debugpy.py"""

import json
import queue
import socket
import threading
import time


class DapClient:
    def __init__(self, host, port, timeout=20):
        deadline = time.monotonic() + timeout
        while True:
            try:
                self.sock = socket.create_connection((host, port), timeout=2)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.2)
        self.sock.settimeout(None)
        self.seq = 0
        self.msgs = queue.Queue()
        self.log = []
        self._buf = b""
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        f = self.sock.makefile("rb")
        try:
            while True:
                headers = {}
                while True:
                    line = f.readline()
                    if not line:
                        return
                    line = line.strip()
                    if not line:
                        break
                    k, v = line.decode().split(":", 1)
                    headers[k.strip().lower()] = v.strip()
                body = f.read(int(headers["content-length"]))
                msg = json.loads(body)
                self.log.append(msg)
                self.msgs.put(msg)
        except OSError:
            return

    def send(self, command, arguments=None):
        self.seq += 1
        msg = {"seq": self.seq, "type": "request", "command": command, "arguments": arguments or {}}
        data = json.dumps(msg).encode()
        self.sock.sendall(b"Content-Length: %d\r\n\r\n" % len(data) + data)
        return self.seq

    def wait(self, pred, timeout=20):
        deadline = time.monotonic() + timeout
        pending = []
        try:
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError("DAP wait timed out")
                try:
                    m = self.msgs.get(timeout=left)
                except queue.Empty:
                    raise TimeoutError("DAP wait timed out") from None
                if pred(m):
                    return m
                pending.append(m)
        finally:
            for m in pending:
                self.msgs.put(m)

    def request(self, command, arguments=None, timeout=20):
        s = self.send(command, arguments)
        r = self.wait(lambda m: m.get("type") == "response" and m.get("request_seq") == s, timeout)
        if not r.get("success"):
            raise RuntimeError(f"{command} failed: {r.get('message')}")
        return r.get("body", {})

    def event(self, name, timeout=20):
        return self.wait(lambda m: m.get("type") == "event" and m.get("event") == name, timeout)

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass
