"""Tests for what a new user meets: key lookup and setup, the setup check, spend reports, progress lines and
clear messages for each failure. No network: OpenRouter's API is stubbed (FakeOpenRouter)."""
import json
import os
import stat
import subprocess

import pytest

import flash_job
from test_flash_job import FAKE_KEY, FakeOpenRouter, env, git, run  # noqa: F401  (env is a fixture)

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
    monkeypatch.setattr(flash_job, "read_clipboard", lambda: "  " + FAKE_KEY + "\n")
    cleared = []
    monkeypatch.setattr(flash_job, "clear_clipboard", lambda: cleared.append(1) or True)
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
    monkeypatch.setattr(flash_job, "read_clipboard", lambda: secret)
    with pytest.raises(SystemExit) as e:
        flash_job.main(["setup", "--from-clipboard"])
    assert "not an OpenRouter key" in str(e.value) and secret not in str(e.value)
    assert secret not in "".join(capsys.readouterr())
    assert not home["keyfile"].exists()


def test_setup_does_not_save_a_key_openrouter_rejects(home, monkeypatch):
    home["or"].status["/api/v1/key"] = 401
    monkeypatch.setattr(flash_job, "read_clipboard", lambda: FAKE_KEY)
    monkeypatch.setattr(flash_job, "clear_clipboard", lambda: True)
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
    monkeypatch.setattr(flash_job, "read_clipboard", lambda: FAKE_KEY)
    monkeypatch.setattr(flash_job, "clear_clipboard", lambda: True)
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
