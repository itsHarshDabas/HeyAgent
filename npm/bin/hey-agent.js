#!/usr/bin/env node
// Launcher for HeyAgent, which is a Python tool. Runs the installed `heyagent`
// command, or tells you how to install it.
const { spawnSync } = require("child_process");

const args = process.argv.slice(2);
const win = process.platform === "win32";

// No shell: cmd.exe split `-c "import heyagent"` into words on Windows, so an installed HeyAgent was
// never found through Python, and it did the same to any argument with a space in it.
function found(cmd, cmdArgs) {
  const r = spawnSync(cmd, cmdArgs, { stdio: "ignore", windowsHide: true });
  return !r.error && r.status === 0;
}

function run(cmd, cmdArgs) {
  const r = spawnSync(cmd, cmdArgs, { stdio: "inherit" });
  process.exit(r.status === null ? 1 : r.status);
}

if (found("heyagent", ["--version"])) run("heyagent", args);
for (const py of win ? ["py", "python"] : ["python3", "python"]) {
  if (found(py, ["-c", "import heyagent"])) run(py, ["-m", "heyagent", ...args]);
}

console.error(
  "\nHeyAgent is a Python tool. Install it with:\n\n" +
    '  pip install hey-agent\n\n' +
    "then run `heyagent`. Needs Python 3.10+.\n" +
    "More: https://github.com/itsHarshDabas/heyagent\n"
);
process.exit(1);
