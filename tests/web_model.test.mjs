// Run by tests/test_web.py when Node.js is there, or on its own: node --test tests/web_model.test.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

// Without a package.json, Node would not read model.js as a module.
const source = readFileSync(new URL("../src/heyagent/web/static/model.js", import.meta.url), "utf8");
const { asDone, asRequest, Call, modelGroups, pluginRow, voiceName, wakePhrase } = await import(`data:text/javascript;base64,${Buffer.from(source).toString("base64")}`);

const AGENTS = [
  { name: "claude", type: "claude-code", label: "Claude Code", wake_words: ["claude"], voice: "af_heart" },
  { name: "codex", type: "codex", label: "Codex", wake_words: ["codex"] },
  { name: "cline", type: "cline", label: "Cline", available: false },
];

function call(more = {}) {
  const c = new Call();
  c.connect({ version: "1", agents: AGENTS, selected: "claude", state: "idle", ...more });
  return c;
}
const events = (c, ...list) => list.forEach(([type, data]) => c.apply({ type, ...data }));

test("before it is connected, everything is off", () => {
  const c = new Call();
  assert.equal(c.mood, "offline");
  assert.deepEqual(c.main.send, []);
  assert.equal(c.agent().label, "agent");
});

test("a whole call", () => {
  const c = call();
  assert.equal(c.mood, "idle");
  assert.match(c.line.text, /Hey Claude/);
  assert.deepEqual(c.main.send, [{ cmd: "talk", agent: "claude" }]);

  events(c, ["wake", { agent: "claude" }], ["state", { state: "listening", agent: "claude" }]);
  assert.equal(c.mood, "listening");
  events(c, ["user_speaking", {}]);
  assert.equal(c.mood, "hearing");
  events(c, ["user_quiet", { transcribing: true }]);
  assert.equal(c.mood, "transcribing");
  events(c, ["transcript", { role: "user", text: "run the tests" }], ["state", { state: "thinking", agent: "claude" }]);
  assert.deepEqual(c.line, { title: "Thinking", text: "run the tests", tone: "said" });
  assert.deepEqual(c.main.send, [{ cmd: "stop", cancel: true }]);
  events(c, ["activity", { agent: "claude", text: "Running npm test" }]);
  assert.equal(c.line.text, "Running npm test");
  events(c, ["speaking", { text: "All green.", seconds: 100 }], ["state", { state: "speaking", agent: "claude" }]);
  assert.deepEqual(c.line, { title: "Speaking", text: "All green.", tone: "spoken" }); // whichever of the two comes first
  assert.ok(c.spoken < 0.1);
  assert.deepEqual(c.main.send, [{ cmd: "stop" }]);
  events(c, ["sleep", {}], ["state", { state: "idle", agent: null }]);
  assert.equal(c.mood, "idle");
});

test("moving the call to another agent shows that agent", () => {
  const c = call({ state: "listening", active: "claude" });
  assert.deepEqual(c.pick("codex"), [{ cmd: "select", agent: "codex" }, { cmd: "talk", agent: "codex" }]);
  assert.equal(c.focus, "codex");
  const byVoice = call({ state: "listening", active: "claude" });
  events(byVoice, ["wake", { agent: "codex" }]); // no state event follows: it is still listening
  assert.equal(byVoice.focus, "codex");
});

test("outside a call, picking an agent only selects it", () => {
  const c = call();
  assert.deepEqual(c.pick("codex"), [{ cmd: "select", agent: "codex" }]);
  assert.deepEqual(c.pick("codex"), []);
  assert.deepEqual(c.pick("nobody"), []);
});

test("a question comes before everything else, and only its own answer ends it", () => {
  const c = call({ state: "thinking", active: "claude" });
  events(c, ["approval", { id: "a", agent: "claude", summary: "Running npm test", expires: Date.now() / 1000 + 60 }]);
  assert.equal(c.mood, "approval");
  assert.ok(c.timeLeft > 0.9);
  events(c, ["approval_result", { id: "other", decision: "deny" }]);
  assert.equal(c.mood, "approval");
  events(c, ["approval_result", { id: "a", decision: "allow" }]);
  assert.equal(c.mood, "thinking");
});

test("a question that is open when the page opens is shown", () => {
  assert.equal(call({ state: "approval", active: "claude", approval: { id: "a", summary: "x" } }).mood, "approval");
});

test("what happened earlier changes nothing now", () => {
  const c = call();
  events(c, ["state", { state: "speaking", agent: "codex", replay: true }], ["approval", { id: "a", replay: true }], ["wake", { agent: "codex", replay: true }]);
  assert.equal(c.mood, "idle");
  assert.equal(c.focus, "claude");
});

test("an agent that helps is shown until it answers, and the call stays where it is", () => {
  const c = call({ state: "thinking", active: "claude" });
  events(c, ["activity", { agent: "claude", text: "Asking Codex", team: true }], ["team_message", { kind: "ask", agent: "claude", to: "codex", text: "Can you check?" }]);
  assert.equal(c.helper, "codex");
  assert.equal(c.line.title, "Working with Codex");
  assert.equal(c.focus, "claude");
  events(c, ["team_message", { kind: "answer", agent: "codex", to: "claude", text: "Yes" }]);
  assert.equal(c.helper, null);
  events(c, ["team_message", { kind: "ask", agent: "claude", to: "codex", text: "And this?" }], ["state", { state: "idle", agent: null }]);
  assert.equal(c.helper, null); // hung up in the middle
});

test("muted: the button turns the microphone on and talks", () => {
  const c = call({ muted: true });
  assert.equal(c.mood, "muted");
  assert.deepEqual(c.main.send, [{ cmd: "mute", value: false }, { cmd: "talk", agent: "claude" }]);
  events(c, ["level", { value: 1 }]);
  assert.equal(c.level, 0);
});

test("without a microphone it asks for text", () => {
  const c = call({ mic: false });
  assert.match(c.line.text, /type/);
  assert.deepEqual(c.main.send, []);
});

test("an agent that is not installed shows how to install it", () => {
  const c = call({ selected: "cline" });
  assert.deepEqual([c.line.tone, c.line.text], ["code", "npm install -g cline"]);
  assert.deepEqual(c.main.send, []);
});

test("when HeyAgent stops, nothing is left over", () => {
  const c = call({ state: "speaking", active: "claude", approval: { id: "a" } });
  c.disconnect();
  assert.equal(c.mood, "offline");
  assert.equal(c.approval, null);
  assert.equal(c.focus, "claude"); // still the one a message would go to
});

test("words", () => {
  assert.equal(asRequest("Running npm install zod"), "run npm install zod");
  assert.equal(asRequest("Use the mouse"), "use the mouse");
  assert.equal(asDone("Editing app.py"), "Edited app.py");
  assert.equal(asDone("Pondering"), "Pondering");
  assert.equal(voiceName("af_heart"), "Heart");
  assert.equal(voiceName("nova"), "nova");
  assert.equal(voiceName(undefined), "Default voice");
  assert.equal(wakePhrase({ wake_words: ["open code"] }), "Hey Open Code");
});

test("the models to pick from", () => {
  const found = [
    { id: "ollama:qwen3.5:9b", label: "qwen3.5:9b", about: "9B", group: "Ollama" },
    { id: "opus", label: "Opus", about: "", group: "" },
  ];
  const ids = (search) => modelGroups(found, search, "Claude Code").map((g) => [g.title, g.models.map((m) => m.id)]);
  assert.deepEqual(ids(""), [["", [""]], ["Ollama", ["ollama:qwen3.5:9b"]], ["Claude Code", ["opus"]]]);
  assert.deepEqual(ids("OLL 9b"), [["Ollama", ["ollama:qwen3.5:9b"]]]);
  assert.deepEqual(ids("nothing like it"), []);
});

test("a plugin offers what can be done with it now", () => {
  const acts = (p) => pluginRow(p).actions.map((a) => a.act);
  assert.deepEqual(acts({ state: "available" }), ["install"]);
  assert.deepEqual(acts({ state: "installed", ours: true, version: "0.2.0" }), ["open", "install", "remove"]);
  assert.deepEqual(acts({ state: "installed", ours: false }), ["open"]); // for another Python: hands off
  assert.deepEqual(acts({ state: "installing" }), []);
  assert.deepEqual(acts({ state: "soon" }), []);
  assert.equal(pluginRow({ state: "installed", version: "0.2.0" }).status, "Installed, 0.2.0");
});
