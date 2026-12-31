set -ex
export HEYCREW_HUB=http://127.0.0.1:9 PYTHONUTF8=1; export HEYAGENT_HOME="$( (pwd -W 2>/dev/null) || pwd )/try-home"; rm -rf "$HEYAGENT_HOME"; mkdir -p "$HEYAGENT_HOME" "try project"
printf '[audio]\nenabled = false\n[tts]\nbackend = "system"\n' > "$HEYAGENT_HOME/config.toml"
H="$PY -m heyagent"
$H plugins; $H plugins add heycrew; $H plugins; $H plugins update heycrew
# folder, then heycrew's own question, then the restart question
printf 'nowhere\ntry project\ny\ny\n' > in.txt
$PY - <<'P'
import subprocess, sys, time
# One line at a time, like a person: the first reader must not swallow the next one's answers.
p = subprocess.Popen([sys.executable, "-u", "-m", "heyagent", "plugins", "open", "heycrew"], stdin=subprocess.PIPE, stdout=open("out.txt", "wb"), stderr=subprocess.STDOUT)
for line in open("in.txt"):
    time.sleep(5); p.stdin.write(line.encode()); p.stdin.flush()
time.sleep(25); print("still running:", p.poll() is None)
import os
if os.name == "nt":
    r = subprocess.run([sys.executable, "-m", "heyagent", "plugins", "update", "heycrew"], capture_output=True, text=True); print(r.stdout, r.stderr)
    r = subprocess.run([sys.executable, "-m", "heyagent", "plugins", "remove", "heycrew"], capture_output=True, text=True); print("remove while open:", r.stdout, r.stderr)
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)])
else:
    subprocess.run(["pkill", "-INT", "-f", "plugins/heycrew/heycrew"])
p.wait()
P
cat out.txt; $H status || true; cat "$HEYAGENT_HOME/config.toml" | grep -n 'agents\|workdir'
$H plugins remove heycrew; $H plugins; ls "$HEYAGENT_HOME"; $H stop
if [ "$RUNNER_OS" = Windows ]; then
  $H plugins add heycrew; rm -f "$HEYAGENT_HOME/config.toml"
  python -c "
import subprocess,time
from heyagent.plugins import Plugins
print(Plugins().open('heycrew')); time.sleep(6)
print(subprocess.run(['powershell','-c','Get-CimInstance Win32_Process | ? {\$_.CommandLine -like \"*--window*\"} | select ProcessId,CommandLine | fl'],capture_output=True,text=True).stdout)"
fi
