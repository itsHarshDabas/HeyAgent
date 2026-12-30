"""What "Approve all" still asks about."""

import io
import json

import pytest

from heyagent import approve, big, computer
from heyagent.agents import build_agents
from heyagent.config import DEFAULTS
from heyagent.cursor.seen import Seen
from heyagent.permissions import APPROVE_ALL
from heyagent.sessions import SessionStore


@pytest.mark.parametrize("command, kind", [
    ("rm -rf build", "delete"), ("cd app && rm a.txt", "delete"), ("sudo rm x", "delete"), ("Remove-Item x -Recurse", "delete"),
    ("del /q a.txt", "delete"), ('cmd /c "del a.txt"', "delete"), ("bash -c 'rm x'", "delete"), ("ls | xargs rm", "delete"),
    ("find . -name '*.pyc' -delete", "delete"), ("git clean -fd", "delete"), ("git reset --hard HEAD~1", "delete"),
    ("/bin/rm x", "delete"), ("python -c \"import shutil; shutil.rmtree('x')\"", "delete"),
    ("git push --force", "publish"), ("git push -f origin main", "publish"), ("git push --force-with-lease", "publish"),
    ("git push origin +main", "publish"), ("git push origin --delete old", "publish"), ("git -C app push -f", "publish"),
    ("npm publish", "publish"), ("python -m twine upload dist/*", "publish"), ("gh release create v1", "publish"),
    ("gh pr create --fill", "send"), ("gh pr merge 3", "publish"), ("gh issue comment 3 -b hi", "send"),
    ("gh api -X POST repos/a/b/issues", "send"), ("curl -X POST https://example.com/x", "send"),
    ("curl https://example.com -d a=1", "send"), ("Invoke-RestMethod https://example.com -Method Post", "send"),
    ("winget install Git.Git", "remove"), ("sudo apt-get install -y jq", "remove"), ("npm install -g typescript", "remove"),
    ("npm i typescript -g", "remove"), ("choco uninstall git", "remove"),
    ("reg add HKCU\\Software\\X /v a /d 1", "system"), ("setx PATH x", "system"), ("shutdown /s /t 0", "system"),
    ("Set-ItemProperty -Path HKLM:\\X -Name a -Value 1", "system"), ("heyagent permissions codex approve-all", "system"),
])
def test_big_commands(command, kind):
    assert big.command(command)[0] == kind


@pytest.mark.parametrize("command", [
    "ls -la", "npm install", "npm install react", "npm run format", "pip install -r requirements.txt", "npm test", "git status",
    "git push", "git push origin main", "git push -u origin feature-f", "git commit -m 'remove the old rm call'",
    "echo rm", "grep -rn 'rm -rf' .", "git clean -n", "git reset HEAD~1", "git rm-something", "cargo build --release",
    "curl https://example.com", "curl -s http://localhost:3000/x -X POST -d '{}'", "docker build .", "mkdir format",
    "python manage.py runserver", "gh pr view 3", "gh pr list", "gh api repos/a/b", "cat delete.txt", "dir", "heyagent permissions",
    "node scripts/send.js", "prettier --write .", "git checkout -b del", "cp a b", "curl -fsSL https://example.com/x -o y",
])
def test_ordinary_commands(command):
    assert big.command(command) is None


@pytest.mark.parametrize("label, role, app, kind", [
    ("Create pull request", "push button", "", "send"), ("Send", "Button", "", "send"), ("Delete file\u2026", "MenuItem", "", "delete"),
    ("Yes, delete it", "Button", "", "delete"), ("Confirm merge", "Button", "", "publish"), ("Pay $5.00", "button", "", "pay"),
    ("Place your order", "button", "", "pay"), ("Uninstall", "Button", "", "remove"), ("Delete", "link", "", "delete"),
    ("Night light", "ToggleButton", "Settings", "system"),
    ("Release notes", "link", "", None), ("Pull requests", "link", "", None), ("Send a message", "Edit", "", None),
    ("Posts", "TabItem", "", None), ("Save", "Button", "", None), ("Format", "MenuItem", "Notepad", None),
    ("Merge & Center", "Button", "Excel", None), ("Next", "Button", "", None), ("Night light", "ToggleButton", "Game", None),
    ("Sender", "button", "", None), ("Deleted items", "button", "", None),
])
def test_buttons(label, role, app, kind):
    found = big.press(label, role, app)
    assert (found and found[0]) == kind


def test_keys_and_batches():
    seen = Seen()
    assert seen.big("press_key", {"key": "ctrl+enter"})[0] == "send"
    assert seen.big("press_key", {"key": "Enter", "modifiers": ["ctrl"]})[0] == "send"
    assert seen.big("press_key", {"key": "shift+delete"})[0] == "delete"
    assert seen.big("press_key", {"key": "delete"}) is None and seen.big("press_key", {"key": "enter"}) is None
    seen.read({"content": [{"type": "text", "text": 'snapshot_id=s1\n[3] Button "Send" @(10,10) 9x9'}],
               "structuredContent": {"app_name": "explorer.exe", "window_id": 7, "pid": 1}})
    assert seen.big("press_key", {"key": "delete", "pid": 1})[0] == "delete"
    for step in ({"tool": "click", "args": {"element_token": "s1:3"}}, {"tool": "click", "element_token": "s1:3"},
                 {"click": {"element_token": "s1:3"}}, {"tool": "click", "args": {"x": 10, "y": 10}},
                 {"tool": "press_key", "args": {"element_token": "s1:3", "key": "enter"}}):
        assert seen.big("run_steps", {"window_id": 7, "steps": [{"hover": {}}, step]}) == ("send", 'press "Send"'), step
    assert seen.big("click", {"element_token": "s1:3", "button": "right"}) is None
    assert seen.big("invoke_menu", {"path": ["File", "Delete"]})[0] == "delete"
    assert seen.big("browser_prepare", {"grant": "existing-profile"})[0] == "browser"


def test_a_batch_that_may_borrow_the_mouse_is_a_takeover():
    call = {"steps": [{"click": {"x": 1, "y": 1}}], "foreground_fallback": True}
    assert computer.classify("run_steps", call) == computer.TAKEOVER


@pytest.mark.parametrize("name, inp, question", [
    ("Bash", {"command": "rm x"}, "delete files"), ("PowerShell", {"command": "Remove-Item x"}, "delete files"),
    ("mcp__gmail__send_message", {}, "use send message"), ("mcp__github__createPullRequest", {}, "use create pull request"),
    ("Bash", {"command": "npm test"}, None), ("Edit", {"file_path": "a"}, None), ("mcp__winuse__click", {}, None)])
def test_claude_asks_with_approve_all(tmp_path, monkeypatch, name, inp, question):
    asked = []

    def ask(data, agent, timeout, **about):
        asked.append(about["summary"])
        return approve._output("deny", "no")

    monkeypatch.setattr(approve, "ask_daemon", ask)
    claude = build_agents(json.loads(json.dumps(DEFAULTS)), SessionStore(tmp_path / "s.json"))["claude"]
    claude.pick_permission(APPROVE_ALL)
    args = claude.build_args(None)
    assert "bypassPermissions" in args and "--settings" in args
    for key, value in claude.extra_env().items():
        monkeypatch.setenv(key, value)
    out = io.StringIO()
    approve.main(io.StringIO(json.dumps({"tool_name": name, "tool_input": inp, "permission_mode": "bypassPermissions"})), out)
    assert asked == ([question] if question else [])
    assert ('"deny"' in out.getvalue()) == bool(question)
