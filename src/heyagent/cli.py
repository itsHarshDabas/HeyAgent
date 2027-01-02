"""`heyagent` command line."""

from __future__ import annotations

import argparse
import sys
import time

from heyagent import __version__
from heyagent import config as config_mod
from heyagent import paths


def _cfg(args):
    from pathlib import Path

    return config_mod.load(Path(args.config) if getattr(args, "config", None) else None)


def _tolerant_output() -> None:
    """Never fail on a character the terminal can't show. On Windows, output that is piped or sent to
    a file uses an old code page, and one curly quote in a reply ended the command with a traceback."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(errors="replace")
            except (OSError, ValueError):
                pass


def cmd_init(args) -> int:
    try:
        p = config_mod.write_template(force=args.force)
    except FileExistsError as e:
        print(f"Config already exists: {e}  (use --force to overwrite)")
        return 1
    print(f"Wrote {p}")
    return 0


def cmd_run(args) -> int:
    from heyagent.control import daemon_running
    from heyagent.daemon import run_foreground

    if daemon_running():
        # Two of them would both listen to the microphone and answer.
        print("HeyAgent is already running in the background. Stop it first with `heyagent stop`, "
              "or open it with `heyagent tui`.")
        return 1

    return run_foreground(args.config, quiet=args.quiet)


def cmd_start(args) -> int:
    from heyagent.daemon import ensure_current, running_version

    if running_version() == __version__:
        print("HeyAgent is already running.")
        return 0
    pid = ensure_current(args.config)
    print(f"HeyAgent is running in the background (pid {pid}). Say 'Hey Claude'. Logs: {paths.log_path()}")
    return 0


def cmd_stop(args) -> int:
    from heyagent.control import daemon_running
    from heyagent.daemon import stop_daemon

    if not daemon_running():
        print("HeyAgent is not running.")
        return 0
    if stop_daemon():
        print("Stopped.")
        return 0
    print("HeyAgent did not stop. End its Python process in the task manager.")
    return 1


def cmd_status(args) -> int:
    from heyagent.control import ControlClient

    try:
        c = ControlClient()
    except (OSError, ValueError):
        print("HeyAgent is not running. Start it with `heyagent start` or `heyagent tui`.")
        return 1
    h = c.hello
    c.close()
    print(f"Running (pid {h.get('pid')}, version {h.get('version') or 'older than 0.2.1'}), "
          f"state: {h.get('state')}, TTS: {h.get('tts')}")
    from heyagent import web

    if web.address():
        print(f"  Web page: {web.address()} (open it with `heyagent web`)")
    if h.get("version") != __version__:
        print(f"  This is not the installed version ({__version__}). Run `heyagent stop`, then `heyagent start`.")
    for a in h.get("agents", []):
        sid = (a.get("session") or {}).get("session_id") or "-"
        ok = "ok" if a.get("available") else a.get("detail")
        print(f"  {a['name']:<8} {a['label']:<14} model={a.get('model') or 'default'} voice={a.get('voice') or '-':<11} session={sid}  [{ok}]")
    return 0


def cmd_tui(args) -> int:
    from heyagent.tui import run_tui

    return run_tui(args.config, start=not args.no_start)


def cmd_bubble(args) -> int:
    from pathlib import Path

    from heyagent import bubble
    from heyagent.bubble.hotkey import pretty

    cfg = config_mod.load(Path(args.config) if args.config else None)
    if not bubble.available():
        raise RuntimeError(bubble.missing())
    if not args.no_start:
        from heyagent.daemon import ensure_current, running_version

        if running_version() is None:
            print("Starting HeyAgent in the background...")
        ensure_current(args.config)
    if bubble.is_open():
        print(bubble.ALREADY_OPEN)
        return 0
    keys = cfg.get("bubble", {})
    hint = (f"{pretty(keys.get('next_agent_key', 'ctrl+alt+h'))} switches agent, "
            f"{pretty(keys.get('prev_agent_key', 'ctrl+alt+shift+h'))} goes back.")
    if args.detach:
        bubble.start_detached(args.config)
        print(f"Bubble is up. {hint} Right-click it to close.")
        return 0
    print(f"Bubble is up. {hint} Right-click it to close, or press Ctrl+C here.")
    return bubble.run(cfg, args.config)


def cmd_web(args) -> int:
    """Open the page in the browser, signed in."""
    import webbrowser

    from heyagent import web

    if not _cfg(args)["web"].get("enabled", True):
        raise RuntimeError(f"The web page is turned off. Set enabled = true under [web] in {paths.config_path()}, "
                           "then run `heyagent stop` and `heyagent web`.")
    if not args.no_start:
        from heyagent.daemon import ensure_current, running_version

        if running_version() is None:
            print("Starting HeyAgent in the background...")
        ensure_current(args.config)
    link = web.sign_in_link()
    if not args.link and webbrowser.open(link):
        print(f"HeyAgent is open in your browser at {web.address()}")
        return 0
    print(f"Open this link in a browser on this computer (it works once, for two minutes):\n{link}")
    return 0


def cmd_ask(args) -> int:
    """Text in, text out (and optionally voice out). Handy for testing an agent without a mic."""
    from heyagent.agents import AgentError, build_agents
    from heyagent.sessions import SessionStore

    cfg = _cfg(args)
    agents = build_agents(cfg, SessionStore())
    name = args.agent
    if name not in agents:
        print(f"Unknown agent '{name}'. Configured: {', '.join(agents)}")
        return 2
    text = " ".join(args.text) or sys.stdin.read()
    speaker = None
    if args.speak:
        from heyagent.speech.audio import Player, Speaker
        from heyagent.speech.tts import agent_voice, build_tts

        speaker = Speaker(build_tts(cfg), Player(cfg["audio"].get("output_device")))
        speaker.voice = agent_voice(cfg, name, cfg["agents"][name])

    def on_chunk(chunk: str) -> None:
        if speaker:
            speaker.feed(chunk)

    try:
        reply = agents[name].ask(text, on_chunk=on_chunk)
    except AgentError as e:
        print(f"Error: {e}")
        return 1
    finally:
        agents[name].shutdown()
    print(reply)
    if speaker:
        speaker.flush()
        speaker.wait(120)
    return 0


def cmd_say(args) -> int:
    from heyagent.speech.audio import Player, Speaker
    from heyagent.speech.tts import agent_voice, build_tts

    cfg = _cfg(args)
    speaker = Speaker(build_tts(cfg), Player(cfg["audio"].get("output_device")))
    voice = args.voice
    if not voice and args.agent and args.agent in cfg["agents"]:
        voice = agent_voice(cfg, args.agent, cfg["agents"][args.agent])
    speaker.say(" ".join(args.text) or "Hey! This is HeyAgent. How do I sound?", voice)
    speaker.wait(120)
    return 0


def cmd_voices(args) -> int:
    from heyagent.speech.tts import KOKORO_VOICES, agent_voice

    cfg = _cfg(args)
    print("Natural Kokoro voices (local, free). Set one per agent with `voice = \"...\"`.\n")
    used: dict[str | None, list[str]] = {}
    for n, a in cfg["agents"].items():
        used.setdefault(agent_voice(cfg, n, a), []).append(n)
    for vid, desc in KOKORO_VOICES.items():
        tag = f"  <- {', '.join(used[vid])}" if vid in used else ""
        print(f"  {vid:<12} {desc}{tag}")
    if args.play:
        from heyagent.speech.audio import Player, Speaker
        from heyagent.speech.tts import build_tts

        speaker = Speaker(build_tts(cfg), Player(cfg["audio"].get("output_device")))
        for vid in (args.only or list(KOKORO_VOICES)):
            print(f"Playing {vid}...")
            speaker.say(f"Hi, I'm {vid.split('_')[1].title()}. Want me to take this call?", vid)
            speaker.wait(60)
    return 0


def cmd_models(args) -> int:
    """Which model each agent uses, what an agent offers, or another one for it."""
    from heyagent.agents import build_agents
    from heyagent.control import ControlClient
    from heyagent.sessions import SessionStore

    agents = build_agents(_cfg(args), SessionStore())
    if not args.agent:
        for name, agent in agents.items():
            print(f"  {name:<10} {agent.model or 'default'}")
        print("\nSee what one offers with `heyagent models claude`, pick with `heyagent models claude opus`, and go "
              "back with `heyagent models claude default`.")
        return 0
    agent = agents.get(args.agent)
    if agent is None:
        print(f"Unknown agent '{args.agent}'. Configured: {', '.join(agents)}")
        return 2
    if not args.model:
        group = None
        for m in [*agent.local_models(), *agent.own_models()]:
            if m.group != group:
                group = m.group
                print(f"\n{group or agent.label}")
            mark = "*" if m.id == agent.model else " "
            print(f"{mark} {m.id:<40} {' · '.join(x for x in (m.label if m.label != m.id else '', m.about) if x)}".rstrip())
        print(f"\nIn use: {agent.model or 'the default of ' + agent.label}. Any other name it knows works too.")
        return 0
    model = "" if args.model == "default" else args.model
    try:
        client = ControlClient()
    except (OSError, ValueError):
        client = None
    if client is not None and client.hello.get("version") == __version__:
        from heyagent.models import clean_id

        clean_id(model)
        return _tell(client, {"cmd": "set_model", "agent": agent.name, "model": model}, f"{agent.label} now uses")
    note = agent.pick_model(model)
    config_mod.save_pref(["agents", agent.name, "picked_model"], agent.picked)
    print(" ".join(x for x in (f"{agent.label} now uses {agent.model or 'its default model'}.", note) if x))
    return 0


def _tell(client, command: dict, answer: str) -> int:
    """Have the running HeyAgent do it, and print what it says: a message that starts with `answer`."""
    client.send(command)
    client.sock.settimeout(30)
    try:
        for ev in client.events():
            if ev.get("replay"):
                continue
            if ev.get("type") == "error":
                print(f"Error: {ev.get('message')}")
                return 1
            if ev.get("type") == "log" and str(ev.get("message")).startswith(answer):
                print(ev["message"])
                return 0
    except OSError:
        pass
    finally:
        client.close()
    print("Error: HeyAgent did not answer. Look at `heyagent status`.")
    return 1


def cmd_permissions(args) -> int:
    """What each agent may do without asking, or another mode for one."""
    from heyagent.agents import build_agents
    from heyagent.control import ControlClient
    from heyagent.permissions import LABELS, clean_mode
    from heyagent.sessions import SessionStore

    agents = build_agents(_cfg(args), SessionStore())
    if not args.agent:
        for name, agent in agents.items():
            print(f"  {name:<10} {LABELS[agent.permission]}")
        print("\nSee what one can do with `heyagent permissions claude`, and pick with `heyagent permissions claude "
              "read-only` (or ask, approve-all, default).")
        return 0
    agent = agents.get(args.agent)
    if agent is None:
        print(f"Unknown agent '{args.agent}'. Configured: {', '.join(agents)}")
        return 2
    if not args.mode:
        for row in agent.permissions():
            mark = "*" if row["id"] == agent.permission else " " if row["available"] else "-"
            print(f"{mark} {row['id'] or 'default':<12} {'' if row['available'] else 'Not possible. '}{row['about']}")
        return 0
    try:
        mode = clean_mode(args.mode)
        note = agent.pick_permission(mode)  # says here already what can't be
    except ValueError as e:
        print(f"Error: {e}")
        return 2
    try:
        client = ControlClient()
    except (OSError, ValueError):
        client = None
    if client is not None and client.hello.get("version") == __version__:
        return _tell(client, {"cmd": "set_permission", "agent": agent.name, "mode": mode}, f"Permission for {agent.label}")
    config_mod.save_pref(["agents", agent.name, "picked_permission"], agent.chosen_permission)
    print(" ".join(x for x in (f"Permission for {agent.label}: {LABELS[agent.permission]}.", note) if x))
    return 0


def _set_up(plugin, start: list[str]) -> bool:
    """Let a plugin add its agents to HeyAgent. It says itself what it changes, and asks."""
    import subprocess
    from pathlib import Path

    from heyagent.control import daemon_running
    from heyagent.daemon import start_background, stop_daemon
    from heyagent.plugins import needs_setup

    print(f"{plugin.label} works in one project of yours.")
    while True:
        # Dragging a folder into a terminal puts quotes around it.
        typed = input("Which folder is it in? ").strip().strip("\"'")
        if not typed:
            return False
        folder = Path(typed).expanduser()
        if folder.is_dir():
            break
        print(f"There is no folder {folder}")
    code = subprocess.call([*start, "setup", "--folder", str(folder.resolve())])
    if code or needs_setup(plugin):
        return False
    if daemon_running():
        if input("HeyAgent has to restart to know them. Restart it now? [Y/n] ").strip().lower() in ("n", "no"):
            print("Then run `heyagent stop` and `heyagent start` later.")
            return True
        if not stop_daemon():
            raise RuntimeError("HeyAgent did not stop. Run `heyagent stop`, then `heyagent start`")
    start_background(None)
    return True


def _open_plugin(plugin) -> int:
    import subprocess

    from heyagent.plugins import command, needs_setup

    start = command(plugin)
    if not start:
        raise RuntimeError(f"{plugin.label} isn't installed yet")
    if needs_setup(plugin) and not _set_up(plugin, start):
        print(f"{plugin.label} isn't set up yet. Open it again when you're ready.")
        return 1
    return subprocess.call(start)  # right here: this is a terminal already


def cmd_plugins(args) -> int:
    """Our other tools: what there is, and installing, opening or removing one."""
    from heyagent.plugins import PLUGINS, Plugins, find

    plugins = Plugins()
    if args.do == "list":
        for r in plugins.rows():
            state = {"soon": "coming soon", "available": "not installed"}.get(
                r["state"], f"installed {r['version']}".rstrip())
            print(f"  {r['id']:<10} {state:<16} {r['about']}")
        print("\nInstall one with `heyagent plugins add heyremote`, then `heyagent plugins open heyremote`. "
              "`remove` takes it off again.")
        return 0
    if not args.name:
        print(f"Say which one: {', '.join(p.id for p in PLUGINS)}")
        return 2
    plugin = find(args.name)
    if args.do == "remove":
        print(plugins.remove(plugin.id))
    elif args.do == "open":
        if not args.window:
            return _open_plugin(plugin)
        code = 1  # in a window of its own, which closes with this: leave time to read what went wrong
        try:
            code = _open_plugin(plugin)
        except (EOFError, OSError, RuntimeError, ValueError) as e:
            print(f"Error: {e}")
        if code:
            input("Press Enter to close this window. ")
        return code
    else:
        if plugin.released:
            print(f"Installing {plugin.label}...", flush=True)
        print(plugins.install(plugin.id))
        print(f"Open it with `heyagent plugins open {plugin.id}`. {plugin.first}.")
    return 0


def cmd_whatsapp(args) -> int:
    """The auto-reply for WhatsApp: open its settings, see how it is, or stop it."""
    from heyagent.control import ControlClient
    from heyagent.whatsapp import store

    try:
        client = ControlClient()
    except (OSError, ValueError):
        client = None
    if args.do == "off":
        if client is None:
            store.Settings().turn(False)
        else:
            client.sock.settimeout(20)
            client.send({"cmd": "whatsapp", "do": "off"})
            try:
                next(ev for ev in client.events() if ev.get("type") == "whatsapp" and not ev["settings"]["on"])
            except (OSError, StopIteration) as e:
                raise RuntimeError("HeyAgent didn't confirm it. Run `heyagent stop` to be sure") from e
        print("WhatsApp auto-reply is off. Nothing is sent until you connect it again.")
        return 0
    if args.do == "log":
        for row in reversed(store.Log().last()):
            when = time.strftime("%d %b %H:%M", time.localtime(row["ts"]))
            print(f"{when}  {row['what']:<8} {row.get('name', '')}: {row.get('text') or row.get('summary') or ''} "
                  f"{row.get('why', '')}".rstrip(" :"))
        return 0
    from heyagent.plugins import Plugins
    from heyagent.daemon import ensure_current

    if client is None:
        ensure_current(args.config)
    print(Plugins().open("whatsapp"))
    return 0


INSTALL_DRIVER = ("irm https://cua.ai/driver/install.ps1 | iex" if sys.platform == "win32"
                  else '/bin/bash -c "$(curl -fsSL https://cua.ai/driver/install.sh)"')


def _computer_status(cfg) -> str:
    from heyagent import computer

    cu = cfg.get("computer_use")
    if not computer.enabled(cu):
        return "off. Turn it on with `heyagent computer on`"
    if not computer.driver_path(cu):
        return f"on, but '{computer.settings(cu)['command']}' is missing. Install Cua Driver with:  {INSTALL_DRIVER}"
    return f"on, through {computer.driver_path(cu)}"


def cmd_computer(args) -> int:
    """Whether agents may see and use your apps, each with a cursor of its own."""
    if args.what == "cursors":
        return _show_cursors(_cfg(args))
    if args.what:
        config_mod.save_pref(["computer_use", "enabled"], args.what == "on")
    print(f"Computer use is {_computer_status(_cfg(args))}.")
    if args.what:
        print("Restart HeyAgent for this: `heyagent stop`, then `heyagent`.")
    return 0


def _show_cursors(cfg, seconds: float = 8.0) -> int:
    """All agents' cursors on the screen for a moment."""
    import math
    import time

    from heyagent.agents import build_agents
    from heyagent.cursor.window import SMALL, Pointer
    from heyagent.sessions import SessionStore

    agents = [a for a in build_agents(cfg, SessionStore()).values() if a.takes_computer]
    shown = [Pointer(a.label, a.color) for a in agents]
    shown += [Pointer("a subagent", a.color, SMALL) for a in agents[:1]]
    if not all([p.start() for p in shown]):
        problem = next((p.error for p in shown if p.error), None)
        print(f"The cursors can't be shown: {problem}" if problem else
              "HeyAgent draws the cursors on Windows only. Here you see the ones of Cua Driver.")
        return 1
    try:
        for step in range(int(seconds)):
            for i, p in enumerate(shown):
                turn = 0.5 * step * (1 if step % 2 else -1)
                p.move(300 + 190 * (i % 4) + 30 * math.cos(turn), 240 + 130 * (i // 4) + 24 * math.sin(turn))
                if (i + step) % 3 == 0:
                    p.press()
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    for p in shown:
        p.close()
    return 0


def cmd_devices(args) -> int:
    from heyagent.speech.audio import list_devices

    print(list_devices())
    return 0


def cmd_sessions(args) -> int:
    from heyagent.sessions import SessionStore

    store = SessionStore()
    if args.action == "reset":
        store.reset(args.agent)
        print(f"Next conversation with {args.agent} starts a fresh session.")
    elif args.action == "set":
        store.set(args.agent, args.session_id)
        print(f"{args.agent} will continue session {args.session_id}.")
    else:
        data = store.all()
        if not data:
            print("No sessions yet.")
        for name, info in data.items():
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(info.get("updated", 0)))
            print(f"  {name:<8} {info.get('session_id')}  turns={info.get('turns', 0)}  last={when}")
        print("\nContinue a voice session in the terminal: `claude --resume <id>`, "
              "`codex resume <id>`, `gemini --resume <id>`.")
    return 0


def cmd_doctor(args) -> int:
    import importlib.util

    from heyagent.agents import build_agents
    from heyagent.sessions import SessionStore

    cfg = _cfg(args)
    print(f"HeyAgent {__version__}, Python {sys.version.split()[0]}, config: {paths.config_path()}"
          f"{'' if paths.config_path().exists() else ' (not created; using defaults)'}")
    checks = {
        "sounddevice (audio)": "sounddevice",
        "faster-whisper (local speech recognition)": "faster_whisper",
        "kokoro-onnx (natural local voices)": "kokoro_onnx",
        "textual (TUI)": "textual",
        "openwakeword (optional)": "openwakeword",
        "openai (optional cloud speech)": "openai",
        "anthropic (optional Claude API agent)": "anthropic",
    }
    for label, mod in checks.items():
        ok = importlib.util.find_spec(mod) is not None
        print(f"  [{'x' if ok else ' '}] {label}")
    print("Agents:")
    for name, agent in build_agents(cfg, SessionStore()).items():
        ok, detail = agent.check()
        print(f"  [{'x' if ok else ' '}] {name} ({agent.type_name}): {detail}")
    print(f"Computer use: {_computer_status(cfg)}")
    try:
        from heyagent.speech.audio import _sd

        sd = _sd()
        print(f"Default input: {sd.query_devices(kind='input')['name']}")
        print(f"Default output: {sd.query_devices(kind='output')['name']}")
    except Exception as e:
        print(f"Audio devices: {e}")
    return 0


def cmd_issues(args) -> int:
    from heyagent.issues.cli import main as issues_main

    return issues_main(args.issue_args)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="heyagent", description="Talk to your AI agents. Say 'Hey Claude'.")
    p.add_argument("--version", action="version", version=f"heyagent {__version__}")
    p.add_argument("--config", help="path to config.toml")
    sub = p.add_subparsers(dest="command")

    sub.add_parser("init", help="write a starter config file").add_argument("--force", action="store_true")
    r = sub.add_parser("run", help="run the voice daemon in this terminal")
    r.add_argument("--quiet", action="store_true")
    sub.add_parser("start", help="run the voice daemon in the background")
    sub.add_parser("stop", help="stop the background daemon")
    sub.add_parser("status", help="show daemon and agent status")
    t = sub.add_parser("tui", help="open the interactive TUI (starts the daemon if needed)")
    t.add_argument("--no-start", action="store_true", help="don't start the daemon automatically")

    b = sub.add_parser("bubble", help="show the floating agent bubble (starts the daemon if needed)")
    b.add_argument("--no-start", action="store_true", help="don't start the daemon automatically")
    b.add_argument("--detach", action="store_true", help="open it in the background and give the terminal back")

    w = sub.add_parser("web", help="open HeyAgent in your browser (starts the daemon if needed)")
    w.add_argument("--no-start", action="store_true", help="don't start the daemon automatically")
    w.add_argument("--link", action="store_true", help="print the link instead of opening a browser")

    a = sub.add_parser("ask", help="send a text message to an agent (uses the same session)")
    a.add_argument("agent")
    a.add_argument("text", nargs="*")
    a.add_argument("--speak", action="store_true", help="also speak the reply")

    s = sub.add_parser("say", help="speak text with the configured voice")
    s.add_argument("text", nargs="*")
    s.add_argument("--voice")
    s.add_argument("--agent")

    v = sub.add_parser("voices", help="list (and preview) natural voices")
    v.add_argument("--play", action="store_true")
    v.add_argument("only", nargs="*", help="voice ids to preview")

    m = sub.add_parser("models", help="show or change the model an agent uses")
    m.add_argument("agent", nargs="?")
    m.add_argument("model", nargs="?", help="a model from the list, or `default`")

    pm = sub.add_parser("permissions", help="show or change what an agent may do without asking")
    pm.add_argument("agent", nargs="?")
    pm.add_argument("mode", nargs="?", help="ask, read-only, approve-all or default")

    pl = sub.add_parser("plugins", help="add our other tools, like HeyRemote for your phone")
    pl.add_argument("do", nargs="?", choices=["list", "add", "update", "open", "remove"], default="list")
    pl.add_argument("name", nargs="?")
    pl.add_argument("--window", action="store_true", help=argparse.SUPPRESS)  # it was opened for this alone

    wa = sub.add_parser("whatsapp", help="auto-reply on WhatsApp when you're away: its settings, its log, or stop it")
    wa.add_argument("do", nargs="?", choices=["open", "log", "off"], default="open")

    cu = sub.add_parser("computer", help="let agents see and use your apps, each with a cursor of its own")
    cu.add_argument("what", nargs="?", choices=["on", "off", "cursors"], help="cursors shows what they look like")
    sub.add_parser("devices", help="list audio devices")

    se = sub.add_parser("sessions", help="list, reset or set agent sessions")
    se.add_argument("action", nargs="?", choices=["list", "reset", "set"], default="list")
    se.add_argument("agent", nargs="?")
    se.add_argument("session_id", nargs="?")

    sub.add_parser("doctor", help="check your setup")
    i = sub.add_parser("issues", help="find fresh, unclaimed GitHub issues (same as the `issues` command)", add_help=False)
    i.add_argument("issue_args", nargs=argparse.REMAINDER)
    return p


COMMANDS = {
    "init": cmd_init, "run": cmd_run, "start": cmd_start, "stop": cmd_stop, "status": cmd_status,
    "tui": cmd_tui, "bubble": cmd_bubble, "web": cmd_web, "ask": cmd_ask, "say": cmd_say, "voices": cmd_voices,
    "models": cmd_models,
    "permissions": cmd_permissions,
    "plugins": cmd_plugins, "whatsapp": cmd_whatsapp,
    "computer": cmd_computer, "devices": cmd_devices, "sessions": cmd_sessions, "doctor": cmd_doctor, "issues": cmd_issues,
}


def main(argv: list[str] | None = None) -> int:
    _tolerant_output()
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["issues"]:  # hand everything after `issues` to its own parser
        from heyagent.issues.cli import main as issues_main

        return issues_main(argv[1:])
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        args.command = "tui"
        args.no_start = False
    if args.command == "sessions" and args.action in ("reset", "set") and not args.agent:
        parser.error("sessions reset/set needs an agent name")
    if args.command == "sessions" and args.action == "set" and not args.session_id:
        parser.error("sessions set needs a session id")
    if args.config:
        from pathlib import Path

        path = Path(args.config).expanduser()
        if not path.is_file():
            print(f"Error: there is no config file at {path}", file=sys.stderr)
            return 1
        args.config = str(path)
    try:
        return COMMANDS[args.command](args) or 0
    except KeyboardInterrupt:
        return 130
    except (RuntimeError, ValueError) as e:  # ValueError: a setting with a value that isn't known
        print(f"Error: {e}", file=sys.stderr)
        return 1
