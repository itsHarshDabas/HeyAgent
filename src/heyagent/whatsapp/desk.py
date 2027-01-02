"""The desk: who is waiting for you, since when, and what to do when the time is up.

It knows nothing about WhatsApp's library, the page or a real model. It gets messages and the time, and it is given
ways to write, send and ping. Nothing here runs a model while it waits: that happens once, when a reply is due.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable

from heyagent.whatsapp import rules, store
from heyagent.whatsapp.rules import AWAY, DECLINE, OFF
from heyagent.whatsapp.writer import Answer, WriterError, assistant_name

SETTLE_S = 20.0  # somebody who is still typing gets to finish, so it all goes into one reply
SETTLE_AT_MOST_S = 120.0
MAX_KEPT = 30  # messages of one chat
MAX_PER_HOUR = 20  # replies in all. More than that looks like a robot to WhatsApp, and something is wrong
SENT_IDS_KEPT = 500
ALARM_EVERY_S = 120.0  # somebody who writes "urgent" ten times in a row rings once

Send = Callable[[str, str, "dict[str, Any] | None"], str]  # (chat, text, message to quote) -> the id it got
Write = Callable[[str, str, str, str, "list[dict[str, Any]]", bool], Answer]
Ping = Callable[[str, str, str], None]  # (kind, title, text)


class Desk:
    """A message is a dict: id, chat, alt (the same chat's other id), chat_name, group, sender_name, from_me, text,
    ts, tagged (you are mentioned or quoted), known (in your contacts; None when that can't be told), bot."""

    def __init__(self, settings: store.Settings, log: store.Log, write: Write, send: Send, ping: Ping) -> None:
        self.settings, self.log = settings, log
        self._write, self._send, self._ping = write, send, ping
        self._lock = threading.RLock()
        self._sending = threading.Lock()  # held from the last check until it is sent, so a stop is a stop
        self.ready = False  # connected, and everything that came while we were away is in
        saved = store.read("state.json")
        self.chats: dict[str, dict[str, Any]] = saved.get("chats") or {}
        self.alias: dict[str, str] = saved.get("alias") or {}
        self.wrote: set[str] = set(saved.get("wrote") or [])  # chats you have ever written in
        self.sent_ids: list[str] = saved.get("sent_ids") or []
        self.sent_at: list[float] = saved.get("sent_at") or []

    def _save(self) -> None:
        store.write("state.json", {"chats": self.chats, "alias": self.alias, "wrote": sorted(self.wrote),
                                   "sent_ids": self.sent_ids[-SENT_IDS_KEPT:], "sent_at": self.sent_at})

    # ------------------------------------------------------------------ messages
    def _chat_id(self, chat: str, alt: str = "") -> str:
        """WhatsApp knows a person by a phone number and by a hidden id, and a message can have either. They must
        end up in the same chat, or your own answer wouldn't stop the timer."""
        if chat.endswith("@g.us"):
            return chat
        number = next((x for x in (chat, alt) if x.endswith("@s.whatsapp.net")), "")
        hidden = next((x for x in (chat, alt) if x.endswith("@lid")), "")
        if number and hidden and self.alias.get(hidden) != number:
            self.alias[hidden] = number
            old = self.chats.pop(hidden, None)
            if old and number not in self.chats:
                self.chats[number] = old
            if hidden in self.wrote:
                self.wrote.add(number)
        return number or self.alias.get(hidden, hidden) or chat

    def you_wrote(self, chats: list[str]) -> None:
        """Chats that your history has messages of yours in."""
        with self._lock:
            self.wrote |= {self._chat_id(c) for c in chats}
            self._save()

    def handle(self, m: dict[str, Any], now: float | None = None) -> None:
        now = time.time() if now is None else now
        with self._lock:
            chat = self._chat_id(m["chat"], m.get("alt") or "")
            at = min(float(m["ts"]), now)  # a wrong clock must not put it in the future
            if m.get("from_me"):
                if m["id"] not in self.sent_ids:
                    self._you_answered(chat, at)
                return
            if not self._ours(chat, m):
                return
            c = self.chats.setdefault(chat, {"pending": [], "state": "", "answered": 0.0})
            c.update(name=m.get("chat_name") or c.get("name") or "Someone", known=m.get("known"), group=bool(m.get("group")))
            if at <= c["answered"] or any(p["id"] == m["id"] for p in c["pending"]):
                return  # you have seen it, or it came twice
            text = str(m.get("text") or "")
            kind = rules.urgent(text)
            if kind == "sensitive" and self._may_decline(chat, c):
                kind = ""  # every scam is about money. The model tells them apart, and you get a ping if it can't
            if kind:
                # Not for a model to answer, and not to wait for. From here on this chat is yours.
                c.update(pending=[], state="yours", handled=at)
                c.pop("since", None)
                c["alarm"] = {"kind": kind, "ts": at, "text": f"{m.get('sender_name') or c['name']}: {text}"[:300]}
                self._save()
                if self.ready:  # else your own answer to it may still be on its way
                    self._alarm(c, now)
                return
            if c["state"] and not (c["state"] == "replied" and rules.asks_who(text, self._assistant())):
                return  # one reply until you answer. "Who is this?" gets one of its own
            c["pending"] = [*c["pending"], {"id": m["id"], "ts": at, "text": text, "sender": m.get("sender") or "",
                                            "sender_name": m.get("sender_name") or ""}][-MAX_KEPT:]
            c.setdefault("since", at)
            self._save()

    def _alarm(self, c: dict[str, Any], now: float) -> None:
        alarm = c.get("alarm")
        if alarm and now - c.get("alarmed", 0.0) >= ALARM_EVERY_S:
            del c["alarm"]
            c["alarmed"] = now
            self._save()
            self.log.add("pinged", name=c["name"], kind=alarm["kind"], summary=alarm["text"])
            self._tell(alarm["kind"], c, alarm["text"])

    def _ours(self, chat: str, m: dict[str, Any]) -> bool:
        """Whether this chat is one to look after at all."""
        if not self.settings["on"] or m.get("bot") or rules.automatic(str(m.get("text") or "")):
            return False
        if self._mode(chat) == OFF:
            return False
        if m.get("group"):
            name = self.settings["groups"].get(chat)
            return (name is not None and bool(m.get("tagged"))
                    and not rules.class_group(name) and not rules.class_group(str(m.get("chat_name") or "")))
        return bool(self.settings["dms"])

    def _mode(self, chat: str) -> str:
        return str(self.settings["chats"].get(chat, {}).get("mode") or AWAY)

    def _may_decline(self, chat: str, c: dict[str, Any]) -> bool:
        """A number you don't have and never wrote to, where you want spam turned down."""
        return (c.get("known") is False and chat not in self.wrote and not c["group"]
                and (self.settings["decline"] or self._mode(chat) == DECLINE))

    def _assistant(self) -> str:
        return assistant_name(self.settings["writer"], self.settings["model"])

    def _you_answered(self, chat: str, at: float) -> None:
        self.wrote.add(chat)
        c = self.chats.get(chat)
        if c and at >= c["answered"]:
            c["answered"] = at
            c["pending"] = [p for p in c["pending"] if p["ts"] > at]
            if at >= c.get("handled", 0.0):
                c["state"] = ""
            c.pop("since", None)
            if c.get("alarm", {}).get("ts", at + 1) <= at:
                del c["alarm"]
            if c["pending"]:
                c["since"] = c["pending"][0]["ts"]
        self._save()

    # ------------------------------------------------------------------ when the time is up
    def due_at(self, c: dict[str, Any]) -> float:
        due = c["since"] + self.settings["wait_minutes"] * 60
        return max(due, min(c["pending"][-1]["ts"] + SETTLE_S, due + SETTLE_AT_MOST_S))

    def waiting(self) -> list[dict[str, Any]]:
        """For the page: who waits for you, the one that is due first on top."""
        with self._lock:
            rows = [{"chat": k, "name": c["name"], "count": len(c["pending"]), "due": self.due_at(c)}
                    for k, c in self.chats.items() if c["pending"]]
        return sorted(rows, key=lambda r: r["due"])

    def recent(self) -> list[dict[str, Any]]:
        """For the page: chats to pick a mode for."""
        picked = self.settings["chats"]
        with self._lock:
            names = {k: c["name"] for k, c in reversed(self.chats.items()) if not c.get("group")}
        names = {**{k: v["name"] for k, v in picked.items() if not k.endswith("@g.us")}, **names}
        return [{"chat": k, "name": n, "mode": self._mode(k)} for k, n in names.items()][:40]

    def tick(self, now: float | None = None) -> None:
        """Deal with every chat whose time is up. Call it now and then, always from the same thread."""
        now = time.time() if now is None else now
        with self._lock:
            if not (self.ready and self.settings["on"]):
                return
            for c in self.chats.values():
                self._alarm(c, now)
            due = [k for k, c in self.chats.items() if c["pending"] and self.due_at(c) <= now]
        for chat in due:
            self._answer(chat, now)

    def _answer(self, chat: str, now: float) -> None:
        with self._lock:
            c = self.chats[chat]
            messages = list(c["pending"])
            if not messages or not self._still_allowed(chat, c):
                self._done(c, now, "")
                return
            mode = DECLINE if self._may_decline(chat, c) else self._mode(chat)
            who = any(rules.asks_who(m["text"], self._assistant()) for m in messages)
            late = now - c["since"] > max(self.settings["stale_hours"] * 3600, self.settings["wait_minutes"] * 120)
            last = messages[-1]
        heard = f"{last['sender_name'] or c['name']}: {last['text'] or '(no text)'}"[:200]
        why = ""
        if late:
            why = "It came while this PC was away, so nothing was sent."
        elif mode == DECLINE and not self._may_decline(chat, c):
            why = "Decline is only for unknown numbers, so nothing was sent."
        elif len([t for t in self.sent_at if now - t < 3600]) >= MAX_PER_HOUR:
            why = f"{MAX_PER_HOUR} replies went out in the last hour, so nothing more is sent for now."
        if why:
            return self._hand_over(chat, messages, now, "late" if late else "held", heard, why)
        try:
            answer = self._write(self.settings["writer"], self.settings["model"], self.settings["name"], mode, messages, who)
        except WriterError as e:
            return self._hand_over(chat, messages, now, "held", heard, str(e))
        summary = answer.summary or heard
        if answer.kind != ("spam" if mode == DECLINE else "normal"):
            return self._hand_over(chat, messages, now, answer.kind, summary,
                                   {"spam": "Looks like spam.", "unsure": "Not sure what this is."}.get(answer.kind, ""))
        text = rules.clean(answer.reply)
        refused = rules.refuse(text, mode, self.settings["name"], self._assistant())
        if refused:
            self.log.add("blocked", chat=chat, name=c["name"], text=text, why=refused)
            return self._hand_over(chat, messages, now, "held", summary, f"The reply was not sent: {refused}.")
        self._deliver(chat, messages, text, mode, summary, now)

    def _still_allowed(self, chat: str, c: dict[str, Any]) -> bool:
        """The settings may have changed while it waited, or while the model was writing."""
        return self._ours(chat, {"group": c["group"], "chat_name": c["name"], "tagged": True})

    def _same(self, chat: str, messages: list[dict[str, Any]]) -> bool:
        """Whether it still waits for an answer. Not if you wrote one, or something urgent came after it."""
        ids = {p["id"] for p in self.chats[chat]["pending"]}
        return messages[-1]["id"] in ids and self._still_allowed(chat, self.chats[chat])

    def _done(self, c: dict[str, Any], now: float, state: str) -> None:
        c.update(pending=[], state=state or c["state"], handled=now)
        c.pop("since", None)
        self._save()

    def _hand_over(self, chat: str, messages: list[dict[str, Any]], now: float, kind: str, summary: str, why: str) -> None:
        with self._lock:
            if not self._same(chat, messages):
                return
            c = self.chats[chat]
            self._done(c, now, "yours")
        self.log.add("pinged", chat=chat, name=c["name"], kind=kind, summary=summary, why=why)
        self._tell(kind, c, f"{summary} {why}".strip())

    def _deliver(self, chat: str, messages: list[dict[str, Any]], text: str, mode: str, summary: str, now: float) -> None:
        about = {"chat": chat, "name": self.chats[chat]["name"], "text": text, "mode": mode,
                 "model": f"{self.settings['writer']} {self.settings['model']}".strip()}
        with self._sending:
            with self._lock:
                if not (self.ready and self._same(chat, messages)):
                    return
                c = self.chats[chat]
                dry = self.settings["dry_run"]
                # Written down before it is sent: after a crash in between, nobody gets it twice.
                self._done(c, now, "who" if c["state"] == "replied" else "replied")
                if not dry:
                    self.sent_at = [t for t in self.sent_at if now - t < 3600] + [now]
                    self._save()
            if dry:
                self.log.add("draft", **about)
            else:
                try:
                    sent = self._send(chat, text, messages[-1] if c["group"] else None)
                except Exception as e:  # whatever the connection says
                    self.log.add("failed", **about, why=str(e)[:200])
                    self._tell("held", c, f"{summary} The reply didn't go out: {str(e)[:100]}")
                    return
                self.sent(sent)
                self.log.add("sent", id=sent, **about)
        self._tell("draft" if dry else "sent", c, f"{summary} {'Draft' if dry else 'Replied'}: {text}")

    def sent(self, message_id: str) -> None:
        """A message of ours, so that it isn't taken for one of yours."""
        with self._lock:
            self.sent_ids.append(message_id)
            self._save()

    def _tell(self, kind: str, c: dict[str, Any], text: str) -> None:
        title = {"urgent": "{} needs you now", "sensitive": "{} sent something for you to answer", "late": "{} wrote a while ago",
                 "draft": "{} is waiting (dry run)"}.get(kind, "{} is waiting for you")
        self._ping(kind, title.format(c["name"][:60]), text)

    def stop(self) -> None:
        """The kill switch: returns when nothing can go out any more, and forgets who was waiting."""
        self.ready = False
        with self._lock:
            for c in self.chats.values():
                c["pending"] = []
                c.pop("since", None)
                c.pop("alarm", None)
            self._save()
        with self._sending:
            pass
