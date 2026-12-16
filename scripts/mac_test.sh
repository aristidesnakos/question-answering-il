#!/usr/bin/env bash
# One-command local check for macOS (also works on Linux).
#
#   bash scripts/mac_test.sh            # set up, run every check, print a summary
#   bash scripts/mac_test.sh --quick    # skip the 30 s full evaluation
#   bash scripts/mac_test.sh --serve    # after the checks, leave the server running and open the page
#
# Needs internet only the first time (to install 5 Python packages), unless a ./wheels
# folder exists (see README, "Run it"). Everything else runs offline.
# Written for the Bash 3.2 that ships with macOS: no associative arrays or bash-4 features.

set -u
cd "$(dirname "$0")/.." || exit 1
ROOT="$(pwd)"
LOGS="$ROOT/.mac_test_logs"
PORT=8765
QUICK=0
SERVE=0
for arg in "$@"; do
  case "$arg" in
    --quick) QUICK=1 ;;
    --serve) SERVE=1 ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg"; exit 2 ;;
  esac
done

mkdir -p "$LOGS"
RESULTS=""
FAILED=0
SERVER_PID=""

cleanup() { [ -n "$SERVER_PID" ] && kill "$SERVER_PID" 2>/dev/null; }
trap cleanup EXIT INT TERM

say()  { printf '\n\033[1m== %s\033[0m\n' "$1"; }
record() {  # record NAME STATUS DETAIL
  RESULTS="${RESULTS}$(printf '%-28s %-5s %s' "$1" "$2" "$3")
"
  [ "$2" = "FAIL" ] && FAILED=$((FAILED + 1))
}
run_step() {  # run_step NAME LOGFILE command...
  name="$1"; log="$2"; shift 2
  say "$name"
  start=$(date +%s)
  if "$@" > "$log" 2>&1; then
    status=PASS
  else
    status=FAIL
  fi
  secs=$(( $(date +%s) - start ))
  tail -n 15 "$log"
  record "$name" "$status" "${secs}s, log: ${log#$ROOT/}"
}

# ---------------------------------------------------------------- 1. machine
say "Machine"
OS="$(uname -s)"
echo "OS: $OS $(uname -m)"
if [ "$OS" = "Darwin" ]; then
  MEM_GB=$(( $(sysctl -n hw.memsize) / 1024 / 1024 / 1024 ))
  echo "RAM: ${MEM_GB} GB"
  if [ "$MEM_GB" -lt 8 ]; then
    echo "Note: less than the 8 GB the brief assumed. The service peaks near 70 MB, so this should still be fine."
  fi
fi

# ---------------------------------------------------------------- 2. python >= 3.11
say "Python"
PY=""
for cand in python3.13 python3.12 python3.11 python3; do
  if command -v "$cand" >/dev/null 2>&1; then
    if "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
      PY="$(command -v "$cand")"; break
    fi
  fi
done
if [ -z "$PY" ]; then
  echo "No Python 3.11 or newer found. macOS's built-in python3 is too old."
  echo "Install one, then re-run this script:"
  echo "  brew install python@3.12        (Homebrew)"
  echo "  or the installer from https://www.python.org/downloads/macos/"
  exit 1
fi
echo "Using $PY ($("$PY" --version))"
record "Python >= 3.11" PASS "$("$PY" --version 2>&1)"

# ---------------------------------------------------------------- 3. venv + packages
say "Virtual environment and packages"
if [ ! -x .venv/bin/python ]; then
  "$PY" -m venv .venv || { echo "could not create .venv"; exit 1; }
fi
VPY="$ROOT/.venv/bin/python"
if "$VPY" -c 'import fastapi, uvicorn, httpx, pytest, pytest_asyncio' 2>/dev/null; then
  echo "Packages already installed."
  record "Packages" PASS "already installed"
else
  if [ -d wheels ]; then
    echo "Installing offline from ./wheels"
    "$VPY" -m pip install --no-index --find-links wheels -r requirements.txt > "$LOGS/pip.log" 2>&1
  else
    echo "Installing from PyPI (needs internet this one time)"
    "$VPY" -m pip install -q --upgrade pip > "$LOGS/pip.log" 2>&1
    "$VPY" -m pip install -r requirements.txt >> "$LOGS/pip.log" 2>&1
  fi
  if "$VPY" -c 'import fastapi, uvicorn, httpx, pytest, pytest_asyncio' 2>/dev/null; then
    record "Packages" PASS "installed"
  else
    tail -n 20 "$LOGS/pip.log"
    record "Packages" FAIL "see .mac_test_logs/pip.log (offline? see README for ./wheels)"
    printf '\n%s' "$RESULTS"; exit 1
  fi
fi

# ---------------------------------------------------------------- 4. checks
run_step "Dataset check"            "$LOGS/data.log"  "$VPY" scripts/fetch_data.py
run_step "Unit tests (offline)"     "$LOGS/tests.log" "$VPY" -m pytest -q
run_step "Terminal demo"            "$LOGS/demo.log"  "$VPY" scripts/ask.py --demo all
if [ "$QUICK" = 1 ]; then
  run_step "Evaluation (retrieval)" "$LOGS/eval.log"  "$VPY" scripts/eval.py --only retrieval
else
  echo; echo "(full evaluation takes about 30 s; use --quick to skip)"
  run_step "Evaluation (full)"      "$LOGS/eval.log"  "$VPY" scripts/eval.py
fi

# ---------------------------------------------------------------- 5. real server
say "Real server on port $PORT"
while curl -s --noproxy '*' "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1; do
  PORT=$((PORT + 1))   # something already listens there; try the next port
done
"$VPY" -m uvicorn --factory app.main:create_app --host 127.0.0.1 --port "$PORT" > "$LOGS/server.log" 2>&1 &
SERVER_PID=$!
ready=0
for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
  if curl -s --noproxy '*' "http://127.0.0.1:$PORT/readyz" 2>/dev/null | grep -q '"ready":true'; then ready=1; break; fi
  sleep 0.5
done
if [ "$ready" = 1 ]; then
  "$VPY" - "$PORT" > "$LOGS/server_probe.log" 2>&1 <<'PYEOF'
import json, sys, httpx
port = sys.argv[1]
c = httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=30)
ok = True
def check(label, cond, detail=""):
    global ok
    ok &= bool(cond)
    print(f"{'PASS' if cond else 'FAIL'}  {label}  {detail}")
r = c.get("/readyz").json();                     check("/readyz", r.get("passages") == 1204, r)
check("/healthz", c.get("/healthz").json() == {"ok": True})
page = c.get("/");                               check("study page /", page.status_code == 200 and 'role="status"' in page.text)
a = c.post("/ask", json={"question": "When was the British East India Company established?"}).json()
check("answered with source", a["status"] == "answered" and a["citations"][0]["passage_id"] == "31-22", a["answer"][:60])
n = c.post("/ask", json={"question": "How do I tune the carburettor on a 1972 Vespa scooter?"}).json()
check("off-topic -> no_answer", n["status"] == "no_answer", n["meta"].get("reason"))
again = c.post("/ask", json={"question": "  WHEN WAS THE BRITISH EAST INDIA COMPANY ESTABLISHED? "}).json()
check("cache hit", again["meta"]["cached"] is True)
e = c.post("/ask", json={"question": "   "});      check("empty -> 400", e.status_code == 400, e.json()["error"]["code"])
t = c.post("/ask", json={"question": "x" * 501});  check("too long -> 413", t.status_code == 413, t.json()["error"]["code"])
m = c.post("/ask", content=b"{oops", headers={"content-type": "application/json"}); check("bad JSON -> 422", m.status_code == 422)
sys.exit(0 if ok else 1)
PYEOF
  probe=$?
  cat "$LOGS/server_probe.log"
  RSS_MB=$(( $(ps -o rss= -p "$SERVER_PID" | tr -d ' ') / 1024 ))
  echo "Server resident memory now: ${RSS_MB} MB"
  if [ "$probe" = 0 ]; then record "Real server + HTTP checks" PASS "port $PORT, ${RSS_MB} MB resident"
  else record "Real server + HTTP checks" FAIL "see .mac_test_logs/server_probe.log"; fi
  if grep -q "carburettor\|EAST INDIA" "$LOGS/server.log"; then
    record "No question text in logs" FAIL "question text found in server.log"
  else
    record "No question text in logs" PASS "checked server.log"
  fi
else
  tail -n 20 "$LOGS/server.log"
  record "Real server + HTTP checks" FAIL "did not become ready; see .mac_test_logs/server.log"
fi

# ---------------------------------------------------------------- 6. summary
say "Summary"
printf '%-28s %-5s %s\n' "CHECK" "" "DETAIL"
printf '%s' "$RESULTS"
echo
if [ "$FAILED" = 0 ]; then echo "All checks passed."; else echo "$FAILED check(s) failed. Logs are in .mac_test_logs/"; fi

if [ "$SERVE" = 1 ] && [ "$ready" = 1 ]; then
  URL="http://127.0.0.1:$PORT/"
  echo; echo "Server left running at $URL  (Ctrl+C to stop)"
  command -v open >/dev/null 2>&1 && open "$URL"
  wait "$SERVER_PID"
fi
exit "$FAILED"
