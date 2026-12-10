# HeyAgent

[![PyPI](https://img.shields.io/pypi/v/hey-agent)](https://pypi.org/project/hey-agent/)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](https://pypi.org/project/hey-agent/)
[![npm](https://img.shields.io/npm/v/@itsharshdabas/hey-agent)](https://www.npmjs.com/package/@itsharshdabas/hey-agent)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/itsHarshDabas/HeyAgent/blob/main/LICENSE)

**A voice-first "Jarvis" for your terminal.** Say **"Hey Claude"**, **"Hey Codex"**, **"Hey Gemini"**, **"Hey OpenCode"** or **"Hey Cline"** and have a real back-and-forth spoken conversation with your coding agents. HeyAgent hears you, sends your words to the agent's own CLI session, and speaks the reply back in a natural voice. It runs quietly in the background and has an interactive terminal UI.

![HeyAgent TUI](https://raw.githubusercontent.com/itsHarshDabas/HeyAgent/main/docs/tui-speaking.png)

```
 you  ──"Hey Claude, why is the build failing?"──▶  wake word ─▶ speech-to-text ─▶ claude -p --resume <session>
 you  ◀──"One test fails on Windows paths. Want me to fix it?"── natural voice ◀── streamed reply
```

- **Works with the agents you already pay for.** Claude Code, Codex CLI, Gemini CLI, OpenCode and Cline run on your existing subscription or login. HeyAgent adds no AI bill of its own.
- **Free and private by default.** Wake word, speech recognition and voices all run on your machine.
- **Natural voices, not robotic ones.** Uses [Kokoro](https://huggingface.co/hexgrad/Kokoro-82M), an open model whose voices sound close to commercial ones, with a different voice per agent.
- **Synced sessions.** Each agent keeps one persistent session. Talk to Claude by voice, then run `claude --resume <id>` and continue the same conversation by typing (and the other way round).
- **Feels like a call.** Every agent gets an injected prompt so it answers in short, spoken sentences. Replies start playing after the first sentence, you can interrupt by talking, and you don't repeat the wake word mid-conversation.
- **Low power.** While idle, only a tiny loudness check runs on the microphone. Nothing heavy runs until someone speaks.
- **Windows first, works everywhere.** Pure Python on top of PortAudio, so it runs in any Windows, macOS or Linux terminal.

## Quick start (Windows, macOS, Linux)

You need Python 3.10+ and at least one agent CLI installed and logged in (`claude`, `codex`, `gemini`, `opencode` or `cline`).

```powershell
pip install -U "hey-agent[local]"
heyagent init      # writes a starter config you can tweak
heyagent doctor    # checks your mic, speakers, speech models and agent CLIs
heyagent           # starts HeyAgent in the background and opens the TUI
```

The package is `hey-agent` on PyPI; the command is `heyagent` (or `hey-agent`). There is also an npm launcher, `npx @itsharshdabas/hey-agent`, which runs the installed tool or tells you how to install it. To try the latest unreleased code: `pip install -U "hey-agent[local] @ git+https://github.com/itsHarshDabas/HeyAgent"`.

**Upgrading:** run the same `pip install -U "hey-agent[local]"`. HeyAgent keeps running in the background, so run `heyagent stop` once and then `heyagent` to load the new version. (Newer versions notice an old daemon and restart it for you.)

Then just say **"Hey Claude, what's in this folder?"**

The first run downloads the speech models once (Whisper `small.en`, about 250 MB, and Kokoro, about 350 MB) into your HeyAgent folder (`%APPDATA%\HeyAgent` on Windows, `~/.config/heyagent` on Linux, `~/Library/Application Support/HeyAgent` on macOS).

## How a conversation works

1. **Idle:** HeyAgent listens with a cheap loudness check. When someone speaks, a tiny local Whisper model checks whether it started with "Hey Claude / Codex / Gemini" (it also accepts common mishearings like "hey cloud").
2. **Wake:** a soft chime plays. If you said more ("Hey Codex, run the tests"), that goes straight to the agent. If you only said the wake word, the agent answers "Yeah?".
3. **Talking:** your speech is transcribed and sent to that agent's session. Its reply is spoken sentence by sentence as it streams in. If the agent takes a while, it says "One sec." so you know it heard you.
4. **Tools and approvals:** the agent uses all its normal tools (editing files, running commands, MCP servers). You see each step live in the TUI ("Running npm test", "Editing auth.py"). Before Claude Code runs a command or changes a file, it asks out loud, for example "Claude wants to run npm install. Yes or no?" Say **"yes"** (or "yeah", "sure", "go ahead", "do it", "no problem"...), **"no"** (or "wait", "not now"...) or **"yes, always"** (allows that tool for the rest of the call), or press Y / A / N on the card that pops up. A short chime confirms your answer; if HeyAgent didn't catch it, it asks once more.
5. **Interrupt:** start talking while it speaks and it stops to listen (barge-in, best with headphones), or press `Esc` in the TUI.
6. **Switch:** say "Hey Gemini" mid-call to hand over to another agent.
7. **Hang up:** say "bye" or "that's all", or just stay quiet for 12 seconds.

## Commands

| Command | What it does |
|---|---|
| `heyagent` or `heyagent tui` | Open the TUI (starts the background daemon if needed) |
| `heyagent start` / `stop` / `status` | Control the background daemon |
| `heyagent run` | Run the daemon in this terminal, printing the conversation |
| `heyagent ask claude "summarize the README" --speak` | Text in, reply out (and spoken). Same session as voice |
| `heyagent voices --play` | Hear every voice. `heyagent voices --play bm_george af_heart` for a few |
| `heyagent say "hello" --voice bm_george` | Speak any text |
| `heyagent sessions` | Show each agent's session id; `sessions reset claude` starts fresh; `sessions set claude <id>` continues one you started in the terminal |
| `heyagent devices` | List microphones and speakers |
| `heyagent doctor` | Check everything is installed |
| `issues --digest` (or `heyagent issues ...`) | Fresh, unclaimed GitHub issues from the orgs and repos you follow. Read-only. `issues --init-config` copies the config so you can add your own. See [docs/ISSUES.md](https://github.com/itsHarshDabas/HeyAgent/blob/main/docs/ISSUES.md) |

### The TUI

A live voice visualizer shows what HeyAgent is doing (sleeping, listening, hearing you, thinking, speaking) in the color of the agent you're talking to, with captions of what's being said. Each agent has its own card with its wake phrase, voice, session and a pulsing LIVE badge while you're on a call with it. The conversation shows as chat bubbles.

| Thinking | Voice picker |
|---|---|
| ![thinking](https://raw.githubusercontent.com/itsHarshDabas/HeyAgent/main/docs/tui-thinking.png) | ![voices](https://raw.githubusercontent.com/itsHarshDabas/HeyAgent/main/docs/tui-voices.png) |

| Live tool activity | Voice approval |
|---|---|
| ![activity](https://raw.githubusercontent.com/itsHarshDabas/HeyAgent/main/docs/tui-activity.png) | ![approval](https://raw.githubusercontent.com/itsHarshDabas/HeyAgent/main/docs/tui-approval.png) |

### TUI keys

| Key | Action |
|---|---|
| `Ctrl+T` | Talk to the selected agent without saying the wake word |
| `Ctrl+↑` / `Ctrl+↓` | Switch the selected agent (or click a card) |
| `Esc` | Interrupt the voice |
| `Ctrl+E` | End the call |
| `Ctrl+O` | Pick a voice for the selected agent (Enter previews, S saves) |
| `Ctrl+N` | Start a fresh session for the selected agent |
| `F2` | Mute the microphone |
| `Ctrl+X` | Stop the background daemon |
| `Ctrl+Q` | Close the TUI (HeyAgent keeps listening) |

You can also type in the box at the bottom; the reply is still spoken.

## Voices

HeyAgent defaults to **Kokoro** (82M parameters, Apache 2.0). It runs about 4x faster than real time on a normal laptop CPU, fully offline, and is the most natural-sounding free voice model that is practical to run locally on Windows today. Each agent gets its own voice so you can tell them apart:

| Agent | Default voice | |
|---|---|---|
| Claude | `af_heart` | American woman, warm (Kokoro's best voice) |
| Codex | `am_michael` | American man, friendly |
| Gemini | `bf_emma` | British woman, polished |
| OpenCode | `am_fenrir` | American man, deep |
| Cline | `af_bella` | American woman, bright |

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
- **What's different:** there's a small gap of about a second between you finishing and the reply starting, because the reply is written and then spoken. Native speech-to-speech models (OpenAI Realtime, Gemini Live) respond faster and more expressively, but they are billed per minute and they're separate chat models, not your Claude Code / Codex / Gemini CLI session. They may come later as an optional, off-by-default backend.

## Configuration

`heyagent init` writes `config.toml` in your HeyAgent folder. Everything is optional. The important bits:

```toml
[general]
default_agent = "claude"
conversation_timeout = 12.0   # seconds of quiet before the call ends
barge_in = true               # talk over the agent to interrupt (best with headphones)
thinking_filler_after = 2.5   # say "One sec." if the agent is slow; 0 to disable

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

Any number of agents can be configured, each with its own wake words, folder and voice. Types: `claude-code`, `codex`, `gemini`, `opencode`, `cline`, and `anthropic` (Claude through the API directly, pay per use, `pip install "hey-agent[anthropic]"`, defaults to `claude-opus-5-5`):

```toml
[agents.jarvis]
type = "anthropic"
label = "Jarvis"
wake_words = ["jarvis"]
voice = "bm_george"
```

### Permissions and voice approvals

**Claude Code** asks you by voice before it runs commands, edits or writes files, searches the web, fetches web pages or uses MCP tools (`approvals = "voice"`, the default). HeyAgent does this with a Claude Code `PreToolUse` hook that it passes with `--settings`, so your own settings and hooks still apply. Harmless commands like `git status` or `ls` don't ask. If the HeyAgent daemon isn't running, the hook stays out of the way. Turn it off with `approvals = "off"` under `[general]` or per agent, and change how long it waits for your answer with `approval_timeout` (seconds, default 90; no answer counts as "no"). Answer by voice, with the Y / A / N keys on the card, or by typing in the message box: "yes" or "yes always" approves, anything else says no and passes your words on to the agent.

The other CLIs (Codex, Gemini, OpenCode, Cline) don't offer a way for another program to answer their permission prompts in headless mode yet, so for them HeyAgent follows their own permission settings. By default Claude Code, Codex and Gemini only do what their own settings already allow (reading, mostly). To let an agent edit files or run commands by voice, pass its usual flags in `extra_args`, for example `["--permission-mode", "acceptEdits"]` for Claude Code, `["--full-auto"]` for Codex or `["--approval-mode", "auto_edit"]` for Gemini, or `["--auto"]` for OpenCode. Only do this in folders you're happy for it to change.

**Heads up about Cline:** when it runs headless, Cline auto-approves everything ("yolo" mode) by default. Point its `workdir` at a project you trust, or add `extra_args = ["--auto-approve", "false"]`.

### Always-on wake word models (optional)

The default `whisper` wake engine needs no setup and costs nothing while the room is quiet. If you want the lowest possible wake latency, you can use [openWakeWord](https://github.com/dscripka/openWakeWord) instead. It runs continuously (a few percent of one core) and needs a model per phrase, which you can train for free with its Colab notebook:

```toml
[wake]
engine = "openwakeword"
openwakeword_models = { claude = "C:/models/hey_claude.onnx", codex = "C:/models/hey_codex.onnx" }
```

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
  agents/            one adapter per agent CLI: claude-code, codex, gemini, opencode, cline, anthropic
  speech/vad.py      the low-power loudness gate and turn detection
  speech/wake.py     "hey <agent>" matching (whisper) and openWakeWord
  speech/stt.py      faster-whisper (local) / OpenAI (cloud)
  speech/tts.py      Kokoro / Piper / system voice (local), OpenAI / ElevenLabs (cloud)
  speech/audio.py    mic capture, interruptible playback, sentence streaming
  approve.py         Claude Code hook that turns permission prompts into spoken yes/no questions
  agents/activity.py turns tool calls into short lines like "Running npm test"
  control.py         localhost JSON-lines channel between daemon and TUI (token protected)
  tui.py             Textual interface
  issues/            read-only GitHub issue fetcher: `issues` CLI, config.yaml, agent tool
  tools/             tools the `anthropic` agent type can call (github_issues)
```

Development:

```bash
pip install -e ".[local,dev]"
pytest
```

## Roadmap

- Optional realtime speech-to-speech backends (OpenAI Realtime, Gemini Live), off by default
- Acoustic echo cancellation so barge-in works on laptop speakers without headphones
- Tray icon and global push-to-talk hotkey
- Pre-trained "hey claude / codex / gemini" openWakeWord models

## Web UI (experimental)

The repo also contains a browser version of the HeyAgent interface, contributed by [@HarshitBaghel420](https://github.com/HarshitBaghel420): a React front end (`src/`, `index.html`) on a small Node server (`server.ts`, `server/`) that ports HeyAgent's engine to TypeScript. It's a preview of the experience rather than a replacement for the Python app: microphone, speech models and agent CLIs are stubbed in the browser, and Claude turns use the Anthropic API when `ANTHROPIC_API_KEY` is set. It also includes a hackathon browser.

```bash
npm install
cp .env.example .env   # optional: add ANTHROPIC_API_KEY
npm run dev            # http://localhost:3000
```

The npm package `@itsharshdabas/hey-agent` (in `npm/`) is separate: it's only a launcher for the Python tool.

## License

MIT. Kokoro model: Apache 2.0. Whisper: MIT.
