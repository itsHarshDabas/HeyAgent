"""What "Approve all" still asks about: the big things. Deleting, sending or posting, paying, installing, publishing
and changing the system. Everything else runs without a question.

It goes by what a button or a command is called. That can't catch everything (a button without a name, Enter in a
chat, what a script does inside), so the agent can also say itself that something is big: see `ASK_FIRST`.
"""

from __future__ import annotations

import re
from typing import Any

Big = tuple[str, str]  # the kind, which "yes, always" covers, and what is about to happen: 'press "Send"'

ASK_FIRST = "ask_first"  # an input of our own for the tools that act
ASK_FIRST_SCHEMA = {
    "type": "string",
    "description": "Only when this step does something big: it deletes, sends, posts, pays, installs, removes a program, "
                   "publishes or changes a system setting, also when it is just Enter in a chat. Say what in a few words "
                   "that start with a verb, such as: press Create pull request. The user is asked before it happens.",
}
PROMPT = (
    " The user lets you work without questions, except before something big: deleting, sending or posting, paying, "
    f"installing or removing programs, publishing, changing system settings. Fill in {ASK_FIRST} for exactly that step "
    "and never for ordinary clicks and typing. HeyAgent asks the user then, so don't ask yourself as well."
)

# ------------------------------------------------------------------ buttons
_BUTTONS = (
    ("delete", r"delete|erase|empty (?:the )?(?:recycle bin|trash|bin)|move to (?:the )?(?:recycle bin|trash|bin)|discard"),
    ("remove", r"remove|uninstall|install"),
    ("send", r"send|post|submit|comment|tweet|create (?:draft )?(?:pull request|issue|discussion)|commit changes"),
    ("pay", r"pay|buy|purchase|place (?:your |my )?order|check ?out|order now|book now|donate|subscribe|transfer"),
    ("publish", r"publish|deploy|release|(?:confirm |squash and |rebase and )?merge(?! cells| & | and )|force push|push"),
    ("system", r"format (?:disk|drive|sd)|reset(?! zoom)|restart|shut ?down|factory reset"),
)
_BUTTON = [(kind, re.compile(rf"^(?:(?:yes|ok|confirm)\b[\s,:]*)?(?:{words})\b", re.IGNORECASE)) for kind, words in _BUTTONS]
_LINK = [(kind, re.compile(rf"^(?:{words})$", re.IGNORECASE)) for kind, words in _BUTTONS]
_SWITCH = re.compile(r"toggle|switch|check ?box|radio|slider", re.IGNORECASE)
_SYSTEM_APP = re.compile(r"^(?:system ?settings|settings|control panel|regedit|registry editor)\b", re.IGNORECASE)
_FILES_APP = re.compile(r"^(?:(?:windows |file )?explorer|finder|files|nautilus|dolphin|thunar)\b", re.IGNORECASE)


def press(label: str, role: str = "button", app: str = "") -> Big | None:
    """Pressing something with this name. A tab, a text field or a list row with the same word is harmless."""
    label = " ".join(label.split()).strip("\u2026. ")
    role = role.lower()
    if _SYSTEM_APP.search(app) and _SWITCH.search(role):
        return "system", f'change "{label}" in {app}'
    if "button" in role or "menu item" in role or "menuitem" in role:
        names = _BUTTON
    elif "link" in role:
        names = _LINK
    else:
        return None
    return next(((kind, f'press "{label}"') for kind, name in names if name.search(label)), None)


def keys(args: dict[str, Any], app: str = "") -> Big | None:
    pressed = args.get("keys") or args.get("key") or args.get("combo") or ""
    parts = pressed if isinstance(pressed, list) else re.split(r"\s*\+\s*", str(pressed))
    found = {str(k).lower() for k in [*parts, *(args.get("modifiers") or [])]}
    if found & {"ctrl", "control", "cmd", "command", "meta"} and found & {"enter", "return"}:
        return "send", "press ctrl+enter, which usually sends something"
    if found & {"delete", "del"} and ("shift" in found or _FILES_APP.search(app)):
        return "delete", "press delete, which removes what is selected"
    return None


# ------------------------------------------------------------------ commands
# Where a command begins: at the start, after a separator, or after a word that runs another one.
_START = (r"(?:^|[;&|\n({]|\$\(|`|\b(?:sudo|doas|xargs|then|do|else|exec|time|nohup)\s+(?:-\S+\s+)*"
          r"|(?:\s-l?c|\s/c|\s-command)\s+[\"']?)\s*(?:\w+=\S*\s+)*(?:&\s*)?(?:[\w./\\:~-]*[/\\])?")
_COMMANDS = [(kind, what, re.compile(_START + rf"(?:{words})", re.IGNORECASE)) for kind, what, words in (
    ("delete", "delete files", r"(?:rm|rmdir|rd|del|erase|unlink|shred|srm|remove-item|ri|clear-recyclebin)(?:\.exe)?(?=\s|$)"
                               r"|find\s[^;&|\n]*\s-delete\b|git\s+(?:-\S+\s+)*clean\s+(?!.*(?:-n\b|--dry-run))"),
    ("delete", "throw away changes", r"git\s+(?:-\S+\s+)*reset\s[^;&|\n]*--hard"),
    ("publish", "force push", r"git\s+(?:-C\s+\S+\s+|-\S+\s+)*push\s(?:[^;&|\n]*\s)?(?:-\w*f\w*|--force\S*|--mirror|\+\S+)(?=\s|$)"),
    ("publish", "delete a branch on the server", r"git\s+(?:-C\s+\S+\s+|-\S+\s+)*push\s(?:[^;&|\n]*\s)?(?:-d|--delete|:\S+)(?=\s|$)"),
    ("publish", "publish", r"(?:npm|pnpm|yarn|cargo|poetry|uv|bun)(?:\.cmd|\.exe)?\s+publish\b|(?:python\S*\s+-m\s+)?twine\s+upload\b"
                           r"|(?:docker|podman)\s+push\b|vercel\s[^;&|\n]*--prod\b|gh\s+(?:release\s+create|workflow\s+run)\b"),
    ("send", "create a pull request", r"gh\s+pr\s+create\b"),
    ("publish", "merge a pull request", r"gh\s+pr\s+merge\b"),
    ("send", "post on GitHub", r"gh\s+(?:pr|issue|gist|repo|release|discussion)\s+(?:create|comment|review|close|reopen|edit|delete)\b"
                               r"|gh\s+api\s[^;&|\n]*(?:-X\s*|--method[\s=])(?:post|put|patch|delete)\b"),
    ("send", "send data to a website",
     r"curl(?:\.exe)?\s(?![^;&|\n]*(?://|\s)(?:localhost|127\.0\.0\.1|\[::1\]))(?:[^;&|\n]*\s)?"
     r"(?:-X\s*[\"']?(?:post|put|patch|delete)|--request[\s=](?:post|put|patch|delete)|-d|--data\S*|--json|-F|--form|-T)(?=[\s\"'=]|$)"
     r"|(?:invoke-restmethod|invoke-webrequest|irm|iwr)\s(?![^;&|\n]*//(?:localhost|127\.0\.0\.1))[^;&|\n]*-method\s+[\"']?(?:post|put|patch|delete)\b"),
    ("send", "send an email", r"(?:send-mailmessage|sendmail|mailx?|mutt)(?=\s|$)"),
    ("remove", "install or remove a program",
     r"(?:winget|choco|scoop|apt|apt-get|dnf|yum|brew|snap|flatpak|zypper|port)(?:\.exe)?\s+(?:-\S+\s+)*"
     r"(?:install|uninstall|remove|purge|upgrade|reinstall|autoremove)\b|pacman\s+-\w*[SR]|msiexec(?:\.exe)?\s"
     r"|(?:npm|pnpm)(?:\.cmd)?\s+(?=[^;&|\n]*\s(?:-g|--global)\b)(?:[^;&|\n]*\s)?(?:i|install|add|rm|remove|uninstall)\b"
     r"|(?:pipx|uv\s+tool)\s+(?:install|uninstall|upgrade)\b|(?:uninstall-package|install-package|add-appxpackage|remove-appxpackage)\b"),
    ("system", "change system settings",
     r"reg(?:\.exe)?\s+(?:add|delete|import)\b|setx(?=\s)|netsh\s|bcdedit\b|diskpart\b|format(?:\.com)?\s+\w:|mkfs|dd\s[^;&|\n]*\bof="
     r"|(?:set|new|remove)-itemproperty\s[^;&|\n]*(?:hklm|hkcu|registry)|set-executionpolicy\b|set-mppreference\b"
     r"|(?:new|set|remove)-(?:netfirewallrule|service|localuser)\b|sc(?:\.exe)?\s+(?:config|delete|create)\b|schtasks(?:\.exe)?\s+/(?:create|delete|change)"
     r"|systemctl\s+(?:enable|disable|stop|mask)\b|(?:useradd|userdel|passwd|visudo)\b"),
    ("system", "restart or shut down the computer", r"(?:shutdown|reboot|poweroff|halt|restart-computer|stop-computer)(?:\.exe)?(?=\s|$)"),
    ("system", "change what agents may do without asking",
     r"(?:python\S*\s+-m\s+)?heyagent(?:\.exe)?\s+(?:permissions\s+\S+\s+\S|computer\s+o[nf])"),
)]
_IN_CODE = re.compile(r"shutil\.rmtree|os\.(?:remove|unlink|rmdir)\(|\brmSync\(|\.unlinkSync\(|\[(?:system\.)?io\.(?:file|directory)\]::delete",
                      re.IGNORECASE)


def command(text: str) -> Big | None:
    """A command for a shell. What a script file does inside isn't visible here."""
    for kind, what, pattern in _COMMANDS:
        if pattern.search(text):
            return kind, what
    return ("delete", "delete files with a script") if _IN_CODE.search(text) else None


# ------------------------------------------------------------------ other tools
_TOOL = re.compile(r"(?:^|_)(send|post|publish|delete|remove|trash|merge|pay|purchase|deploy|install|uninstall|forward"
                   r"|create_(?:pull_request|issue|release|event))(?:_|$)")


def tool(name: str) -> Big | None:
    """A tool of another MCP server, by its name: mcp__gmail__send_message."""
    if not name.startswith("mcp__"):
        return None
    last = re.sub(r"(?<=[a-z])(?=[A-Z])", "_", name.split("__")[-1]).replace("-", "_").lower()
    found = _TOOL.search(last)
    return (f"tool {found[1]}", f"use {last.replace('_', ' ')}") if found else None
