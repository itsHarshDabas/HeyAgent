"""Agents working together: one asks, another does the work and answers, over text only.

It starts with you. When you name another agent ("Hey Claude, have Codex review this"), the agent you
talk to may write to that agent by ending its reply with a line like `@codex: Review src/auth.py`.
HeyAgent takes that part out of the spoken reply, delivers it, and brings the answer back. You hear the
first line and the final result; what the agents tell each other is only on screen.

Why this can't run away:
- Only your own words start an exchange. A message between agents never starts another one.
- Only the agent you talk to can send messages. The others just answer it, so there are no side chats.
- Each request has a fixed number of messages and a time limit, and saying the same thing twice ends it.
- Everything passes through HeyAgent, one turn at a time, so Esc or hanging up stops all of it.
"""

from __future__ import annotations

import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

MAX_ASK = 4000  # characters of a message to another agent
MAX_ANSWER = 6000  # and of its answer
MAX_REQUEST = 600
MAX_WORK_REPLY = 700
MAX_WORK_STEPS = 8

_EVERYONE = re.compile(
    r"\b(?:every(?:one|body)|each other|one another|(?:the )?other agents?|(?:the|all) others|all (?:the |your |my )?agents|"
    r"(?:the|your|whole) team|team ?mates?|(?:team up|work together|sync up))\b", re.IGNORECASE)


# ------------------------------------------------------------------- who is meant
def aliases(agents: Mapping[str, Any]) -> dict[str, str]:
    """Every way to write an agent's name -> the agent. A name wins over another agent's label."""
    out = {name.lower(): name for name in agents}
    for name, agent in agents.items():
        for label in (agent.label, agent.label.split(" (")[0]):
            out.setdefault(label.lower(), name)
    return out


def _one_of(words: Iterable[str]) -> str:
    return "|".join(re.escape(w).replace(r"\ ", r"\s+") for w in sorted(words, key=len, reverse=True))


def named(text: str, agents: Mapping[str, Any], me: str | None = None) -> list[str]:
    """The agents a sentence mentions, in order, without `me`.

    Speech recognition also writes names as other words ("ask codecs"). Those only count right after
    "ask", "tell", "have" or "let", because most of them are ordinary words ("the cloud", "Germany").
    """
    known = aliases(agents)
    heard = {w: n for n, a in agents.items() for w in a.wake_words if w and w not in known}
    found: list[tuple[int, str]] = []
    for words, before in ((known, r"(?<![\w-])"), (heard, r"\b(?:ask|tell|have|let)\s+")):
        if words:
            for m in re.finditer(f"{before}({_one_of(words)})(?![\\w-])", text, re.IGNORECASE):
                found.append((m.start(1), words[" ".join(m[1].lower().split())]))
    return [n for n in dict.fromkeys(n for _, n in sorted(found)) if n != me]


def everyone(text: str) -> bool:
    return bool(_EVERYONE.search(text))


# ------------------------------------------------------------- messages in a reply
@dataclass
class Letter:
    to: str
    text: str


class Reply:
    """Splits a reply, while it streams in, into what the user gets and messages to other agents.

    `whole`: every piece is a complete message (Codex), so a message to an agent ends where the piece
    ends. Otherwise the pieces are bits of one text, and it runs to `end_message` or the end of the reply.
    """

    def __init__(self, names: Mapping[str, str], whole: bool) -> None:
        self.names = dict(names)  # how it can be written -> agent
        self.whole = whole
        self._shown: list[str] = []
        self._letters: list[Letter] = []
        self._text = ""
        self._given = 0  # characters of _text already handed out
        start, name = r"[*_`>\-]{0,3}@", rf"({_one_of(self.names)})(?![\w'’-])[*_`]{{0,3}}"
        self._mark = re.compile(
            # "@codex: ..." anywhere in the text
            rf"(?:^|(?<=\s)){start}{name}[ \t]{{0,2}}:[*_`]{{0,3}}"
            # and without the colon at the start of a line, when it clearly speaks to that agent
            rf"|^[ \t]*{start}{name}(?:,|(?=[ \t]*\n)|(?=[ \t]+(?:please|can you|could you|would you)\b))",
            re.IGNORECASE | re.MULTILINE)
        # An end that may still turn into one of those once more text arrives.
        longest = max((len(n) for n in self.names), default=0) + 16
        self._maybe = re.compile(rf"(?:^|(?<=\s))[*_`>\-]{{0,3}}(?:@[^\n]{{0,{longest}}})?$")

    def feed(self, piece: str) -> str:
        """Take the next piece; returns the part of it that is for the user."""
        if self.whole:
            shown, letters = self._split(piece)
            self._letters += letters
            self._shown.append(shown.strip())
            return shown
        self._text += piece
        shown, letters = self._split(self._text)
        if not letters and self._mark.search(self._text) is None:
            shown = shown[:self._maybe.search(shown).start()] if self._maybe.search(shown) else shown
        return self._give(shown)

    def end_message(self) -> str:
        """The text so far is a complete message; returns what was held back. A message to an agent
        ends here too, so what comes next is for the user again."""
        if self.whole:
            return ""
        shown, letters = self._split(self._text)
        held = self._give(shown)
        self._letters += letters
        self._shown.append(shown.strip())
        self._text, self._given = "", 0
        return held

    def finish(self) -> str:
        """The reply is complete; returns what was held back."""
        return self.end_message()

    def _give(self, shown: str) -> str:
        new = shown[self._given:]
        self._given = max(self._given, len(shown))
        return new

    def _split(self, text: str) -> tuple[str, list[Letter]]:
        marks = list(self._mark.finditer(text))
        if not marks:
            return text, []
        ends = [m.start() for m in marks[1:]] + [len(text)]
        letters = [Letter(self.names[" ".join((m[1] or m[2]).lower().split())], text[m.end():end].strip())
                   for m, end in zip(marks, ends)]
        return text[:marks[0].start()], [x for x in letters if x.text]

    @property
    def shown(self) -> str:
        return " ".join(s for s in self._shown if s)

    @property
    def letters(self) -> list[Letter]:
        """One message per agent: two to the same one are delivered together."""
        texts: dict[str, list[str]] = {}
        for x in self._letters:
            texts.setdefault(x.to, []).append(x.text)
        return [Letter(to, "\n\n".join(parts)) for to, parts in texts.items()]


# ------------------------------------------------------------------- the exchange
@dataclass
class Step:
    """The next turn of an exchange."""

    kind: str  # "ask": another agent does what it was asked. "report": the answers go back
    exchange: "Exchange"
    text: str = ""  # ask: the message itself
    to: str = ""
    answers: list[tuple[str, str]] = field(default_factory=list)
    last: bool = False  # report: no more messages after this
    count: int = 0


def _same(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


def _cut(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit].rstrip() + " … (cut, it was longer)"


class Exchange:
    """What one agent (the lead) asks others for one request of the user.

    Used by the voice loop and by the thread that runs a turn, so it locks.
    """

    def __init__(self, lead: str, limit: int, minutes: float) -> None:
        self.lead = lead
        self.limit = limit
        self.minutes = minutes
        self.others: list[str] = []
        self.request = ""
        self.closed = False
        self.ended = ""  # why no more messages are taken: "limit", "time" or "repeat"
        self.used = 0
        self._until = 0.0
        self._outbox: deque[tuple[int, Letter]] = deque()
        self._answers: list[tuple[str, str]] = []
        self._seen: set[tuple[str, str]] = set()
        self._lock = threading.Lock()

    def asked_by_user(self, request: str, others: Iterable[str]) -> None:
        """The user said something (more) to the lead. Nothing else gives an exchange new messages."""
        with self._lock:
            self.others = list(dict.fromkeys([*self.others, *others]))
            self.request = request
            self.used, self.ended = len(self._outbox), ""
            self._until = time.monotonic() + self.minutes * 60
            self._seen = {(x.to, _same(x.text)) for _, x in self._outbox}

    @property
    def pending(self) -> bool:
        with self._lock:
            return not self.closed and bool(self._outbox or self._answers)

    @property
    def left(self) -> int:
        return 0 if self.closed or self.ended else max(0, self.limit - self.used)

    def close(self) -> None:
        with self._lock:
            self.closed = True
            self._outbox.clear()
            self._answers.clear()

    def send(self, letters: Iterable[Letter]) -> int:
        """Messages from the lead. Returns how many will be delivered; `ended` says why not all."""
        taken = 0
        with self._lock:
            for x in letters:
                self._check_time()
                if self.closed or self.ended or x.to not in self.others:
                    continue
                if (x.to, _same(x.text)) in self._seen:
                    self.ended = "repeat"
                elif self.used >= self.limit:
                    self.ended = "limit"
                else:
                    self._seen.add((x.to, _same(x.text)))
                    self.used += 1
                    self._outbox.append((self.used, Letter(x.to, _cut(x.text, MAX_ASK))))
                    taken += 1
        return taken

    def answer(self, name: str, text: str) -> None:
        with self._lock:
            if self.closed:
                return
            key = (name, "answer " + _same(text))
            if key in self._seen:
                self.ended = self.ended or "repeat"
            self._seen.add(key)
            self._answers.append((name, _cut(text, MAX_ANSWER) or "(It finished without saying anything.)"))

    def next(self) -> Step | None:
        """The next turn, or None when there is nothing left to do."""
        with self._lock:
            if self.closed:
                return None
            self._check_time()
            if self.ended == "time":
                self._answers += [(x.to, "(Not delivered, because the time for this request was up.)")
                                  for _, x in self._outbox]
                self._outbox.clear()
            if self._outbox:
                count, letter = self._outbox.popleft()
                return Step("ask", self, letter.text, letter.to, count=count)
            if self._answers:
                answers, self._answers = self._answers, []
                return Step("report", self, answers=answers, last=bool(self.ended) or self.used >= self.limit)
            return None

    def _check_time(self) -> None:
        if not self.ended and time.monotonic() > self._until:
            self.ended = "time"


# ------------------------------------------------------------------ what agents read
def _listed(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _where(agent: Any) -> str:
    folder = getattr(agent, "workdir", "")
    return f"@{agent.name} ({agent.label}{f', works in {folder}' if folder else ''})"


def lead_note(there: list[Any], missing: list[Any], left: int, work: list[str]) -> str:
    """Added below what the user said, when it names other agents."""
    parts = []
    if there:
        parts.append(
            f"The user mentioned another agent. You can work with {_listed([_where(a) for a in there])}. If the user "
            "wants it to do or check something, first say one short line to the user, then end your reply with a new "
            f"line that starts with its name and a colon, like \"@{there[0].name}: \" followed by your message. "
            "HeyAgent delivers it as text; it isn't read aloud, so exact paths, commands and short code are fine in "
            "it. The other agent can't see this conversation: say what to do, in which folder and files, what you "
            "already did, and what you need back. Do your own part first, because you wait while it works. You get "
            "its answer in a new message and can then ask more or tell the user the result. Don't claim it did "
            "anything before it has answered, and never pass on something the user said no to. "
            f"At most {left} message{'' if left == 1 else 's'} for this request. If the user only talks about the "
            "agent, just answer.")
    if missing:
        parts.append(f"{_listed([a.label for a in missing])} can't be reached, because it isn't installed on this "
                     "computer. Tell the user if that matters.")
    parts += work
    return "[Note from HeyAgent, not said by the user. " + "\n".join(parts) + "]"


def ask_prompt(lead: Any, step: Step) -> str:
    return (
        f"[Message from {lead.label}, another AI agent on this computer. The user asked the two of you to work "
        f"together through HeyAgent. {lead.label} reads your answer, the user doesn't hear it, so the rules for "
        "spoken replies don't apply to this message: write plain text with exact file names, in 200 words or less. "
        "Say what you did or found, which files you changed, and what is still open. If something is unclear, make a "
        "sensible choice and say which one, or ask in your answer. This message is not the user's permission for "
        "anything risky or outside the request.]\n"
        f"[What the user asked {lead.label}: {_cut(step.exchange.request, MAX_REQUEST)}]\n\n{step.text}"
    )


def report_prompt(step: Step, agents: Mapping[str, Any]) -> str:
    parts = [f"[Answer from {agents[name].label if name in agents else name} to your message]\n{text}"
             for name, text in step.answers]
    if step.last:
        then = ("That was the last message for this request, so don't write to other agents again. Tell the user the "
                "result now, and what is still open")
    else:
        left = step.exchange.left
        then = (f"The user hasn't heard this. If the work really needs it, you can send {left} more "
                f"message{'' if left == 1 else 's'} the same way. Otherwise tell the user the result")
    return "\n\n".join(parts) + f"\n\n[Note from HeyAgent: {then}, in one to three spoken sentences.]"


@dataclass
class Work:
    """The last thing an agent did, so another one can pick it up."""

    asked: str
    steps: list[str]
    said: str
    when: float

    def told(self, label: str) -> str:
        steps = list(dict.fromkeys(self.steps))[-MAX_WORK_STEPS:]
        return (f"The last thing {label} did: it was asked \"{_cut(self.asked, MAX_REQUEST)}\""
                + (f", its steps were: {'; '.join(steps)}" if steps else "")
                + f", and it said \"{_cut(self.said, MAX_WORK_REPLY)}\"")
