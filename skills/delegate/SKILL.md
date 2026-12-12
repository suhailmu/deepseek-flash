---
name: delegate
description: Hand one bounded, well-specified coding job (write tests for a module, fix a bug that has a reproduction, a mechanical refactor or port, fixtures or boilerplate) to DeepSeek V4.1 Flash through OpenRouter, in a throwaway git worktree with a cost cap, then review its patch before applying it. Use when the user asks to hand work to DeepSeek or Flash, or to save Claude usage on output-heavy work. Not for design decisions, unclear requirements, security-sensitive code, or code that must not leave this machine.
---

# Hand a job to DeepSeek V4.1 Flash

You (Claude) stay the lead: you choose the job, write the brief, review the result, and decide what
goes in. Flash does the typing. The job runner is:

```
python3 "${CLAUDE_SKILL_DIR}/flash_job.py"
```

It runs the job in OpenCode with Flash pinned to DeepInfra (fp8, fallbacks off, output budget
128,000), in a new git worktree of the repo at HEAD, and writes a patch for you to review. It does not
change the user's working files.

## Before the first job in a session

Run `python3 "${CLAUDE_SKILL_DIR}/flash_job.py" doctor --repo .` (free, a few seconds). If it reports a
FAIL, follow the `setup` skill of this plugin (`/deepseek-flash:setup`) before going on. In short:

- **No key, or a rejected key:** ask the user to make a key at https://openrouter.ai/settings/keys,
  copy it, and tell you when it is copied. Then run
  `python3 "${CLAUDE_SKILL_DIR}/flash_job.py" setup --from-clipboard`.
- **Never** ask the user to paste the key into the chat, and never print, echo or read the key, the
  key file or the clipboard yourself. If a key is pasted into the chat anyway, do not repeat it; tell
  the user it is now in this conversation's history, and that they should delete it on OpenRouter and
  make a new one.
- **OpenCode missing:** ask before installing it (`npm install -g @opencode/cli@2.5.1`).
- **No credits, a used-up limit, blocked by privacy settings:** the user fixes these on OpenRouter's
  website; pass on the fix the check prints.

Also make sure the user has agreed that this repo's code may be sent to DeepSeek V4.1 Flash, hosted by
DeepInfra, through OpenRouter. Flash can read any file in the worktree: do not use this on a repo with
secrets in tracked files, and never put a key or password in the brief.

## How the job is contained

- The OpenRouter key stays inside the job runner. OpenCode gets a one-time dummy token and talks to a
  local proxy that holds the key, admits only DeepSeek V4.1 Flash with the DeepInfra pin and only the
  two API paths OpenCode needs, never follows a redirect, and stops at the cap.
- On macOS, OpenCode and the test command run under `sandbox-exec`: they can write only in the job's
  worktree and its temp and OpenCode folders, cannot read `~/.ssh`, `~/.aws`, `~/.gnupg`,
  `~/.config/gh`, the key's folder and similar, and can connect only to the proxy and OpenCode's own
  server. On Linux there is no sandbox (the summary says so): code run in a job runs with the user's
  rights and could read the saved key, so use it only on repositories the user trusts.
- OpenCode's project config is switched off; Flash may run only the test command unless you allow more.
- A patch that contains the key is not written.
- Not stopped: the home folder's path (so the user name) can reach the model in tool output, for
  example in compiler warnings.

## Good jobs and bad jobs

Good: the result can be checked by a test command. "Add tests for parse_invoice covering these
cases", "fix: to_cents('12.3') returns 1203, should be 1230", "port this module from callbacks to
async", "add a --json flag to the export command; interface: ...".

Bad: anything where the hard part is judgment (architecture, API design, what the user really wants),
security or money code you cannot fully test, changes across most of a large codebase, or anything
needing secrets. Do those yourself.

The job starts from HEAD. If the change depends on uncommitted work, ask the user before committing it.

## Steps

1. **Write the brief** to a file outside the repo (for example in the scratch or temp folder):
   - the goal, in one or two sentences;
   - where: the files or modules involved;
   - the interface: names and signatures the result must have, if tests or callers depend on them;
   - how it is checked: the test command, and the behaviour that must hold (edge cases included);
   - limits: what must not change (public API, existing tests, other modules), and what is out of scope.
2. **Run it** from the repo, in the background (it takes from 20 seconds to several minutes):

   ```
   python3 "${CLAUDE_SKILL_DIR}/flash_job.py" run --repo . --brief <brief file> \
       --test-cmd "<test command>" --cap 0.50
   ```

   It prints a progress line at every step, for example
   `[flash] 1:42  step 9  billed $0.0061  tokens in 412.3k (96% cached), out 3.1k, reasoning 1.2k`.
   While it runs, check the output about once a minute and give the user the latest line in a few
   words (time, step, cost so far). Do not paste every line.

   Flash may run the test command (with extra arguments) and nothing else. To allow other commands,
   give each with `--allow "<command pattern>"` (repeatable; this replaces the default, so include
   the test command too). If the build writes outside the repo (a compiler cache in the home folder),
   add `--allow-write <folder>`. If the tests need local network ports, add `--allow-localhost`. The
   job stops at `--cap` dollars or `--timeout` seconds (default 1800).
3. **Read the summary**: `stopped` (finished / cap / timeout), cost, `served_by` (must be DeepInfra
   only), files and lines changed, `tests_edited` (existing tests that lost lines or gained a skip
   marker: look at these first), `test_config_changed`, the test result, `warnings`, any `problem:`
   lines, and Flash's own account. Then read `changes.patch` in full.
4. **Review it as you would a junior colleague's patch.** Look for:
   - a rewrite where a fix was asked for, which drops behaviour the old code had;
   - edge cases the tests do not cover (in one trial Flash's fix made "-12.3" -1170 cents instead of
     -1230, and its new tests did not catch it);
   - weakened or deleted tests, hard-coded expected values, broad `except` clauses;
   - changes outside the job's scope.
5. **Apply** what you accept with the `apply` command the summary prints (`git apply --3way`). Run the
   full test suite yourself. Fix small problems yourself; for a larger one, send one follow-up job with
   a sharper brief. Do not loop more than twice: if two jobs miss, do it yourself.
6. **Clean up** with the `clean` command the summary prints. It removes the worktree, the job's branch
   and the job folder. It also works for a job that failed before it finished.
7. **Tell the user** what Flash did, what you changed after review, and the cost: the `spend:` line
   gives this job's billed cost and the key's spend today and this month.

## Cost and speed (measured December 2026)

- Small jobs (a function and its tests): about $0.002-0.005 and 15-60 seconds.
- A real change in a 47,000-line C++/Swift app: $0.055 on average ($0.009-0.109), a median of about
  7 minutes; builds and tests take most of the time.
- A cap of $0.50 is far above a normal job; a job that reaches it is too big: split it.
- The bill on OpenRouter's activity page is the one that counts. `/deepseek-flash:usage` shows the
  totals.

## If it goes wrong

Every message from the job runner names the fix. The common ones:
- `No OpenRouter key found`, `does not recognise this key`: run the `setup` skill.
- `no credits`, `spending limit is used up`, `lack of credit (402)`: the user adds credit or raises the
  key's limit on OpenRouter.
- `settings exclude DeepInfra`: the user's OpenRouter privacy settings block the only host this
  plugin uses; they change them at https://openrouter.ai/settings/privacy.
- `OpenCode is not installed`: ask, then `npm install -g @opencode/cli@2.5.1`.
- `stopped: cap` or `timeout`: the job was too big or unclear. Split it or sharpen the brief.
- Tests fail only inside the job with "Operation not permitted": the sandbox blocked a write outside
  the repo (add the folder with `--allow-write`) or a local connection (add `--allow-localhost`).
- `OpenCode's config is not only the job's own`: a newer OpenCode reads a config the job did not
  expect. Do not work around it; tell the user.
- Anything else: `proxy.jsonl` (every request, without the key), `stderr.txt` and
  `opencode-server.log` in the job folder.
