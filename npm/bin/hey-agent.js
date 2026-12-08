#!/usr/bin/env node
// Launcher for HeyAgent, which is a Python tool. Runs the installed `heyagent`
// command, or tells you how to install it.
const { spawnSync } = require("child_process");

const args = process.argv.slice(2);
const win = process.platform === "win32";

function found(cmd, cmdArgs) {
  const r = spawnSync(cmd, cmdArgs, { stdio: "ignore", shell: win });
  return !r.error && r.status === 0;
}

function run(cmd, cmdArgs) {
  const r = spawnSync(cmd, cmdArgs, { stdio: "inherit", shell: win });
  process.exit(r.status === null ? 1 : r.status);
}

if (found("heyagent", ["--version"])) run("heyagent", args);
for (const py of win ? ["py", "python"] : ["python3", "python"]) {
  if (found(py, ["-c", "import heyagent"])) run(py, ["-m", "heyagent", ...args]);
}

console.error(
  "\nHeyAgent is a Python tool. Install it with:\n\n" +
    '  pip install "hey-agent[local]"\n\n' +
    "then run `heyagent`. Needs Python 3.10+.\n" +
    "More: https://github.com/itsHarshDabas/heyagent\n"
);
process.exit(1);
