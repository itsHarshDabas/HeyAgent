"""The web server behind the HeyAgent page. It runs inside the daemon and only answers this computer.

Whoever can use the page can type to your coding agents and approve what they do, so being on
127.0.0.1 is not protection enough: every website you visit, and every other user of this computer,
can reach that address too. Three things keep them out:

  - the API wants a key, which only the page in your browser and your own config folder know
  - a browser gets the key by trading in a link from `heyagent web`, which works once and not for long
  - requests that carry another site's name are refused (DNS rebinding, cross-site requests)
"""

from __future__ import annotations

import json
import os
import queue
import secrets
import socketserver
import threading
import time
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from heyagent import __version__, paths
from heyagent.bubble.icons import ICONS
from heyagent.events import EventBus

DEFAULT_PORT = 4392  # H-E-Y-A on a phone's keypad
PORTS_TO_TRY = 10  # the port and the ones after it, when another program has it

HISTORY = 200  # past events a page gets when it opens
MAX_BACKLOG = 2000  # unread events before a page that stopped reading is let go
LEVEL_BACKLOG = 20  # loudness readings are only worth sending to a page that keeps up
HEARTBEAT_S = 10.0
SOCKET_TIMEOUT_S = 30.0
MAX_BODY = 256 * 1024
CODE_LIFETIME_S = 120.0
# A browser opens at most six connections to one address and every open page holds one, so a seventh
# page would hang and its buttons with it. The page that was opened first gives up its place.
MAX_PAGES = 4

STATIC = Path(__file__).parent / "static"
FILES = {
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/bubble.js": ("bubble.js", "text/javascript; charset=utf-8"),
    "/chat.js": ("chat.js", "text/javascript; charset=utf-8"),
    "/link.js": ("link.js", "text/javascript; charset=utf-8"),
    "/whatsapp.js": ("whatsapp.js", "text/javascript; charset=utf-8"),
    "/model.js": ("model.js", "text/javascript; charset=utf-8"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
    "/favicon-ask.svg": ("favicon-ask.svg", "image/svg+xml"),
    "/favicon.ico": ("favicon.ico", "image/x-icon"),
    "/icon-192.png": ("icon-192.png", "image/png"),
    "/icon-512.png": ("icon-512.png", "image/png"),
    "/fonts/onest.woff2": ("fonts/onest.woff2", "font/woff2"),
    "/fonts/jetbrains-mono.woff2": ("fonts/jetbrains-mono.woff2", "font/woff2"),
}
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
                               "font-src 'self'; connect-src 'self'; manifest-src 'self'; base-uri 'none'; "
                               "form-action 'none'; frame-ancestors 'none'",
    "X-Frame-Options": "DENY",  # nobody may lay an invisible "Allow" button under your mouse
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
}

# Icons only the page needs. The agents' icons and the call buttons are the bubble's own.
PAGE_ICONS = {
    "send": '<path d="M12 19.5V5M5.5 11.2L12 4.7l6.5 6.5" fill="none" stroke="{ink}" stroke-width="2.4" '
            'stroke-linecap="round" stroke-linejoin="round"/>',
    "voice": '<path d="M4 10v4M8 6.5v11M12 3.5v17M16 7.5v9M20 10.5v3" fill="none" stroke="{ink}" stroke-width="2.2" '
             'stroke-linecap="round"/>',
    "play": '<path d="M8 5.6v12.8c0 .8.9 1.3 1.6.8l9.2-6.4c.6-.4.6-1.2 0-1.6L9.6 4.8C8.9 4.3 8 4.8 8 5.6z" '
            'fill="{ink}"/>',
    "new": '<path d="M12 5v14M5 12h14" fill="none" stroke="{ink}" stroke-width="2.4" stroke-linecap="round"/>',
    "copy": '<rect x="8.5" y="8.5" width="11" height="11" rx="2.6" fill="none" stroke="{ink}" stroke-width="2"/>'
            '<path d="M5.7 15.3A2.2 2.2 0 0 1 4.5 13.3V6.7a2.2 2.2 0 0 1 2.2-2.2h6.6c.9 0 1.6.5 2 1.2" fill="none" '
            'stroke="{ink}" stroke-width="2" stroke-linecap="round"/>',
    "help": '<path d="M8.7 9a3.4 3.4 0 1 1 5.2 2.9c-1.2.8-1.9 1.5-1.9 2.9" fill="none" stroke="{ink}" '
            'stroke-width="2.2" stroke-linecap="round"/><circle cx="12" cy="18.6" r="1.4" fill="{ink}"/>',
    "alert": '<path d="M12 6.5v7" fill="none" stroke="{ink}" stroke-width="2.4" stroke-linecap="round"/>'
             '<circle cx="12" cy="17.6" r="1.5" fill="{ink}"/>',
    "down": '<path d="M12 5v14M5.5 12.8L12 19.3l6.5-6.5" fill="none" stroke="{ink}" stroke-width="2.4" '
            'stroke-linecap="round" stroke-linejoin="round"/>',
    "power": '<path d="M12 3.5v8M7 6.8a7.5 7.5 0 1 0 10 0" fill="none" stroke="{ink}" stroke-width="2.2" '
             'stroke-linecap="round"/>',
    # A chip.
    "model": '<rect x="6.5" y="6.5" width="11" height="11" rx="2.6" fill="none" stroke="{ink}" stroke-width="2.2"/>'
             '<path d="M9.5 3v3M14.5 3v3M9.5 18v3M14.5 18v3M3 9.5h3M3 14.5h3M18 9.5h3M18 14.5h3" fill="none" '
             'stroke="{ink}" stroke-width="2" stroke-linecap="round"/>',
    # A shield.
    "permission": '<path d="M12 3.2l7.2 2.6v5.4c0 4.6-2.9 7.9-7.2 9.6-4.3-1.7-7.2-5-7.2-9.6V5.8z" fill="none" '
                  'stroke="{ink}" stroke-width="2.2" stroke-linejoin="round"/><path d="M8.9 11.8l2.3 2.3 4-4.2" '
                  'fill="none" stroke="{ink}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>',
    # A plug.
    "plugin": '<path d="M9 3.5v4.7M15 3.5v4.7M6.2 8.2h11.6v3a5.8 5.8 0 0 1-11.6 0zM12 17v3.8" fill="none" '
              'stroke="{ink}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>',
    # A speech bubble with a clock in it: answers after a while.
    "reply": '<path d="M12 3.8a8.2 8.2 0 1 1-3.9 15.4L4 20.2l1-4A8.2 8.2 0 0 1 12 3.8z" fill="none" stroke="{ink}" '
             'stroke-width="2.2" stroke-linejoin="round"/><path d="M12 8v4.2l2.7 1.7" fill="none" stroke="{ink}" '
             'stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>',
    "lock": '<rect x="5.5" y="10.5" width="13" height="9.5" rx="2.4" fill="none" stroke="{ink}" stroke-width="2.2"/>'
            '<path d="M8.5 10.5V8a3.5 3.5 0 0 1 7 0v2.5" fill="none" stroke="{ink}" stroke-width="2.2"/>',
    "agent": '<circle cx="12" cy="12" r="5" fill="{ink}"/>',
}


@lru_cache(maxsize=1)
def index() -> bytes:
    """The page with all icons in it, for <use href="#i-mic">. They take the color of the text around
    them, and they are still there when HeyAgent stops while the page is open."""
    symbols = "".join(f'<symbol id="i-{name}" viewBox="0 0 24 24">{body.replace("{ink}", "currentColor")}</symbol>'
                      for name, body in {**ICONS, **PAGE_ICONS}.items())
    page = (STATIC / "index.html").read_text(encoding="utf-8")
    return page.replace("<!--icons-->", f'<svg hidden xmlns="http://www.w3.org/2000/svg">{symbols}</svg>').encode()


# --------------------------------------------------------------------------- where the page is
def info() -> dict[str, Any]:
    """The key and port of the page, from the config folder. Empty if it never ran."""
    try:
        data = json.loads(paths.web_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_info(data: dict[str, Any]) -> None:
    f = paths.web_path()
    f.touch(mode=0o600, exist_ok=True)
    if os.name != "nt":
        f.chmod(0o600)
    f.write_text(json.dumps(data), encoding="utf-8")


# --------------------------------------------------------------------------- server
class _Handler(BaseHTTPRequestHandler):
    server: "WebServer"
    protocol_version = "HTTP/1.1"
    timeout = SOCKET_TIMEOUT_S  # also ends a stream whose page is frozen and stopped reading

    def log_message(self, *_: Any) -> None:
        pass

    def version_string(self) -> str:
        return "HeyAgent"

    # ------------------------------------------------------------- answers
    def _reply(self, status: int, body: bytes = b"", kind: str = "", **headers: str) -> None:
        self.send_response(status)
        for name, value in {**HEADERS, "Cache-Control": "no-cache", **headers}.items():
            self.send_header(name.replace("_", "-"), value)
        if kind:
            self.send_header("Content-Type", kind)
        if status != 204:
            self.send_header("Content-Length", str(len(body)))
        if status >= 400:
            self.close_connection = True  # what's left of the request was not read
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data: dict[str, Any], status: int = 200) -> None:
        self._reply(status, json.dumps(data).encode(), "application/json")

    def _refuse(self, status: int, message: str) -> None:
        self._json({"error": message}, status)

    # ------------------------------------------------------------- who is asking
    def _same_site(self) -> bool:
        """Is this our own page (or a program here), and not another website using your browser?"""
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        if host.partition(":")[0] in ("127.0.0.1", "localhost") and origin in (None, f"http://{host}"):
            return True
        self._refuse(403, "This page can only be used from its own address.")
        return False

    def _has_key(self) -> bool:
        given = self.headers.get("X-HeyAgent-Key", "")
        if secrets.compare_digest(given.encode(), self.server.key.encode()):
            return True
        self._refuse(401, "Open this page with `heyagent web`.")
        return False

    def _body(self) -> dict[str, Any] | None:
        try:
            size = int(self.headers.get("Content-Length", ""))
        except ValueError:
            size = -1
        if not 0 <= size <= MAX_BODY:
            self._refuse(413 if size > MAX_BODY else 411, "Too long." if size > MAX_BODY else "No length given.")
            return None
        try:
            data = json.loads(self.rfile.read(size) or b"{}")
        except ValueError:
            data = None
        if not isinstance(data, dict):
            self._refuse(400, "That was not JSON.")
            return None
        return data

    # ------------------------------------------------------------- requests
    def do_GET(self) -> None:
        if not self._same_site():
            return
        path = urlsplit(self.path).path
        if path == "/api/events":
            if self._has_key():
                self._events()
        elif self.headers.get("Host", "").startswith("localhost"):
            # To a browser that is a different site, one that doesn't know the key.
            self._reply(302, Location=f"http://127.0.0.1:{self.server.port}/")
        elif path == "/":
            self._reply(200, index(), "text/html; charset=utf-8")
        elif path in FILES:
            name, kind = FILES[path]
            cache = "max-age=604800" if name.startswith("fonts/") else "no-cache"
            self._reply(200, (STATIC / name).read_bytes(), kind, Cache_Control=cache)
        else:
            self._refuse(404, "There is nothing here.")

    def do_POST(self) -> None:
        if not self._same_site():
            return
        path = urlsplit(self.path).path
        if path == "/api/pair":
            data = self._body()
            if data is None:
                return
            if self.server.redeem(str(data.get("code") or "")):
                self._json({"key": self.server.key})
            else:
                self._refuse(403, "This link was used already or is too old.")
            return
        if path not in ("/api/command", "/api/link"):
            self._refuse(404, "There is nothing here.")
            return
        if not self._has_key():
            return
        data = self._body()
        if data is None:
            return
        if path == "/api/link":
            self._json({"url": f"{self.server.url}#{self.server.new_code()}"})
        elif not isinstance(data.get("cmd"), str):
            self._refuse(400, "No command given.")
        else:
            self.server.on_command(data)
            self._reply(204)

    def _events(self) -> None:
        """Everything that happens, one JSON object per line, for as long as the page is open."""
        srv = self.server
        page = _Page()
        srv.enter(page)
        unsubscribe, past = srv.bus.subscribe_with_history(page.put, HISTORY)
        try:
            self.close_connection = True
            self.send_response(200)
            for name, value in {**HEADERS, "Cache-Control": "no-store", "Content-Type": "application/x-ndjson",
                                "Connection": "close"}.items():
                self.send_header(name, value)
            self.end_headers()
            self._write({"type": "hello", "version": __version__, **srv.snapshot()},
                        *({**ev, "replay": True} for ev in past))
            while not page.closed:
                try:
                    ev = page.events.get(timeout=HEARTBEAT_S)
                except queue.Empty:
                    self._write()  # an empty line: "still here", and how we notice that the page is gone
                    continue
                if ev is None:
                    break
                self._write(ev)
        except (OSError, ValueError):
            pass  # the page was closed
        finally:
            unsubscribe()
            srv.leave(page)

    def _write(self, *events: dict[str, Any]) -> None:
        self.wfile.write("".join(json.dumps(ev, default=str) + "\n" for ev in events).encode() or b"\n")
        self.wfile.flush()


class _Page:
    """One open page and what it still has to read."""

    def __init__(self) -> None:
        self.events: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=MAX_BACKLOG)
        self.closed = False

    def put(self, ev: dict[str, Any]) -> None:
        """Called from the voice loop, so it must never wait."""
        if ev.get("type") == "level" and self.events.qsize() > LEVEL_BACKLOG:
            return
        try:
            self.events.put_nowait(ev)
        except queue.Full:
            self.closed = True

    def close(self) -> None:
        try:
            self.events.put_nowait(None)
        except queue.Full:
            self.closed = True


class WebServer(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows this option means something else: two programs could share the port, and the browser
    # would reach either one at random.
    allow_reuse_address = os.name != "nt"

    def __init__(self, bus: EventBus, on_command: Callable[[dict[str, Any]], None],
                 snapshot: Callable[[], dict[str, Any]], port: int = DEFAULT_PORT) -> None:
        self.bus = bus
        self.on_command = on_command
        self.snapshot = snapshot
        self._lock = threading.Lock()
        self._codes: dict[str, float] = {}  # one-time code -> when it runs out
        self._pages: list[_Page] = []
        self._bind_first_free(port)
        self.port = self.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/"
        # The key stays the same across restarts, so a browser that has it stays signed in.
        key = info().get("key")
        self.key = key if isinstance(key, str) and len(key) >= 32 else secrets.token_urlsafe(32)
        _save_info({"port": self.port, "key": self.key, "pid": os.getpid()})

    def _bind_first_free(self, port: int) -> None:
        last = port + PORTS_TO_TRY - 1 if port else 0
        while True:
            try:
                super().__init__(("127.0.0.1", port), _Handler)
                return
            except OSError:
                if port >= min(last, 65535):
                    raise
                port += 1

    def server_bind(self) -> None:
        # HTTPServer looks up this computer's full name here, which takes seconds on some networks.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]

    def handle_error(self, request, client_address) -> None:  # noqa: ANN001
        pass  # a browser that hangs up in the middle is nothing to report

    def start(self) -> None:
        threading.Thread(target=self.serve_forever, args=(0.1,), daemon=True, name="web").start()

    def close(self) -> None:
        with self._lock:
            pages = list(self._pages)
        for page in pages:
            page.close()
        self.shutdown()
        self.server_close()

    # ------------------------------------------------------------- sign-in links
    def new_code(self) -> str:
        code = secrets.token_urlsafe(24)
        now = time.monotonic()
        with self._lock:
            self._codes = {c: until for c, until in self._codes.items() if until > now}
            self._codes[code] = now + CODE_LIFETIME_S
        return code

    def redeem(self, code: str) -> bool:
        with self._lock:
            return self._codes.pop(code, 0.0) > time.monotonic()

    # ------------------------------------------------------------- open pages
    def enter(self, page: _Page) -> None:
        with self._lock:
            self._pages.append(page)
            crowded = self._pages[:-MAX_PAGES]
        for old in crowded:
            old.put({"type": "replaced"})
            old.close()

    def leave(self, page: _Page) -> None:
        with self._lock:
            if page in self._pages:
                self._pages.remove(page)
