"""Local control channel so the TUI (or scripts) can attach to the background daemon.

JSON lines over TCP on 127.0.0.1, guarded by a random token stored in the user's config folder.
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import socketserver
import threading
from typing import Any, Callable, Iterator

from heyagent import paths
from heyagent.events import EventBus


class _Handler(socketserver.StreamRequestHandler):
    server: "ControlServer"

    def handle(self) -> None:
        srv = self.server
        lock = threading.Lock()

        def send(obj: dict[str, Any]) -> None:
            data = (json.dumps(obj, default=str) + "\n").encode()
            with lock:
                self.wfile.write(data)
                self.wfile.flush()

        try:
            first = json.loads(self.rfile.readline().decode() or "{}")
        except json.JSONDecodeError:
            return
        if first.get("token") != srv.token:
            send({"type": "error", "message": "bad token"})
            return
        from heyagent import __version__

        send({"type": "hello", "pid": os.getpid(), "version": __version__, **srv.snapshot()})
        for ev in list(srv.bus.history)[-80:]:
            send({**ev, "replay": True})

        def forward(ev: dict[str, Any]) -> None:
            try:
                send(ev)
            except OSError:
                pass

        unsubscribe = srv.bus.subscribe(forward)
        try:
            for line in self.rfile:
                try:
                    cmd = json.loads(line.decode())
                except json.JSONDecodeError:
                    continue
                if isinstance(cmd, dict):
                    srv.on_command(cmd)
        except OSError:
            pass
        finally:
            unsubscribe()


class ControlServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address) -> None:  # noqa: ANN001
        # Clients (like `heyagent status`) hang up abruptly; that's not an error worth logging.
        pass

    def __init__(self, bus: EventBus, on_command: Callable[[dict[str, Any]], None],
                 snapshot: Callable[[], dict[str, Any]], port: int = 0) -> None:
        self.bus = bus
        self.on_command = on_command
        self.snapshot = snapshot
        self.token = secrets.token_hex(16)
        try:
            super().__init__(("127.0.0.1", port), _Handler)
        except OSError:
            super().__init__(("127.0.0.1", 0), _Handler)  # port busy: pick any free one
        self.port = self.server_address[1]

    def start(self) -> None:
        threading.Thread(target=self.serve_forever, daemon=True, name="control").start()
        paths.control_path().write_text(
            json.dumps({"port": self.port, "token": self.token, "pid": os.getpid()}), encoding="utf-8"
        )

    def close(self) -> None:
        try:
            info = json.loads(paths.control_path().read_text(encoding="utf-8"))
            if info.get("pid") == os.getpid():
                paths.control_path().unlink(missing_ok=True)
        except (OSError, json.JSONDecodeError):
            pass
        self.shutdown()
        self.server_close()


class ControlClient:
    def __init__(self, timeout: float = 2.0) -> None:
        info = json.loads(paths.control_path().read_text(encoding="utf-8"))
        self.sock = socket.create_connection(("127.0.0.1", int(info["port"])), timeout=timeout)
        self.sock.settimeout(None)
        self.file = self.sock.makefile("rwb")
        self.send({"token": info["token"]})
        self.hello = json.loads(self.file.readline().decode() or "{}")
        if self.hello.get("type") != "hello":
            raise ConnectionError(self.hello.get("message", "daemon refused the connection"))

    def send(self, obj: dict[str, Any]) -> None:
        self.file.write((json.dumps(obj) + "\n").encode())
        self.file.flush()

    def events(self) -> Iterator[dict[str, Any]]:
        for line in self.file:
            try:
                yield json.loads(line.decode())
            except json.JSONDecodeError:
                continue

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def daemon_running() -> bool:
    try:
        c = ControlClient(timeout=1.0)
    except (OSError, ValueError, ConnectionError, json.JSONDecodeError):
        return False
    c.close()
    return True
