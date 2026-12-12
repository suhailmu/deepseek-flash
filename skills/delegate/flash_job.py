#!/usr/bin/env python3
"""Hand one bounded coding job to DeepSeek V4.1 Flash, in a throwaway git worktree.

    flash_job.py setup --from-clipboard     save the OpenRouter key (never printed), then run the checks
    flash_job.py doctor [--repo .] [--live] check everything a job needs, with a fix for each problem
    flash_job.py usage                      what jobs cost: today, this month, and the key's spend on OpenRouter
    flash_job.py run   --repo . --brief brief.md [--test-cmd "python3 -m pytest -q"] [--cap 0.50]
    flash_job.py clean <job_dir>
    flash_job.py remove-key

`run` makes a new worktree of the repo at HEAD and runs OpenCode headless with DeepSeek V4.1 Flash
(OpenRouter, pinned to DeepInfra fp8, fallbacks off, output budget 128,000). It writes changes.patch
and summary.json in the job folder; your working files are not changed. `clean` removes the job's
worktree, its branch and the job folder.

Isolation:
- The key comes from --key-file, the key saved by `setup`, or OPENROUTER_API_KEY, and stays in this process. OpenCode gets a
  one-time dummy token and talks to a local proxy (flash_proxy.py) that holds the key, accepts only
  that token, only DeepSeek V4.1 Flash with the DeepInfra pin, only the two API paths OpenCode
  needs, and stops at the spending cap.
- On macOS, OpenCode and the test command run under sandbox-exec: writes only in the job's
  worktree, temp and OpenCode folders (plus --allow-write), no reading of ~/.ssh, ~/.aws, the key
  file's folder and similar, network only to the proxy's port.
- This script's own git commands name the git folder explicitly and run with hooks and fsmonitor
  off, so nothing written in the worktree can make them run code.
- OpenCode's project config is switched off, and the job stops unless OpenCode reports only the
  job's own config.
- Flash may run only the test command, with or without extra arguments, unless --allow says more.
- A patch that contains the key is not written.
Tested with OpenCode v2.5.1.
"""
import argparse
import datetime
import getpass
import http.client
import json
import math
import os
import re
import secrets
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import flash_proxy  # noqa: E402

MODEL = "deepseek/deepseek-v4.1-flash"
PIN = {"order": ["deepinfra/fp8"], "allow_fallbacks": False}
MAX_OUTPUT = 128000
AGENTS = ("build", "plan", "general", "explore", "title", "summary", "compaction")
# never part of a change, even in a repo whose .gitignore forgets them
JUNK = (".opencode", "__pycache__", "*.pyc", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".DS_Store")
EXCLUDE = [f":(exclude,glob)**/{j}" for j in JUNK] + [f":(exclude,glob)**/{j}/**" for j in JUNK if "*" not in j]
DIFF_FLAGS = ["--no-textconv", "--no-ext-diff", "--no-color", "--no-renames", "--ignore-submodules=none",
              "--submodule=short", "--src-prefix=a/", "--dst-prefix=b/"]
SAFE_GIT = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false"]
TEST_PATH = re.compile(r"(^|/)(tests?|spec|__tests__)/|(^|/)test_[^/]*$|_test\.[a-z]+$|Tests?\.[a-z]+$|\.(test|spec)\.[a-z]+$")
TEST_CONFIG = re.compile(r"(^|/)(conftest\.py|pytest\.ini|tox\.ini|setup\.cfg|pyproject\.toml|\.coveragerc|"
                         r"(jest|vitest|playwright)\.config\.[a-z]+|karma\.conf\.[a-z]+|\.mocharc[.a-z]*|"
                         r"phpunit\.xml(\.dist)?|CMakeLists\.txt|Package\.swift|package\.json)$")
SKIP_MARK = re.compile(r"skip|xfail|XCTSkip|DISABLED_|\.only\(|\bxit\(|\bxdescribe\(|@Ignore|@Disabled", re.I)
JOB_ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{6}")
DENY_READ = (".ssh", ".aws", ".gnupg", ".config/gh", ".netrc", ".docker", ".kube", "Library/Keychains")
PREAMBLE = """You are working in a git worktree of this project. Do the job below and nothing else.
- Keep the change as small as the job allows; match the project's style.
- {tests}
- Do not edit, skip or delete existing tests unless the job says so. Add new tests for new behaviour.
- Do not commit, push, or touch files outside this folder.
- The only shell commands you may run: {allowed}.
- When you finish, say in two or three lines what you changed and how you checked it.

JOB:
"""

OPENROUTER = "https://openrouter.ai"
TESTED_OPENCODE = "2.5.1"
KEY_RE = re.compile(r"sk-or-[A-Za-z0-9_-]{20,}")
SETUP = "/deepseek-flash:setup"
NO_KEY = ("No OpenRouter key found.\n"
          "  1. Make a key at https://openrouter.ai/settings/keys and give it a monthly spending limit (for example $20).\n"
          f"  2. Copy it, then run {SETUP} in Claude Code (it reads the key from the clipboard).\n"
          "     Do not paste the key into the chat.\n"
          "  (A key in OPENROUTER_API_KEY also works, but a saved key is safer: on macOS, code run in a job cannot read it.)")
OPENCODE_MISSING = ("OpenCode is not installed (DeepSeek Flash works through it).\n"
                    f"  Install it: npm install -g @opencode/cli@{TESTED_OPENCODE}   (needs Node.js: https://nodejs.org)")
NOT_A_KEY = "is not an OpenRouter key (they start with sk-or- and have no spaces or line breaks)"
NO_CREDITS = ("Your OpenRouter account has no credits left ({}): add credits at https://openrouter.ai/settings/credits")
LIMIT_USED_UP = ("The key's spending limit is used up: raise it at https://openrouter.ai/settings/keys, "
                 "or wait for it to reset")
CLIP_READ = (["pbpaste"], ["wl-paste", "--no-newline"], ["xclip", "-selection", "clipboard", "-o"],
             ["xsel", "--clipboard", "--output"])
CLIP_CLEAR = {"pbpaste": ["pbcopy"], "wl-paste": ["wl-copy", "--clear"], "xclip": ["xclip", "-selection", "clipboard", "-i"],
              "xsel": ["xsel", "--clipboard", "--input"]}


def config_dir():
    """Where the saved key and the job ledger live (the sandbox may not read it)."""
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config"),
                        "deepseek-flash")


def default_key_file():
    return os.path.join(config_dir(), "openrouter-key")


def _tilde(path):
    home = os.path.expanduser("~")
    return "~" + path[len(home):] if path == home or path.startswith(home + os.sep) else path


def resolve_key(key_file=None):
    """(key, where it came from, folders the sandbox must not read). Order: --key-file, the key saved by
    `setup`, OPENROUTER_API_KEY. Never prints the key."""
    dflt = default_key_file()
    if key_file:
        path = os.path.abspath(os.path.expanduser(key_file))
        if not os.path.isfile(path):
            raise SystemExit(f"the key file {_tilde(path)} does not exist")
    elif os.path.lexists(dflt):
        if not os.path.isfile(dflt):  # a folder or a broken link: never fall back to another key silently
            raise SystemExit(f"{_tilde(dflt)} is not a key file (a folder or a broken link): move it away, then run {SETUP}")
        path = dflt
    else:
        key = os.environ.get("OPENROUTER_API_KEY", "").strip()
        if not key:
            raise SystemExit(NO_KEY)
        if not KEY_RE.fullmatch(key):
            raise SystemExit(f"OPENROUTER_API_KEY {NOT_A_KEY}; fix it, or save the key with {SETUP}")
        return key, "OPENROUTER_API_KEY", []
    try:
        with open(path) as f:
            key = f.read().strip()
    except OSError as e:
        raise SystemExit(f"cannot read the key file {_tilde(path)}: {e.strerror}")
    if not key:
        raise SystemExit(f"the key file {_tilde(path)} is empty.\n{NO_KEY}")
    if not KEY_RE.fullmatch(key):  # checked before the key goes into any header or message
        raise SystemExit(f"the key file {_tilde(path)} holds something that {NOT_A_KEY}; run {SETUP} again")
    return key, _tilde(path), [os.path.dirname(path), os.path.dirname(os.path.realpath(path))]


def _redact(text, key):
    return text.replace(key, "[REDACTED]") if key and isinstance(text, str) else text


def _redact_json(v, key):
    """Redact the key in every string of decoded JSON (an escaped key only appears after decoding)."""
    if isinstance(v, str):
        return _redact(v, key)
    if isinstance(v, list):
        return [_redact_json(x, key) for x in v]
    if isinstance(v, dict):
        return {_redact(k, key): _redact_json(x, key) for k, x in v.items()}
    return v


def _api(method, path, key=None, body=None, timeout=20):
    """(HTTP status, JSON body). Status 0 only when no answer came; an unreadable answer keeps its status.
    The key never appears in what this returns, even if an error message or the server quotes it."""
    hdrs = {"Accept": "application/json"}
    if key:
        hdrs["Authorization"] = "Bearer " + key
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    try:
        req = urllib.request.Request(OPENROUTER + path, data=data, headers=hdrs, method=method)
        resp = flash_proxy.OPENER.open(req, timeout=timeout)  # never follows a redirect
    except urllib.error.HTTPError as e:
        resp = e
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as e:
        return 0, {"error": _redact(str(getattr(e, "reason", e)), key)[:200]}
    status = resp.getcode()
    try:
        raw = resp.read()
    except (OSError, ValueError, http.client.HTTPException) as e:
        return status, {"error": f"OpenRouter's answer was cut off ({type(e).__name__})"}
    finally:
        try:
            resp.close()
        except Exception:
            pass
    try:
        return status, _redact_json(json.loads((raw or b"null").decode("utf-8", "replace")), key)
    except ValueError:
        return status, {"error": "OpenRouter's answer was not JSON"}


def openrouter_get(path, key=None, timeout=20):
    """GET an OpenRouter API path: (HTTP status, JSON body or None); status 0 means no connection."""
    return _api("GET", path, key, timeout=timeout)


def openrouter_post(path, key, body, timeout=60):
    return _api("POST", path, key, body, timeout)


def _num(x):
    """A finite number from an API or ledger field, or None."""
    if isinstance(x, bool):
        return None
    try:
        v = float(x)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if math.isfinite(v) else None


def _usd(x):
    x = _num(x)
    if x is None:
        return "?"
    a = abs(x)
    return f"${x:.6f}" if 0 < a < 0.0001 else f"${x:.4f}" if 0 < a < 0.01 else f"${x:.2f}"


def _k(n):
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.1f}k" if n >= 1e3 else str(int(n))


def _msg(body):
    """The error message in an OpenRouter error body."""
    if isinstance(body, dict):
        e = body.get("error")
        if isinstance(e, dict):
            return str(e.get("message") or "")[:300]
        if e:
            return str(e)[:300]
    return ""


def key_status(key):
    """Ask OpenRouter about the key (costs nothing). Returns (problem or None, the key's data)."""
    st, body = openrouter_get("/api/v1/key", key)
    if st == 200 and isinstance(body, dict) and isinstance(body.get("data"), dict):
        return None, body["data"]
    if st == 401:
        return ("OpenRouter does not recognise this key (401): it was deleted, disabled or mistyped. "
                f"Make a new key at https://openrouter.ai/settings/keys and run {SETUP}."), {}
    if st == 0:
        return f"could not reach OpenRouter ({_msg(body) or 'no connection'}): check the internet connection", {}
    return f"OpenRouter answered HTTP {st} when checking the key: {_msg(body) or 'no details'}", {}


def credit_balance(key):
    """The account's credit left, or None if OpenRouter does not say."""
    st, body = openrouter_get("/api/v1/credits", key)
    d = body.get("data") if isinstance(body, dict) else None
    if st != 200 or not isinstance(d, dict):
        return None
    total, used = _num(d.get("total_credits")), _num(d.get("total_usage"))
    return None if total is None or used is None else total - used


def spend_line(info):
    """The key's spend as OpenRouter reports it (UTC day and month; every model used with the key)."""
    parts = [f"spent today {_usd(info.get('usage_daily'))}", f"this month {_usd(info.get('usage_monthly'))}"]
    if info.get("limit") is None:
        parts.append("no spending limit set")
    else:
        parts.append(f"limit {_usd(info.get('limit'))}, {_usd(info.get('limit_remaining'))} left")
    return ", ".join(parts)


def error_hint(status, message=""):
    """What to do about an error OpenRouter returned."""
    m = (message or "").lower()
    if status == 401:
        return f"OpenRouter rejected the key (401): make a new key at https://openrouter.ai/settings/keys and run {SETUP}"
    if status == 402:
        return ("OpenRouter refused for lack of credit (402): add credits at https://openrouter.ai/settings/credits, "
                "or raise the key's limit at https://openrouter.ai/settings/keys")
    if status in (403, 404) and any(w in m for w in ("data policy", "privacy", "allowed provider", "no endpoints",
                                                       "ignored", "guardrail")):
        return ("Your OpenRouter settings exclude DeepInfra, the only host this plugin uses: check "
                "https://openrouter.ai/settings/privacy, and any ignored providers or guardrails on the key")
    if status == 429:
        return "Rate-limited by OpenRouter or DeepInfra (429): wait a minute and try again"
    if status >= 500:
        return f"OpenRouter or DeepInfra had a server error ({status}): try again later"
    return f"OpenRouter answered HTTP {status}: {message[:200]}" if status >= 400 else ""


def cost_is_complete(reqs):
    """False if any request was sent but its cost never came back (the proxy then stops the job)."""
    for r in reqs:
        st = r.get("status") or 0
        if st == 599 or (r.get("method") == "POST" and not r.get("refused") and st < 400 and r.get("cost") is None):
            return False
    return True


def upstream_problems(reqs):
    """Hints for the errors OpenRouter returned during a job (the proxy's own refusals are reported elsewhere)."""
    out = []
    for r in reqs:
        st = r.get("status") or 0
        if r.get("refused") or st < 400:
            continue
        if st == 599:
            h = ("the connection to OpenRouter failed during the job: that request's cost is unknown, so no more "
                 "requests were sent (the bill is at https://openrouter.ai/activity)")
        else:
            body = r.get("error_body") or ""
            try:
                msg = _msg(json.loads(body))
            except ValueError:
                msg = body
            h = error_hint(st, msg)
        if h and h not in out:
            out.append(h)
    return out


def read_clipboard():
    tried = []
    for cmd in CLIP_READ:
        if shutil.which(cmd[0]):
            tried.append(cmd[0])
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                continue
            if r.returncode == 0:
                return r.stdout, cmd[0]
    how = ("From your own terminal, pipe the key in instead: <a command that prints the key> | "
           "python3 flash_job.py setup --stdin")
    if tried:
        raise SystemExit(f"Could not read the clipboard ({', '.join(tried)} failed). {how}")
    raise SystemExit(f"No clipboard tool found (pbpaste, wl-paste, xclip or xsel). {how}")


def clear_clipboard(tool=None):
    """Empty the clipboard that `tool` (the one read_clipboard used) belongs to."""
    tools = [tool] if tool else [c[0] for c in CLIP_READ if shutil.which(c[0])]
    for t in tools:
        w = CLIP_CLEAR.get(t)
        if w and shutil.which(w[0]):
            try:
                return subprocess.run(w, input="", text=True, capture_output=True, timeout=10).returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                return False
    return False


def save_key(text, verify=True):
    """Check the key with OpenRouter, then save it where only this user can read it. Never prints it."""
    key = (text or "").strip()
    if not key:
        raise SystemExit("No key was given. Copy the key from https://openrouter.ai/settings/keys, then run "
                         f"{SETUP} in Claude Code (or: flash_job.py setup --from-clipboard).")
    if not KEY_RE.fullmatch(key):
        raise SystemExit("That is not an OpenRouter key (they start with sk-or- and have no spaces). Nothing was saved.\n"
                         "  Copy the key from https://openrouter.ai/settings/keys and try again.")
    info = {}
    if verify:
        problem, info = key_status(key)
        if problem:
            raise SystemExit(problem + "\nNothing was saved.")
    d, path = config_dir(), default_key_file()
    if os.path.isdir(path) and not os.path.islink(path):
        raise SystemExit(f"{_tilde(path)} is a folder, not a key file: move it away and run setup again. "
                         "Nothing was saved.")
    tmp = None
    try:
        os.makedirs(d, mode=0o700, exist_ok=True)
        os.chmod(d, 0o700)
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".key-")  # created 0600
        with os.fdopen(fd, "w") as f:
            f.write(key + "\n")
        os.replace(tmp, path)
        tmp = None
    except OSError as e:
        raise SystemExit(f"could not save the key in {_tilde(d)}: {e.strerror or e}. Nothing was saved.")
    finally:
        if tmp and os.path.lexists(tmp):  # never leave a second copy of the key behind
            os.remove(tmp)
    return path, info


def ledger_path():
    return os.path.join(config_dir(), "jobs.jsonl")


def record_job(s):
    """Add a finished job to the spend record that `usage` reads (no key, no code, no paths).
    Returns a warning if it could not be recorded. Never writes through a link."""
    rec = {"ts": round(time.time()), "date": time.strftime("%Y-%m-%d"), "job_id": s["job_id"], "stopped": s["stopped"],
           "cost_usd": s["proxy_cost_usd"], "cost_complete": s["cost_complete"], "opencode_cost_usd": s["cost_usd"],
           "steps": s["steps"], "wall_s": s["wall_s"], "tokens": s["tokens"]}
    path = ledger_path()
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_NONBLOCK", 0), 0o600)
        with os.fdopen(fd, "a") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise OSError("it is not a plain file")
            f.write(json.dumps(rec) + "\n")
        return None
    except OSError as e:
        return f"this job's cost was not added to the spend record {_tilde(path)} ({e.strerror or e})"


def usage_report(key_file=None, out=print):
    out("DeepSeek Flash: spend")
    recs, skipped, unreadable = [], 0, None
    try:
        with open(ledger_path()) as f:
            for ln in f:
                try:
                    r = json.loads(ln)
                except ValueError:
                    r = None
                if isinstance(r, dict) and _num(r.get("cost_usd")) is not None:
                    recs.append(r)
                elif ln.strip():
                    skipped += 1
    except FileNotFoundError:
        pass
    except OSError as e:
        unreadable = e.strerror or str(e)
    if unreadable:
        out(f"  Could not read the spend record {_tilde(ledger_path())} ({unreadable}): the job totals below are "
            "missing jobs")
    today = time.strftime("%Y-%m-%d")
    for label, sel in (("today", lambda r: r.get("date") == today),
                       ("this month", lambda r: str(r.get("date", ""))[:7] == today[:7]),
                       ("all time", lambda r: True)):
        js = [r for r in recs if sel(r)]
        cost = sum(_num(r.get("cost_usd")) or 0 for r in js)
        tok = sum(_num(t.get(k)) or 0 for r in js for t in [r.get("tokens")] if isinstance(t, dict)
                  for k in ("input", "cache_read", "output", "reasoning"))
        unknown = any(r.get("cost_complete") is False for r in js)
        out(f"  Jobs run on this computer {label}: {len(js)} job{'' if len(js) == 1 else 's'}, {_usd(cost)} billed"
            f"{' (some costs unknown)' if unknown else ''}, {_k(tok)} tokens")
    if skipped:
        out(f"  ({skipped} unreadable line{'' if skipped == 1 else 's'} in the spend record skipped)")
    try:
        key = resolve_key(key_file)[0]
    except SystemExit as e:
        key = None
        if str(e) == NO_KEY:
            out(f"  No OpenRouter key is set up, so OpenRouter's own figures are not shown (run {SETUP}).")
        else:
            out(f"  OpenRouter key: {str(e).splitlines()[0]}")
    if key:
        problem, info = key_status(key)
        if problem:
            out(f"  OpenRouter: {problem}")
        else:
            out(f"  OpenRouter, this key (every model used with it; UTC days): {spend_line(info)}; "
                f"all time {_usd(info.get('usage'))}")
            bal = credit_balance(key)
            if bal is not None:
                out(f"  Account credit left: {_usd(bal)}")
    out("  The bill, per model: https://openrouter.ai/activity")


def doctor(repo=None, key_file=None, live=False, out=print):
    """Check everything a job needs and print one line per check, with a fix for each problem.
    Returns the number of problems (warnings do not count)."""
    problems = [0]

    def line(ok, text, fix=None):
        out(f"  {'ok  ' if ok is True else 'FAIL' if ok is False else 'warn'}  " + text.replace("\n", "\n        "))
        if fix:
            out(f"        fix: {fix}")
        if ok is False:
            problems[0] += 1

    out("DeepSeek Flash: setup check")
    v = sys.version_info
    line(v >= (3, 9), f"Python {v.major}.{v.minor}.{v.micro}", None if v >= (3, 9) else "install Python 3.9 or later")
    if os.name == "nt":
        line(False, "Windows is not supported", "use macOS or Linux (on Windows, WSL)")
    has_git = bool(shutil.which("git"))
    line(has_git, "git" if has_git else "git is not installed", None if has_git else "install git (on macOS: xcode-select --install)")
    oc = shutil.which("opencode")
    if not oc:
        line(False, "OpenCode is not installed (DeepSeek Flash works through it)",
             f"npm install -g @opencode/cli@{TESTED_OPENCODE}" + ("" if shutil.which("npm") else
                                                                  "   (needs Node.js first: https://nodejs.org)"))
    else:
        try:
            r = subprocess.run([oc, "--version"], capture_output=True, text=True, timeout=60)
            m = re.search(r"\d+\.\d+\.\d+", r.stdout + r.stderr)
            ver = m.group(0) if m else None
        except (OSError, subprocess.TimeoutExpired):
            ver = None
        if ver == TESTED_OPENCODE:
            line(True, f"OpenCode {ver}")
        else:
            line(None, f"OpenCode {ver or '(version unknown)'}: this plugin was tested with {TESTED_OPENCODE}",
                 f"if jobs fail, install the tested version: npm install -g @opencode/cli@{TESTED_OPENCODE}")
    if sys.platform == "darwin":
        sb = bool(shutil.which("sandbox-exec"))
        line(True if sb else None, "sandbox: macOS sandbox-exec" if sb else
             "sandbox-exec not found: jobs would run unconfined, and code they run could read your saved key",
             None if sb else "use it only on repositories you trust")
    else:
        line(None, "no sandbox on this system: OpenCode and the tests run with your user's rights, and code they "
                   "run could read your saved key", "use it only on repositories you trust")

    key, problem = None, None
    try:
        key, source, _ = resolve_key(key_file)
    except SystemExit as e:
        line(False, str(e))
    if key:
        if source == "OPENROUTER_API_KEY":
            line(None, "the key comes from OPENROUTER_API_KEY: code run in a job could read it from the process list",
                 f"save it with {SETUP} instead, and unset the variable")
        else:
            mode = stat.S_IMODE(os.stat(os.path.expanduser(source)).st_mode)
            if mode & 0o077:
                line(None, f"others on this computer can read the key file {source}", f"chmod 600 {source}")
            else:
                line(True, f"key: {source} (only you can read it)")
        if not key.startswith("sk-or-"):
            line(None, "the key does not look like an OpenRouter key (they start with sk-or-)",
                 f"run {SETUP} with the key from https://openrouter.ai/settings/keys")
        problem, info = key_status(key)
        if problem:
            line(False, problem)
        else:
            line(True, f"OpenRouter accepts the key: {spend_line(info)}")
            left = _num(info.get("limit_remaining"))
            if info.get("limit") is None:
                line(None, "the key has no spending limit", "set a monthly limit at https://openrouter.ai/settings/keys "
                                                           "(for example $20)")
            elif left is not None and left <= 0:
                line(False, "the key's spending limit is used up", "raise it at https://openrouter.ai/settings/keys, "
                                                                   "or wait for it to reset")
            elif left is not None and left < 0.5:
                line(None, f"only {_usd(left)} left on the key's spending limit",
                     "raise it at https://openrouter.ai/settings/keys")
            bal = credit_balance(key)
            if bal is not None and bal <= 0:
                line(False, f"the account has no credits ({_usd(bal)} left)",
                     "add credits at https://openrouter.ai/settings/credits")
            elif bal is not None and bal < 1:
                line(None, f"only {_usd(bal)} of credit left on the account",
                     "add credits at https://openrouter.ai/settings/credits")
            elif bal is not None:
                line(True, f"account credit: {_usd(bal)} left")

    st, body = openrouter_get(f"/api/v1/models/{MODEL}/endpoints")
    data = body.get("data") if isinstance(body, dict) else None
    eps = data.get("endpoints") if isinstance(data, dict) else None
    if st == 0:
        line(False, f"could not reach OpenRouter ({_msg(body) or 'no connection'})", "check the internet connection")
    elif not isinstance(eps, list):
        line(None, f"could not read the model's hosts from OpenRouter (HTTP {st})")
    else:
        ep = next((e for e in eps if isinstance(e, dict) and e.get("tag") == PIN["order"][0]), None)
        if ep:
            try:
                p = ep.get("pricing") or {}
                price = (f": {_usd(float(p['prompt']) * 1e6)} in, {_usd(float(p['completion']) * 1e6)} out "
                         "per million tokens")
            except (KeyError, TypeError, ValueError):
                price = ""
            line(True, f"DeepSeek V4.1 Flash is served by DeepInfra (fp8){price}")
        else:
            line(False, "DeepInfra (fp8) no longer serves DeepSeek V4.1 Flash on OpenRouter",
                 "this plugin needs an update: look for one with /plugin")

    if live and key and not problem:
        st, body = openrouter_post("/api/v1/chat/completions", key, {
            "model": MODEL, "provider": PIN, "max_tokens": 64, "usage": {"include": True},
            "messages": [{"role": "user", "content": "Reply with the word ok."}]})
        ch = body.get("choices") if isinstance(body, dict) else None
        msg = ch[0].get("message") if isinstance(ch, list) and ch and isinstance(ch[0], dict) else None
        said = isinstance(msg, dict) and any(isinstance(msg.get(k), str) and msg[k].strip()
                                             for k in ("content", "reasoning"))
        ok = st == 200 and isinstance(body, dict) and not body.get("error") and said
        if ok and body.get("provider") == "DeepInfra":
            use = body.get("usage") if isinstance(body.get("usage"), dict) else {}
            line(True, f"a live request worked: answered by DeepInfra, cost {_usd(use.get('cost'))}")
        elif ok:
            line(False, f"a live request was answered by {body.get('provider') or 'an unnamed host'}, not DeepInfra",
                 "the route is not pinned as expected: do not run jobs, and report this")
        else:
            line(False, f"a live request failed (HTTP {st})",
                 error_hint(st, _msg(body)) or _msg(body) or "no usable answer came back")

    if repo and has_git:
        absr = os.path.abspath(os.path.expanduser(repo))
        top = _git(absr, "rev-parse", "--show-toplevel", check=False)
        if top.returncode:
            line(False, f"{_tilde(absr)} is not inside a git repository",
                 "run jobs from a git repository (git init, then commit once)")
        elif _git(absr, "rev-parse", "--verify", "--quiet", "HEAD", check=False).returncode:
            line(False, "the repository has no commits yet", "commit once: a job starts from HEAD")
        else:
            line(True, f"repository: {_tilde(top.stdout.strip())}")
    n = problems[0]
    out("All set." if not n else f"{n} problem{'' if n == 1 else 's'} to fix; run this check again afterwards.")
    return n


def build_config(allow_shell, base_url=None):
    """OpenCode config: Flash only, every agent pinned, host pinned, deny by default."""
    perms = [{"action": "*", "resource": "*", "effect": "deny"}]
    perms += [{"action": a, "resource": "*", "effect": "allow"} for a in ("read", "glob", "grep", "edit")]
    perms += [{"action": "shell", "resource": pat, "effect": "allow"} for pat in allow_shell]
    perms += [{"action": "external_directory", "resource": "*", "effect": "deny"}]
    provider = {"models": {MODEL: {"body": {"provider": PIN}, "limit": {"output": MAX_OUTPUT}}}}
    if base_url:
        provider["settings"] = {"baseURL": base_url}
    return {
        "$schema": "https://opencode.ai/config.json",
        "model": f"openrouter/{MODEL}",
        "update": "disable",
        "enabled_providers": ["openrouter"],
        "agents": {a: {"model": f"openrouter/{MODEL}"} for a in AGENTS},
        "providers": {"openrouter": provider},
        "permissions": perms,
    }


def allow_patterns(test_cmd, allow):
    """Shell commands Flash may run: the ones given, else the test command with or without extra arguments."""
    if allow:
        return list(allow)
    return [test_cmd, test_cmd + " *"] if test_cmd else []


def _git(repo, *args, check=True, binary=False, extra_env=None, git_dir=None):
    """git with no inherited GIT_* variables, no key, no hooks, no fsmonitor; git_dir set = do not trust repo/.git."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "OPENROUTER_API_KEY"}
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.update(extra_env or {})
    where = ["--git-dir", git_dir, "--work-tree", repo] if git_dir else []
    return subprocess.run(["git", *SAFE_GIT, *where, "-C", repo, *args], capture_output=True, text=not binary,
                          check=check, env=env)


def _write(path, data):
    """Write a job output atomically (a planted symlink at the path is replaced, not followed)."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp-")
    with os.fdopen(fd, "wb") as f:
        f.write(data.encode() if isinstance(data, str) else data)
    os.replace(tmp, path)


def _min_env(job_dir):
    env = {k: os.environ[k] for k in ("PATH", "HOME", "USER", "LOGNAME", "LANG", "SHELL") if k in os.environ}
    env.update(TERM="dumb", NO_COLOR="1", TMPDIR=os.path.join(job_dir, "tmp"))
    return env


def _tool_env(job_dir, dummy):
    env = _min_env(job_dir)
    for v in ("CONFIG", "DATA", "CACHE", "STATE"):
        d = os.path.join(job_dir, "xdg", v.lower())
        os.makedirs(d, exist_ok=True)
        env[f"XDG_{v}_HOME"] = d
    env.update(OPENROUTER_API_KEY=dummy, OPENCODE_DISABLE_PROJECT_CONFIG="1", OPENCODE_DISABLE_AUTOUPDATE="1")
    return env


def _sb(path):
    return '"' + os.path.realpath(path).replace("\\", "\\\\").replace('"', '\\"') + '"'


def sandbox_profile(write_paths, deny_read_paths, ports, allow_localhost=False, job_dir=None):
    writes = " ".join(f"(subpath {_sb(p)})" for p in write_paths)
    reads = " ".join(f"(subpath {_sb(p)})" for p in deny_read_paths)
    nets = ["localhost:*"] if allow_localhost else [f"localhost:{int(p)}" for p in ports]
    net = " ".join(f'(remote ip "{n}")' for n in nets)
    fixed = " ".join(f"(literal {_sb(p)})" for p in write_paths)
    return ("(version 1)\n(allow default)\n"
            f"(deny file-write* (require-not (require-any {writes} (subpath \"/dev\"))))\n"
            f"(deny file-write* {fixed})\n"  # inside them yes; the folders themselves cannot be moved or replaced
            "(deny file-mount)\n"  # a mount over work/, tmp/ or xdg/ would swap them without a write
            f"(deny file-read* {reads})\n"
            + (f"(deny file-read-data (require-all (subpath {_sb(job_dir)}) (require-not (require-any {writes}))))\n"
               if job_dir else "")  # the job's own files (this profile, job.json, logs) name the home folder
            + f"(deny network-outbound (require-not (require-any {net})))\n")


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _reap(pgid, grace_s):
    """TERM the whole process group, then KILL whatever is left after grace_s."""
    try:
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    end = time.time() + grace_s
    while time.time() < end:
        try:
            os.killpg(pgid, 0)
        except (ProcessLookupError, PermissionError):
            return
        time.sleep(0.05)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _supervise(cmd, cwd, env, timeout_s, grace_s, on_line):
    """Run cmd in its own process group. On stop or timeout: TERM, then KILL. When it ends, nothing it
    started survives. Returns (returncode, reason or None, stderr text)."""
    p = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, start_new_session=True)
    reason = {"v": None}

    def stop(why):
        if reason["v"] is None:
            reason["v"] = why
            threading.Thread(target=_reap, args=(p.pid, grace_s), daemon=True).start()

    def read_out():
        for raw in p.stdout:
            on_line(raw.decode("utf-8", "replace"), stop)

    err = []
    readers = [threading.Thread(target=read_out, daemon=True),
               threading.Thread(target=lambda: err.append(p.stderr.read()), daemon=True)]
    for t in readers:
        t.start()
    timer = threading.Timer(timeout_s, stop, args=("timeout",))
    timer.daemon = True
    timer.start()
    try:
        p.wait()
    finally:
        timer.cancel()
        _reap(p.pid, grace_s)  # children that outlive the main process (and hold its pipes) go too
        for t in readers:
            t.join(timeout=grace_s + 5)
    return p.returncode, reason["v"], b"".join(e or b"" for e in err).decode("utf-8", "replace")


def _same_folder(path, ident):
    """True if path is still the very folder recorded at creation (not a symlink, not a swapped folder)."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    import stat as _stat
    return _stat.S_ISDIR(st.st_mode) and [st.st_dev, st.st_ino] == list(ident)


def _snapshot(job, name):
    """The worktree's change against base, in a private index outside the sandbox's reach."""
    if not _same_folder(job["work"], job["work_id"]):
        raise SystemExit("the job's worktree folder was replaced while the job ran; no patch was made")
    idx = os.path.join(job["private"], f"{name}.index")
    if os.path.exists(idx):
        os.remove(idx)
    ex = {"GIT_INDEX_FILE": idx}
    g = dict(extra_env=ex, git_dir=job["admin"])
    _git(job["work"], "read-tree", job["base"], **g)
    _git(job["work"], "add", "-A", "--", ".", *EXCLUDE, **g)
    tail = [job["base"], "--", ".", *EXCLUDE]
    patch = _git(job["work"], "diff", "--cached", "--binary", *DIFF_FLAGS, *tail, binary=True, **g).stdout
    text = _git(job["work"], "diff", "--cached", "--text", *DIFF_FLAGS, *tail, binary=True, **g).stdout
    raw = _git(job["work"], "diff", "--cached", "--numstat", "-z", *DIFF_FLAGS, *tail, **g).stdout
    files = []
    for rec in raw.split("\0"):
        if rec.count("\t") >= 2:
            a, d, path = rec.split("\t", 2)
            files.append({"path": path, "added": int(a) if a != "-" else 0, "removed": int(d) if d != "-" else 0,
                          "binary": a == "-"})
    return patch, text, files, g


def run_job(repo, brief, jobs_dir=None, test_cmd=None, allow=(), cap_usd=0.50, timeout_s=1800,
            test_timeout_s=1800, sandbox=True, allow_write=(), opencode="opencode", kill_grace_s=10,
            key_file=None, deny_read=(), allow_localhost=False, progress=None):
    say = progress or (lambda line: None)
    deny_extra = [os.path.abspath(os.path.expanduser(d)) for d in deny_read]
    key, key_source, key_dirs = resolve_key(key_file)
    deny_extra += key_dirs + [config_dir()]
    for name, v in (("cap_usd", cap_usd), ("timeout_s", timeout_s), ("test_timeout_s", test_timeout_s)):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0:
            raise ValueError(f"{name} must be a finite number above 0, got {v!r}")
    allow = allow_patterns(test_cmd, allow)
    for label, text in [("the brief", brief), ("the test command", test_cmd or "")] + [("--allow", a) for a in allow]:
        if key in text:
            raise SystemExit(f"{label} contains the OpenRouter key; refusing to run")
    kb = key.encode()

    def red(s):
        return s.replace(key, "[REDACTED]") if s else s

    # everything that can be checked is checked before a worktree or job folder exists
    warnings = []
    if not shutil.which("git"):
        raise SystemExit("git is not installed (on macOS: xcode-select --install)")
    top = _git(os.path.abspath(repo), "rev-parse", "--show-toplevel", check=False)
    if top.returncode:
        raise SystemExit(f"{_tilde(os.path.abspath(repo))} is not inside a git repository: a job runs in a git "
                         "worktree, so start it from a git repository")
    repo = top.stdout.strip()
    if _git(repo, "rev-parse", "--verify", "--quiet", "HEAD", check=False).returncode:
        raise SystemExit("the repository has no commits yet: a job starts from HEAD, so commit once first")
    oc = shutil.which(opencode)
    if not oc:
        raise SystemExit(OPENCODE_MISSING)
    problem, info = key_status(key)
    if problem:
        raise SystemExit(problem)
    left = _num(info.get("limit_remaining"))
    if left is not None and left <= 0:
        raise SystemExit(LIMIT_USED_UP)
    if left is not None and left < cap_usd:
        warnings.append(f"only {_usd(left)} left on the key's spending limit (the job's cap is {_usd(cap_usd)}); "
                        "the job may stop early")
    bal = credit_balance(key)
    if bal is not None and bal <= 0:
        raise SystemExit(NO_CREDITS.format(_usd(bal)))
    if bal is not None and bal < cap_usd:
        warnings.append(f"only {_usd(bal)} of credit left on the OpenRouter account; the job may stop early")
    jobs_dir = os.path.abspath(jobs_dir or os.path.join(tempfile.gettempdir(), "flash-jobs"))
    job_id = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)
    job_dir = os.path.join(jobs_dir, job_id)
    job = {"job_id": job_id, "job_dir": job_dir, "repo": repo, "worktree": os.path.join(job_dir, "work"),
           "branch": f"flash-job/{job_id}", "base_commit": _git(repo, "rev-parse", "HEAD").stdout.strip(),
           "created": time.time()}
    work, base = job["worktree"], job["base_commit"]
    if _git(repo, "status", "--porcelain").stdout.strip():
        warnings.append("the repo has uncommitted changes; the job starts from HEAD and does not see them")
    for d in ("tmp", "private"):
        os.makedirs(os.path.join(job_dir, d))
    mpath = os.path.join(job_dir, "job.json")
    _write(mpath, json.dumps(job, indent=2))  # written first, so `clean` works after any failure
    _git(repo, "worktree", "add", "-q", "-b", job["branch"], work, base)
    job["admin"] = _git(work, "rev-parse", "--absolute-git-dir").stdout.strip()  # before anything runs in it
    st = os.lstat(work)
    job["work_id"] = [st.st_dev, st.st_ino]
    _write(mpath, json.dumps(job, indent=2))
    jg = {"work": work, "admin": job["admin"], "base": base, "private": os.path.join(job_dir, "private"),
          "work_id": job["work_id"]}
    subs = [ln.split("\t", 1)[1] for ln in _git(work, "ls-files", "-s", git_dir=job["admin"]).stdout.splitlines()
            if ln.startswith("160000 ")]
    if subs:
        warnings.append(f"the repo has submodules ({', '.join(subs[:5])}); the worktree does not check them out, "
                        "and changes inside them are not captured")
    say(f"[flash] job {job_id} started: cap {_usd(cap_usd)}, time limit {timeout_s // 60} min")
    dummy = "flash-job-" + secrets.token_hex(16)
    plog = os.path.join(job_dir, "proxy.jsonl")
    srv = flash_proxy.make_server(key, dummy, plog, cap_usd=cap_usd, allowed_models={MODEL}, required_pin=PIN)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    oc_server = None
    try:
        env = _tool_env(job_dir, dummy)
        # OpenCode's own server, on a port we choose, so the sandbox can allow exactly two ports
        oc_port = _free_port()
        oc_url = f"http://127.0.0.1:{oc_port}"
        env["OPENCODE_SERVER_PASSWORD"] = secrets.token_hex(16)
        use_sandbox = bool(sandbox and shutil.which("sandbox-exec"))
        if sandbox and not use_sandbox:
            warnings.append("sandbox-exec is not available here: OpenCode and the test command were not confined")
        if not sandbox:
            warnings.append("run with --no-sandbox: OpenCode and the test command were not confined")
        wrap = []
        if use_sandbox:
            home = os.path.expanduser("~")
            prof = os.path.join(job_dir, "sandbox.sb")
            _write(prof, sandbox_profile([work, os.path.join(job_dir, "tmp"), os.path.join(job_dir, "xdg"), *allow_write],
                                         [os.path.join(home, d) for d in DENY_READ] + deny_extra,
                                         [srv.server_address[1], oc_port], allow_localhost, job_dir))
            wrap = ["sandbox-exec", "-f", prof]
        cfg_dir = os.path.join(env["XDG_CONFIG_HOME"], "opencode")
        os.makedirs(cfg_dir, exist_ok=True)
        own_cfg = os.path.join(cfg_dir, "opencode.json")
        _write(own_cfg, json.dumps(build_config(allow, f"http://127.0.0.1:{srv.server_address[1]}/api/v1"), indent=2))

        # never start OpenCode's shared background service: it would outlive the job
        subprocess.run(wrap + [oc, "service", "set", "disabled", "true"], cwd=work, env=env,
                       capture_output=True, timeout=120)
        oc_log = open(os.path.join(job_dir, "opencode-server.log"), "wb")
        oc_server = subprocess.Popen(wrap + [oc, "serve", "--hostname", "127.0.0.1", "--port", str(oc_port)],
                                     cwd=work, env=env, stdin=subprocess.DEVNULL, stdout=oc_log, stderr=oc_log,
                                     start_new_session=True)
        oc_log.close()
        deadline = time.time() + 60
        while True:
            try:
                socket.create_connection(("127.0.0.1", oc_port), timeout=0.5).close()
                break
            except OSError:
                if oc_server.poll() is not None or time.time() > deadline:
                    raise SystemExit("OpenCode's server did not start; see opencode-server.log in the job folder")
                time.sleep(0.1)
        # fail closed unless OpenCode reports its config sources and every one is the job's own
        r = subprocess.run(wrap + [oc, "debug", "config", "--server", oc_url], cwd=work, env=env,
                           capture_output=True, text=True, timeout=120)
        try:
            sources = json.loads(r.stdout) if r.returncode == 0 else None
        except ValueError:
            sources = None
        if not (isinstance(sources, list) and sources and all(isinstance(x, dict) and x.get("path") for x in sources)):
            raise SystemExit("could not read OpenCode's config sources (opencode debug config); refusing to run")
        paths = [os.path.realpath(x["path"]) for x in sources]
        inside = os.path.realpath(os.path.join(job_dir, "xdg")) + os.sep
        outside = [p for p in paths if not (p + os.sep).startswith(inside)]
        if outside or os.path.realpath(own_cfg) not in paths:
            raise SystemExit(f"OpenCode's config is not only the job's own (other sources: {outside}); refusing to run")

        tests_line = (f"Run `{test_cmd}` after every change and before you finish." if test_cmd
                      else "No test command was given; check your change by reading it carefully.")
        prompt = PREAMBLE.format(tests=tests_line, allowed=", ".join(f"`{a}`" for a in allow) or "none") + brief.strip() + "\n"
        _write(os.path.join(job_dir, "brief.md"), prompt)

        state = {"cost": 0.0, "steps": 0, "final": ""}
        tokens = {"input": 0, "output": 0, "reasoning": 0, "cache_read": 0}
        log = open(os.path.join(job_dir, "events.jsonl"), "w")

        def on_event(line, stop):
            log.write(red(line))
            try:
                ev = json.loads(line)
            except ValueError:
                return
            part = ev.get("part") or {}
            if ev.get("type") == "step_finish":
                state["steps"] += 1
                state["cost"] += part.get("cost") or 0
                t = part.get("tokens") or {}
                for k in ("input", "output", "reasoning"):
                    tokens[k] += t.get(k) or 0
                tokens["cache_read"] += (t.get("cache") or {}).get("read") or 0
                if state["cost"] >= cap_usd:
                    stop("cap")
                el = time.time() - t0
                tin = tokens["input"] + tokens["cache_read"]
                say(f"[flash] {int(el // 60)}:{int(el % 60):02d}  step {state['steps']}  billed {_usd(srv.spent[0])}  "
                    f"tokens in {_k(tin)} ({round(100 * tokens['cache_read'] / tin) if tin else 0}% cached), "
                    f"out {_k(tokens['output'])}, reasoning {_k(tokens['reasoning'])}")
            elif ev.get("type") == "text" and part.get("text"):
                state["final"] = part["text"].strip()

        cmd = wrap + [oc, "run", "--server", oc_url, "--format", "json", "--archived", "--model", f"openrouter/{MODEL}", prompt]
        t0 = time.time()
        try:
            rc, why, err = _supervise(cmd, work, env, timeout_s, kill_grace_s, on_event)
        finally:
            log.close()
        wall = time.time() - t0
        _write(os.path.join(job_dir, "stderr.txt"), red(err))
    finally:
        if oc_server is not None:
            _reap(oc_server.pid, kill_grace_s)
            try:
                oc_server.wait(timeout=kill_grace_s + 5)
            except subprocess.TimeoutExpired:
                pass
        srv.shutdown()
        srv.stop_forwarding()  # a request still queued is refused, never sent
        srv.server_close()

    end = time.time() + max(2, kill_grace_s)  # a request still streaming has not logged its cost yet
    while srv.inflight[0] and time.time() < end:
        time.sleep(0.05)
    inflight_left = srv.inflight[0]
    patch, text, files, g = _snapshot(jg, "change")
    existed = set(_git(work, "ls-tree", "-r", "-z", "--name-only", base, git_dir=job["admin"]).stdout.split("\0"))
    tests_edited, tests_extended = [], []
    for f in files:
        if f["path"] not in existed or not TEST_PATH.search(f["path"]):
            continue
        if f["removed"] or f["binary"]:
            tests_edited.append(f["path"])
            continue
        diff = _git(work, "diff", "--cached", "-U0", *DIFF_FLAGS, base, "--", f["path"], **g).stdout
        added = [ln for ln in diff.splitlines() if ln.startswith("+") and not ln.startswith("+++")]
        (tests_edited if any(SKIP_MARK.search(ln) for ln in added) else tests_extended).append(f["path"])
    test_config_changed = [f["path"] for f in files if TEST_CONFIG.search(f["path"])]

    tests = None
    if test_cmd:
        out = []
        say(f"[flash] running the tests: {red(test_cmd)}")
        trc, twhy, terr = _supervise(wrap + ["/bin/sh", "-c", test_cmd], work, _min_env(job_dir), test_timeout_s,
                                     kill_grace_s, lambda line, stop: out.append(line))
        say(f"[flash] tests: {'stopped (' + twhy + ')' if twhy else 'exit ' + str(trc)}")
        tests = {"cmd": red(test_cmd), "returncode": None if twhy else trc,
                 "tail": red(("".join(out) + terr)[-3000:]) + (f"\n[stopped: {twhy}]" if twhy else "")}
        after, after_text, _, _ = _snapshot(jg, "after-tests")
        if after != patch:
            warnings.append("the test command changed files: changes.patch is Flash's change before the tests ran; "
                            "changes-after-tests.patch is the tree the tests saw")
            if kb in after or kb in after_text:
                warnings.append("the tree after the tests contains the OpenRouter key; changes-after-tests.patch "
                                "was not written")
            else:
                _write(os.path.join(job_dir, "changes-after-tests.patch"), after)

    patch_path = os.path.join(job_dir, "changes.patch")
    if kb in patch or kb in text:
        warnings.append("the change contains the OpenRouter key; changes.patch was not written")
        patch_path = None
    else:
        _write(patch_path, patch)

    reqs = []
    if os.path.exists(plog):
        for ln in open(plog):
            try:
                reqs.append(json.loads(ln))
            except ValueError:
                pass
    problems = upstream_problems(reqs)
    if rc not in (0, None) and not why and not state["steps"] and not problems:
        problems.append("OpenCode stopped before doing anything: see stderr.txt in the job folder")
    cost_complete = cost_is_complete(reqs) and not inflight_left
    if not cost_complete:
        warnings.append("at least one request's cost is unknown: the cost shown is a known subtotal; the bill is at "
                        "https://openrouter.ai/activity")
    try:  # optional: a hiccup here must not lose the job's summary or its record
        kp, kinfo = key_status(key)
        key_spend = None if kp else spend_line(kinfo)
    except Exception:
        key_spend = None
    summary = {
        "job_id": job_id, "job_dir": job_dir, "repo": repo, "base_commit": base, "branch": job["branch"],
        "worktree": work, "model": MODEL, "pin": PIN, "max_output": MAX_OUTPUT, "sandbox": use_sandbox,
        "stopped": why or ("finished" if rc == 0 else f"exit {rc}"),
        "wall_s": round(wall, 1), "steps": state["steps"], "tokens": tokens,
        "cost_usd": round(state["cost"], 6),
        "cost_note": "as reported by OpenCode; OpenRouter's activity page is the bill",
        "proxy_cost_usd": round(sum(_num(r.get("cost")) or 0 for r in reqs), 6), "cost_complete": cost_complete,
        "served_by": sorted({p for r in reqs for p in r.get("served_by") or []}),
        "refused_requests": [r.get("refused") for r in reqs if r.get("refused")],
        "files": files, "lines_added": sum(f["added"] for f in files), "lines_removed": sum(f["removed"] for f in files),
        "tests_edited": tests_edited, "tests_extended": tests_extended, "test_config_changed": test_config_changed,
        "tests": tests, "patch": patch_path,
        "final_message": red(state["final"])[:2000], "allowed_commands": allow, "warnings": warnings,
        "problems": problems, "key_source": key_source, "key_spend": key_spend,
        "stderr_tail": red(err)[-600:] if rc not in (0, None) else "",
        "apply": shlex.join(["git", "-C", repo, "apply", "--3way", patch_path]) if patch_path else None,
        "clean": shlex.join([sys.executable, os.path.abspath(__file__), "clean", job_dir]),
    }
    ledger_warning = record_job(summary)
    if ledger_warning:
        warnings.append(ledger_warning)
    _write(os.path.join(job_dir, "summary.json"), json.dumps(summary, indent=2))
    say(f"[flash] done: {summary['stopped']}, {_usd(summary['proxy_cost_usd'])} billed, {state['steps']} steps")
    return summary


def clean_job(job_dir):
    """Remove one job's worktree, branch and folder, after checking they are the job's own."""
    job_dir = os.path.abspath(job_dir)
    mp = os.path.join(job_dir, "job.json")
    if not os.path.isfile(mp) or os.path.islink(mp):
        raise SystemExit(f"{job_dir} is not a flash job folder (no job.json); nothing removed")
    m = json.load(open(mp))
    jid = os.path.basename(job_dir)
    work = os.path.join(job_dir, "work")
    branch = f"flash-job/{jid}"
    rp = os.path.realpath
    if not (JOB_ID.fullmatch(jid) and m.get("job_id") == jid and rp(m.get("job_dir", "")) == rp(job_dir)
            and rp(m.get("worktree", "")) == rp(work) and m.get("branch") == branch):
        raise SystemExit("job.json does not match this job folder; nothing removed")
    repo = m.get("repo", "")
    listing = _git(repo, "worktree", "list", "--porcelain", check=False).stdout
    registered = None
    for block in listing.strip().split("\n\n"):
        lines = dict(ln.split(" ", 1) for ln in block.splitlines() if " " in ln)
        # compare without resolving work itself: a symlink put in its place must not match
        if os.path.normpath(lines.get("worktree", "")) in (os.path.normpath(work), os.path.join(rp(job_dir), "work")):
            registered = lines
    present = os.path.lexists(work)
    if present and not (m.get("work_id") and _same_folder(work, m["work_id"])):
        raise SystemExit("the job's worktree folder is not the one the job created (moved, replaced or a link); "
                         "nothing removed")
    if present and registered is None:
        raise SystemExit("the job's worktree is not registered in the repo that job.json names; nothing removed")
    if registered is not None and registered.get("branch", f"refs/heads/{branch}") != f"refs/heads/{branch}":
        raise SystemExit(f"the job's worktree has another branch checked out ({registered['branch']}); nothing removed")
    admin = rp(m["admin"]) if m.get("admin") else ""  # resolved once: no link left to re-point
    if registered is not None and admin:
        # remove it the way `git worktree remove` does, without reading or writing anything inside work/:
        # Flash's code may have rewritten work/.git
        common = _git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir", check=False).stdout.strip()
        try:
            recorded = open(os.path.join(admin, "gitdir")).read().strip()
        except OSError:
            recorded = ""
        if not (common and os.path.dirname(admin) == rp(os.path.join(common, "worktrees"))
                and os.path.basename(recorded) == ".git" and rp(os.path.dirname(recorded)) == rp(work)):
            raise SystemExit("the job's git admin folder does not match its worktree; nothing removed")
        if present:
            shutil.rmtree(work)
        shutil.rmtree(admin)
    elif registered is not None:  # the job failed before anything ran in the worktree
        r = _git(repo, "worktree", "remove", "--force", work, check=False)
        if r.returncode:
            raise SystemExit(f"git worktree remove failed: {r.stderr.strip()}")
    if _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode == 0:
        r = _git(repo, "branch", "-D", branch, check=False)
        if r.returncode:
            raise SystemExit(f"could not delete branch {branch}: {r.stderr.strip()}")
    shutil.rmtree(job_dir)


def _positive(kind):
    def parse(s):
        v = kind(s)
        if not math.isfinite(v) or v <= 0:
            raise argparse.ArgumentTypeError(f"must be a finite number above 0, got {s}")
        return v
    return parse


def main(argv=None):
    try:
        return _main(argv)
    except subprocess.CalledProcessError as e:
        err = e.stderr.decode("utf-8", "replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
        raise SystemExit(f"a git command failed: {err.strip()[:500] or 'exit ' + str(e.returncode)}")


def _main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    st = sub.add_parser("setup", help="save the OpenRouter key (checked first, never printed), then run the checks")
    st.add_argument("--from-clipboard", action="store_true", help="read the key from the clipboard, then clear it")
    st.add_argument("--stdin", action="store_true", help="read the key from standard input")
    st.add_argument("--keep-clipboard", action="store_true", help="do not clear the clipboard afterwards")
    st.add_argument("--no-verify", action="store_true", help="save without asking OpenRouter whether the key works")
    st.add_argument("--repo", help="also check this repository")
    d = sub.add_parser("doctor", help="check everything a job needs, with a fix for each problem")
    d.add_argument("--repo", help="also check this repository")
    d.add_argument("--key-file")
    d.add_argument("--live", action="store_true", help="also send one tiny request (costs about $0.00002)")
    u = sub.add_parser("usage", help="what jobs cost (this computer) and the key's spend (OpenRouter)")
    u.add_argument("--key-file")
    sub.add_parser("remove-key", help="delete the key saved by setup (the key itself keeps working)")
    r = sub.add_parser("run", help="run one job")
    r.add_argument("--repo", default=".")
    r.add_argument("--brief", required=True, help="a file with the job, or - for stdin")
    r.add_argument("--test-cmd", help="given to Flash, and run in the worktree after the job")
    r.add_argument("--allow", action="append", default=[],
                   help="a shell command pattern Flash may run (repeatable); default: the test command")
    r.add_argument("--cap", type=_positive(float), default=0.50, help="stop at this cost in USD (default 0.50)")
    r.add_argument("--timeout", type=_positive(int), default=1800, help="seconds for Flash (default 1800)")
    r.add_argument("--test-timeout", type=_positive(int), default=1800, help="seconds for the test command")
    r.add_argument("--key-file", help="read the OpenRouter key from this file (its folder becomes unreadable "
                                      "in the sandbox); default: the key saved by setup, else OPENROUTER_API_KEY")
    r.add_argument("--deny-read", action="append", default=[], help="another folder the sandbox may not read")
    r.add_argument("--allow-write", action="append", default=[],
                   help="extra folder the sandbox lets OpenCode and the tests write to (e.g. a build cache)")
    r.add_argument("--allow-localhost", action="store_true",
                   help="let the tests connect to any localhost port (default: only the proxy)")
    r.add_argument("--no-sandbox", action="store_true", help="do not confine OpenCode and the tests (not advised)")
    r.add_argument("--jobs-dir")
    c = sub.add_parser("clean", help="remove a job's worktree, branch and folder")
    c.add_argument("job_dir")
    a = ap.parse_args(argv)
    if a.cmd == "setup":
        tool = None
        if a.from_clipboard:
            text, tool = read_clipboard()
        elif a.stdin or not sys.stdin.isatty():
            text = sys.stdin.read()
        else:
            text = getpass.getpass("OpenRouter key (input hidden): ")
        clip_note = ""
        if a.from_clipboard and not a.keep_clipboard and KEY_RE.fullmatch((text or "").strip()):
            # it held a key: clear it whatever happens next (text that is not a key is left alone)
            clip_note = (" The clipboard was cleared." if clear_clipboard(tool)
                         else " Clear your clipboard now: it still holds the key.")
        try:
            path, _ = save_key(text, verify=not a.no_verify)
        except SystemExit as e:
            raise SystemExit(str(e) + ("\n" + clip_note.strip() if clip_note else ""))
        print(f"Saved your OpenRouter key to {_tilde(path)} (only your user can read it).{clip_note}\n")
        return 1 if doctor(repo=a.repo) else 0
    if a.cmd == "doctor":
        return 1 if doctor(repo=a.repo, key_file=a.key_file, live=a.live) else 0
    if a.cmd == "usage":
        usage_report(a.key_file)
        return 0
    if a.cmd == "remove-key":
        p = default_key_file()
        if os.path.isdir(p) and not os.path.islink(p):
            raise SystemExit(f"{_tilde(p)} is a folder, not a saved key; nothing was removed")
        if os.path.lexists(p):
            os.remove(p)
            print(f"Removed the saved key ({_tilde(p)}). The key itself works until you delete it at "
                  "https://openrouter.ai/settings/keys.")
        else:
            print(f"There is no saved key ({_tilde(p)}).")
        return 0
    if a.cmd == "clean":
        clean_job(a.job_dir)
        print(f"removed {a.job_dir}")
        return 0
    brief = sys.stdin.read() if a.brief == "-" else open(a.brief).read()
    s = run_job(a.repo, brief, a.jobs_dir, a.test_cmd, a.allow, a.cap, a.timeout, a.test_timeout,
                not a.no_sandbox, a.allow_write, key_file=a.key_file, deny_read=a.deny_read,
                allow_localhost=a.allow_localhost, progress=lambda line: print(line, flush=True))
    t = s["tests"]
    print(json.dumps({k: s[k] for k in ("job_dir", "stopped", "cost_usd", "wall_s", "steps", "served_by", "lines_added",
                                         "lines_removed", "tests_edited", "test_config_changed", "warnings")}, indent=2))
    print("files:", ", ".join(f"{f['path']} (+{f['added']}/-{f['removed']})" for f in s["files"]) or "none")
    if t:
        print(f"tests: exit {t['returncode']}")
    print("Flash says:", s["final_message"][:600])
    for p in s["problems"]:
        print("problem:", p)
    print(f"spend: this job {_usd(s['proxy_cost_usd'])} billed" +
          ("" if s["cost_complete"] else " (a known subtotal: some costs are unknown)") +
          (f"; OpenRouter key: {s['key_spend']}" if s["key_spend"] else ""))
    print("review:", s["patch"])
    print("apply: ", s["apply"])
    print("clean: ", s["clean"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
