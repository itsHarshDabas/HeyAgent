# HeyAgent

[![PyPI](https://img.shields.io/pypi/v/hey-agent)](https://pypi.org/project/hey-agent/)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](https://pypi.org/project/hey-agent/)
[![npm](https://img.shields.io/npm/v/@itsharshdabas/hey-agent)](https://www.npmjs.com/package/@itsharshdabas/hey-agent)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/itsHarshDabas/HeyAgent/blob/main/LICENSE)

**A voice-first "Jarvis" for your terminal.** Say **"Hey Claude"**, **"Hey Codex"**, **"Hey Gemini"**, **"Hey OpenCode"** or any of [14 agents](#agents-it-works-with) and have a real back-and-forth spoken conversation with your coding agents. HeyAgent hears you, sends your words to the agent's own CLI session, and speaks the reply back in a natural voice. It runs quietly in the background and has an interactive terminal UI.

![HeyAgent TUI](https://raw.githubusercontent.com/itsHarshDabas/HeyAgent/main/docs/tui-speaking.png)

```
 you  ──"Hey Claude, why is the build failing?"──▶  wake word ─▶ speech-to-text ─▶ claude -p --resume <session>
 you  ◀──"One test fails on Windows paths. Want me to fix it?"── natural voice ◀── streamed reply
```

- **Works with the agents you already pay for.** Claude Code, Codex CLI, Gemini CLI, OpenCode, Cline, Copilot CLI and [more](#agents-it-works-with) run on your existing subscription or login. HeyAgent adds no AI bill of its own.
- **Free and private by default.** Wake word, speech recognition and voices all run on your machine.
- **Natural voices, not robotic ones.** Uses [Kokoro](https://huggingface.co/hexgrad/Kokoro-82M), an open model whose voices sound close to commercial ones, with a different voice per agent.
- **Synced sessions.** Each agent keeps one persistent session. Talk to Claude by voice, then run `claude --resume <id>` and continue the same conversation by typing (and the other way round).
- **Feels like a call.** Every agent gets an injected prompt so it answers in short, spoken sentences. Replies start playing while the rest is still being written, you can interrupt by talking, and you don't repeat the wake word mid-conversation.
- **Agents that work together.** Say "have Codex review this" and Claude and Codex sync up over text, with hard limits so they can't loop.
- **Any model, from any screen.** Pick the model each agent runs on in the terminal, the web page or the bubble, including [local models](#models) from Ollama and LM Studio.
- **Low power.** While idle, only a tiny loudness check runs on the microphone. Nothing heavy runs until someone speaks. The speech models are loaded when HeyAgent starts, and the recognizer is unloaded after 10 quiet minutes.
- **Windows first, works everywhere.** Pure Python on top of PortAudio, so it runs in any Windows, macOS or Linux terminal.

## Quick start (Windows, macOS, Linux)

You need Python 3.10+ and at least one agent CLI installed and logged in ([the list](#agents-it-works-with)).

```powershell
pip install -U hey-agent
heyagent init      # writes a starter config you can tweak
heyagent doctor    # checks your mic, speakers, speech models and agent CLIs
heyagent           # starts HeyAgent in the background and opens the TUI
```

The package is `hey-agent` on PyPI; the command is `heyagent` (or `hey-agent`). There is also an npm launcher, `npx @itsharshdabas/hey-agent`, which runs the installed tool or tells you how to install it. To try the latest unreleased code: `pip install -U "hey-agent @ git+https://github.com/itsHarshDabas/HeyAgent"`.

**Upgrading:** run the same `pip install -U hey-agent`. HeyAgent keeps running in the background, so run `heyagent stop` once and then `heyagent` to load the new version. (Newer versions notice an old daemon and restart it for you.)

The voices, speech recognition and the floating bubble all come with it, about 200 MB to download. The old `hey-agent[local,bubble]` still works and gives you the same.

Then just say **"Hey Claude, what's in this folder?"**

The first run downloads the speech models once (Whisper `small.en`, about 250 MB, and Kokoro, about 350 MB) into your HeyAgent folder (`%APPDATA%\HeyAgent` on Windows, `~/.config/heyagent` on Linux, `~/Library/Application Support/HeyAgent` on macOS).

## How a conversation works

1. **Idle:** HeyAgent listens with a cheap loudness check. When someone speaks, a tiny local Whisper model checks whether it started with "Hey Claude / Codex / Gemini" (it also accepts common mishearings like "hey cloud").
2. **Wake:** a soft chime plays. If you said more ("Hey Codex, run the tests"), that goes straight to the agent. If you only said the wake word, the agent answers "Yeah?".
3. **Talking:** your speech is transcribed and sent to that agent's session. Its reply is spoken sentence by sentence as it streams in. If the agent takes a while, it says "One sec." so you know it heard you.
4. **Tools and approvals:** the agent uses all its normal tools (editing files, running commands, MCP servers). You see each step live in the TUI ("Running npm test", "Editing auth.py"). Before Claude Code runs a command or changes a file, it asks out loud, for example "Claude wants to run npm install. Yes or no?" Say **"yes"** (or "yeah", "sure", "go ahead", "do it", "no problem"...), **"no"** (or "wait", "not now"...) or **"yes, always"** (allows that tool for the rest of the call), or press Y / A / N on the card that pops up. A short chime confirms your answer; if HeyAgent didn't catch it, it asks once more.
5. **Interrupt:** start talking while it speaks and it stops to listen (barge-in, also without headphones), or press `Esc` in the TUI.
6. **Switch:** say "Hey Gemini" mid-call to hand over to another agent.
7. **Team up:** say "have Codex review this" and the agents sort it out over text, then you hear the result. See [Agents working together](#agents-working-together).
8. **Hang up:** say "bye" or "that's all", or just stay quiet for 12 seconds.

## Agents it works with

| Agent | Say | Command it uses | Local models | Asks you out loud first |
|---|---|---|---|---|
| Claude Code | "Hey Claude" | `claude` | yes | yes |
| Codex CLI | "Hey Codex" | `codex` | yes | when you pick it |
| Gemini CLI | "Hey Gemini" | `gemini` | no, it can't use them | when you pick it |
| OpenCode | "Hey OpenCode" | `opencode` | yes | when you pick it |
| Cline | "Hey Cline" | `cline` | yes | yes |
| Kilo Code | "Hey Kilo" | `kilo` | yes | when you pick it |
| Copilot CLI | "Hey Copilot" | `copilot` | yes | yes |
| Qwen Code | "Hey Qwen" | `qwen` | yes | yes |
| Droid | "Hey Droid" | `droid` | yes | yes |
| Pi | "Hey Pi" | `pi` | yes | yes |
| Oh My Pi | "Hey Oh My Pi" | `omp` | yes | yes |
| Hermes Agent | "Hey Hermes" | `hermes` | yes | for commands it finds dangerous |
| OpenClaw | "Hey OpenClaw" | `openclaw` | yes | no, OpenClaw's own settings decide |
| DeepSeek Harness | "Hey DeepSeek" | `dsh` | yes | when you pick it, for what its sandbox blocks |

The first five are always in the list. The others show up by themselves once their command is installed. A few need something extra:

- **Hermes Agent** needs its editor support: `pip install "hermes-agent[acp]"`. Hermes Desktop is a window around the same agent, so HeyAgent talks to the `hermes` command and not to the window.
- **Droid** needs you to sign in to Factory first, also for local models.
- **OpenClaw** is reached through its Gateway. When that isn't running, HeyAgent runs the turn without it. With the Gateway, local models have to be set up in OpenClaw itself.

## Models

Every agent keeps the model you set in its own CLI until you pick another one in HeyAgent:

| Where | How |
|---|---|
| Terminal UI | `F3` for the selected agent. Type to search, Enter to use it |
| Web page | `S`, or the model button |
| Bubble | Right-click, then **Model** |
| Command line | `heyagent models claude` lists them, `heyagent models claude opus` picks one, `heyagent models claude default` goes back |

The change counts from the next thing you say, and the conversation goes on. HeyAgent remembers the choice. You can also set it in the config with `model = "..."` for an agent; what you pick on screen wins.

**Models on your own computer.** When [Ollama](https://ollama.com) or [LM Studio](https://lmstudio.ai) is running, its models are in the same list, for every agent that can use them (see the table above). They cost nothing and your code stays on your computer. Good to know:

- Coding agents send long prompts. Give the model a large context (Ollama: `OLLAMA_CONTEXT_LENGTH=64000`, LM Studio: the context slider when you load it) and pick one that can use tools.
- Most agents keep a separate conversation for local models, because the two kinds can't always read each other's history. Your other conversation is still there when you switch back.

```toml
[local_models]
enabled = true
ollama_url = "http://127.0.0.1:11434"     # another address or computer
lmstudio_url = "http://127.0.0.1:1234"
```

## Permissions

Pick what each agent may do. It counts from the next thing you say, the conversation goes on, and HeyAgent remembers it.

| Mode | What it means |
|---|---|
| **Ask for approval** | It asks you out loud before it changes files or runs commands |
| **Read-only** | It looks at your files and changes nothing |
| **Approve all** | It does everything without asking, except something big. Only use this in folders you're happy for it to change |

**"Approve all" still asks before something big**: deleting files, sending or posting, paying, installing or removing
programs, publishing or force pushing, and changing system settings. "I'm going to press "Create pull request". Yes or
no?" Say "yes, always" to stop being asked about that kind for the rest of the call.

- **On your screen** this works for every agent with [computer use](#computer-use-let-agents-see-and-use-your-apps).
  HeyAgent looks at what the button is called, and the agent can say itself that a step is big.
- **For commands and connected tools** it works for Claude Code. The other agents run every command without asking.
- **It can't catch everything.** HeyAgent doesn't see what a script does inside, a button without a name, a button that
  isn't in English, or that Enter sends a chat message, unless the agent says so. Use "Ask for approval" when it matters.


| Where | How |
|---|---|
| Terminal UI | `F4` for the selected agent |
| Web page | `P`, or the shield button |
| Bubble | Right-click, then **Permission** |
| Command line | `heyagent permissions claude` shows them, `heyagent permissions claude read-only` picks one, `heyagent permissions claude default` goes back |
| Config | `permission = "read-only"` for an agent. What you pick on screen wins |

Not every agent can keep to every mode. HeyAgent shows that instead of pretending:

- **Hermes Agent** has no read-only mode, because it runs most commands without asking anyone. When it asks for approval, that is for edits and for commands it finds dangerous.
- **OpenClaw** can't be changed from here. Its Gateway decides (`openclaw approvals`).
- **DeepSeek Harness** fixes this when a conversation begins, so another mode starts a new one. It asks for what its read-only sandbox blocks.
- **Gemini, OpenCode, Kilo Code, Copilot and Pi** can't run any command in read-only mode, not even `git status`. The others can still run commands that only look.
- Until you pick a mode, Codex, Gemini, OpenCode, Kilo Code and DeepSeek Harness go by their own settings.
- [Computer use](#computer-use-let-agents-see-and-use-your-apps) goes by the same mode, whichever agent it is.

## Plugins

More tools that work with HeyAgent, installed from inside it:

| Plugin | What it does |
|---|---|
| **[HeyRemote](https://github.com/itsHarshDabas/HeyRemote)** | Your agents and your PC's scripts on your phone, encrypted, over your own Wi-Fi |
| **[HeyCrew](https://github.com/itsHarshDabas/heycrew)** | A crew of agents that plans, builds and reviews, led from your phone |
| **[WhatsApp auto-reply](#whatsapp-auto-reply)** | Tells people you're away when you haven't answered for ten minutes, and pings you |

| Where | How |
|---|---|
| Terminal UI | `F5`, then Enter to install. Enter again opens it, `U` updates it, `X` removes it |
| Web page | `+`, or the plug button |
| Bubble | Right-click, then **Add plugin** |
| Command line | `heyagent plugins` lists them. `heyagent plugins add heyremote` installs one, `open`, `update` and `remove` do what they say |

HeyRemote is installed into the same Python as HeyAgent, from PyPI. HeyCrew is a program of its own: HeyAgent downloads it from its GitHub releases, checks it against the checksums there and keeps it in the `plugins` folder next to your config. There are downloads for Windows, Macs with Apple silicon and Linux on x64. The first time you open it, it asks which project its crew works in.

The WhatsApp auto-reply is a part of HeyAgent. Adding it only downloads the library that talks to WhatsApp.

HeyAgent only installs what is on this list. On Windows, opening one gives it a window of its own; on macOS and Linux HeyAgent shows the command to run.

## WhatsApp auto-reply

When somebody writes to you on WhatsApp and you haven't answered for ten minutes, your assistant tells them that you're away, and you get a short summary. It never pretends to be you: "Hey, I'm Claude, Sam's assistant. Sam is away right now and will get back to you."

> **Your number can get banned.** This links to WhatsApp the way WhatsApp Web does, through [neonize](https://pypi.org/project/neonize/), an unofficial library. WhatsApp's terms don't allow unofficial automation, and it can limit or ban a number for it. HeyAgent sends little, but that is no protection. Try it with a second number first, and don't use it with a number you can't afford to lose.

**Set it up**

1. Run `heyagent plugins add whatsapp`, or press `+` on the web page. It needs Python 3.11.5 or newer.
2. Run `heyagent whatsapp`. The web page opens on its settings.
3. Press **Connect**. On your phone, open WhatsApp, then **Linked devices**, then **Link a device**, and scan the code.
4. Turn on **Reply to direct messages**, and the groups you want.
5. It starts in **Dry run**: after ten minutes it writes a draft into the log and sends nothing. Read a few of those, then turn dry run off.

Nothing is on by default, and it only works while HeyAgent runs.

**What it does**

| | |
|---|---|
| When | Ten minutes after the first message you haven't answered. Several messages get one reply. Writing back yourself, on your phone or PC, cancels it. Just reading doesn't |
| Where | Direct messages, and groups you turn on. In groups only when you're tagged or quoted. Groups with a name like a class, college or course stay off |
| How often | One reply per chat until you write there again. Somebody who then asks who is replying gets one more answer. At most 20 replies an hour in all |
| Spam | Optional: a short "not interested" in your name, only to numbers that aren't in your contacts, that you never wrote to, and when the model is sure it's spam. When it isn't sure, you only get a ping |
| Urgent or private | Words like "urgent", "hospital", "OTP" or "money" ping you at once, and nothing is sent. This is a word list, so it can miss things |
| After a break | If your PC slept or was off, it first catches up with what you answered yourself. Messages older than two hours only ping you |

**How you hear about it:** as a notification from the icon next to the clock on Windows, on the web page, in your own "Message yourself" chat on WhatsApp, and on your phone through [HeyRemote](#use-it-from-your-phone), from the version after 0.2.0.

**What keeps it safe**

- The model that writes has no tools, no files and no shell, and it runs only when a reply is due. Claude Code is started with an empty list of tools, and HeyAgent stops it if it reports any. The Claude API and local models get a request without tools. Agents that can't be run like this aren't offered.
- Messages are passed on as data. Whatever one talks the model into, HeyAgent's own code then checks the reply and holds it back if it has a link, a number, a code or an address in it, promises something, or doesn't say that it's your assistant.
- To stop everything: **Stop now** on the page, **Stop WhatsApp replies** in the menu of the icon next to the clock, or `heyagent whatsapp off`. It stays off until you connect again.

**What is kept, and where:** the WhatsApp session, settings and log are in the `whatsapp` folder next to your config. Whoever has the session file can use your WhatsApp, so never share that folder. It has its own `.gitignore`. Messages that get a reply are sent to Anthropic, unless you pick a local model from Ollama or LM Studio. The log has the names, summaries and replies. To unlink, press **Unlink this computer**, or remove HeyAgent under **Linked devices** on your phone.

## New session

Start fresh when an agent should forget the conversation: `Ctrl+N` in the terminal UI, **New session** on the web page, right-click the bubble and pick **New session**, or run `heyagent sessions reset claude`.

## Commands

| Command | What it does |
|---|---|
| `heyagent` or `heyagent tui` | Open the TUI (starts the background daemon if needed) |
| `heyagent bubble` | Show the floating agent bubble at the top of your screen (`--detach` gives the terminal back) |
| `heyagent web` | Open HeyAgent in your browser, at `http://127.0.0.1:4392` |
| `heyagent start` / `stop` / `status` | Control the background daemon |
| `heyagent run` | Run the daemon in this terminal, printing the conversation |
| `heyagent ask claude "summarize the README" --speak` | Text in, reply out (and spoken). Same session as voice |
| `heyagent voices --play` | Hear every voice. `heyagent voices --play bm_george af_heart` for a few |
| `heyagent say "hello" --voice bm_george` | Speak any text |
| `heyagent models claude opus` | Pick the model an agent runs on. Without the last word it lists them. See [Models](#models) |
| `heyagent permissions claude read-only` | Pick what an agent may do. Without the last word it lists the modes. See [Permissions](#permissions) |
| `heyagent plugins` | More tools for HeyAgent, like HeyRemote for your phone. `heyagent plugins add heyremote` installs one. See [Plugins](#plugins) |
| `heyagent whatsapp` | Open the settings of the [WhatsApp auto-reply](#whatsapp-auto-reply). `heyagent whatsapp off` stops it at once, `heyagent whatsapp log` shows what it did |
| `heyagent computer on` | Let agents see and use your apps, each with its own colored cursor (`off` stops it, `cursors` shows them). See [Computer use](#computer-use-let-agents-see-and-use-your-apps) |
| `heyagent sessions` | Show each agent's session id; `sessions reset claude` starts fresh; `sessions set claude <id>` continues one you started in the terminal |
| `heyagent devices` | List microphones and speakers |
| `heyagent doctor` | Check everything is installed |
| `issues --digest` (or `heyagent issues ...`) | Fresh, unclaimed GitHub issues from the orgs and repos you follow. Read-only. `issues --init-config` copies the config so you can add your own. See [docs/ISSUES.md](https://github.com/itsHarshDabas/HeyAgent/blob/main/docs/ISSUES.md) |

### The TUI

The HeyAgent bubble shows what is going on (sleeping, listening, hearing you, thinking, speaking) in the color and with the icon of the agent you're talking to. Your voice runs into it and the agent's voice runs out of it, and the caption lights up word by word as it is spoken. Next to it are your agents with their wake phrase and voice, and below it the conversation, with every step the agent takes. It fits any window from 60 columns up, and you can click agents, keys and answers with the mouse.

| Working on it | Voice picker |
|---|---|
| ![thinking](https://raw.githubusercontent.com/itsHarshDabas/HeyAgent/main/docs/tui-thinking.png) | ![voices](https://raw.githubusercontent.com/itsHarshDabas/HeyAgent/main/docs/tui-voices.png) |

| Hearing you | Asking for your OK |
|---|---|
| ![activity](https://raw.githubusercontent.com/itsHarshDabas/HeyAgent/main/docs/tui-activity.png) | ![approval](https://raw.githubusercontent.com/itsHarshDabas/HeyAgent/main/docs/tui-approval.png) |

### TUI keys

| Key | Action |
|---|---|
| `Ctrl+T` | Talk to the selected agent without saying the wake word |
| `Ctrl+↑` / `Ctrl+↓` | Switch the selected agent (or click it) |
| `Esc` | Interrupt the voice, or stop the work while the agent is thinking |
| `Ctrl+E` | End the call |
| `Ctrl+O` | Pick a voice for the selected agent (Enter previews, S saves) |
| `F3` | Pick the model for the selected agent, local ones too |
| `F4` | Pick what the selected agent may do: ask for approval, read-only or approve all |
| `F5` | Add a [plugin](#plugins) |
| `Ctrl+N` | Start a fresh session for the selected agent |
| `Ctrl+B` | Open the floating bubble, or close it |
| `F2` | Mute the microphone |
| `↑` / `↓` | Bring back what you typed before |
| `PageUp` / `PageDown` | Scroll the conversation |
| `F1` | Show all keys, what you can say, and how to continue the session in a terminal |
| `Ctrl+X` twice | Stop HeyAgent completely |
| `Ctrl+R` | Start it again when it isn't running |
| `Ctrl+Q` | Close the TUI (HeyAgent keeps listening) |

You can also type in the box at the bottom; the reply is still spoken.

## Agents working together

Name another agent and the one you're talking to can put it to work: "Hey Claude, fix the login bug and have Codex review it", "ask Gemini and Codex which approach is better", "work on this with the others".

```
 you          "Have Codex review my change."
 Claude       "Sure, asking Codex."                                    spoken
 Claude → Codex    Review src/auth.py in ~/code/app. I changed ...     text only
 Codex → Claude    Line 42 breaks on an empty password ...             text only
 Claude       "Codex found a bug with empty passwords. I fixed it."    spoken
```

- **They never talk out loud to each other.** What they write is on screen, in the TUI and in the log. You hear the first line and the final result, from the agent you're talking to.
- **They can't get stuck in a loop.** Only something you say starts it. Only the agent you talk to can send messages; the others just answer. Each request has at most 6 messages and 20 minutes, and saying the same thing twice ends it. Then the agent has to stop and tell you where things stand.
- **You stay in charge.** `Esc` or "bye" stops all of them. What you say while they work goes first. Claude Code still asks for your OK before it runs or changes something, also when another agent asked for it (unless you said "always" in this call). The others keep to the permission you gave each of them.
- **They know what the other did.** Say "Hey Codex, check what Claude just did" and Codex gets Claude's last request, steps and reply along with your question.
- **Only the agents you name.** What the agents write to each other goes to those agents' AI services. An agent that you pay per use (`type = "anthropic"`) never joins unless you name it.

They take turns, so two agents never change the same files at the same moment. Each keeps its own session and works in its own `workdir`, so point them at the same project if they should share files. Every message is a turn on that agent's plan.

```toml
[team]
enabled = true
max_messages = 6    # messages to other agents for one request
max_minutes = 20
```

## The floating bubble

A small round bubble that floats at the top of your screen, on top of every app, in the color and icon of the agent you're talking to. It breathes while sleeping, pulses while listening, follows your voice while you talk and runs a light around its outline while thinking. It opens up when there is something to read: what it heard, what the agent is doing, what it says (word by word, along with the voice), what went wrong, or a question that needs your OK, with Allow / Always / Deny buttons and a border that runs down with the time to answer.

![The floating bubble](https://raw.githubusercontent.com/itsHarshDabas/HeyAgent/main/docs/bubble.png)

```
heyagent bubble --detach
```

Or press `Ctrl+B` in the HeyAgent window: it opens the bubble, and closes it again. The bubble stays when you close the window.

| Do this | What happens |
|---|---|
| `Ctrl+Alt+H` (from any app) | Next agent. In a call, the call moves to that agent |
| `Ctrl+Alt+Shift+H` | Previous agent |
| Scroll on the bubble | Switch agent |
| Click | Talk to the agent (no wake word); while it speaks, interrupt it; when HeyAgent isn't running, start it |
| Rest the mouse on it | Buttons to mute, stop the work or hang up, and all agents to pick from |
| Drag | Move it; it remembers where you left it |
| Right-click | Pick an agent, mute, stop, end the call, close the bubble |

Change the keys in `config.toml`:

```toml
[bubble]
next_agent_key = "ctrl+alt+h"
prev_agent_key = "ctrl+alt+shift+h"
size = 60
```

The keys need both Ctrl and Alt, so they don't fire while you type. Windows needs nothing extra for them; on macOS, allow your terminal (or Python) under Privacy & Security > Accessibility the first time. On Linux they need X11 and `pip install "hey-agent[bubble]"`; on Wayland, scroll on the bubble instead. To open it at login on Windows, add a second startup shortcut with `pythonw -m heyagent bubble`.

## The icon next to the clock (Windows)

While HeyAgent runs, its icon is in the notification area, behind the small `^` arrow next to the clock. It is there even when no HeyAgent window is open, and it goes away when HeyAgent stops. Rest the mouse on it to see what is going on ("Claude Code is thinking"), and click it to open the terminal, the web page or the bubble, mute the microphone, or stop HeyAgent.

Windows puts new icons behind the arrow. To always see it, drag it from there onto the taskbar. To turn it off:

```toml
[tray]
enabled = false
```

## The web page

HeyAgent in your browser, at **http://127.0.0.1:4392** (4392 is H-E-Y-A on a phone's keypad). The bubble fills the room, and the room takes the color of the agent you're talking to. It ripples with your voice, swirls while the agent thinks and pops when you hang up, and what the agent says lights up word by word. The conversation sits next to it, with every step, and you can type there too. When an agent needs your OK, the whole page turns amber.

![HeyAgent in the browser](https://raw.githubusercontent.com/itsHarshDabas/HeyAgent/main/docs/web-speaking.jpg)

```
heyagent web
```

This starts HeyAgent if needed and opens the page. There is nothing to install or build: the running HeyAgent serves it. Your microphone and speakers are still used by HeyAgent itself, so the page never asks for the microphone, and you can close it any time.

| Asking for your OK | Agents working together |
|---|---|
| ![approval](https://raw.githubusercontent.com/itsHarshDabas/HeyAgent/main/docs/web-approval.jpg) | ![agents working together](https://raw.githubusercontent.com/itsHarshDabas/HeyAgent/main/docs/web-team.jpg) |

| Key | Action |
|---|---|
| `T` | Talk without saying the wake word (or click the bubble) |
| `Esc` | Interrupt the voice, or stop the work |
| `M` / `E` | Mute the microphone / end the call |
| `1` to `9` | Switch agent. In a call, the call moves to that agent |
| `V` | Pick a voice, and hear each one first |
| `S` | Pick a model |
| `+` | Add a [plugin](#plugins) |
| `W` | [WhatsApp auto-reply](#whatsapp-auto-reply), if you added it |
| `/` | Write a message |
| `Y` / `A` / `N` | Allow, always, deny |
| `?` | Everything you can say and press |

It follows your light or dark mode and also fits in a narrow window next to your editor.

**Who can open it:** only a browser on this computer that you let in. `heyagent web` signs the browser in with a link that works once, for two minutes, and the browser stays signed in after that. Other devices can't reach the page, and other websites and other users of the computer are refused, because whoever has the page can talk to your agents and approve what they do. For your phone there is [HeyRemote](#use-it-from-your-phone).

If another program has port 4392, HeyAgent takes the next free one; `heyagent status` shows the address. To change the port or turn the page off:

```toml
[web]
enabled = true
port = 4392
```

## Voices

HeyAgent defaults to **Kokoro** (82M parameters, Apache 2.0). It runs about 4x faster than real time on a normal laptop CPU, fully offline, and is the most natural-sounding free voice model that is practical to run locally on Windows today. Each agent gets its own voice so you can tell them apart:

| Agent | Default voice | |
|---|---|---|
| Claude | `af_heart` | American woman, warm (Kokoro's best voice) |
| Codex | `am_michael` | American man, friendly |
| Gemini | `bf_emma` | British woman, polished |
| OpenCode | `am_fenrir` | American man, deep |
| Cline | `af_bella` | American woman, bright |
| Kilo Code | `bm_george` | British man, classic butler |
| Copilot CLI | `am_puck` | American man, upbeat |
| Qwen Code | `af_nicole` | American woman, soft |
| Droid | `af_aoede` | American woman, calm |
| Pi | `am_echo` | American man, relaxed |
| Oh My Pi | `bm_fable` | British man, storyteller |
| Hermes Agent | `bm_lewis` | British man, deep |
| OpenClaw | `bf_isabella` | British woman, warm |
| DeepSeek Harness | `af_sarah` | American woman, clear |

Other favourites: `af_bella`, `af_nicole`, `am_fenrir`, `am_puck`, `bf_isabella`, `bm_george` (very Jarvis), `bm_fable`, `bm_lewis`. Run `heyagent voices` for the list. Change a voice in the TUI with `Ctrl+O`, or in the config:

```toml
[agents.claude]
voice = "bm_george"
```

**Why Kokoro?** We compared the open options. Chatterbox, F5-TTS, XTTS and Orpheus can sound even more expressive and can clone voices, but they need a GPU (or are too slow on CPU) for real-time conversation, and XTTS's license forbids commercial use. Piper is very light but sounds noticeably more synthetic. Kokoro is the best balance of natural sound, speed on a CPU and a permissive license. If you want the most lifelike voices and don't mind paying, set `tts.backend = "elevenlabs"` or `"openai"`.

## Local vs cloud speech: what's the difference?

HeyAgent has two jobs besides the agent itself: turning your voice into text (**speech-to-text**) and turning the reply into voice (**text-to-speech**). Each can run **locally** on your computer or in the **cloud**.

| | Local (default) | Cloud (opt-in) |
|---|---|---|
| Cost | Free | Pay per use (roughly a few cents per hour of talking for speech-to-text; voices cost more) |
| Privacy | Audio never leaves your computer | Your audio/text is sent to OpenAI or ElevenLabs |
| Internet | Works offline (except the agent itself) | Needs a connection |
| Setup | One-time model download (~600 MB) | API key in an environment variable |
| Your computer | Uses some CPU/RAM while you talk (Whisper `small.en` ~500 MB RAM) | Very light |
| Quality and speed | Very good on a modern laptop; slower on old machines | Best quality, fast even on weak machines |

**Recommendation:** stay local. Switch only if your machine struggles or you want a premium voice.

```toml
[stt]
backend = "openai"          # needs OPENAI_API_KEY; pip install "hey-agent[openai]"

[tts]
backend = "elevenlabs"      # needs ELEVENLABS_API_KEY; pip install "hey-agent[elevenlabs]"
elevenlabs_voice_id = "..."
```

Wake-word spotting always stays local, so idle listening never costs money.

## Is this the same as the Claude / ChatGPT / Gemini apps' voice mode?

It's built to feel like it, but it works differently. The voice modes in the consumer apps have no public API, so nothing outside those apps can plug into them. HeyAgent instead puts its own ears and voice around the agent you already use in your terminal:

- **What you gain:** the agent is your *coding* agent, with your files, tools and session history, and it runs on your existing subscription for free.
- **What's different:** there's a gap of a few seconds between you finishing and the reply starting, because your words are recognized, the reply is written and then spoken. HeyAgent overlaps those steps where it can (see [Speed](#speed)). Native speech-to-speech models (OpenAI Realtime, Gemini Live) respond faster and more expressively, but they are billed per minute and they're separate chat models, not your Claude Code / Codex / Gemini CLI session. They may come later as an optional, off-by-default backend.

## Speed

What HeyAgent does so that you wait less:

- It recognizes your words during the pause that ends your turn, not after it.
- Claude Code stays open during a call and for five minutes after it, so it doesn't start again for every sentence. Codex and OpenCode are started while you are still talking.
- Claude's reply is spoken while it is being written, and a long first sentence starts at its first comma.

If you want more: a smaller `silence_ms` ends your turn sooner (but cuts you off when you pause to think), and `model = "base.en"` recognizes speech faster but less accurately. Short on memory? Set `keep_ready = false` and `preload = false`.

## Configuration

`heyagent init` writes `config.toml` in your HeyAgent folder. Everything is optional. The important bits:

```toml
[general]
default_agent = "claude"
conversation_timeout = 12.0   # seconds of quiet before the call ends
barge_in = true               # talk over the agent to interrupt it
thinking_filler_after = 6.0   # say "One sec." if there is no answer after 6 seconds; 0 to disable
keep_ready = true             # start agents early and keep Claude Code open during a call
preload = true                # load the speech models at the start, not when you first speak

[audio]
input_device = "Microphone (USB)"   # name or number from `heyagent devices`
vad_threshold = 0.008               # raise if background noise wakes it up, lower if it misses you
silence_ms = 800                    # how long a pause ends your turn

[wake]
engine = "whisper"   # "whisper" (default) | "openwakeword" | "none" (push-to-talk only)

[stt]
model = "small.en"   # default: accurate on a normal CPU. "base.en" = lighter, "distil-large-v3" = best on a GPU
wake_model = "small.en"   # same model = one copy in memory
beam_size = 5        # 1 is faster, 5 is more accurate
window_s = 20        # sound Whisper looks at, in seconds; 30 is its own standard and slower

[tts]
backend = "kokoro"   # "kokoro" | "piper" | "system" | "openai" | "elevenlabs"
speed = 1.05

[agents.claude]
type = "claude-code"
wake_words = ["claude", "cloud", "clod"]
workdir = "C:/Users/you/code/my-project"   # where the agent works
voice = "af_heart"
extra_args = ["--permission-mode", "acceptEdits"]   # let it edit files without asking

[agents.codex]
type = "codex"
workdir = "C:/Users/you/code/my-project"

[agents.gemini]
type = "gemini"
enabled = false   # hide an agent you don't use

[agents.opencode]
type = "opencode"
wake_words = ["open code", "opencode"]
model = "anthropic/claude-sonnet-5-5"   # optional, any OpenCode model id
extra_args = ["--auto"]                 # optional, auto-approve permissions

[agents.cline]
type = "cline"
wake_words = ["cline", "klein", "kline"]
```

### Adding more agents

Any number of agents can be configured, each with its own wake words, folder and voice. Types: `claude-code`, `codex`, `gemini`, `opencode`, `cline`, `kilo`, `copilot`, `qwen`, `droid`, `pi`, `omp`, `hermes`, `openclaw`, `dsh`, and `anthropic` (Claude through the API directly, pay per use, `pip install "hey-agent[anthropic]"`, defaults to `claude-opus-5-5`):

```toml
[agents.jarvis]
type = "anthropic"
label = "Jarvis"
wake_words = ["jarvis"]
voice = "bm_george"
```

### Voice approvals

This is what happens until you pick a mode under [Permissions](#permissions).

**Claude Code** asks you by voice before it runs commands, edits or writes files, searches the web, fetches web pages or uses MCP tools (`approvals = "voice"`, the default). HeyAgent does this with a Claude Code `PreToolUse` hook that it passes with `--settings`, so your own settings and hooks still apply. It needs Claude Code 2.1.139 or newer (`claude update`). Harmless commands like `git status` or `ls` don't ask. If the HeyAgent daemon isn't running, the hook stays out of the way. Turn it off with `approvals = "off"` under `[general]` or per agent, and change how long it waits for your answer with `approval_timeout` (seconds, default 90; no answer counts as "no"). Answer by voice, with the Y / A / N keys on the card, or by typing in the message box: "yes" or "yes always" approves, anything else says no and passes your words on to the agent.

**Cline, Copilot, Qwen Code, Droid, Oh My Pi, Hermes Agent and Pi** ask the same way, about whatever they themselves would ask you in a terminal. Pi never asks by itself, so HeyAgent adds the question for everything but reading and searching. With `approvals = "off"`, Cline and Pi go ahead without asking, and the others may only do what their own settings allow.

**Codex, Gemini, OpenCode, Kilo Code, OpenClaw and DeepSeek Harness** follow their own permission settings. By default Codex and Gemini only do what those already allow (reading, mostly). To let an agent edit files or run commands by voice, pick another mode, or pass its usual flags in `extra_args`, for example `["--full-auto"]` for Codex, `["--approval-mode", "auto_edit"]` for Gemini or `["--auto"]` for OpenCode (for Claude Code without the questions: `["--permission-mode", "acceptEdits"]`). Only do this in folders you're happy for it to change.

### Always-on wake word models (optional)

The default `whisper` wake engine needs no setup and costs nothing while the room is quiet. If you want the lowest possible wake latency, you can use [openWakeWord](https://github.com/dscripka/openWakeWord) instead. It runs continuously (a few percent of one core) and needs a model per phrase, which you can train for free with its Colab notebook:

```toml
[wake]
engine = "openwakeword"
openwakeword_models = { claude = "C:/models/hey_claude.onnx", codex = "C:/models/hey_codex.onnx" }
```

## Computer use (let agents see and use your apps)

HeyAgent can let your agents read what's on your screen and work your apps, each with **a cursor of its own** in its
own color: orange for Claude, green for Codex, blue for Gemini and so on. Your real mouse stays yours. Ask "Hey
Claude, what does the error in that dialog say?" or "Hey Codex, open Notepad and write my standup notes".

When Claude, Codex, Copilot, OpenCode or Kilo splits the work over **subagents**, each of them gets a smaller cursor
with its own name, in the color of its agent. The other agents don't say which subagent makes a click, so there
the subagents share the agent's cursor. They take turns, because there is only one screen.

![Claude's and Codex's own cursors at work](https://raw.githubusercontent.com/itsHarshDabas/HeyAgent/main/docs/cursors.png)

It works through [Cua Driver](https://github.com/trycua/cua) (free, open source, MIT) and is **off by default**. To
turn it on:

```powershell
irm https://cua.ai/driver/install.ps1 | iex     # Windows. macOS / Linux: see the Cua Driver README
heyagent computer on
```

Then restart HeyAgent (`heyagent stop`, then `heyagent`). `heyagent computer` tells you whether it is ready, and
`heyagent computer cursors` shows what the cursors look like (Windows; on macOS and Linux you see the ones Cua Driver
draws). `color = "#ff8800"` under `[agents.claude]` gives an agent another color.

**How it stays safe**

- **Looking is free, acting asks.** Screenshots and reading an app's text run without a question. Every click,
  keystroke or app launch is asked out loud first, for example "Codex wants to click "Save", type "hello" and
  press enter. Yes or no?" Say "yes, always" to stop being asked for that kind of action for the rest of the call.
  With "Approve all" you are asked only before something big, and with "Read-only" the agent can look and not touch.
- **Your mouse stays yours.** Agents act in the background: their clicks and typing go straight to the app, so your
  real pointer is left alone. A click on a point of the whole screen would move it, so HeyAgent refuses those and
  sends the agent to the window instead. The desktop with its icons counts as a window.
- **Borrowing your mouse asks every time.** Some apps don't take background input (web pages in Chrome or Edge, Electron
  apps like VS Code, Slack or Discord, terminals, and windows covered by others). For those the agent has to borrow
  your real mouse and keyboard for a moment. HeyAgent asks every time, and "yes, always" never covers it.
  Only "Approve all" does: the agent can then click and type in any open window, also after a sentence it misheard, and
  you are asked only before [something big](#permissions). With `real_mouse = "never"` under `[computer_use]` it is refused in every mode.
- Say "no" to refuse one action. Press `Ctrl+E` (end the call) to stop the agent right away; that also forgets every
  "yes, always".

**Which agents:** all except Pi and OpenClaw, which take no tools from HeyAgent, and Claude through the API. Gemini
doesn't have it in "Read-only". While it is on, Gemini asks you out loud about its other work too.

**If you connected Cua Driver to Claude Code yourself**, HeyAgent hides that connection from Claude while computer
use is on. It is the same driver with its own cursor and without the rules above. Your Claude Code settings stay as
they are.

Keyboard focus is shared, so an agent can't type into one app while you type into another.

## Running at startup (Windows)

Press `Win+R`, type `shell:startup`, and add a shortcut with target:

```
pythonw -m heyagent start
```

HeyAgent then starts silently at login. Open the TUI any time with `heyagent`.

## Use it from your phone

[HeyRemote](https://github.com/itsHarshDabas/HeyRemote) is a companion app and PC helper: boot HeyAgent from your
phone, see the chat, type or hold to talk through the phone's mic, and answer approvals with Yes / Always / No
buttons. Everything between the phone and the PC is end-to-end encrypted and only works with phones you paired.

```bash
pip install heyremote
heyremote        # press p, then scan the code with the HeyRemote app
```

Phone push-to-talk audio arrives as the `audio` control command and goes through the same speech path as the PC
mic, minus the wake word.

## How it's built

```
src/heyagent/
  engine.py          the voice loop: idle -> listening -> thinking -> speaking, barge-in
  team.py            messages between agents, and the limits that keep them from looping
  agents/            one adapter per agent CLI, and acp.py for all that speak the Agent Client Protocol
  models.py          the models of Ollama and LM Studio, and names of models
  agents/process.py  agent programs that are started early or stay open between turns
  speech/vad.py      the low-power loudness gate and turn detection
  speech/wake.py     "hey <agent>" matching (whisper) and openWakeWord
  speech/stt.py      faster-whisper (local) / OpenAI (cloud)
  speech/early.py    recognizing speech while the pause that ends your turn runs
  speech/tts.py      Kokoro / Piper / system voice (local), OpenAI / ElevenLabs (cloud)
  speech/echo.py     telling your voice from HeyAgent's own, coming back from the speakers
  speech/audio.py    mic capture, interruptible playback, sentence streaming
  computer.py        which screen tools only look, which act, and which would take your mouse
  cursor/            the agents' own cursors, and the gate between an agent and Cua Driver
  approve.py         Claude Code hook that turns permission prompts into spoken yes/no questions
  agents/activity.py turns tool calls into short lines like "Running npm test"
  control.py         localhost JSON-lines channel between daemon and TUI (token protected)
  tui.py             Textual interface
  web/               the page in your browser: a small local server and plain HTML, CSS and JavaScript
  issues/            read-only GitHub issue fetcher: `issues` CLI, config.yaml, agent tool
  tools/             tools the `anthropic` agent type can call (github_issues)
```

Development:

```bash
pip install -e ".[dev]"
pytest
```

## Roadmap

- Optional realtime speech-to-speech backends (OpenAI Realtime, Gemini Live), off by default
- Tray icon and global push-to-talk hotkey
- Pre-trained "hey claude / codex / gemini" openWakeWord models

## Web UI (experimental)

This is not [the web page](#the-web-page) above, which comes with HeyAgent and talks to your real agents. The repo also contains a browser version of the HeyAgent interface, contributed by [@HarshitBaghel420](https://github.com/HarshitBaghel420): a React front end (`src/`, `index.html`) on a small Node server (`server.ts`, `server/`) that ports HeyAgent's engine to TypeScript. It's a preview of the experience rather than a replacement for the Python app: microphone, speech models and agent CLIs are stubbed in the browser, and Claude turns use the Anthropic API when `ANTHROPIC_API_KEY` is set. It also includes a hackathon browser.

```bash
npm install
cp .env.example .env   # optional: add ANTHROPIC_API_KEY
npm run dev            # http://localhost:3000
```

The npm package `@itsharshdabas/hey-agent` (in `npm/`) is separate: it's only a launcher for the Python tool.

## License

MIT. Kokoro model: Apache 2.0. Whisper: MIT. The web page's fonts, Onest and JetBrains Mono: SIL Open Font License 1.1.
