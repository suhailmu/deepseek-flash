"""Tests for what a new user meets: key lookup and setup, the setup check, spend reports, progress lines and
clear messages for each failure. No network: OpenRouter's API is stubbed (FakeOpenRouter)."""
import json
import os
import stat
import subprocess

import pytest

from test_flash_job import FAKE_KEY, FakeOpenRouter, env, git, run  # noqa: F401,I001  (sets the import path; env is a fixture)

import flash_job  # noqa: E402

OTHER_KEY = "sk-or-v1-" + "b" * 64


FAKE_OPENCODE_VERSION = "#!/bin/sh\necho 'opencode v2.5.1'\n"


@pytest.fixture
def home(tmp_path, monkeypatch):
    """An isolated config folder, no key in the environment, OpenRouter stubbed, an `opencode` that reports 2.5.1."""
    bindir = tmp_path / "home-bin"
    bindir.mkdir()
    (bindir / "opencode").write_text(FAKE_OPENCODE_VERSION)
    (bindir / "opencode").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    fake = FakeOpenRouter()
    monkeypatch.setattr(flash_job, "openrouter_get", fake.get)
    monkeypatch.setattr(flash_job, "openrouter_post", fake.post)
    return {"tmp": tmp_path, "or": fake, "keyfile": tmp_path / "config" / "deepseek-flash" / "openrouter-key"}


def save(home, key=FAKE_KEY):
    d = home["keyfile"].parent
    d.mkdir(parents=True, exist_ok=True)
    home["keyfile"].write_text(key + "\n")
    home["keyfile"].chmod(0o600)


# ---- finding the key ------------------------------------------------------------------------------

def test_no_key_anywhere_explains_how_to_set_one_up(home):
    with pytest.raises(SystemExit) as e:
        flash_job.resolve_key()
    msg = str(e.value)
    assert "No OpenRouter key found" in msg and "openrouter.ai/settings/keys" in msg
    assert "/deepseek-flash:setup" in msg and "Do not paste the key into the chat" in msg


def test_the_saved_key_comes_before_the_environment(home, monkeypatch):
    save(home, FAKE_KEY)
    monkeypatch.setenv("OPENROUTER_API_KEY", OTHER_KEY)
    key, source, deny = flash_job.resolve_key()
    assert key == FAKE_KEY and source.endswith("openrouter-key")
    assert str(home["keyfile"].parent) in deny  # the sandbox may not read the key's folder


def test_a_named_key_file_comes_first(home, tmp_path):
    save(home, FAKE_KEY)
    other = tmp_path / "elsewhere" / "k"
    other.parent.mkdir()
    other.write_text(OTHER_KEY)
    assert flash_job.resolve_key(str(other))[0] == OTHER_KEY


def test_the_environment_is_the_last_resort(home, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", OTHER_KEY)
    assert flash_job.resolve_key()[:2] == (OTHER_KEY, "OPENROUTER_API_KEY")


def test_a_missing_or_empty_key_file_is_named(home, tmp_path):
    with pytest.raises(SystemExit, match="does not exist"):
        flash_job.resolve_key(str(tmp_path / "nope"))
    save(home, "")
    with pytest.raises(SystemExit, match="is empty"):
        flash_job.resolve_key()


# ---- saving the key ---------------------------------------------------------------------------------

def test_setup_saves_the_key_privately_and_never_prints_it(home, capsys, monkeypatch):
    monkeypatch.setattr(flash_job, "read_clipboard", lambda: ("  " + FAKE_KEY + "\n", "pbpaste"))
    cleared = []
    monkeypatch.setattr(flash_job, "clear_clipboard", lambda tool=None: cleared.append(tool) or True)
    flash_job.main(["setup", "--from-clipboard"])
    out = capsys.readouterr()
    assert FAKE_KEY not in out.out + out.err
    assert home["keyfile"].read_text().strip() == FAKE_KEY
    assert stat.S_IMODE(home["keyfile"].stat().st_mode) == 0o600
    assert stat.S_IMODE(home["keyfile"].parent.stat().st_mode) == 0o700
    assert cleared and "clipboard was cleared" in out.out
    assert ("GET", "/api/v1/key", FAKE_KEY) in home["or"].calls  # checked with OpenRouter before saving


def test_setup_refuses_text_that_is_not_a_key_and_does_not_echo_it(home, capsys, monkeypatch):
    secret = "my bank password 12345"
    monkeypatch.setattr(flash_job, "read_clipboard", lambda: (secret, "pbpaste"))
    with pytest.raises(SystemExit) as e:
        flash_job.main(["setup", "--from-clipboard"])
    assert "not an OpenRouter key" in str(e.value) and secret not in str(e.value)
    assert secret not in "".join(capsys.readouterr())
    assert not home["keyfile"].exists()


def test_setup_does_not_save_a_key_openrouter_rejects(home, monkeypatch):
    home["or"].status["/api/v1/key"] = 401
    monkeypatch.setattr(flash_job, "read_clipboard", lambda: (FAKE_KEY, "pbpaste"))
    monkeypatch.setattr(flash_job, "clear_clipboard", lambda tool=None: True)
    with pytest.raises(SystemExit) as e:
        flash_job.main(["setup", "--from-clipboard"])
    assert "does not recognise this key" in str(e.value) and "Nothing was saved" in str(e.value)
    assert not home["keyfile"].exists()


def test_setup_reads_a_piped_key(home, monkeypatch, capsys):
    monkeypatch.setattr(flash_job.sys, "stdin", __import__("io").StringIO(FAKE_KEY + "\n"))
    flash_job.main(["setup", "--stdin"])
    assert home["keyfile"].read_text().strip() == FAKE_KEY
    assert FAKE_KEY not in "".join(capsys.readouterr())


def test_setup_with_nothing_to_read_says_what_to_do(home, monkeypatch):
    monkeypatch.setattr(flash_job.sys, "stdin", __import__("io").StringIO(""))
    with pytest.raises(SystemExit, match="--from-clipboard"):
        flash_job.main(["setup", "--stdin"])


def test_replacing_a_saved_key(home, monkeypatch):
    save(home, OTHER_KEY)
    monkeypatch.setattr(flash_job, "read_clipboard", lambda: (FAKE_KEY, "pbpaste"))
    monkeypatch.setattr(flash_job, "clear_clipboard", lambda tool=None: True)
    flash_job.main(["setup", "--from-clipboard"])
    assert home["keyfile"].read_text().strip() == FAKE_KEY


def test_remove_key(home, capsys):
    save(home)
    flash_job.main(["remove-key"])
    assert not home["keyfile"].exists()
    flash_job.main(["remove-key"])  # a second time is not an error
    assert "no saved key" in capsys.readouterr().out


# ---- the setup check --------------------------------------------------------------------------------

def _doctor(capsys, **kw):
    n = flash_job.doctor(**kw)
    return n, capsys.readouterr().out


def test_doctor_all_good(home, capsys):
    save(home)
    repo = home["tmp"] / "repo"
    repo.mkdir()
    git(repo, "init", "-q", check=True)
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "i", check=True)
    n, out = _doctor(capsys, repo=str(repo))
    assert n == 0 and "All set" in out
    assert "OpenRouter accepts the key" in out and "$19.50 left" in out
    assert "DeepInfra (fp8)" in out and "$0.14" in out and "$0.42" in out
    assert FAKE_KEY not in out


def test_doctor_without_a_key(home, capsys):
    n, out = _doctor(capsys)
    assert n >= 1 and "FAIL" in out and "No OpenRouter key found" in out


def test_doctor_with_a_rejected_key(home, capsys):
    save(home)
    home["or"].status["/api/v1/key"] = 401
    n, out = _doctor(capsys)
    assert n >= 1 and "does not recognise this key" in out


def test_doctor_without_credits(home, capsys):
    save(home)
    home["or"].credits = {"total_credits": 5, "total_usage": 5}
    n, out = _doctor(capsys)
    assert n >= 1 and "no credits" in out and "openrouter.ai/settings/credits" in out


def test_doctor_with_a_used_up_key_limit(home, capsys):
    save(home)
    home["or"].key.update(limit=5, limit_remaining=0)
    n, out = _doctor(capsys)
    assert n >= 1 and "limit is used up" in out


def test_doctor_warns_when_the_key_has_no_limit(home, capsys):
    save(home)
    home["or"].key.update(limit=None, limit_remaining=None)
    n, out = _doctor(capsys)
    assert n == 0 and "no spending limit" in out


def test_doctor_without_opencode(home, capsys, monkeypatch):
    save(home)
    real = flash_job.shutil.which
    monkeypatch.setattr(flash_job.shutil, "which", lambda name: None if name == "opencode" else real(name))
    n, out = _doctor(capsys)
    assert n >= 1 and "OpenCode is not installed" in out and "npm install -g @opencode/cli" in out


def test_doctor_when_deepinfra_no_longer_serves_the_model(home, capsys):
    save(home)
    home["or"].endpoints = [{"tag": "someone/fp4", "provider_name": "Someone", "pricing": {}}]
    n, out = _doctor(capsys)
    assert n >= 1 and "DeepInfra" in out


def test_doctor_offline(home, capsys):
    save(home)
    home["or"].status["/api/v1/key"] = 0
    n, out = _doctor(capsys)
    assert n >= 1 and "could not reach OpenRouter" in out


def test_doctor_warns_about_a_key_file_others_can_read(home, capsys):
    save(home)
    home["keyfile"].chmod(0o644)
    n, out = _doctor(capsys)
    assert "chmod 600" in out


def test_doctor_warns_about_a_key_in_the_environment(home, capsys, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", FAKE_KEY)
    n, out = _doctor(capsys)
    assert n == 0 and "OPENROUTER_API_KEY" in out and "/deepseek-flash:setup" in out


def test_doctor_live_request_and_a_privacy_block(home, capsys):
    save(home)
    n, out = _doctor(capsys, live=True)
    assert n == 0 and "live request worked" in out and "DeepInfra" in out
    home["or"].status["/api/v1/chat/completions"] = 404
    n, out = _doctor(capsys, live=True)
    assert n >= 1 and "openrouter.ai/settings/privacy" in out


def test_doctor_names_a_folder_that_is_not_a_repo(home, capsys, tmp_path):
    save(home)
    plain = tmp_path / "plain"
    plain.mkdir()
    n, out = _doctor(capsys, repo=str(plain))
    assert n >= 1 and "not inside a git repository" in out


# ---- the job runner's own checks ---------------------------------------------------------------------

def test_a_rejected_key_stops_the_job_before_anything_is_made(env):
    env["or"].status["/api/v1/key"] = 401
    with pytest.raises(SystemExit, match="does not recognise this key"):
        run(env)
    assert not os.path.exists(env["jobs"])


def test_no_credits_stops_the_job_before_anything_is_made(env):
    env["or"].credits = {"total_credits": 1, "total_usage": 1}
    with pytest.raises(SystemExit, match="no credits"):
        run(env)
    assert not os.path.exists(env["jobs"])


def test_little_left_on_the_key_is_a_warning(env):
    env["or"].key.update(limit=1, limit_remaining=0.2)
    s = run(env)
    assert any("left on the key" in w for w in s["warnings"])


def test_offline_stops_the_job(env):
    env["or"].status["/api/v1/key"] = 0
    with pytest.raises(SystemExit, match="could not reach OpenRouter"):
        run(env)


def test_missing_opencode_stops_the_job_before_anything_is_made(env, monkeypatch):
    real = flash_job.shutil.which
    monkeypatch.setattr(flash_job.shutil, "which", lambda name: None if name == "opencode" else real(name))
    with pytest.raises(SystemExit, match="npm install -g @opencode/cli"):
        run(env)
    assert not os.path.exists(env["jobs"])


def test_a_folder_that_is_not_a_repo(env, tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(SystemExit, match="not inside a git repository"):
        run(env, repo=str(plain))


def test_a_repo_with_no_commits(env, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    git(empty, "init", "-q", check=True)
    with pytest.raises(SystemExit, match="no commits yet"):
        run(env, repo=str(empty))


# ---- progress and spend ------------------------------------------------------------------------------

def test_progress_lines_show_steps_cost_and_tokens(env):
    lines = []
    s = run(env, progress=lines.append, test_cmd="true")
    steps = [ln for ln in lines if " step " in ln]
    assert len(steps) == 2 and "step 2" in steps[-1]
    assert "billed" in steps[-1] and "tokens in" in steps[-1] and "cached" in steps[-1]
    assert any("started" in ln for ln in lines) and any("running the tests" in ln for ln in lines)
    assert s["stopped"] == "finished"


def test_each_job_is_recorded_and_the_usage_report_adds_them_up(env, capsys):
    run(env)
    run(env)
    ledger = os.path.join(os.environ["XDG_CONFIG_HOME"], "deepseek-flash", "jobs.jsonl")
    recs = [json.loads(ln) for ln in open(ledger)]
    assert len(recs) == 2 and all("cost_usd" in r and "tokens" in r for r in recs)
    assert FAKE_KEY not in open(ledger).read()
    flash_job.main(["usage"])
    out = capsys.readouterr().out
    assert "today: 2 jobs" in out and "this month" in out
    assert "spent today $0.10" in out and "$19.50 left" in out
    assert "openrouter.ai/activity" in out


def test_usage_without_a_key_still_shows_the_jobs(home, capsys):
    flash_job.main(["usage"])
    out = capsys.readouterr().out
    assert "today: 0 jobs" in out and "No OpenRouter key" in out


def test_the_summary_carries_the_keys_spend(env):
    s = run(env)
    assert "spent today $0.10" in s["key_spend"]


@pytest.mark.parametrize("status,body,want", [
    (401, "User not found.", "rejected the key"),
    (402, "Insufficient credits", "openrouter.ai/settings/credits"),
    (404, "No endpoints found matching your data policy", "openrouter.ai/settings/privacy"),
    (404, "No allowed providers are available for the selected model", "openrouter.ai/settings/privacy"),
    (429, "Rate limit exceeded", "wait a minute"),
    (503, "Service unavailable", "try again later"),
])
def test_upstream_errors_come_with_a_fix(status, body, want):
    assert want in flash_job.error_hint(status, body)


def test_upstream_errors_in_the_proxy_log_reach_the_summary(env, monkeypatch):
    real_snapshot = flash_job._snapshot

    def snap(job, name):  # write one upstream error into the proxy's log, as if OpenRouter had refused
        with open(os.path.join(os.path.dirname(job["private"]), "proxy.jsonl"), "a") as f:
            f.write(json.dumps({"method": "POST", "status": 402, "error_body":
                                '{"error":{"message":"Insufficient credits"}}'}) + "\n")
        return real_snapshot(job, name)
    monkeypatch.setattr(flash_job, "_snapshot", snap)
    s = run(env)
    assert any("openrouter.ai/settings/credits" in p for p in s["problems"])


def test_cli_run_prints_progress_and_spend(env, capsys, tmp_path):
    (env["bin"] / "control.json").write_text(json.dumps({"mode": "edit", "outside": str(tmp_path / "o")}))
    brief = tmp_path / "brief.md"
    brief.write_text("Add an add(a, b) function to calc.py.")
    flash_job.main(["run", "--repo", env["repo"], "--brief", str(brief), "--jobs-dir", env["jobs"], "--timeout", "20"])
    out = capsys.readouterr().out
    assert "[flash]" in out and "step 2" in out and "spend:" in out and FAKE_KEY not in out


def test_the_cli_turns_a_failing_git_command_into_a_message(env, monkeypatch, tmp_path):
    def boom(*a, **k):
        raise subprocess.CalledProcessError(128, ["git", "worktree", "add"], stderr="fatal: disk full")
    monkeypatch.setattr(flash_job, "_git", boom)
    brief = tmp_path / "brief.md"
    brief.write_text("x")
    with pytest.raises(SystemExit, match="git command failed.*disk full"):
        flash_job.main(["run", "--repo", env["repo"], "--brief", str(brief), "--jobs-dir", env["jobs"]])


def test_tiny_costs_are_not_shown_as_zero():
    assert flash_job._usd(0.0000196) == "$0.000020"
    assert flash_job._usd(0.0009) == "$0.0009"
    assert flash_job._usd(0) == "$0.00" and flash_job._usd(15.352) == "$15.35"


# ---- Codex review, round 1 (12 Dec) ------------------------------------------------------------------

import http.client  # noqa: E402
import io  # noqa: E402
import urllib.error  # noqa: E402

import flash_proxy  # noqa: E402

REAL_GET = flash_job.openrouter_get


class StubResponse:
    def __init__(self, status, body=b"", fail=None):
        self.status, self.body, self.fail = status, body, fail

    def getcode(self):
        return self.status

    def read(self, *a):
        if self.fail:
            raise self.fail
        return self.body

    def close(self):
        pass


class StubOpener:
    def __init__(self, result):
        self.result = result

    def open(self, req, timeout=None):
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


@pytest.fixture
def api(home, monkeypatch):
    """The real _api, with the network replaced by a stub opener."""
    monkeypatch.setattr(flash_job, "openrouter_get", REAL_GET)

    def use(result):
        monkeypatch.setattr(flash_proxy, "OPENER", StubOpener(result))
    return use


def test_a_two_line_key_file_is_refused_without_showing_it(home):
    save(home, FAKE_KEY + "\nsomething else")
    with pytest.raises(SystemExit) as e:
        flash_job.resolve_key()
    assert "not an OpenRouter key" in str(e.value) and FAKE_KEY not in str(e.value)


def test_a_malformed_key_in_the_environment_is_refused_without_showing_it(home, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "Bearer " + FAKE_KEY)
    with pytest.raises(SystemExit) as e:
        flash_job.resolve_key()
    assert "OPENROUTER_API_KEY" in str(e.value) and FAKE_KEY not in str(e.value)


def test_an_error_that_quotes_the_key_is_redacted(api):
    api(ValueError(f"Invalid header value b'Bearer {FAKE_KEY}'"))
    problem, _ = flash_job.key_status(FAKE_KEY)
    assert problem and FAKE_KEY not in problem


def test_an_upstream_body_that_echoes_the_key_is_redacted(api):
    body = json.dumps({"error": {"message": f"bad key {FAKE_KEY}"}}).encode()
    api(urllib.error.HTTPError("u", 403, "Forbidden", {}, io.BytesIO(body)))
    problem, _ = flash_job.key_status(FAKE_KEY)
    assert "403" in problem and FAKE_KEY not in problem


def test_a_cut_off_response_is_not_a_crash(api):
    api(StubResponse(200, fail=http.client.IncompleteRead(b"{")))
    problem, _ = flash_job.key_status(FAKE_KEY)
    assert problem and "cut off" in problem and "internet" not in problem


def test_a_non_json_answer_is_not_called_a_connection_problem(api):
    api(StubResponse(200, b"<html>maintenance</html>"))
    problem, _ = flash_job.key_status(FAKE_KEY)
    assert "HTTP 200" in problem and "internet" not in problem


def test_a_redirect_is_reported_not_followed(api):
    api(urllib.error.HTTPError("u", 302, "Found", {"Location": "https://elsewhere.example"}, io.BytesIO(b"")))
    problem, _ = flash_job.key_status(FAKE_KEY)
    assert "302" in problem


def test_a_failed_save_leaves_no_copy_of_the_key(home):
    home["keyfile"].mkdir(parents=True)  # a folder where the key file should go
    with pytest.raises(SystemExit) as e:
        flash_job.save_key(FAKE_KEY)
    assert "Nothing was saved" in str(e.value) and FAKE_KEY not in str(e.value)
    leftovers = [p for p in home["keyfile"].parent.iterdir() if p.name.startswith(".key-")]
    assert leftovers == []


def test_the_ledger_is_not_written_through_a_link(env, tmp_path):
    d = tmp_path / "config" / "deepseek-flash"
    d.mkdir(parents=True)
    target = tmp_path / "precious.txt"
    target.write_text("keep me\n")
    (d / "jobs.jsonl").symlink_to(target)
    s = run(env)
    assert target.read_text() == "keep me\n"
    assert any("spend record" in w for w in s["warnings"])


def test_a_ledger_that_cannot_be_written_is_reported(env, tmp_path):
    d = tmp_path / "config" / "deepseek-flash"
    d.mkdir(parents=True)
    d.chmod(0o500)
    try:
        s = run(env)
    finally:
        d.chmod(0o700)
    assert any("spend record" in w for w in s["warnings"])


def test_odd_numbers_from_openrouter_do_not_crash(env, capsys):
    env["or"].key.update(usage_daily="lots", limit_remaining="0.2", limit="1")
    s = run(env)  # "0.2" left, below the cap: a warning, not a crash
    assert any("left on the key" in w for w in s["warnings"])
    assert "spent today ?" in s["key_spend"]
    flash_job.main(["usage"])
    flash_job.doctor()
    assert "spent today ?" in capsys.readouterr().out


def test_the_live_check_needs_a_real_answer_from_deepinfra(home, capsys, monkeypatch):
    save(home)
    for answer, want in [({}, "failed"), ({"error": {"message": "nope"}}, "failed"),
                         ({"choices": [{"message": {"content": "ok"}}], "provider": "Elsewhere", "usage": "x"}, "not DeepInfra")]:
        monkeypatch.setattr(flash_job, "openrouter_post", lambda *a, _r=answer, **k: (200, _r))
        n, out = _doctor(capsys, live=True)
        assert n >= 1 and want in out and "live request worked" not in out


def test_unknown_costs_are_flagged_not_counted_as_known(env, monkeypatch, capsys):
    real_snapshot = flash_job._snapshot

    def snap(job, name):
        with open(os.path.join(os.path.dirname(job["private"]), "proxy.jsonl"), "a") as f:
            f.write(json.dumps({"method": "POST", "status": 599, "error": "connection reset"}) + "\n")
        return real_snapshot(job, name)
    monkeypatch.setattr(flash_job, "_snapshot", snap)
    s = run(env)
    assert s["cost_complete"] is False
    assert not any("keep the cost known" in p for p in s["problems"])
    assert any("unknown" in w for w in s["warnings"])
    flash_job.main(["usage"])
    assert "some costs unknown" in capsys.readouterr().out


def test_usage_skips_malformed_ledger_lines(home, capsys):
    d = home["keyfile"].parent
    d.mkdir(parents=True)
    good = json.dumps({"date": __import__("time").strftime("%Y-%m-%d"), "cost_usd": 0.01,
                       "tokens": {"input": 10, "output": 5}})
    (d / "jobs.jsonl").write_text("\n".join(["null", "[]", "not json", json.dumps({"cost_usd": "x", "tokens": 3}),
                                             good]) + "\n")
    flash_job.main(["usage"])
    out = capsys.readouterr().out
    assert "today: 1 job, $0.01" in out and "skipped" in out


def test_usage_says_when_the_ledger_cannot_be_read(home, capsys):
    d = home["keyfile"].parent
    d.mkdir(parents=True)
    (d / "jobs.jsonl").write_text("{}\n")
    (d / "jobs.jsonl").chmod(0)
    try:
        flash_job.main(["usage"])
    finally:
        (d / "jobs.jsonl").chmod(0o600)
    assert "Could not read the spend record" in capsys.readouterr().out


def test_a_folder_at_the_saved_key_path_is_reported_not_skipped(home, monkeypatch, capsys):
    home["keyfile"].mkdir(parents=True)
    monkeypatch.setenv("OPENROUTER_API_KEY", OTHER_KEY)
    with pytest.raises(SystemExit) as e:
        flash_job.resolve_key()
    assert "openrouter-key" in str(e.value) and OTHER_KEY not in str(e.value)
    with pytest.raises(SystemExit, match="folder"):
        flash_job.main(["remove-key"])
    flash_job.main(["usage"])
    assert "openrouter-key" in capsys.readouterr().out


def test_the_clipboard_is_cleared_even_when_the_key_is_rejected(home, monkeypatch):
    home["or"].status["/api/v1/key"] = 401
    monkeypatch.setattr(flash_job, "read_clipboard", lambda: (FAKE_KEY, "pbpaste"))
    cleared = []
    monkeypatch.setattr(flash_job, "clear_clipboard", lambda tool=None: cleared.append(tool) or True)
    with pytest.raises(SystemExit) as e:
        flash_job.main(["setup", "--from-clipboard"])
    assert cleared and "clipboard was cleared" in str(e.value)


def test_reading_the_clipboard_tries_the_next_tool_when_one_fails(monkeypatch):
    monkeypatch.setattr(flash_job.shutil, "which", lambda name: name if name in ("wl-paste", "xclip") else None)
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd[0])
        return subprocess.CompletedProcess(cmd, 1 if cmd[0] == "wl-paste" else 0, stdout=FAKE_KEY, stderr="")
    monkeypatch.setattr(flash_job.subprocess, "run", fake_run)
    assert flash_job.read_clipboard() == (FAKE_KEY, "xclip") and calls == ["wl-paste", "xclip"]


def test_without_a_sandbox_the_check_warns_the_saved_key_is_readable(home, capsys, monkeypatch):
    save(home)
    monkeypatch.setattr(flash_job.sys, "platform", "linux")
    n, out = _doctor(capsys)
    assert "could read your saved key" in out


# ---- Codex review, round 2 (12 Dec) ------------------------------------------------------------------

def test_a_json_escaped_key_in_an_answer_is_redacted(api):
    escaped = "".join(f"\\u{ord(c):04x}" for c in FAKE_KEY)  # the key, written as JSON escapes
    body = ('{"error": {"message": "bad key ' + escaped + '"}}').encode()
    api(urllib.error.HTTPError("u", 403, "Forbidden", {}, io.BytesIO(body)))
    problem, _ = flash_job.key_status(FAKE_KEY)
    assert "403" in problem and FAKE_KEY not in problem and "[REDACTED]" in problem


def test_the_clipboard_tool_that_supplied_the_key_is_the_one_cleared(monkeypatch):
    have = {"wl-paste", "wl-copy", "xclip"}
    monkeypatch.setattr(flash_job.shutil, "which", lambda name: name if name in have else None)
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd[0])
        return subprocess.CompletedProcess(cmd, 1 if cmd[0] == "wl-paste" else 0, stdout=FAKE_KEY, stderr="")
    monkeypatch.setattr(flash_job.subprocess, "run", fake_run)
    text, tool = flash_job.read_clipboard()
    assert text == FAKE_KEY and tool == "xclip"
    assert flash_job.clear_clipboard(tool) is True
    assert calls == ["wl-paste", "xclip", "xclip"]  # xclip read it, so xclip is cleared (not wl-copy)


def test_a_request_still_running_when_the_job_ends_marks_the_cost_unknown(env, monkeypatch):
    real = flash_job.flash_proxy.make_server

    def make(*a, **k):
        srv = real(*a, **k)
        srv.inflight[0] = 1  # as if a request were still streaming when the job stopped
        return srv
    monkeypatch.setattr(flash_job.flash_proxy, "make_server", make)
    s = run(env, kill_grace_s=0)
    assert s["cost_complete"] is False


def test_the_proxy_counts_requests_in_flight(tmp_path, monkeypatch):
    import threading
    import time as _t
    gate = threading.Event()

    class Slow:
        def open(self, req, timeout=None):
            gate.wait(5)
            return StubResponse(200, b'{"usage": {"cost": 0.001}, "provider": "DeepInfra"}')
    monkeypatch.setattr(flash_proxy, "OPENER", Slow())
    srv = flash_proxy.make_server(FAKE_KEY, "dummy-token", str(tmp_path / "p.jsonl"), allowed_models={"m"},
                                  required_pin={"order": ["x"]})
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]

    def post():
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/v1/chat/completions",
                                     data=json.dumps({"model": "m", "provider": {"order": ["x"]}}).encode(),
                                     headers={"Authorization": "Bearer dummy-token", "Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=10).read()
        except Exception:
            pass
    t = threading.Thread(target=post)
    t.start()
    for _ in range(100):
        if srv.inflight[0]:
            break
        _t.sleep(0.02)
    assert srv.inflight[0] == 1
    gate.set()
    t.join(10)
    for _ in range(100):
        if not srv.inflight[0]:
            break
        _t.sleep(0.02)
    srv.shutdown()
    srv.server_close()
    assert srv.inflight[0] == 0


import urllib.request  # noqa: E402


def test_the_live_check_needs_a_usable_answer_even_from_deepinfra(home, capsys, monkeypatch):
    save(home)
    for answer in ({"provider": "DeepInfra", "choices": [{}]},
                   {"provider": "DeepInfra", "choices": [{"message": "x"}]},
                   {"provider": "DeepInfra", "choices": [{"message": {"content": "", "reasoning": None}}]}):
        monkeypatch.setattr(flash_job, "openrouter_post", lambda *a, _r=answer, **k: (200, _r))
        n, out = _doctor(capsys, live=True)
        assert n >= 1 and "live request worked" not in out
    good = {"provider": "DeepInfra", "choices": [{"message": {"content": "ok"}}], "usage": {"cost": 1.7e-05}}
    monkeypatch.setattr(flash_job, "openrouter_post", lambda *a, **k: (200, good))
    n, out = _doctor(capsys, live=True)
    assert n == 0 and "live request worked" in out


def test_a_mac_without_sandbox_exec_warns_the_saved_key_is_readable(home, capsys, monkeypatch):
    save(home)
    real = flash_job.shutil.which
    monkeypatch.setattr(flash_job.sys, "platform", "darwin")
    monkeypatch.setattr(flash_job.shutil, "which", lambda name: None if name == "sandbox-exec" else real(name))
    n, out = _doctor(capsys)
    assert "could read your saved key" in out


def test_huge_numbers_do_not_crash():
    assert flash_job._num(10 ** 400) is None and flash_job._usd(10 ** 400) == "?"


def test_a_failed_replace_removes_the_temporary_key_and_keeps_the_old_one(home, monkeypatch):
    save(home, OTHER_KEY)

    def fail(src, dst):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(flash_job.os, "replace", fail)
    with pytest.raises(SystemExit) as e:
        flash_job.save_key(FAKE_KEY)
    assert "Nothing was saved" in str(e.value) and FAKE_KEY not in str(e.value)
    assert [p.name for p in home["keyfile"].parent.iterdir() if p.name.startswith(".key-")] == []
    assert home["keyfile"].read_text().strip() == OTHER_KEY


# ---- Codex review, round 3 (12 Dec) ------------------------------------------------------------------

class Upstream:
    """A billed upstream answer, as the proxy streams it."""
    status = 200
    headers = {"Content-Type": "application/json"}

    def __init__(self, body=b'{"usage": {"cost": 0.001}, "provider": "DeepInfra"}'):
        self.left = body

    def read(self, n=-1):
        chunk, self.left = self.left, b""
        return chunk

    def close(self):
        pass


def _proxy(tmp_path, opener, monkeypatch):
    import threading
    monkeypatch.setattr(flash_proxy, "OPENER", opener)
    srv = flash_proxy.make_server(FAKE_KEY, "dummy-token", str(tmp_path / "p.jsonl"), allowed_models={"m"},
                                  required_pin={"order": ["x"]})
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _post(srv, out):
    req = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}/api/v1/chat/completions",
                                 data=json.dumps({"model": "m", "provider": {"order": ["x"]}}).encode(),
                                 headers={"Authorization": "Bearer dummy-token", "Content-Type": "application/json"})
    try:
        out.append(urllib.request.urlopen(req, timeout=10).status)
    except urllib.error.HTTPError as e:
        out.append(e.code)
    except Exception as e:
        out.append(repr(e))


def _until(cond, s=5):
    import time as _t
    end = _t.time() + s
    while not cond() and _t.time() < end:
        _t.sleep(0.02)
    return cond()


def test_a_queued_request_is_counted_and_never_sent_once_the_job_ends(tmp_path, monkeypatch):
    import threading
    gate, sent = threading.Event(), []

    class Slow:
        def open(self, req, timeout=None):
            sent.append(1)
            gate.wait(5)
            return Upstream()
    srv = _proxy(tmp_path, Slow(), monkeypatch)
    results = []
    a = threading.Thread(target=_post, args=(srv, results))
    a.start()
    assert _until(lambda: sent)  # A is upstream
    b = threading.Thread(target=_post, args=(srv, results))
    b.start()
    assert _until(lambda: srv.inflight[0] == 2)  # B is queued behind A, and counted
    srv.shutdown()
    srv.stop_forwarding()
    gate.set()
    a.join(10)
    b.join(10)
    srv.server_close()
    assert len(sent) == 1  # B was never sent upstream
    assert sorted(map(str, results)) == ["200", "402"], results
    assert srv.inflight[0] == 0


def test_a_request_after_the_job_ends_is_refused_without_being_sent(tmp_path, monkeypatch):
    sent = []

    class Fast:
        def open(self, req, timeout=None):
            sent.append(1)
            return Upstream()
    srv = _proxy(tmp_path, Fast(), monkeypatch)
    srv.stop_forwarding()
    results = []
    _post(srv, results)
    srv.shutdown()
    srv.server_close()
    assert results == [402] and sent == []


def test_the_live_check_survives_an_answer_that_is_not_an_object(home, capsys, monkeypatch):
    save(home)
    for answer in (None, [], "ok", 5):
        monkeypatch.setattr(flash_job, "openrouter_post", lambda *a, _r=answer, **k: (200, _r))
        n, out = _doctor(capsys, live=True)
        assert n >= 1 and "live request failed" in out
