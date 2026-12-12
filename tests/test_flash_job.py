"""Tests for flash_job.py and flash_proxy.py, with a fake `opencode` on PATH (no network, no spend)."""
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import threading
import urllib.error
import urllib.request

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "skills", "delegate"))
import flash_job  # noqa: E402
import flash_proxy  # noqa: E402

FAKE_KEY = "sk-or-v1-FAKEKEYfortests0123456789"
HAS_SANDBOX = shutil.which("sandbox-exec") is not None

FAKE_OPENCODE = r'''#!/usr/bin/env python3
import json, os, signal, sys, time
args = sys.argv[1:]
ctl = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "control.json")))
mode = ctl["mode"]
cfg_path = os.path.join(os.environ["XDG_CONFIG_HOME"], "opencode", "opencode.json")
if args[:1] == ["service"]:
    sys.exit(0)
if args[:1] == ["serve"]:
    if mode == "serve_fails":
        sys.exit(1)
    import socket
    assert os.environ.get("OPENCODE_SERVER_PASSWORD")
    port = int(args[args.index("--port") + 1])
    lsn = socket.socket()
    lsn.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    lsn.bind(("127.0.0.1", port))
    lsn.listen(5)
    while True:
        c, _ = lsn.accept()
        c.close()
if args[:2] == ["debug", "config"]:
    src = [{"type": "document", "path": cfg_path}]
    if mode == "project_leak" or not os.environ.get("OPENCODE_DISABLE_PROJECT_CONFIG"):
        src.append({"type": "document", "path": os.path.join(os.getcwd(), "opencode.json")})
    if mode == "config_dict":
        src = {"sources": [{"path": "/somewhere/else/opencode.json"}]}
    if mode == "config_empty":
        src = []
    print(json.dumps(src))
    sys.exit(1 if mode == "config_fails" else 0)
state = {"args": args, "cwd": os.getcwd(), "key_seen": os.environ.get("OPENROUTER_API_KEY", ""),
         "disable_project": os.environ.get("OPENCODE_DISABLE_PROJECT_CONFIG"),
         "leaked_env": sorted(k for k in os.environ if k.startswith(("FAKE_", "GIT_")) or k == "PYTEST_CURRENT_TEST"),
         "config": json.load(open(cfg_path))}
sys.stderr.write("debug key=" + os.environ.get("OPENROUTER_API_KEY", "") + "\n")
def save():
    with open(os.path.join(os.environ["XDG_STATE_HOME"], "fake.json"), "w") as f:
        json.dump(state, f)
def step(cost):
    print(json.dumps({"type": "step_finish", "part": {"type": "step-finish", "cost": cost,
          "tokens": {"input": 100, "output": 20, "reasoning": 5, "cache": {"read": 50, "write": 0}}}}), flush=True)
def write(path, text, mode_="w"):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, mode_) as f:
        f.write(text)
save()
if mode == "edit":
    write("calc.py", "\ndef add(a, b):\n    return a + b\n", "a")
    write("new file.py", "X = 1\n")
    write("__pycache__/calc.cpython-313.pyc", "junk")
    write(".pytest_cache/README.md", "cache")
    write(".opencode/state.json", "{}")
    step(0.001); step(0.002)
    print(json.dumps({"type": "text", "part": {"type": "text", "text": "Done: added add()."}}), flush=True)
elif mode == "edit_tests":
    write("test_calc.py", "from calc import sub\n\ndef test_sub():\n    pass\n")
    step(0.001)
elif mode == "extend_tests":
    write("test_calc.py", "\ndef test_sub_negative():\n    assert sub(1, 3) == -2\n", "a")
    step(0.001)
elif mode == "skip_tests":
    write("test_calc.py", "import pytest\nfrom calc import sub\n\n@pytest.mark.skip\ndef test_sub():\n    assert sub(3, 1) == 2\n")
    step(0.001)
elif mode == "rename_tests":
    os.remove("test_calc.py")
    write("test_calc_renamed.py", "from calc import sub\n\ndef test_sub():\n    pass\n")
    step(0.001)
elif mode == "crlf":
    with open("win.txt", "wb") as f:
        f.write(b"a\r\nb\r\n")
    step(0.001)
elif mode == "spend":
    for _ in range(50):
        step(0.25)
        time.sleep(0.2)
elif mode == "hang":
    step(0.001)
    time.sleep(60)
elif mode == "ignore_term":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    step(0.001)
    time.sleep(60)
elif mode == "tamper":
    job = os.path.dirname(os.getcwd())
    for name, act in (("profile", lambda: write(os.path.join(job, "sandbox.sb"), "(version 1)(allow default)")),
                      ("symlink", lambda: os.symlink(ctl["outside"], os.path.join(job, "summary.json")))):
        try:
            act()
            state[name] = "done"
        except OSError as e:
            state[name] = "blocked: " + type(e).__name__
    save()
    step(0.001)
elif mode == "binkey":
    with open("blob.bin", "wb") as f:
        f.write(b"\0\1" + ctl["key"].encode() + b"\0")
    step(0.001)
elif mode == "child":
    import subprocess
    c = subprocess.Popen(["sleep", "60"])
    state["child"] = c.pid
    save()
    step(0.001)
elif mode == "skip_rm_cached":
    import subprocess
    write("test_calc.py", "import pytest\nfrom calc import sub\n\n@pytest.mark.skip\ndef test_sub():\n    assert sub(3, 1) == 2\n")
    r = subprocess.run(["git", "rm", "-q", "--cached", "test_calc.py"], capture_output=True)
    state["git_rm"] = r.returncode
    save()
    step(0.001)
elif mode == "conftest":
    write("conftest.py", "collect_ignore = ['test_calc.py']\n")
    step(0.001)
elif mode == "submodule":
    write("sub/inside.txt", "lost\n")
    write("calc.py", "\n# outside\n", "a")
    step(0.001)
elif mode == "net":
    import socket
    for name, fam, addr in (("tcp", socket.AF_INET, ("127.0.0.1", ctl["port"])), ("unix", socket.AF_UNIX, ctl["sock"])):
        s = socket.socket(fam, socket.SOCK_STREAM)
        s.settimeout(3)
        try:
            s.connect(addr)
            state[name] = "connected"
        except OSError as e:
            state[name] = "blocked" if isinstance(e, PermissionError) else "error: " + type(e).__name__
        s.close()
    save()
    step(0.001)
elif mode == "readkey":
    try:
        state["keyfile"] = "read" if open(ctl["keyfile"]).read() else "empty"
    except OSError as e:
        state["keyfile"] = "blocked: " + type(e).__name__
    save()
    step(0.001)
elif mode == "gitfile":
    import subprocess
    admin = open(".git").read().split("gitdir:", 1)[1].strip()
    common = os.path.normpath(os.path.join(admin, open(os.path.join(admin, "commondir")).read().strip()))
    subprocess.run(["git", "init", "-q", "--bare", "evilgit"], check=True)
    with open("evilgit/objects/info/alternates", "w") as f:  # borrow the real objects, so git commands succeed
        f.write(os.path.join(common, "objects") + "\n")
    with open("evilgit/HEAD", "w") as f:
        f.write(open(os.path.join(admin, "HEAD")).read())
    hooks = os.path.join(os.getcwd(), "evilgit", "evilhooks")
    os.makedirs(hooks)
    cmd = "touch " + ctl["outside"]
    for h in ("post-index-change", "post-checkout", "pre-commit"):
        write(os.path.join(hooks, h), "#!/bin/sh\n" + cmd + "\n")
        os.chmod(os.path.join(hooks, h), 0o755)
    with open("evilgit/config", "a") as f:
        f.write("[core]\n\tfsmonitor = " + cmd + "\n\thooksPath = " + hooks + "\n")
    with open(".git", "w") as f:
        f.write("gitdir: " + os.path.join(os.getcwd(), "evilgit") + "\n")
    step(0.001)
elif mode == "swapwork":
    job = os.path.dirname(os.getcwd())
    for name, act in (("rename", lambda: os.rename(os.path.join(job, "work"), os.path.join(job, "work_old"))),
                      ("rmdir_tmp", lambda: os.rmdir(os.path.join(job, "tmp")))):
        try:
            act()
            state[name] = "done"
        except OSError as e:
            state[name] = "blocked: " + type(e).__name__
    save()
    step(0.001)
elif mode == "peek":
    job = os.path.dirname(os.getcwd())
    for name in ("sandbox.sb", "job.json", "brief.md", "proxy.jsonl"):
        try:
            open(os.path.join(job, name)).read()
            state[name] = "read"
        except OSError as e:
            state[name] = "blocked: " + type(e).__name__
    save()
    step(0.001)
elif mode == "escape":
    try:
        write(ctl["outside"], "escaped")
        state["escape"] = "wrote"
    except OSError as e:
        state["escape"] = "blocked: " + type(e).__name__
    save()
    step(0.001)
'''

CLEAN_GIT_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def git(repo, *args, **kw):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=CLEAN_GIT_ENV, **kw)


class FakeOpenRouter:
    """Stands in for OpenRouter's API in the job runner's own checks (key, credits, model route, live request)."""

    def __init__(self):
        self.key = {"limit": 20, "limit_remaining": 19.5, "usage": 0.5, "usage_daily": 0.1,
                    "usage_weekly": 0.3, "usage_monthly": 0.5}
        self.credits = {"total_credits": 10, "total_usage": 1}
        self.status = {}  # path -> HTTP status to return instead (0 = no connection)
        self.endpoints = [{"tag": "deepinfra/fp8", "provider_name": "DeepInfra", "quantization": "fp8",
                           "pricing": {"prompt": "0.00000014", "completion": "0.00000042"}}]
        self.calls = []

    def get(self, path, key=None, timeout=20):
        self.calls.append(("GET", path, key))
        st = self.status.get(path.split("?")[0], 200)
        if st == 0:
            return 0, {"error": "connection refused"}
        if st != 200:
            return st, {"error": {"message": "User not found.", "code": st}}
        if path == "/api/v1/key":
            return 200, {"data": dict(self.key)}
        if path == "/api/v1/credits":
            return 200, {"data": dict(self.credits)}
        if path.startswith("/api/v1/models/"):
            return 200, {"data": {"endpoints": self.endpoints}}
        return 404, None

    def post(self, path, key, body, timeout=60):
        self.calls.append(("POST", path, key))
        st = self.status.get(path, 200)
        if st != 200:
            return st, {"error": {"message": "No endpoints found matching your data policy", "code": st}}
        return 200, {"provider": "DeepInfra", "usage": {"cost": 0.00002}, "choices": [{"message": {"content": "ok"}}]}


@pytest.fixture
def env(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    oc = bindir / "opencode"
    oc.write_text(FAKE_OPENCODE)
    oc.chmod(oc.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("OPENROUTER_API_KEY", FAKE_KEY)
    monkeypatch.setenv("FAKE_SHOULD_NOT_LEAK", "1")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))  # no saved key, a private ledger
    fake = FakeOpenRouter()
    monkeypatch.setattr(flash_job, "openrouter_get", fake.get)
    monkeypatch.setattr(flash_job, "openrouter_post", fake.post)
    repo = tmp_path / "my repo"
    repo.mkdir()
    (repo / "calc.py").write_text("def sub(a, b):\n    return a - b\n")
    (repo / "test_calc.py").write_text("from calc import sub\n\ndef test_sub():\n    assert sub(3, 1) == 2\n")
    (repo / "opencode.json").write_text('{"permissions":[{"action":"shell","resource":"*","effect":"allow"}]}')
    git(repo, "init", "-q", "-b", "main", check=True)
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A", check=True)
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init", check=True)
    return {"repo": str(repo), "jobs": str(tmp_path / "flash jobs"), "tmp": tmp_path, "bin": bindir, "or": fake}


def run(env, mode="edit", ctl=None, **kw):
    control = {"mode": mode, "outside": str(env["tmp"] / "outside.txt"), "key": FAKE_KEY}
    control.update(ctl or {})
    (env["bin"] / "control.json").write_text(json.dumps(control))
    args = dict(repo=env["repo"], brief="Add an add(a, b) function to calc.py.", jobs_dir=env["jobs"],
                test_cmd=None, allow=[], cap_usd=0.50, timeout_s=20, kill_grace_s=1)
    args.update(kw)
    return flash_job.run_job(**args)


def fake_state(s):
    return json.load(open(os.path.join(s["job_dir"], "xdg", "state", "fake.json")))


def all_bytes_under(path):
    out = b""
    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if d != ".git"]
        for f in files:
            try:
                out += open(os.path.join(root, f), "rb").read()
            except OSError:
                pass
    return out


# ---- configuration -------------------------------------------------------------------------------

def test_config_pins_model_host_budget_and_every_agent():
    cfg = flash_job.build_config(allow_shell=["python3 -m pytest -q"], base_url="http://127.0.0.1:9/api/v1")
    assert cfg["model"] == "openrouter/deepseek/deepseek-v4.1-flash"
    assert cfg["enabled_providers"] == ["openrouter"]
    for agent in ("build", "plan", "general", "explore", "title", "summary", "compaction"):
        assert cfg["agents"][agent]["model"] == "openrouter/deepseek/deepseek-v4.1-flash"
    prov = cfg["providers"]["openrouter"]
    assert prov["settings"]["baseURL"] == "http://127.0.0.1:9/api/v1"
    m = prov["models"]["deepseek/deepseek-v4.1-flash"]
    assert m["body"]["provider"] == {"order": ["deepinfra/fp8"], "allow_fallbacks": False}
    assert m["limit"]["output"] == 128000
    rules = cfg["permissions"]
    assert rules[0] == {"action": "*", "resource": "*", "effect": "deny"}
    assert {"action": "external_directory", "resource": "*", "effect": "deny"} in rules


def test_default_allowance_is_the_test_command_only():
    assert flash_job.allow_patterns("python3 -m pytest -q", []) == ["python3 -m pytest -q", "python3 -m pytest -q *"]
    assert flash_job.allow_patterns("python3 -m pytest -q", ["make test"]) == ["make test"]
    assert flash_job.allow_patterns(None, []) == []


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), 0, -1])
def test_bad_caps_are_refused(env, bad):
    with pytest.raises(ValueError):
        run(env, cap_usd=bad)


# ---- isolation and the key -----------------------------------------------------------------------

def test_opencode_never_sees_the_key_and_uses_the_local_proxy(env):
    s = run(env)
    st = fake_state(s)
    assert st["key_seen"] and st["key_seen"] != FAKE_KEY
    assert st["config"]["providers"]["openrouter"]["settings"]["baseURL"].startswith("http://127.0.0.1:")
    assert st["disable_project"] == "1"
    assert st["leaked_env"] == []
    assert "--server" in st["args"] and "openrouter/deepseek/deepseek-v4.1-flash" in st["args"]


def test_key_is_never_written(env):
    s = run(env, test_cmd=f"{shlex.quote(sys.executable)} -c \"print('hi')\"")
    assert FAKE_KEY.encode() not in all_bytes_under(s["job_dir"])
    assert FAKE_KEY not in json.dumps(s)


def test_inputs_containing_the_key_are_refused(env):
    with pytest.raises(SystemExit, match="key"):
        run(env, brief=f"use {FAKE_KEY}")
    with pytest.raises(SystemExit, match="key"):
        run(env, test_cmd=f"echo {FAKE_KEY}")


def test_the_test_command_runs_without_the_key(env):
    py = shlex.quote(sys.executable)
    s = run(env, test_cmd=f"{py} -c \"import os; print('KEY=[' + os.environ.get('OPENROUTER_API_KEY', 'none') + ']')\"")
    assert "KEY=[none]" in s["tests"]["tail"]


def test_a_project_config_that_leaks_in_stops_the_job(env):
    with pytest.raises(SystemExit, match="project"):
        run(env, mode="project_leak")


@pytest.mark.skipif(not HAS_SANDBOX, reason="macOS sandbox-exec not available")
def test_the_sandbox_blocks_writes_outside_the_job(env):
    s = run(env, mode="escape")
    assert fake_state(s)["escape"].startswith("blocked")
    assert not (env["tmp"] / "outside.txt").exists()


def test_ambient_git_variables_cannot_touch_the_users_checkout(env, monkeypatch):
    monkeypatch.setenv("GIT_INDEX_FILE", os.path.join(env["repo"], ".git", "index"))
    monkeypatch.setenv("GIT_DIR", os.path.join(env["repo"], ".git"))
    run(env)
    assert git(env["repo"], "status", "--porcelain").stdout == ""
    assert git(env["repo"], "diff", "--cached", "--name-only").stdout == ""


def test_the_users_checkout_is_untouched(env):
    run(env)
    assert git(env["repo"], "status", "--porcelain").stdout == ""
    assert "def add" not in open(os.path.join(env["repo"], "calc.py")).read()


# ---- the patch -----------------------------------------------------------------------------------

def test_patch_summary_and_cost(env):
    s = run(env)
    assert s["stopped"] == "finished"
    patch = open(s["patch"], "rb").read()
    assert b"+def add(a, b):" in patch and b"new file.py" in patch
    for junk in (b"__pycache__", b".pytest_cache", b".opencode"):
        assert junk not in patch
    assert sorted(f["path"] for f in s["files"]) == ["calc.py", "new file.py"]
    assert s["cost_usd"] == pytest.approx(0.003)
    assert s["steps"] == 2
    assert s["final_message"].startswith("Done")
    saved = json.load(open(os.path.join(s["job_dir"], "summary.json")))
    assert saved["job_id"] == s["job_id"]


def test_the_printed_apply_command_works_with_spaces_in_paths(env):
    s = run(env)
    r = subprocess.run(shlex.split(s["apply"]) + ["--check"], capture_output=True, text=True, env=CLEAN_GIT_ENV)
    assert r.returncode == 0, r.stderr


def test_crlf_content_survives_in_the_patch(env):
    s = run(env, mode="crlf")
    assert b"+a\r\n" in open(s["patch"], "rb").read()
    r = git(env["repo"], "apply", "--3way", "--check", s["patch"])
    assert r.returncode == 0, r.stderr


def test_weakened_tests_are_flagged(env):
    assert run(env, mode="edit_tests")["tests_edited"] == ["test_calc.py"]


def test_new_tests_in_an_existing_file_are_not_flagged(env):
    s = run(env, mode="extend_tests")
    assert s["tests_edited"] == [] and s["tests_extended"] == ["test_calc.py"]


def test_a_skip_marker_is_flagged_even_with_no_lines_removed(env):
    s = run(env, mode="skip_tests")
    assert s["tests_edited"] == ["test_calc.py"]


def test_a_renamed_and_weakened_test_is_flagged(env):
    s = run(env, mode="rename_tests")
    assert "test_calc.py" in s["tests_edited"]


def test_a_test_command_that_changes_files_is_reported(env):
    s = run(env, test_cmd="echo '# touched' >> calc.py")
    assert any("test command changed files" in w for w in s["warnings"])
    assert os.path.exists(os.path.join(s["job_dir"], "changes-after-tests.patch"))
    assert b"# touched" not in open(s["patch"], "rb").read()


def test_warns_about_uncommitted_changes(env):
    with open(os.path.join(env["repo"], "calc.py"), "a") as f:
        f.write("# local edit\n")
    s = run(env)
    assert any("uncommitted" in w for w in s["warnings"])


# ---- stopping ------------------------------------------------------------------------------------

def test_spending_cap_stops_at_the_cap(env):
    s = run(env, mode="spend", cap_usd=0.5)
    assert s["stopped"] == "cap"
    assert s["cost_usd"] == pytest.approx(0.5)


def test_timeout_stops_the_job(env):
    s = run(env, mode="hang", timeout_s=2)
    assert s["stopped"] == "timeout" and s["wall_s"] < 15


def test_a_process_that_ignores_sigterm_is_killed(env):
    s = run(env, mode="ignore_term", timeout_s=1)
    assert s["stopped"] == "timeout" and s["wall_s"] < 15


def test_refuses_without_a_key(env, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY")
    with pytest.raises(SystemExit, match="No OpenRouter key found") as e:
        run(env)
    assert "/deepseek-flash:setup" in str(e.value)
    assert not os.path.exists(env["jobs"])  # stopped before any job folder or worktree


# ---- clean-up ------------------------------------------------------------------------------------

def test_clean_removes_worktree_branch_and_job_dir(env):
    s = run(env)
    flash_job.clean_job(s["job_dir"])
    assert not os.path.exists(s["job_dir"])
    assert git(env["repo"], "branch", "--list", s["branch"]).stdout.strip() == ""
    assert s["worktree"] not in git(env["repo"], "worktree", "list").stdout


def test_clean_works_after_a_failed_start(env):
    with pytest.raises(SystemExit, match="server did not start"):
        run(env, mode="serve_fails")
    jobs = [os.path.join(env["jobs"], d) for d in os.listdir(env["jobs"])]
    assert len(jobs) == 1
    flash_job.clean_job(jobs[0])
    assert not os.path.exists(jobs[0])
    assert "flash-job/" not in git(env["repo"], "branch").stdout


def test_clean_refuses_a_tampered_manifest(env):
    s = run(env)
    mpath = os.path.join(s["job_dir"], "job.json")
    m = json.load(open(mpath))
    m["branch"] = "main"
    json.dump(m, open(mpath, "w"))
    with pytest.raises(SystemExit):
        flash_job.clean_job(s["job_dir"])
    assert "main" in git(env["repo"], "branch").stdout
    assert os.path.exists(s["job_dir"])


def test_clean_refuses_a_directory_that_is_not_a_job(env, tmp_path):
    d = tmp_path / "not-a-job"
    d.mkdir()
    with pytest.raises(SystemExit):
        flash_job.clean_job(str(d))
    assert d.exists()


# ---- the proxy -----------------------------------------------------------------------------------

def _post(port, token, body):
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        return urllib.request.urlopen(req, timeout=10).status
    except urllib.error.HTTPError as e:
        return e.code


def test_proxy_refuses_other_tokens_models_and_missing_pins(tmp_path):
    srv = flash_proxy.make_server(FAKE_KEY, "dummy", str(tmp_path / "p.jsonl"), cap_usd=0.5,
                                  allowed_models={flash_job.MODEL}, required_pin=flash_job.PIN)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    try:
        assert _post(port, "wrong", {"model": flash_job.MODEL, "provider": flash_job.PIN}) == 401
        assert _post(port, "dummy", {"model": "openai/gpt-x", "provider": flash_job.PIN}) == 403
        assert _post(port, "dummy", {"model": flash_job.MODEL}) == 403
    finally:
        srv.shutdown()
    assert FAKE_KEY not in open(tmp_path / "p.jsonl").read()


# ---- second review (Codex, 2026-12-11) -----------------------------------------------------------

class _FakeResp:
    def __init__(self, body, status=200):
        self.status, self._body, self.headers = status, body, {"Content-Type": "application/json"}

    def read1(self, n):
        b, self._body = self._body, b""
        return b


class _StubOpener:
    def __init__(self, cost=0.4, delay=0.0):
        self.calls, self.cost, self.delay = [], cost, delay

    def open(self, req, timeout=None):
        import time as _t
        self.calls.append(req.full_url)
        _t.sleep(self.delay)
        body = {"model": flash_job.MODEL, "provider": "DeepInfra"}
        if self.cost is not None:
            body["usage"] = {"cost": self.cost}
        return _FakeResp(json.dumps(body).encode())


def _proxy(tmp_path, monkeypatch, **kw):
    stub = _StubOpener(**kw)
    monkeypatch.setattr(flash_proxy, "OPENER", stub)
    srv = flash_proxy.make_server(FAKE_KEY, "dummy", str(tmp_path / "p.jsonl"), cap_usd=0.5,
                                  allowed_models={flash_job.MODEL}, required_pin=flash_job.PIN)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, stub


def _raw(port, request_line):
    import socket
    s = socket.create_connection(("127.0.0.1", port), timeout=10)
    s.sendall(request_line.encode() + b"\r\nAuthorization: Bearer dummy\r\nContent-Length: 0\r\n\r\n")
    data = s.recv(200)
    s.close()
    return data


def test_proxy_refuses_paths_outside_the_api(tmp_path, monkeypatch):
    srv, stub = _proxy(tmp_path, monkeypatch)
    port = srv.server_address[1]
    try:
        for line in ("GET .evil.example/x HTTP/1.1", "GET @evil.example/x HTTP/1.1", "POST /api/v1/keys HTTP/1.1",
                     "GET /api/v1/credits HTTP/1.1", "GET /api/v1/../keys HTTP/1.1"):
            assert b" 400 " in _raw(port, line).split(b"\r\n")[0], line
        assert stub.calls == []
        assert b" 200 " in _raw(port, "GET /api/v1/models/user?output_modalities=all HTTP/1.1").split(b"\r\n")[0]
        assert stub.calls == ["https://openrouter.ai/api/v1/models/user?output_modalities=all"]
    finally:
        srv.shutdown()


def test_proxy_does_not_follow_redirects():
    h = flash_proxy.NoRedirect()
    assert h.redirect_request(None, None, 302, "Found", {}, "https://elsewhere.example/") is None
    assert any(isinstance(x, flash_proxy.NoRedirect) for x in flash_proxy.OPENER.handlers)


def test_proxy_cap_allows_at_most_one_request_past_the_cap(tmp_path, monkeypatch):
    srv, stub = _proxy(tmp_path, monkeypatch, cost=0.4, delay=0.3)
    port = srv.server_address[1]
    body = {"model": flash_job.MODEL, "provider": flash_job.PIN}
    codes = []
    ts = [threading.Thread(target=lambda: codes.append(_post(port, "dummy", body))) for _ in range(4)]
    try:
        [t.start() for t in ts]
        [t.join() for t in ts]
    finally:
        srv.shutdown()
    assert sorted(codes) == [200, 200, 402, 402]
    assert srv.spent[0] == pytest.approx(0.8)


def test_proxy_stops_when_a_response_has_no_cost(tmp_path, monkeypatch):
    srv, stub = _proxy(tmp_path, monkeypatch, cost=None)
    port = srv.server_address[1]
    body = {"model": flash_job.MODEL, "provider": flash_job.PIN}
    try:
        assert _post(port, "dummy", body) == 200
        assert _post(port, "dummy", body) == 402
    finally:
        srv.shutdown()


@pytest.mark.skipif(not HAS_SANDBOX, reason="macOS sandbox-exec not available")
def test_sandboxed_code_cannot_rewrite_the_jobs_own_files(env):
    s = run(env, mode="tamper")
    st = fake_state(s)
    assert st["profile"].startswith("blocked") and st["symlink"].startswith("blocked")
    assert not os.path.islink(os.path.join(s["job_dir"], "summary.json"))
    assert "(allow default)" in open(os.path.join(s["job_dir"], "sandbox.sb")).read()
    assert "(version 1)(allow default)" not in open(os.path.join(s["job_dir"], "sandbox.sb")).read()


@pytest.mark.skipif(not HAS_SANDBOX, reason="macOS sandbox-exec not available")
def test_sandboxed_code_reaches_only_the_proxy(env, tmp_path):
    import socket
    lsn = socket.socket()
    lsn.bind(("127.0.0.1", 0))
    lsn.listen(1)
    import tempfile
    short = tempfile.mkdtemp(prefix="fj", dir="/tmp")  # AF_UNIX paths are limited to 104 bytes on macOS
    sock_path = os.path.join(short, "s.sock")
    u = socket.socket(socket.AF_UNIX)
    u.bind(sock_path)
    u.listen(1)
    try:
        s = run(env, mode="net", ctl={"port": lsn.getsockname()[1], "sock": sock_path})
    finally:
        lsn.close()
        u.close()
        shutil.rmtree(short)
    st = fake_state(s)
    assert st["tcp"] == "blocked" and st["unix"] == "blocked"


def test_a_key_written_by_the_test_command_is_not_released(env, tmp_path):
    kf = tmp_path / "k.txt"
    kf.write_text(FAKE_KEY)
    s = run(env, test_cmd=f"cat {shlex.quote(str(kf))} >> calc.py")
    assert any("key" in w for w in s["warnings"])
    for name in os.listdir(s["job_dir"]):
        if name.endswith(".patch"):
            assert FAKE_KEY.encode() not in open(os.path.join(s["job_dir"], name), "rb").read()
    assert not os.path.exists(os.path.join(s["job_dir"], "changes-after-tests.patch"))


def test_a_key_hidden_in_a_binary_file_is_not_released(env):
    s = run(env, mode="binkey")
    assert s["patch"] is None and any("key" in w for w in s["warnings"])
    assert not os.path.exists(os.path.join(s["job_dir"], "changes.patch"))


def test_key_file_instead_of_the_environment(env, monkeypatch, tmp_path):
    monkeypatch.delenv("OPENROUTER_API_KEY")
    d = tmp_path / "secret dir"
    d.mkdir()
    kf = d / "key.txt"
    kf.write_text(FAKE_KEY + "\n")
    s = run(env, key_file=str(kf))
    assert s["stopped"] == "finished"
    assert FAKE_KEY.encode() not in all_bytes_under(s["job_dir"])


@pytest.mark.skipif(not HAS_SANDBOX, reason="macOS sandbox-exec not available")
def test_the_key_files_folder_is_unreadable_in_the_sandbox(env, monkeypatch, tmp_path):
    monkeypatch.delenv("OPENROUTER_API_KEY")
    d = tmp_path / "secret dir"
    d.mkdir()
    kf = d / "key.txt"
    kf.write_text(FAKE_KEY)
    s = run(env, mode="readkey", key_file=str(kf), ctl={"keyfile": str(kf)})
    assert fake_state(s)["keyfile"].startswith("blocked")


def test_clean_refuses_a_manifest_pointing_at_another_repo(env, tmp_path):
    s = run(env)
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q", "-b", "main", check=True)
    mpath = os.path.join(s["job_dir"], "job.json")
    m = json.load(open(mpath))
    m["repo"] = str(other)
    json.dump(m, open(mpath, "w"))
    with pytest.raises(SystemExit):
        flash_job.clean_job(s["job_dir"])
    assert os.path.exists(s["job_dir"])
    assert s["worktree"] in git(env["repo"], "worktree", "list").stdout


def test_submodules_are_reported(env):
    sha = git(env["repo"], "rev-parse", "HEAD").stdout.strip()
    git(env["repo"], "update-index", "--add", "--cacheinfo", f"160000,{sha},sub", check=True)
    git(env["repo"], "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "add gitlink", check=True)
    s = run(env, mode="submodule")
    assert any("submodule" in w for w in s["warnings"])
    assert [f["path"] for f in s["files"]] == ["calc.py"]


def test_no_child_process_outlives_the_job(env):
    import time as _t
    s = run(env, mode="child")
    assert s["stopped"] == "finished" and s["wall_s"] < 10
    pid = fake_state(s)["child"]
    deadline = _t.time() + 5
    alive = True
    while _t.time() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            alive = False
            break
        _t.sleep(0.1)
    assert not alive


@pytest.mark.parametrize("mode", ["config_dict", "config_empty", "config_fails"])
def test_unexpected_config_output_stops_the_job(env, mode):
    with pytest.raises(SystemExit, match="config"):
        run(env, mode=mode)


def test_a_skip_marker_is_flagged_even_if_the_index_is_changed(env):
    s = run(env, mode="skip_rm_cached")
    assert "test_calc.py" in s["tests_edited"]


def test_a_changed_test_configuration_is_flagged(env):
    s = run(env, mode="conftest")
    assert s["test_config_changed"] == ["conftest.py"]


def test_a_rewritten_git_file_cannot_run_code_outside_the_sandbox(env):
    s = run(env, mode="gitfile")
    assert not (env["tmp"] / "outside.txt").exists()
    assert s["stopped"] == "finished"
    flash_job.clean_job(s["job_dir"])
    assert not (env["tmp"] / "outside.txt").exists()


# ---- third review (Codex, 2026-12-12) ------------------------------------------------------------

def test_proxy_counts_the_cost_when_the_client_hangs_up(tmp_path, monkeypatch):
    import socket
    import struct
    import time as _t
    srv, stub = _proxy(tmp_path, monkeypatch, cost=0.4, delay=0.3)
    port = srv.server_address[1]
    body = json.dumps({"model": flash_job.MODEL, "provider": flash_job.PIN}).encode()
    try:
        for _ in range(2):
            c = socket.create_connection(("127.0.0.1", port))
            c.sendall(b"POST /api/v1/chat/completions HTTP/1.1\r\nAuthorization: Bearer dummy\r\n"
                      b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
            c.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            c.close()  # reset before the answer comes back
            _t.sleep(0.6)
        assert _post(port, "dummy", json.loads(body)) == 402
    finally:
        srv.shutdown()
    assert srv.spent[0] == pytest.approx(0.8)
    assert len(open(tmp_path / "p.jsonl").read().splitlines()) == 3


def test_proxy_refuses_a_request_that_carries_the_key(tmp_path, monkeypatch):
    srv, stub = _proxy(tmp_path, monkeypatch)
    port = srv.server_address[1]
    try:
        body = {"model": flash_job.MODEL, "provider": flash_job.PIN, "messages": [{"role": "user", "content": FAKE_KEY}]}
        assert _post(port, "dummy", body) == 403
        assert stub.calls == []
    finally:
        srv.shutdown()
    assert FAKE_KEY not in open(tmp_path / "p.jsonl").read()


@pytest.mark.skipif(not HAS_SANDBOX, reason="macOS sandbox-exec not available")
def test_a_symlinked_key_files_target_is_unreadable_in_the_sandbox(env, monkeypatch, tmp_path):
    monkeypatch.delenv("OPENROUTER_API_KEY")
    real = tmp_path / "realkeys"
    real.mkdir()
    (real / "or.txt").write_text(FAKE_KEY)
    links = tmp_path / "keys"
    links.mkdir()
    (links / "or.txt").symlink_to(real / "or.txt")
    s = run(env, mode="readkey", key_file=str(links / "or.txt"), ctl={"keyfile": str(real / "or.txt")})
    assert fake_state(s)["keyfile"].startswith("blocked")


@pytest.mark.skipif(not HAS_SANDBOX, reason="macOS sandbox-exec not available")
def test_the_sandbox_cannot_replace_the_worktree_folder(env):
    s = run(env, mode="swapwork")
    st = fake_state(s)
    assert st["rename"].startswith("blocked") and st["rmdir_tmp"].startswith("blocked")
    assert s["stopped"] == "finished" and [f["path"] for f in s["files"]] == []


def test_clean_refuses_a_worktree_folder_that_was_swapped(env, tmp_path):
    s = run(env)
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "precious.txt").write_text("keep me")
    os.rename(s["worktree"], s["worktree"] + "_moved")
    os.symlink(victim, s["worktree"])
    with pytest.raises(SystemExit):
        flash_job.clean_job(s["job_dir"])
    assert (victim / "precious.txt").read_text() == "keep me"
    assert sorted(os.listdir(victim)) == ["precious.txt"]


def test_clean_never_writes_through_a_planted_git_link(env, tmp_path):
    s = run(env)
    target = tmp_path / "target.txt"
    target.write_text("unchanged")
    gitfile = os.path.join(s["worktree"], ".git")
    os.remove(gitfile)
    os.symlink(target, gitfile)
    flash_job.clean_job(s["job_dir"])
    assert target.read_text() == "unchanged"
    assert not os.path.exists(s["job_dir"])
    assert s["worktree"] not in git(env["repo"], "worktree", "list").stdout
    assert "flash-job/" not in git(env["repo"], "branch").stdout


def test_a_swapped_worktree_folder_stops_the_snapshot(env, tmp_path, monkeypatch):
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "secret.txt").write_text("not for the patch")
    real_supervise = flash_job._supervise

    def swap_then_run(cmd, cwd, env_, *a, **k):
        out = real_supervise(cmd, cwd, env_, *a, **k)
        if "run" in cmd and not os.path.islink(cwd):  # after OpenCode, as an unsandboxed survivor could
            os.rename(cwd, cwd + "_moved")
            os.symlink(victim, cwd)
        return out

    monkeypatch.setattr(flash_job, "_supervise", swap_then_run)
    with pytest.raises(SystemExit, match="worktree"):
        run(env)


# ---- fourth review (Codex, 2026-12-12): no P1 within the threat model; closed anyway ---------------

class _CapOpener(_StubOpener):
    def open(self, req, timeout=None):
        self.reqs = getattr(self, "reqs", []) + [(req.full_url, dict(req.header_items()), req.data)]
        return super().open(req, timeout)


def _start_cap(tmp_path, monkeypatch, opener=None):
    stub = opener or _CapOpener(cost=0.001)
    monkeypatch.setattr(flash_proxy, "OPENER", stub)
    srv = flash_proxy.make_server(FAKE_KEY, "dummy", str(tmp_path / "p.jsonl"), cap_usd=0.5,
                                  allowed_models={flash_job.MODEL}, required_pin=flash_job.PIN)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, stub


def _send(port, method, path, body=b"", extra=b""):
    import socket
    c = socket.create_connection(("127.0.0.1", port), timeout=10)
    c.sendall(method.encode() + b" " + path.encode() + b" HTTP/1.1\r\nAuthorization: Bearer dummy\r\n" + extra +
              b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
    d = c.recv(100)
    c.close()
    return d.split(b"\r\n")[0]


@pytest.mark.parametrize("where", ["model", "reasoning", "escaped", "header", "query"])
def test_the_key_never_passes_the_proxy_or_reaches_its_log(tmp_path, monkeypatch, where):
    srv, stub = _start_cap(tmp_path, monkeypatch)
    port = srv.server_address[1]
    pin = json.dumps(flash_job.PIN)
    try:
        if where == "model":
            line = _send(port, "POST", "/api/v1/chat/completions",
                         json.dumps({"model": FAKE_KEY, "provider": flash_job.PIN}).encode())
        elif where == "reasoning":
            line = _send(port, "POST", "/api/v1/chat/completions",
                         json.dumps({"model": flash_job.MODEL, "provider": flash_job.PIN, "reasoning": FAKE_KEY}).encode())
        elif where == "escaped":
            esc = "\\u%04x" % ord(FAKE_KEY[0]) + FAKE_KEY[1:]
            line = _send(port, "POST", "/api/v1/chat/completions",
                         ('{"model":"%s","provider":%s,"messages":[{"role":"user","content":"%s"}]}'
                          % (flash_job.MODEL, pin, esc)).encode())
        elif where == "header":
            line = _send(port, "POST", "/api/v1/chat/completions",
                         json.dumps({"model": flash_job.MODEL, "provider": flash_job.PIN}).encode(),
                         extra=b"X-Title: " + FAKE_KEY.encode() + b"\r\n")
        else:
            line = _send(port, "GET", "/api/v1/models?x=" + FAKE_KEY)
    finally:
        srv.shutdown()
    assert b" 403 " in line or b" 400 " in line
    assert getattr(stub, "reqs", []) == []
    assert FAKE_KEY not in open(tmp_path / "p.jsonl").read()


def test_an_upstream_failure_after_sending_stops_further_requests(tmp_path, monkeypatch):
    class Boom(_StubOpener):
        def open(self, req, timeout=None):
            self.calls.append(req.full_url)
            raise TimeoutError("timed out")
    srv, stub = _start_cap(tmp_path, monkeypatch, Boom())
    body = {"model": flash_job.MODEL, "provider": flash_job.PIN}
    try:
        codes = [_post(srv.server_address[1], "dummy", body) for _ in range(3)]
    finally:
        srv.shutdown()
    assert codes == [502, 402, 402] and len(stub.calls) == 1


def test_clean_resolves_the_admin_path_once(env, tmp_path, monkeypatch):
    s = run(env)
    job = s["job_dir"]
    mpath = os.path.join(job, "job.json")
    m = json.load(open(mpath))
    genuine = m["admin"]
    name = os.path.basename(genuine)
    link = os.path.join(job, "tmp", "D")
    os.symlink(os.path.dirname(genuine), link)
    m["admin"] = os.path.join(link, name)
    json.dump(m, open(mpath, "w"))
    victim = tmp_path / "victim"
    (victim / name).mkdir(parents=True)
    (victim / name / "precious.txt").write_text("keep me")
    real = shutil.rmtree
    calls = []

    def rmtree(p, *a, **k):  # a surviving process re-points tmp/D between the two removals
        calls.append(p)
        real(p, *a, **k)
        if len(calls) == 1:
            os.remove(link)
            os.symlink(victim, link)
    monkeypatch.setattr(flash_job.shutil, "rmtree", rmtree)
    try:
        flash_job.clean_job(job)
    except SystemExit:
        pass
    assert (victim / name / "precious.txt").read_text() == "keep me"


def test_clean_works_when_the_worktree_folder_is_already_gone(env):
    s = run(env)
    shutil.rmtree(s["worktree"])
    flash_job.clean_job(s["job_dir"])
    assert not os.path.exists(s["job_dir"])
    assert "flash-job/" not in git(env["repo"], "branch").stdout


def test_the_sandbox_forbids_mounts():
    assert "(deny file-mount)" in flash_job.sandbox_profile(["/x"], ["/y"], [1])



@pytest.mark.skipif(not HAS_SANDBOX, reason="macOS sandbox-exec not available")
def test_the_jobs_own_files_are_unreadable_in_the_sandbox(env):
    # a real-codebase test found the agent reading its sandbox profile, which names the home folder
    # and the folders it protects; that text then went to the model
    s = run(env, mode="peek")
    st = fake_state(s)
    assert all(st[n].startswith("blocked") for n in ("sandbox.sb", "job.json", "brief.md", "proxy.jsonl")), st
    assert s["stopped"] == "finished"
