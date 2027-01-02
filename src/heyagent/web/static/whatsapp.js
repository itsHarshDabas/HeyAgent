// The settings of the WhatsApp auto-reply. All names and messages in here were written by other people, so
// they only ever go in as text.

import { el, icon } from "/chat.js";

const $ = (id) => document.getElementById(id);
const SVG = "http://www.w3.org/2000/svg";

const STATES = {
  off: ["Off.", "Nothing is read and nothing is sent."],
  starting: ["Connecting…", ""],
  qr: ["Scan the code.", "A new one shows up every few seconds."],
  syncing: ["Catching up…", "Nothing is sent until your own replies are in."],
  ready: ["Connected.", ""],
  offline: ["No connection.", "It tries again by itself."],
};
const SWITCHES = [
  ["dry_run", "Dry run", "Writes drafts to the log and sends nothing"],
  ["dms", "Reply to direct messages", "To people who wrote while you were away"],
  ["decline", "Say no to spam from unknown numbers", "Only when it's clearly spam or a scam. This one goes out in your name"],
  ["ping_self", "Summaries in my own chat", "In “Message yourself” on WhatsApp, next to the notifications"],
];
const MODES = [["away", "Away reply"], ["decline", "Decline spam"], ["off", "Off"]];
const MODELS = [
  ["claude-code", "haiku", "Claude Code, Haiku"],
  ["claude-code", "sonnet", "Claude Code, Sonnet"],
  ["claude-code", "opus", "Claude Code, Opus"],
  ["anthropic", "", "Claude API, paid per use"],
];
const LOGGED = { sent: "Sent", draft: "Draft", blocked: "Not sent", failed: "Failed", pinged: "Left to you", stopped: "Stopped" };

export const inMinutes = (due, now) => (due <= now ? "due now" : `in ${Math.ceil((due - now) / 60)} min`);

export class WhatsAppPanel {
  /** send(command) tells HeyAgent; `wanted`: open as soon as it is known to be there. */
  constructor(send, wanted) {
    this.send = send;
    this.wanted = wanted;
    this.local = [];
    this.drawn = {};
    $("open-whatsapp").onclick = () => this.open();
    $("wa-on").onclick = () => send({ do: "on" });
    $("wa-off").onclick = () => send({ do: "off" });
    $("wa-unlink").onclick = () => send({ do: "unlink" });
    for (const [id, key] of [["wa-name", "name"], ["wa-wait", "wait_minutes"], ["wa-stale", "stale_hours"]]) {
      $(id).onchange = () => send({ do: "set", key, value: $(id).value });
      $(id).onkeydown = (e) => e.key === "Enter" && (e.preventDefault(), $(id).blur());
    }
    $("wa-model").onchange = () => {
      const [writer, model] = JSON.parse($("wa-model").value);
      send({ do: "model", writer, model });
    };
  }

  ask() {
    this.send({ do: "status" });
  }

  async open() {
    if (document.querySelector("dialog[open]") || !(await this.send({ do: "open" }))) return;
    $("wa-note").textContent = "";
    $("whatsapp").showModal();
  }

  show(v) {
    $("open-whatsapp").hidden = !v.installed;
    $("open-whatsapp").classList.toggle("on", v.settings.on);
    if (v.local) this.local = v.local;
    if (this.wanted && v.installed) {
      this.wanted = false;
      this.open();
    }
    const s = v.settings;
    const [now, about] = STATES[v.state];
    $("wa-now").textContent = now;
    $("wa-about").textContent = v.problem || (v.state === "ready" ? (s.dry_run ? "Dry run: it only writes drafts." : "It replies for you.") : about);
    $("wa-on").hidden = s.on;
    $("wa-off").hidden = !s.on;
    $("wa-risk").hidden = s.on && v.state !== "qr";
    $("wa-unlink").hidden = !s.on || v.state === "qr";
    $("wa-note").textContent = v.note ?? "";
    this.part("qr", v.qr, () => this.qr(v.qr));
    this.part("switches", SWITCHES.map(([key]) => s[key]), () =>
      $("wa-switches").replaceChildren(...SWITCHES.map(([key, label, hint]) => this.toggle(key, label, hint, s[key], (on) => this.send({ do: "set", key, value: on })))));
    for (const [id, value] of [["wa-name", s.name], ["wa-wait", s.wait_minutes], ["wa-stale", s.stale_hours]])
      if (document.activeElement !== $(id) || v.note) $(id).value = value;
    this.part("model", [s.writer, s.model, this.local], () => this.models(s));
    $("wa-waiting-box").hidden = !v.waiting.length;
    this.part("waiting", [v.waiting, Math.floor(v.now / 60)], () =>
      $("wa-waiting").replaceChildren(...v.waiting.map((w) => el("li", {}, el("b", { textContent: w.name }), el("span", { textContent: `${w.count} message${w.count === 1 ? "" : "s"}, ${inMinutes(w.due, v.now)}` })))));
    this.part("chats", v.chats, () => this.chats(v.chats));
    this.part("groups", [v.groups, v.state], () => this.groups(v));
    this.part("log", v.log, () => this.log(v.log));
  }

  /** Draw a part again only when it changed, and leave the focus where it was. */
  part(name, value, draw) {
    const key = JSON.stringify(value);
    if (this.drawn[name] === key) return;
    this.drawn[name] = key;
    const at = document.activeElement?.dataset.key;
    draw();
    if (at && !document.activeElement?.dataset.key) document.querySelector(`#whatsapp [data-key="${CSS.escape(at)}"]`)?.focus();
  }

  toggle(key, label, hint, on, change, locked = false) {
    const box = el("input", { type: "checkbox", checked: on, disabled: locked });
    box.setAttribute("role", "switch");
    box.dataset.key = key;
    box.onchange = () => change(box.checked);
    return el("label", { className: "switch" }, el("span", {}, el("b", { textContent: label }), ...(hint ? [el("small", { textContent: hint })] : [])), locked ? icon("lock") : "", box);
  }

  qr(rows) {
    $("wa-qr").hidden = !rows.length;
    const size = rows.length + 8; // with the white edge that phones need
    const svg = $("wa-qr").querySelector("svg");
    svg.setAttribute("viewBox", `0 0 ${size} ${size}`);
    const path = document.createElementNS(SVG, "path");
    path.setAttribute("d", rows.flatMap((row, y) => [...row].map((c, x) => (c === "1" ? `M${x + 4} ${y + 4}h1v1h-1z` : ""))).join(""));
    svg.replaceChildren(path);
  }

  models(s) {
    const all = [...MODELS, ...this.local.map((m) => ["local", m.id, `${m.group}: ${m.label}${m.about ? `, ${m.about}` : ""}`])];
    if (!all.some(([w, m]) => w === s.writer && m === s.model)) all.push([s.writer, s.model, s.model || s.writer]);
    $("wa-model").replaceChildren(...all.map(([w, m, label]) => el("option", { value: JSON.stringify([w, m]), textContent: label, selected: w === s.writer && m === s.model })));
    $("wa-model-note").textContent = (s.writer === "local" ? "" : "The messages it replies to are sent to Anthropic. ") + "It runs without tools, files or a shell, and only when a reply is due."
      + (this.local.length ? "" : " To use a model on this computer, start Ollama or LM Studio and open this again.");
  }

  chats(rows) {
    $("wa-chats").replaceChildren(
      ...rows.map((c) => {
        const pick = el("select", {}, ...MODES.map(([value, label]) => el("option", { value, textContent: label, selected: value === c.mode })));
        pick.dataset.key = `chat ${c.chat}`;
        pick.setAttribute("aria-label", `For ${c.name}`);
        pick.onchange = () => this.send({ do: "chat", chat: c.chat, mode: pick.value });
        return el("li", {}, el("b", { textContent: c.name }), pick);
      }),
      ...(rows.length ? [] : [el("li", { className: "hint", textContent: "Chats show up here once somebody writes to you. Each one starts with the away reply." })]),
    );
  }

  groups({ groups, state }) {
    $("wa-groups").replaceChildren(
      ...groups.map((g) => el("li", {}, this.toggle(`group ${g.chat}`, g.name || "A group without a name", g.locked ? "Class groups stay off" : "", g.on && !g.locked, (on) => this.send({ do: "group", chat: g.chat, on }), g.locked))),
      ...(groups.length ? [] : [el("li", { className: "hint", textContent: state === "ready" ? "No groups found." : "Connect to see your groups." })]),
    );
  }

  log(rows) {
    const when = (ts) => new Date(ts * 1000).toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
    $("wa-log").replaceChildren(
      ...rows.map((r) => el("li", { className: `log ${r.what}` },
        el("p", {}, el("b", { textContent: [LOGGED[r.what] ?? r.what, r.name].filter(Boolean).join(", ") }), el("time", { textContent: when(r.ts) })),
        ...[r.text, r.summary, r.why && `${r.why[0].toUpperCase()}${r.why.slice(1)}`].filter(Boolean).map((t) => el("p", { textContent: t })))),
      ...(rows.length ? [] : [el("li", { className: "hint", textContent: "Nothing yet. Everything it sends, drafts or holds back is written down here." })]),
    );
  }
}
