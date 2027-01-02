"""The connection to WhatsApp, as a linked device like WhatsApp Web. Runs as `python -m heyagent.whatsapp.link`.

A process of its own, for two reasons: the library is a compiled program that could take HeyAgent down with it, and
ending a process is a kill switch that always works. One JSON object per line, in and out:

  in:   {"do": "send", "id": 1, "chat": "...", "text": "...", "quote": {...} or null}, {"do": "groups"}, {"do": "logout"}
  out:  qr, connected, synced, disconnected, loggedout, message, wrote, groups, done (the answer to a send), problem
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from typing import Any

SYNC_AT_MOST_S = 45.0  # WhatsApp says when everything we missed is in. If it doesn't, go on after this long
# What only programs send: menus, buttons, order updates.
BY_PROGRAMS = ("templateMessage", "buttonsMessage", "listMessage", "interactiveMessage", "highlyStructuredMessage",
               "invoiceMessage", "orderMessage")
KINDS = {"imageMessage": "photo", "videoMessage": "video", "ptvMessage": "video", "audioMessage": "voice message",
         "stickerMessage": "sticker", "documentMessage": "file", "contactMessage": "contact",
         "contactsArrayMessage": "contacts", "locationMessage": "location", "liveLocationMessage": "location",
         "pollCreationMessage": "poll", "pollCreationMessageV2": "poll", "pollCreationMessageV3": "poll",
         "eventMessage": "event", "groupInviteMessage": "group invite"}


def bare(jid: Any) -> str:
    """The id of a person or group, without which of their devices it was."""
    return f"{jid.User}@{jid.Server}" if jid.User else ""


def same(a: str, mine: set[str]) -> bool:
    """`a` as WhatsApp writes it in a mention, maybe with a device (123:4@lid)."""
    user, _, server = a.partition("@")
    return f"{user.partition(':')[0].partition('.')[0]}@{server}" in mine


def read_message(ev: Any, mine: set[str]) -> dict[str, Any] | None:
    """A message of the library as the desk wants it. None for what is no message from a person in a chat."""
    from neonize.utils.message import extract_text, unwrap_message

    info, source = ev.Info, ev.Info.MessageSource
    chat = bare(source.Chat)
    if source.Chat.Server not in ("s.whatsapp.net", "lid", "g.us") or chat in mine or ev.IsEdit:
        return None  # status updates, channels, Meta's own bots, and your chat with yourself
    body = unwrap_message(ev.Message)
    filled = [(f.name, v) for f, v in body.ListFields()]
    kind = next((KINDS[name] for name, _ in filled if name in KINDS), "")
    text = extract_text(ev.Message).strip()
    by_program = any(name in BY_PROGRAMS for name, _ in filled)
    if not (text or kind or by_program):
        return None  # a reaction, a deleted message, keys
    tagged = False
    for _, value in filled:
        if hasattr(value, "contextInfo"):
            context = value.contextInfo
            tagged = tagged or any(same(j, mine) for j in context.mentionedJID) or bool(
                context.stanzaID and same(context.participant, mine))
    alt = source.RecipientAlt if source.IsFromMe else source.SenderAlt
    return {
        "id": info.ID, "chat": chat, "alt": "" if source.IsGroup else bare(alt), "group": source.IsGroup,
        "sender": bare(source.Sender), "sender_name": info.Pushname, "from_me": source.IsFromMe,
        "text": " ".join(x for x in (f"[{kind}]" if kind else "", text) if x), "ts": info.Timestamp,
        "tagged": tagged, "bot": by_program or info.HasField("VerifiedName") or source.Sender.Server == "bot",
    }


def your_chats(history: Any) -> list[str]:
    """The chats in a piece of history that have a message of yours."""
    return [c.ID for c in history.conversations if any(m.message.key.fromMe for m in c.messages)]


def qr_rows(code: bytes) -> list[str]:
    """The QR code as rows of 0 and 1, for the page to draw."""
    import segno

    return ["".join("1" if x else "0" for x in row) for row in segno.make_qr(code.decode()).matrix]


class Link:
    def __init__(self, out: Any) -> None:
        self._out, self._lock = out, threading.Lock()
        self.mine: set[str] = set()
        self.groups: dict[str, str] = {}
        self.contacts: dict[str, str] | None = None
        self.contacts_at = 0.0
        self.client: Any = None
        self._synced = threading.Event()

    def say(self, type_: str, **data: Any) -> None:
        with self._lock:
            self._out.write(json.dumps({"type": type_, **data}) + "\n")
            self._out.flush()

    # ------------------------------------------------------------------ what happens
    def start(self, database: str) -> None:
        from neonize import events as e
        from neonize.client import NewClient
        from neonize.proto.waCompanionReg.WAWebProtobufsCompanionReg_pb2 import DeviceProps

        # Under its own name in the list of linked devices on your phone.
        self.client = c = NewClient(database, props=DeviceProps(os="HeyAgent", platformType=DeviceProps.DESKTOP),
                                    uuid="heyagent")
        c.qr(lambda _c, data: self.say("qr", rows=qr_rows(data)))
        on = c.event
        on(e.ConnectedEv)(lambda _c, _ev: threading.Thread(target=self._connected, daemon=True).start())
        on(e.OfflineSyncCompletedEv)(lambda _c, _ev: self._synced.set())
        on(e.DisconnectedEv)(lambda _c, _ev: self._lost())
        on(e.LoggedOutEv)(lambda _c, _ev: self.say("loggedout"))
        on(e.TemporaryBanEv)(lambda _c, _ev: self.say("problem", text="WhatsApp has blocked this number for a while", stop=True))
        on(e.ClientOutdatedEv)(lambda _c, _ev: self.say("problem", text="WhatsApp wants a newer version. Update HeyAgent",
                                                        stop=True))
        on(e.StreamReplacedEv)(lambda _c, _ev: self.say("problem", text="Another program took over this connection", stop=True))
        on(e.NotifyAccountReachoutTimelockEv)(lambda _c, ev: ev.IsActive and self.say(
            "problem", text="WhatsApp has limited this number, so replies are off", stop=True))
        on(e.HistorySyncEv)(lambda _c, ev: self.say("wrote", chats=your_chats(ev.Data)))
        on(e.MessageEv)(lambda _c, ev: self._message(ev))
        c.connect()  # returns when it is over

    def _lost(self) -> None:
        self._synced.clear()
        self.say("disconnected")

    def _connected(self) -> None:
        try:
            me = self.client.me or self.client.get_me()
            self.mine = {x for x in (bare(me.JID), bare(me.LID)) if x}
            if not self.mine:
                raise RuntimeError("WhatsApp didn't say which account this is")
        except Exception as e:  # without it, groups and your own chat can't be told apart
            self.say("problem", text=str(e)[:200], stop=True)
            return
        self.say("connected", me=bare(me.JID), name=me.PushName)
        self._synced.wait(SYNC_AT_MOST_S)
        if self.client.is_connected:
            self.say("synced")

    def _message(self, ev: Any) -> None:
        try:
            m = read_message(ev, self.mine)
            if m is None:
                return
            m["known"] = None if m["group"] else self._known(m["chat"], m["alt"])
            m["chat_name"] = self._group_name(ev.Info.MessageSource.Chat) if m["group"] else (
                self._name(m["chat"], m["alt"]) or ("" if m["from_me"] else m["sender_name"]))
            self.say("message", message=m)
        except Exception as e:
            self.say("problem", text=f"A message could not be read: {type(e).__name__}")

    # ------------------------------------------------------------------ names
    def _book(self) -> dict[str, str]:
        """Your contacts. Only the ones you saved: everybody who ever wrote has an entry with a name of their own."""
        if self.contacts is None or time.monotonic() - self.contacts_at > 300:
            self.contacts = {bare(c.JID): c.Info.FullName or c.Info.FirstName for c in self.client.contact.get_all_contacts()
                             if c.Info.FullName or c.Info.FirstName}
            self.contacts_at = time.monotonic()
        return self.contacts

    def _name(self, *ids: str) -> str:
        return next((self._book()[i] for i in ids if i in self._book()), "")

    def _known(self, *ids: str) -> bool | None:
        """None while your contacts aren't here yet: then nobody counts as unknown."""
        return None if not self._book() else bool(self._name(*ids))

    def _group_name(self, jid: Any) -> str:
        key = bare(jid)
        if key not in self.groups:
            try:
                self.groups[key] = self.client.get_group_info(jid).GroupName.Name
            except Exception:
                return ""
        return self.groups[key]

    # ------------------------------------------------------------------ what it is told to do
    def obey(self, cmd: dict[str, Any]) -> None:
        do = cmd.get("do")
        try:
            if do == "send":
                self.say("done", id=cmd["id"], sent=self._send(cmd))
            elif do == "groups":
                self.groups = {bare(g.JID): g.GroupName.Name for g in self.client.get_joined_groups()}
                self.say("groups", groups=self.groups)
            elif do == "logout":
                self.client.logout()
                self.say("loggedout")
        except Exception as e:
            why = str(e)[:200] or type(e).__name__
            if do == "logout":
                return self.say("loggedout", error=why)
            self.say("done", id=cmd["id"], error=why) if do == "send" else self.say("problem", text=why)

    def _send(self, cmd: dict[str, Any]) -> str:
        from neonize.proto.waE2E.WAWebProtobufsE2E_pb2 import ContextInfo, ExtendedTextMessage, Message
        from neonize.utils.jid import build_jid

        user, _, server = cmd["chat"].partition("@")
        message, quote = Message(conversation=cmd["text"]), cmd.get("quote")
        if quote:
            message = Message(extendedTextMessage=ExtendedTextMessage(text=cmd["text"], contextInfo=ContextInfo(
                stanzaID=quote["id"], participant=quote["sender"], quotedMessage=Message(conversation=quote["text"]))))
        return self.client.send_message(build_jid(user, server), message).ID


def main() -> int:
    # The library prints to stdout now and then. Keep the real one for ourselves and send that elsewhere.
    out = os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n")
    os.dup2(2, 1)
    link = Link(out)

    def listen() -> None:
        for line in sys.stdin.buffer:
            try:
                cmd = json.loads(line)
            except ValueError:
                continue
            threading.Thread(target=link.obey, args=(cmd,), daemon=True).start()
        os._exit(0)  # HeyAgent is gone, so nobody could stop this any more

    threading.Thread(target=listen, daemon=True).start()
    try:
        link.start(sys.argv[1])
        code = 0
    except BaseException as e:
        link.say("problem", text=f"{type(e).__name__}: {e}"[:300])
        code = 1
    out.flush()
    os._exit(code)  # the library leaves threads behind


if __name__ == "__main__":
    sys.exit(main())
