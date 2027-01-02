// Puts the page together: events in, bubble, words, buttons and conversation out.

import { Bubble } from "/bubble.js";
import { Chat, chip, el, icon } from "/chat.js";
import { Link } from "/link.js";
import { asRequest, Call, modelGroups, now, pluginRow, voiceName, wakePhrase } from "/model.js";
import { WhatsAppPanel } from "/whatsapp.js";

const $ = (id) => document.getElementById(id);
const ARMED_AFTER_S = 0.7; // a question that pops up while you press keys doesn't take them at once

const call = new Call();
const bubble = new Bubble(document.querySelector("#bubble canvas"));
const chat = new Chat($("log"), $("jump"), (name) => call.agent(name), (idea) => {
  $("text").value = idea;
  $("text").focus();
  fit();
});
let version = "";
const show = new URLSearchParams(location.search).get("show"); // `heyagent whatsapp` opens the page on its settings
if (show) history.replaceState(null, "", location.pathname + location.hash);

// ------------------------------------------------------------------ link
const link = new Link({
  up(hello) {
    if (version && version !== hello.version) return location.reload(); // HeyAgent was updated
    version = hello.version;
    chat.clear();
    call.connect(hello);
    $("locked").hidden = true;
    showAgents();
    whatsapp.ask();
  },
  event(ev) {
    call.apply(ev);
    if (ev.type === "level") return;
    if (ev.type === "models") return showModels(ev);
    if (ev.type === "plugins") return showPlugins(ev);
    if (ev.type === "whatsapp") return whatsapp.show(ev);
    if (ev.type === "notice") return toast(`${ev.title}. ${ev.text}`);
    chat.apply(ev);
    if (ev.type === "sleep" && !ev.replay) bubble.pop();
    if (ev.type === "snapshot" || ev.type === "state") showAgents();
  },
  down() {
    if (call.active) bubble.pop();
    call.disconnect();
    chat.abandon("stopped");
    chat.sent(null, "not sent");
    showAgents();
  },
  locked(why) {
    $("locked-why").textContent = why ? `${why} Run this to get a new one:` : "Run this once:";
    $("locked").hidden = false;
  },
});

async function send(...commands) {
  if (!commands.length) return true;
  const ok = call.connected && (await link.send(...commands));
  if (!ok) toast("HeyAgent isn't running, so that didn't reach it.");
  return ok;
}

const whatsapp = new WhatsAppPanel((command) => send({ cmd: "whatsapp", ...command }), show === "whatsapp");

// ------------------------------------------------------------------ small things
/** Change text only when it is different, so screen readers and the layout are left in peace. */
function put(node, text) {
  if (node.textContent !== text) node.textContent = text;
}
function use(node, name) {
  const u = node.querySelector("use");
  const href = `#i-${name}`;
  if (u.getAttribute("href") !== href) u.setAttribute("href", href);
}

let toastTimer;
function toast(text) {
  clearTimeout(toastTimer);
  $("toast").textContent = text;
  $("toast").hidden = false;
  toastTimer = setTimeout(() => ($("toast").hidden = true), 5000);
}

function copy(button, text) {
  navigator.clipboard.writeText(text).then(
    () => {
      use(button, "check");
      setTimeout(() => use(button, "copy"), 1500);
    },
    () => toast("The browser didn't allow copying."),
  );
}

// ------------------------------------------------------------------ agents
let agentsShown = "";
function showAgents() {
  const all = call.agents.map((a) => call.agent(a.name));
  const key = JSON.stringify(all.map((a) => [a.name, a.label, a.icon, a.color, a.available]));
  if (key !== agentsShown) {
    agentsShown = key;
    $("agents").replaceChildren(
      ...all.map((a, i) => {
        const b = el("button", { type: "button", title: `${a.label}${i < 9 ? ` (${i + 1})` : ""}` }, el("i", {}, icon(a.icon)), el("span", { textContent: a.label }));
        b.dataset.agent = a.name;
        b.style.setProperty("--agent", a.color);
        b.classList.toggle("missing", !a.available);
        b.onclick = () => pick(a.name);
        return b;
      }),
    );
  }
  for (const b of $("agents").children) {
    b.setAttribute("aria-pressed", String(b.dataset.agent === call.focus));
    b.classList.toggle("live", b.dataset.agent === call.active);
  }
  const who = call.agent();
  put($("who"), who.label);
  const turns = who.session?.turns ?? 0;
  $("who").title = turns ? `${turns} turn${turns === 1 ? "" : "s"} in this session` : "A fresh session";
  put($("voice-now"), voiceName(who.voice));
  put($("model-now"), who.model_name || "Default model");
  $("open-models").disabled = !call.connected;
  put($("permission-now"), who.permission_name);
  $("open-permissions").hidden = !who.permissions?.length;
  $("open-permissions").disabled = !call.connected;
  $("open-permissions").classList.toggle("free", who.permission === "approve-all");
  $("open-voices").hidden = !Object.keys(call.voices).length;
  $("sheet").style.setProperty("--agent", who.color);
  document.body.style.setProperty("--agent", who.color);
  chat.hello(who);
  fitHeader();
}

/** Leave out names until the top row fits, whatever the window and however many agents there are. */
const SHORTER = ["", "no-brand", "short", "short no-brand", "icons", "icons no-brand", "icons no-brand slides"];
function fitHeader() {
  const header = $("agents").parentElement;
  for (const shorter of SHORTER) {
    header.className = shorter;
    if (header.scrollWidth <= header.clientWidth) break;
  }
  if (header.classList.contains("slides")) {
    const row = $("agents"), now = row.querySelector('[aria-pressed="true"]');
    if (now) row.scrollLeft = now.offsetLeft - row.offsetLeft - (row.clientWidth - now.offsetWidth) / 2;
  }
}

function pick(name) {
  send(...call.pick(name));
  showAgents();
}

// ------------------------------------------------------------------ the words under the bubble
let spoken = [];
let lineShown = "";
function showLine({ text, tone }) {
  const node = $("line");
  const key = `${tone}:${text}`;
  if (key !== lineShown) {
    lineShown = key;
    node.className = tone + (text.length > 150 ? " small" : text.length > 80 ? " medium" : "");
    spoken = [];
    if (tone === "spoken") {
      let at = 0;
      node.replaceChildren(
        ...text.split(/(\s+)/).map((word) => {
          const span = el("span", { textContent: word });
          spoken.push({ span, at });
          at += word.length;
          return span;
        }),
      );
    } else node.textContent = tone === "said" ? `“${text}”` : text;
    node.scrollTop = 0;
  }
  if (tone !== "spoken" || !spoken.length) return;
  // Words light up as they are said, and a long sentence scrolls along.
  const reached = call.spoken * text.length;
  let current = spoken[0].span;
  for (const { span, at } of spoken) {
    const lit = at < reached;
    if (lit) current = span;
    if (lit !== span.classList.contains("lit")) span.classList.toggle("lit", lit);
  }
  const low = current.offsetTop + current.offsetHeight * 2 - node.clientHeight;
  if (low > node.scrollTop + 4) node.scrollTop = low;
}

// ------------------------------------------------------------------ questions
let asked = null;
function showQuestion() {
  const q = call.approval;
  if (q?.id !== asked) {
    asked = q?.id ?? null;
    $("ask").hidden = !q;
    if (q) {
      const what = asRequest(String(q.summary ?? `use ${q.tool}`));
      const detail = String(q.detail ?? "");
      put($("ask-what"), `${q.label || call.agent(q.agent).label} wants to ${what}`);
      put($("ask-detail"), detail);
      $("ask-detail").hidden = !detail || what.endsWith(detail.split(/\s+/).join(" "));
      document.querySelector("[data-answer=always]").hidden = !!q.once; // e.g. borrowing the real mouse: asked every time
    }
  }
  if (q) $("ask-time").firstElementChild.style.transform = `scaleX(${call.timeLeft})`;
}

function answer(decision) {
  if (!call.approval) return;
  send({ cmd: "approval_decide", id: call.approval.id, decision });
}

// ------------------------------------------------------------------ drawing
let titleShown = "";
function frame() {
  requestAnimationFrame(frame);
  const t = now();
  const mood = call.mood;
  const who = call.agent();
  const { main, line } = call;
  document.body.dataset.mood = mood;
  document.body.classList.toggle("in-call", !!call.active);

  const loud = mood === "speaking" ? call.voice : mood === "hearing" || mood === "listening" || mood === "approval" ? call.level : 0;
  bubble.show(mood, who.color, loud);
  const size = bubble.frame(t);
  $("bubble").style.setProperty("--size", size.toFixed(3));
  const helper = call.helper && call.agent(call.helper);
  $("helper").hidden = !helper;
  if (helper) {
    use($("helper"), helper.icon);
    $("helper").style.setProperty("--agent", helper.color);
  }
  use($("poke"), mood === "muted" ? "mic-off" : who.icon);

  put($("mood-text"), line.title);
  const busy = call.workingSince && mood !== "offline" ? Math.floor(t - call.workingSince) : 0;
  put($("timer"), busy > 2 ? `${Math.floor(busy / 60)}:${String(busy % 60).padStart(2, "0")}` : "");
  showLine(line);
  showQuestion();

  use($("main"), main.icon);
  put($("main").lastElementChild, main.label);
  $("main").disabled = !main.send.length && !call.active;
  $("main").classList.toggle("on-air", !!call.active && !main.send.length);
  use($("mute"), call.muted ? "mic-off" : "mic");
  put($("mute").lastElementChild, call.muted ? "Unmute" : "Mute");
  $("mute").disabled = !call.connected || !call.mic;
  $("mute").setAttribute("aria-pressed", String(call.muted));
  $("hangup").disabled = !call.active;
  $("controls").style.setProperty("--level", call.level.toFixed(2));

  put($("who"), who.label);
  const hint = mood === "approval" ? "Type yes, no, or what to do instead" : mood === "offline" ? "HeyAgent isn't running" : `Message ${who.label}`;
  if ($("text").placeholder !== hint) $("text").placeholder = hint;
  chat.tick(t);

  const title = mood === "approval" ? `${who.label} needs your OK` : call.active ? `${line.title}: ${who.label}` : "HeyAgent";
  if (title !== titleShown) {
    titleShown = document.title = title;
    $("favicon").href = mood === "approval" ? "/favicon-ask.svg" : "/favicon.svg";
  }
}

// ------------------------------------------------------------------ buttons
const press = () => send(...call.main.send);
$("main").onclick = press;
$("poke").onclick = press;
$("mute").onclick = () => send({ cmd: "mute", value: !call.muted });
$("hangup").onclick = () => send({ cmd: "hangup" });
$("ask").onclick = (e) => {
  const button = e.target.closest("[data-answer]");
  if (button) answer(button.dataset.answer);
};
$("new-session").onclick = async () => {
  if (await send({ cmd: "new_session", agent: call.focus })) toast(`Your next message to ${call.agent().label} starts fresh.`);
};
$("copy-web").onclick = () => copy($("copy-web"), "heyagent web");

// ------------------------------------------------------------------ message box
const sentBefore = [];
let recalled = 0;
const box = $("text");
function fit() {
  box.style.height = "auto";
  box.style.height = `${box.scrollHeight}px`;
}
box.oninput = () => {
  recalled = sentBefore.length;
  fit();
};
box.onkeydown = (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    $("composer").requestSubmit();
  } else if ((e.key === "ArrowUp" || e.key === "ArrowDown") && (!box.value || recalled < sentBefore.length)) {
    // Bring back what you sent before.
    const to = recalled + (e.key === "ArrowUp" ? -1 : 1);
    if (to < 0 || to > sentBefore.length) return;
    e.preventDefault();
    recalled = to;
    box.value = sentBefore[to] ?? "";
    fit();
  }
};
$("composer").onsubmit = async (e) => {
  e.preventDefault();
  const text = box.value.trim();
  if (!text) return;
  box.value = "";
  fit();
  chat.follow();
  if (await send({ cmd: "text", agent: call.focus, text })) {
    sentBefore.push(text);
    recalled = sentBefore.length;
  } else if (!box.value) {
    box.value = text; // nothing you wrote gets lost
    fit();
  }
};

// ------------------------------------------------------------------ voices
$("open-voices").onclick = openVoices;
function openVoices() {
  const who = call.agent();
  if (!Object.keys(call.voices).length || !call.connected) return;
  $("voices-title").textContent = `A voice for ${who.label}`;
  let sampled = false;
  const users = {};
  for (const a of call.agents) (users[a.voice] ??= []).push(call.agent(a.name));
  $("voice-list").replaceChildren(
    ...Object.entries(call.voices).map(([id, about]) => {
      const radio = el("input", { type: "radio", name: "voice", value: id, checked: id === who.voice });
      const name = voiceName(id);
      return el("label", {}, radio, el("i", {}, icon("play")), el("b", { textContent: name }), el("span", { textContent: about }), el("em", {}, ...(users[id] ?? []).map(chip)));
    }),
  );
  $("voice-list").onclick = (e) => {
    if (e.target.name !== "voice") return; // also fires when the arrow keys move the choice
    const id = e.target.value;
    chosen();
    sampled = true;
    send({ cmd: "preview_voice", agent: who.name, voice: id, text: `Hi, I'm ${voiceName(id)}. This is how I'd sound on your calls.` });
  };
  const chosen = () => {
    const id = $("voice-list").querySelector(":checked")?.value;
    $("use-voice").textContent = id && id !== who.voice ? `Use ${voiceName(id)}` : "Done";
  };
  chosen();
  $("voices").onclose = () => {
    const id = $("voice-list").querySelector(":checked")?.value;
    if ($("voices").returnValue === "use" && id && id !== who.voice) send({ cmd: "set_voice", agent: who.name, voice: id });
    else if (sampled) send({ cmd: "stop" }); // don't finish the sample
  };
  $("voices").returnValue = "";
  $("voices").showModal();
}

// ------------------------------------------------------------------ models
let offer = null; // { agent, model, models, loading, local_servers }: what the open list shows
$("open-models").onclick = openModels;
$("close-models").onclick = () => $("models").close();
function openModels() {
  if (!call.connected) return;
  const who = call.agent();
  offer = { agent: who.name, model: who.model ?? "", models: [], loading: true, local_servers: [] };
  $("models-title").textContent = `A model for ${who.label}`;
  $("model-search").value = "";
  drawModels();
  $("models").showModal();
  $("model-search").focus();
  send({ cmd: "models", agent: who.name });
}
function showModels(ev) {
  if (!$("models").open || ev.agent !== offer?.agent) return;
  offer = ev;
  drawModels();
}
function useModel(id) {
  if (id !== offer.model) send({ cmd: "set_model", agent: offer.agent, model: id });
  $("models").close();
}
function drawModels() {
  const { label } = call.agent(offer.agent);
  const typed = $("model-search").value.trim();
  const groups = modelGroups(offer.models, typed, label);
  const row = (id, name, about) => {
    const b = el("button", { type: "button" }, el("b", { textContent: name }), el("span", { textContent: about ?? "" }));
    b.setAttribute("aria-pressed", String(id === offer.model));
    b.onclick = () => useModel(id);
    return b;
  };
  const list = $("model-list");
  const at = [...list.querySelectorAll("button")].indexOf(document.activeElement);
  const top = list.scrollTop;
  list.replaceChildren(
    ...groups.flatMap((g) => [g.title && el("h3", { textContent: g.title }), ...g.models.map((m) => row(m.id, m.label, m.about))]).filter(Boolean),
  );
  if (typed && !/\s/.test(typed) && !offer.models.some((m) => m.id === typed)) list.append(row(typed, typed, "use this name as it is"));
  if (at >= 0) list.querySelectorAll("button")[at]?.focus(); // more models arrived while you were choosing
  list.scrollTop = top;
  const local = offer.local_servers.length;
  const some = offer.models.some((m) => /^(ollama|lmstudio):/.test(m.id));
  $("model-note").textContent = offer.loading
    ? `Asking ${label} which models it has…`
    : !local
      ? `${label} can't run on Ollama or LM Studio.`
      : some
        ? "A local model needs a large context window (64k is a good start)."
        : "To use a local model, start Ollama or LM Studio and open this list again.";
}
$("model-search").oninput = () => {
  $("model-list").scrollTop = 0;
  drawModels();
};
$("models").onkeydown = (e) => {
  const rows = [...$("model-list").querySelectorAll("button")];
  const at = rows.indexOf(document.activeElement);
  if (e.key === "Enter" && at < 0 && e.target === $("model-search")) {
    e.preventDefault();
    if ($("model-search").value.trim()) rows[0]?.click();
  } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    e.preventDefault();
    const to = at + (e.key === "ArrowDown" ? 1 : -1);
    (to < 0 ? $("model-search") : rows[Math.min(to, rows.length - 1)])?.focus();
  }
};

// ------------------------------------------------------------------ permissions
$("open-permissions").onclick = openPermissions;
function openPermissions() {
  const who = call.agent();
  if (!who.permissions?.length || !call.connected) return;
  $("permissions-title").textContent = `What ${who.label} may do`;
  $("permission-list").replaceChildren(
    ...who.permissions.map((p) => {
      const b = el("button", { type: "button", disabled: !p.available }, el("b", { textContent: p.label }), el("span", { textContent: p.available ? p.about : `Not possible. ${p.about}` }));
      b.setAttribute("aria-pressed", String(p.id === who.permission));
      b.onclick = () => {
        if (p.id !== who.permission) send({ cmd: "set_permission", agent: who.name, mode: p.id });
        $("permissions").close();
      };
      return b;
    }),
  );
  $("permissions").showModal();
  $("permission-list").querySelector('[aria-pressed="true"]')?.focus();
}

// ------------------------------------------------------------------ plugins
$("open-plugins").onclick = openPlugins;
async function openPlugins() {
  if (!(await send({ cmd: "plugins" })) || document.querySelector("dialog[open]")) return;
  $("plugin-note").textContent = "";
  $("plugins").showModal();
}
function showPlugins(ev) {
  if (ev.note && $("plugins").open) $("plugin-note").textContent = ev.failed ? "" : ev.note; // why it failed is in the list
  else if (ev.note) toast(ev.note);
  const list = $("plugin-list");
  const at = document.activeElement?.dataset.act; // the list is made again while you may be on a button
  list.replaceChildren(
    ...ev.plugins.map((p) => {
      const { status, actions } = pluginRow(p);
      const buttons = actions.map(({ label, act, main }) => {
        const b = el("button", { type: "button", className: main ? "solid" : "quiet", textContent: label });
        b.dataset.act = `${act} ${p.id}`;
        b.setAttribute("aria-label", `${label} ${p.label}`);
        b.onclick = () => {
          if (!p.inside || act !== "open") return send({ cmd: "plugin", do: act, id: p.id });
          $("plugins").close();
          whatsapp.open();
        };
        return b;
      });
      const words = el("div", {}, el("b", { textContent: p.label }), el("em", { textContent: status }), el("p", { textContent: p.about }));
      if (p.first) words.append(el("p", { className: "next", textContent: `${p.first}. ` }, ...(p.link ? [el("a", { href: p.link, target: "_blank", rel: "noreferrer", textContent: "How it works" })] : [])));
      if (p.error) words.append(el("p", { className: "error", textContent: p.error }));
      return el("li", {}, words, el("div", { className: "acts" }, ...buttons));
    }),
  );
  if (at) list.querySelector(`[data-act="${at}"]`)?.focus();
}

// ------------------------------------------------------------------ help
const SAY = () => [
  [`“${wakePhrase(call.agent())}, run the tests”`, "starts a call"],
  ["Just keep talking", "no name needed during a call"],
  ["Talk over the agent", "it stops and listens"],
  ["“Hey Codex”", "moves the call to another agent"],
  ["“Yes”, “no”, “yes, always”", "answers when it asks"],
  ["“Bye”", "hangs up"],
];
const KEYS = [
  ["T", "talk without saying the name"],
  ["Esc", "interrupt, or stop the work"],
  ["M", "mute the microphone"],
  ["E", "hang up"],
  ["1 to 9", "switch agent"],
  ["S", "switch the model"],
  ["P", "change what it may do"],
  ["V", "pick a voice"],
  ["+", "add a plugin"],
  ["W", "WhatsApp auto-reply, if you added it"],
  ["/", "write a message"],
  ["Y  A  N", "allow, always, deny"],
];
$("open-help").onclick = openHelp;
function openHelp() {
  const rows = (list, tag) => list.flatMap(([a, b]) => [el("dt", {}, ...(tag ? a.split("  ").map((k) => el("kbd", { textContent: k })) : [a])), el("dd", { textContent: b })]);
  $("help-say").replaceChildren(...rows(SAY()));
  $("help-keys").replaceChildren(...rows(KEYS, true));
  const { resume } = call.agent();
  $("help-resume").hidden = !resume;
  $("resume").textContent = resume;
  $("version").textContent = call.version ? `HeyAgent ${call.version}` : "";
  $("shutdown").hidden = !call.connected;
  armShutdown(false);
  $("help").showModal();
}
$("copy-resume").onclick = () => copy($("copy-resume"), $("resume").textContent);
let sure = false;
function armShutdown(on) {
  sure = on;
  $("shutdown").classList.toggle("sure", on);
  $("shutdown").lastElementChild.textContent = on ? "Press again to stop it completely" : "Stop HeyAgent";
}
$("shutdown").onclick = async () => {
  if (!sure) return armShutdown(true);
  await send({ cmd: "shutdown" });
  $("help").close();
};
for (const d of document.querySelectorAll("dialog"))
  d.addEventListener("click", (e) => {
    if (e.target === d) d.close(); // a click beside it
  });

// ------------------------------------------------------------------ keys
addEventListener("keydown", (e) => {
  if (e.ctrlKey || e.metaKey || e.altKey || e.isComposing || document.querySelector("dialog[open]") || !$("locked").hidden) return;
  if (e.key === "Escape") {
    const { icon: what, send: commands } = call.main;
    if (what === "stop") send(...commands);
    else if (document.activeElement === box) box.blur();
    return;
  }
  if (e.target.closest?.("textarea, input") || e.repeat) return;
  const key = e.key.toLowerCase();
  const q = call.approval;
  const decision = { y: "allow", a: "always", n: "deny" }[key];
  if (decision && q) {
    if (now() - q.at > ARMED_AFTER_S && !(q.once && key === "a")) answer(decision);
  } else if (key === "t") {
    if (call.main.icon === "mic") press();
  } else if (key === "m") $("mute").click();
  else if (key === "e") $("hangup").click();
  else if (key === "v") openVoices();
  else if (key === "s") openModels();
  else if (key === "p") openPermissions();
  else if (key === "+") openPlugins();
  else if (key === "w") $("open-whatsapp").hidden || whatsapp.open();
  else if (key === "/") box.focus();
  else if (key === "?") openHelp();
  else if (/^[1-9]$/.test(key)) call.agents[key - 1] && pick(call.agents[key - 1].name);
  else return;
  e.preventDefault();
});

if (!bubble.works) document.body.classList.add("flat"); // no WebGL: a plain bubble from the style sheet
showAgents();
new ResizeObserver(fitHeader).observe($("agents").parentElement);
document.fonts.ready.then(fitHeader);
requestAnimationFrame(frame);
link.start();
