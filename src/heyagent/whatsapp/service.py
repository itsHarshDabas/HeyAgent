"""The WhatsApp plugin inside HeyAgent: starts and stops the connection, and takes what the page says."""

from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
import time
from typing import Any, Callable

from heyagent import notices
from heyagent.events import EventBus
from heyagent.models import as_dicts, local_models
from heyagent.proc import NO_WINDOW, kill_tree
from heyagent.whatsapp import rules, store
from heyagent.whatsapp.desk import Desk
from heyagent.whatsapp.writer import Writer

TICK_S = 2.0
ASLEEP_S = 60.0  # no tick for this long: the PC slept, and the connection only looks alive
SEND_TIMEOUT_S = 40.0
RETRY_S = (5, 15, 60, 300)


def installed() -> bool:
    from heyagent import plugins

    return bool(plugins.version(plugins.find("whatsapp")))


def _start_link() -> "subprocess.Popen[str]":
    from heyagent.plugins import python

    return subprocess.Popen([python(), "-m", "heyagent.whatsapp.link", str(store.session_path())], cwd=store.folder(),
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                            encoding="utf-8", errors="replace", creationflags=NO_WINDOW,
                            start_new_session=sys.platform != "win32")


class WhatsApp:
    def __init__(self, bus: EventBus, cfg: dict[str, Any], start_link: Callable[[], Any] = _start_link) -> None:
        self.bus, self.cfg = bus, cfg
        self.settings, self.log = store.Settings(), store.Log()
        self.writer = Writer(cfg)
        self.desk = Desk(self.settings, self.log, self.writer.write, self._send, self._ping)
        self.state = "off"  # off, starting, qr, syncing, ready, offline
        self.problem = ""
        self.qr: list[str] = []
        self.me = self.me_name = ""
        self.groups: dict[str, str] = {}
        self._start_link = start_link
        self._link: Any = None
        self._lock = threading.RLock()
        self._pipe = threading.Lock()
        self._answers: dict[int, queue.Queue[dict[str, Any]]] = {}
        self._count = 0
        self._retry_at, self._failures = 0.0, 0
        self._closed = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ on and off
    def start(self) -> None:
        """With HeyAgent. Connects only if you had it on."""
        if self.settings["on"] and installed():
            self._connect()

    def close(self) -> None:
        self._closed.set()
        self.desk.ready = False
        self.writer.stop()
        self._hang_up()

    def _connect(self) -> None:
        with self._lock:
            self._hang_up()
            self.state, self.qr = "starting", []
            try:
                link = self._link = self._start_link()
            except OSError as e:
                self.state, self.problem = "offline", str(e)
                return
            threading.Thread(target=self._listen, args=(link,), daemon=True, name="whatsapp").start()
            if self._thread is None:
                self._thread = threading.Thread(target=self._keep_time, daemon=True, name="whatsapp-desk")
                self._thread.start()

    def _hang_up(self) -> None:
        with self._lock:
            link, self._link = self._link, None
            self.desk.ready = False
            self.state, self.qr = "off", []
        for answer in list(self._answers.values()):
            answer.put({"error": "it was stopped"})
        if link:
            kill_tree(link)
            try:
                link.wait(5)  # Windows keeps its files locked until it is really gone
            except subprocess.TimeoutExpired:
                pass

    def kill(self, why: str = "") -> None:
        """The kill switch. Nothing is sent once this returns, and it stays off until you connect again."""
        try:
            self.settings.turn(False)
        finally:
            self._hang_up()
            self.writer.stop()
            self.desk.stop()
            self.problem = why
        self.log.add("stopped", why=why or "you turned it off")

    # ------------------------------------------------------------------ the connection
    def _tell_link(self, cmd: dict[str, Any]) -> None:
        link = self._link
        if link is None:
            raise RuntimeError("WhatsApp isn't connected")
        with self._pipe:
            link.stdin.write(json.dumps(cmd) + "\n")
            link.stdin.flush()

    def _send(self, chat: str, text: str, quote: dict[str, Any] | None) -> str:
        """Only the desk and the summaries to yourself come here, after every check."""
        with self._lock:
            self._count += 1
            number = self._count
            answer = self._answers[number] = queue.Queue()
        try:
            self._tell_link({"do": "send", "id": number, "chat": chat, "text": text, "quote": quote})
            done = answer.get(timeout=SEND_TIMEOUT_S)
        except queue.Empty:
            raise RuntimeError("WhatsApp didn't confirm it") from None
        finally:
            self._answers.pop(number, None)
        if done.get("error"):
            raise RuntimeError(done["error"])
        return str(done["sent"])

    def _listen(self, link: Any) -> None:
        for line in link.stdout:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if self._link is not link:
                break
            try:
                self._heard(ev)
            except Exception as e:  # one odd message must not end it
                self.bus.emit("log", message=f"WhatsApp: {type(e).__name__}: {e}")
        with self._lock:
            if self._link is not link:
                return  # it was us
            self._link = None
            self.desk.ready = False
            scanning, self.qr = self.state == "qr", []
            self.state = "offline"
        for answer in list(self._answers.values()):
            answer.put({"error": "the connection ended"})
        if scanning:  # nobody scanned the code in time
            self.kill("The code ran out. Press Connect for a new one.")
        else:
            self._retry_at = time.monotonic() + RETRY_S[min(self._failures, len(RETRY_S) - 1)]
            self._failures += 1
        self.show()

    def _heard(self, ev: dict[str, Any]) -> None:
        kind = ev.get("type")
        if kind == "message":
            self.desk.handle(ev["message"])
        elif kind == "done":
            answer = self._answers.get(ev["id"])
            if answer:
                answer.put(ev)
            return
        elif kind == "wrote":
            self.desk.you_wrote(ev["chats"])
            return
        elif kind == "qr":
            self.state, self.qr, self.problem = "qr", ev["rows"], ""
        elif kind == "connected":
            self.state, self.qr, self.me, self.problem = "syncing", [], ev["me"], ""
            self.me_name = ev.get("name") or ""
            self._failures = 0
            first = self.me_name.split()[:1]
            if not self.settings["name"] and first and first[0].isalpha():
                self.settings.set("name", first[0])
        elif kind == "synced":
            self.state, self.desk.ready = "ready", True
        elif kind == "disconnected":
            self.state, self.desk.ready = "syncing", False  # it connects again by itself
        elif kind == "groups":
            self.groups = ev["groups"]
            for chat, name in self.groups.items():  # a group can be renamed after you allowed it
                if chat in self.settings["groups"] and self.settings["groups"][chat] != name:
                    self.settings.allow_group(chat, name, not rules.class_group(name))
        elif kind == "loggedout":
            self.kill("WhatsApp didn't answer, so unlink HeyAgent on your phone too, under Linked devices."
                      if ev.get("error") else "HeyAgent was unlinked. Connect again to scan a new code.")
            store.forget_session()
        elif kind == "problem":
            self.problem = ev["text"]
            if ev.get("stop"):
                self.kill(ev["text"])
                notices.add(self.bus, "held", "WhatsApp auto-reply is off", ev["text"])
        self.show()

    # ------------------------------------------------------------------ time
    def _keep_time(self) -> None:
        last = time.time()
        while not self._closed.wait(TICK_S):
            now = time.time()
            slept, last = now - last > ASLEEP_S, now
            try:
                self._tick(slept, now)
            except Exception as e:
                self.bus.emit("log", message=f"WhatsApp: {type(e).__name__}: {e}")
            last = time.time()  # a model that took its time is no sleep

    def _tick(self, slept: bool, now: float) -> None:
        if not self.settings["on"]:
            return
        if slept and self._link is not None or self._link is None and time.monotonic() >= self._retry_at:
            self._connect()  # and with it comes what was missed, your own answers too, before anything is due
            self.show()
            return
        before = self.desk.waiting()
        self.desk.tick(now)
        if before != self.desk.waiting():
            self.show()

    # ------------------------------------------------------------------ telling you
    def _ping(self, kind: str, title: str, text: str) -> None:
        notices.add(self.bus, kind, title, text)
        if self.settings["ping_self"] and not self.settings["dry_run"] and self.me and self.desk.ready:
            try:
                self._send(self.me, f"{title}\n{text}", None)
            except (OSError, RuntimeError):
                pass  # it is in the page and on your phone already

    def view(self) -> dict[str, Any]:
        s = self.settings
        known = {**self.groups, **s["groups"]}
        return {
            "installed": installed(), "state": self.state, "problem": self.problem, "qr": self.qr, "me": self.me_name,
            "settings": {k: v for k, v in s.data.items() if k not in ("groups", "chats")},
            "groups": sorted(({"chat": k, "name": n, "on": k in s["groups"], "locked": rules.class_group(n)}
                              for k, n in known.items()), key=lambda g: (not g["on"], g["locked"], g["name"].lower())),
            "chats": self.desk.recent(), "waiting": self.desk.waiting(), "log": self.log.last(), "now": time.time(),
        }

    def show(self, **more: Any) -> None:
        self.bus.emit("whatsapp", **self.view(), **more)

    # ------------------------------------------------------------------ what the page says
    def command(self, cmd: dict[str, Any]) -> None:
        note, more = "", {}
        try:
            do, chat = cmd.get("do"), str(cmd.get("chat") or "")
            if do == "off":
                self.kill()
            elif do == "on":
                if not installed():
                    raise ValueError("Add the WhatsApp plugin first")
                if self._link is None:
                    self.settings.turn(True)
                    self.problem, self._failures = "", 0
                    self._connect()
            elif do == "unlink":
                try:
                    self._tell_link({"do": "logout"})
                except (OSError, RuntimeError):
                    self.kill("Forgotten here. Unlink HeyAgent on your phone too, under Linked devices.")
                    store.forget_session()
            elif do == "set":
                self.settings.set(str(cmd.get("key")), cmd.get("value"))
            elif do == "model":
                self.settings.use_model(str(cmd.get("writer")), str(cmd.get("model") or ""))
            elif do == "chat":
                name = next((c["name"] for c in self.desk.recent() if c["chat"] == chat), "")
                if not name:
                    raise ValueError("That chat isn't known")
                self.settings.set_chat(chat, name, str(cmd.get("mode")))
            elif do == "group":
                on = cmd.get("on") is True
                if on and chat not in self.groups:
                    raise ValueError("That group isn't known")
                self.settings.allow_group(chat, self.groups.get(chat, ""), on)
            elif do == "open":
                if self.state == "ready":
                    self._tell_link({"do": "groups"})
                more["local"] = as_dicts(local_models(self.cfg.get("local_models")))
        except (OSError, RuntimeError, ValueError) as e:
            note = str(e)
        self.show(**({"note": note} if note else {}), **more)
