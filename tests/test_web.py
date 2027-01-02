"""The page in the browser: who may use it, and that everything reaches it."""

import http.client
import json
import re
import shutil
import socket
import subprocess
import time
from pathlib import Path

import pytest

from heyagent import cli, config, paths, web
from heyagent.events import EventBus
from heyagent.web import server as web_server
from heyagent.web.server import FILES, HEADERS, STATIC, WebServer, index, info

SNAPSHOT = {"state": "idle", "agents": [{"name": "codex", "label": "Codex"}], "selected": "codex"}


class Site:
    """A running page, and a browser that talks to it."""

    def __init__(self, port=0):
        self.bus = EventBus()
        self.commands = []
        self.server = WebServer(self.bus, self.commands.append, lambda: dict(SNAPSHOT), port)
        self.server.start()
        self.port = self.server.port

    def ask(self, path, data=None, key=True, **headers):
        headers = {name.replace("_", "-"): value for name, value in headers.items()}
        if key is True:
            headers["X-HeyAgent-Key"] = self.server.key
        elif key:
            headers["X-HeyAgent-Key"] = key
        body = data if data is None or isinstance(data, bytes) else json.dumps(data).encode()
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            c.request("GET" if body is None else "POST", path, body, headers)
            r = c.getresponse()
            return r, r.read()
        finally:
            c.close()

    def open(self):
        return OpenPage(self)


class OpenPage:
    """The stream of events an open page reads."""

    def __init__(self, site):
        self.c = http.client.HTTPConnection("127.0.0.1", site.port, timeout=5)
        self.c.request("GET", "/api/events", headers={"X-HeyAgent-Key": site.server.key})
        self.answer = self.c.getresponse()
        assert self.answer.status == 200

    def read(self):
        """The next event. None when the server ended the stream."""
        while True:
            line = self.answer.readline()
            if not line:
                return None
            if line.strip():
                return json.loads(line)

    def close(self):
        self.answer.close()
        self.c.close()


@pytest.fixture
def site():
    s = Site()
    yield s
    s.server.close()


def wait_for(pred, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


# ------------------------------------------------------------------ who may use it
def test_only_this_computer_can_reach_it(site):
    assert site.server.server_address[0] == "127.0.0.1"


@pytest.mark.parametrize("path, data", [("/api/events", None), ("/api/command", {"cmd": "stop"}), ("/api/link", {})])
def test_the_api_wants_the_key(site, path, data):
    for key in (False, "guess", site.server.key[:-1]):
        assert site.ask(path, data, key=key)[0].status == 401
    assert site.commands == []


@pytest.mark.parametrize("headers", [
    {"Host": "evil.example"},                    # a name that was pointed at 127.0.0.1
    {"Host": "127.0.0.1.evil.example"},
    {"Origin": "https://evil.example"},          # a website that sends a request from your browser
    {"Origin": "null"},
    {"Origin": "http://127.0.0.1:1"},            # another program's page on this computer
])
def test_other_websites_are_refused_even_with_the_key(site, headers):
    assert site.ask("/api/command", {"cmd": "stop"}, **headers)[0].status == 403
    assert site.ask("/", **headers)[0].status == 403
    assert site.commands == []


def test_the_pages_own_requests_pass(site):
    r, _ = site.ask("/api/command", {"cmd": "text", "agent": "codex", "text": "hi"}, Origin=f"http://127.0.0.1:{site.port}")
    assert r.status == 204
    assert site.commands == [{"cmd": "text", "agent": "codex", "text": "hi"}]


def test_a_link_signs_in_one_browser_once(site):
    url = json.loads(site.ask("/api/link", {})[1])["url"]
    address, _, code = url.partition("#")
    assert address == f"http://127.0.0.1:{site.port}/"
    r, body = site.ask("/api/pair", {"code": code}, key=False)
    assert r.status == 200 and json.loads(body) == {"key": site.server.key}
    assert site.ask("/api/pair", {"code": code}, key=False)[0].status == 403
    for nothing in ({}, {"code": ""}, {"code": None}, {"code": ["x"]}):
        assert site.ask("/api/pair", nothing, key=False)[0].status == 403


def test_a_link_runs_out(site, monkeypatch):
    code = site.server.new_code()
    monkeypatch.setattr(web_server, "CODE_LIFETIME_S", -1.0)
    late = site.server.new_code()
    assert not site.server.redeem(late)
    assert site.server.redeem(code)


def test_the_key_is_kept_and_stays_private():
    first = Site()
    key = first.server.key
    first.server.close()
    assert len(key) >= 32 and info()["key"] == key
    if web_server.os.name != "nt":
        assert paths.web_path().stat().st_mode & 0o077 == 0
    second = Site()
    try:
        assert second.server.key == key  # so the browser stays signed in
        assert key.encode() not in index()
    finally:
        second.server.close()


def test_a_damaged_key_file_is_replaced():
    for broken in ("", "[1]", '{"key": 5}', '{"key": "short"}'):
        paths.web_path().write_text(broken)
        s = Site()
        try:
            assert len(s.server.key) >= 32 and info()["port"] == s.port
        finally:
            s.server.close()


def test_every_answer_has_the_safety_headers(site):
    for path in ("/", "/app.js", "/nope", "/api/events"):
        r, _ = site.ask(path, key=False)
        for name, value in HEADERS.items():
            assert r.getheader(name) == value, (path, name)
    assert "unsafe" not in HEADERS["Content-Security-Policy"]


# ------------------------------------------------------------------ requests
@pytest.mark.parametrize("body, status", [
    (b"not json", 400), (b"[1]", 400), (b"{}", 400), (b'{"cmd": 5}', 400), (b"\xff\xfe", 400),
])
def test_bad_commands_are_refused(site, body, status):
    assert site.ask("/api/command", body)[0].status == status
    assert site.commands == []


def test_a_request_can_not_be_huge(site):
    c = http.client.HTTPConnection("127.0.0.1", site.port, timeout=5)
    c.putrequest("POST", "/api/command")
    c.putheader("X-HeyAgent-Key", site.server.key)
    c.putheader("Content-Length", str(10**9))
    c.endheaders()
    assert c.getresponse().status == 413  # answered without waiting for it
    c.close()


def test_nothing_else_is_served(site):
    for path in ("/server.py", "/static/app.js", "/../server.py", "/..%2fserver.py", "/fonts/", "/index.html", "//etc/passwd"):
        assert site.ask(path)[0].status == 404, path
    assert site.ask("/api/other", {})[0].status == 404


def test_localhost_goes_to_the_address_that_is_signed_in(site):
    r, _ = site.ask("/", Host=f"localhost:{site.port}")
    assert (r.status, r.getheader("Location")) == (302, f"http://127.0.0.1:{site.port}/")


# ------------------------------------------------------------------ events
def test_a_page_gets_the_past_and_then_everything_new(site):
    site.bus.emit("transcript", role="user", agent="codex", text="before")
    page = site.open()
    hello = page.read()
    assert hello["type"] == "hello" and hello["agents"] == SNAPSHOT["agents"] and hello["version"]
    past = page.read()
    assert past["text"] == "before" and past["replay"] is True
    site.bus.emit("team_message", kind="ask", agent="claude", to="codex", text="can you check?")
    site.bus.emit("transcript", role="agent", agent="codex", text="naïve “quotes”\nand a new line")
    assert page.read()["to"] == "codex"
    new = page.read()
    assert new["text"] == "naïve “quotes”\nand a new line" and "replay" not in new
    page.close()


def test_a_closed_page_is_forgotten(site, monkeypatch):
    monkeypatch.setattr(web_server, "HEARTBEAT_S", 0.05)
    page = site.open()
    page.read()
    assert len(site.server._pages) == 1
    page.close()
    assert wait_for(lambda: not site.server._pages and not site.bus._subs)


def test_the_oldest_page_makes_room(site):
    pages = [site.open() for _ in range(web_server.MAX_PAGES)]
    assert all(p.read()["type"] == "hello" for p in pages)
    pages.append(site.open())
    assert pages[-1].read()["type"] == "hello"
    assert pages[0].read()["type"] == "replaced"
    assert pages[0].read() is None
    site.bus.emit("log", message="still here")
    assert all(p.read()["message"] == "still here" for p in pages[1:])
    for p in pages:
        p.close()


def test_a_page_that_stops_reading_never_holds_up_the_voice():
    page = web_server._Page()
    for _ in range(web_server.MAX_BACKLOG * 2):
        page.put({"type": "level", "value": 0.1})
    assert page.events.qsize() <= web_server.LEVEL_BACKLOG + 1 and not page.closed
    for _ in range(web_server.MAX_BACKLOG + 1):
        page.put({"type": "log"})
    assert page.closed
    page.close()


# ------------------------------------------------------------------ starting
def test_it_moves_on_when_the_port_is_taken():
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        taken = other.getsockname()[1]
        if taken > 65000:
            pytest.skip("no room above this port")
        s = Site(taken)
        try:
            assert taken < s.port < taken + web_server.PORTS_TO_TRY
            assert info()["port"] == s.port
        finally:
            s.server.close()


class FakeEngine:
    def command(self, cmd):
        pass

    def snapshot(self):
        return dict(SNAPSHOT)


@pytest.mark.parametrize("settings", [{"enabled": False}, {"port": "abc"}, {"port": 70000}, {"port": None}])
def test_the_daemon_runs_without_the_page(settings):
    assert web.serve({"web": settings}, EventBus(), FakeEngine()) is None


def test_the_port_is_heya_on_a_phone():
    keys = {"H": "4", "E": "3", "Y": "9", "A": "2"}
    assert config.DEFAULTS["web"]["port"] == web_server.DEFAULT_PORT == int("".join(keys[c] for c in "HEYA"))


@pytest.fixture
def daemon(monkeypatch):
    """The page the way the daemon runs it."""
    bus = EventBus()
    server = web.serve({"web": {"port": 0}}, bus, FakeEngine())
    monkeypatch.setattr("heyagent.daemon.control_info", lambda: {"pid": web_server.os.getpid()})
    yield server
    server.close()


def test_heyagent_web_opens_a_signed_in_page(daemon, monkeypatch, capsys):
    opened = []
    monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url) or True)
    assert cli.main(["web", "--no-start"]) == 0
    address, _, code = opened[0].partition("#")
    assert address == daemon.url and daemon.redeem(code)
    assert code not in capsys.readouterr().out


def test_a_link_can_open_the_whatsapp_settings(daemon):
    url = web.sign_in_link("whatsapp")
    address, _, code = url.partition("#")
    assert address == f"{daemon.url}?show=whatsapp" and daemon.redeem(code)


def test_heyagent_web_prints_the_link_without_a_browser(daemon, monkeypatch, capsys):
    monkeypatch.setattr("webbrowser.open", lambda url: False)
    assert cli.main(["web", "--no-start"]) == 0
    code = re.search(r"#(\S+)", capsys.readouterr().out).group(1)
    assert daemon.redeem(code)


def test_heyagent_web_says_what_is_wrong(monkeypatch, capsys):
    assert cli.main(["web", "--no-start"]) == 1
    assert "heyagent stop" in capsys.readouterr().err
    paths.config_path().parent.mkdir(parents=True, exist_ok=True)
    paths.config_path().write_text("[web]\nenabled = false\n")
    assert cli.main(["web"]) == 1
    assert "turned off" in capsys.readouterr().err


def test_an_old_address_is_not_used(daemon, monkeypatch):
    assert web.address() == daemon.url
    monkeypatch.setattr("heyagent.daemon.control_info", lambda: {"pid": -1})  # another daemon runs now
    assert web.address() is None


# ------------------------------------------------------------------ the files of the page
def scripts():
    return [p for p in STATIC.iterdir() if p.suffix in (".js", ".html", ".css")]


def test_every_file_is_there_and_served(site):
    for path in FILES:
        r, body = site.ask(path, key=False)
        assert r.status == 200 and body, path
    on_disk = {"/" + p.relative_to(STATIC).as_posix() for p in STATIC.rglob("*") if p.is_file()}
    assert {p for p in on_disk if not p.endswith((".html", ".txt"))} == set(FILES)


def test_the_page_has_every_icon_it_uses():
    page = index().decode()
    there = set(re.findall(r'<symbol id="i-([\w-]+)"', page))
    used = set(re.findall(r'href="#i-([\w-]+)"', page))
    model = (STATIC / "model.js").read_text(encoding="utf-8")
    used |= set(re.findall(r'icon: "([\w-]+)"', model))
    for name in ("app.js", "chat.js", "whatsapp.js"):
        text = (STATIC / name).read_text(encoding="utf-8")
        used |= set(re.findall(r'\bicon\("([\w-]+)"\)', text)) | set(re.findall(r'\buse\([^,]+, "([\w-]+)"\)', text))
    assert {"mic", "hangup", "claude", "codex", "send"} <= used
    assert used <= there, used - there


def test_no_emojis_stand_in_for_icons():
    emoji = re.compile("[\u2190-\u21ff\u2300-\u27bf\u2900-\u2bff\ufe0f\U0001f000-\U0001faff]")
    for p in scripts():
        assert not emoji.search(p.read_text(encoding="utf-8")), p.name


def test_the_page_loads_nothing_from_the_internet():
    for p in scripts():
        text = p.read_text(encoding="utf-8")
        assert not re.search(r"""(?:src|href)="(?:https?:)?//|url\(\s*["']?https?:|import [^;]*"https?:""", text), p.name


def test_the_page_knows_every_kind_of_agent():
    from heyagent.agents import AGENT_TYPES

    model = (STATIC / "model.js").read_text(encoding="utf-8")
    for kind in AGENT_TYPES:
        assert re.search(rf'^\s+"?{re.escape(kind)}"?: \{{ color', model, re.M), kind


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")
def test_what_the_page_makes_of_the_events():
    script = Path(__file__).with_name("web_model.test.mjs")
    r = subprocess.run([shutil.which("node"), "--test", str(script)], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
