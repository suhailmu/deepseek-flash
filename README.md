# DeepSeek Flash for Claude Code

Claude leads, DeepSeek V4.1 Flash types. This Claude Code plugin lets Claude hand a bounded coding job
(tests for a module, a bug fix with a reproduction, a mechanical refactor) to DeepSeek V4.1 Flash, then
review the patch before anything is applied. Flash runs in a throwaway git worktree with a cost cap. On
macOS it also runs in a sandbox, where neither Flash nor the code it runs can read your saved OpenRouter key.

A typical small job costs well under a cent; a real change in a 47,000-line C++/Swift app cost about
6 cents on average.

## Install

A step-by-step guide, in Simplified Technical English: [docs/install-guide.md](docs/install-guide.md)
([PDF](https://github.com/suhailmu/deepseek-flash/releases/latest/download/deepseek-flash-install-guide.pdf)).

In Claude Code:

```
/plugin marketplace add suhailmu/deepseek-flash
/plugin install deepseek-flash@deepseek-flash
```

Restart Claude Code (or run `/reload-plugins`), then run:

```
/deepseek-flash:setup
```

Setup checks everything and walks you through what is missing. You will need:

- **An OpenRouter account with credit,** and a key from https://openrouter.ai/settings/keys. Give the
  key a monthly spending limit (for example $20). When setup asks, copy the key and say so: setup
  reads it from the clipboard, checks it with OpenRouter, saves it where only your user can read it
  (`~/.config/deepseek-flash/openrouter-key`) and clears the clipboard. **Never paste the key into the
  chat.**
- **OpenCode 2.5.1,** the agent Flash works through: `npm install -g @opencode/cli@2.5.1` (needs
  Node.js). Setup offers to install it.
- **macOS** (jobs run in a sandbox) or **Linux** (no sandbox: jobs run with your rights and could read
  the saved key). Python 3.9+ and git.

## Use

- Ask Claude to *"hand this to DeepSeek Flash: add tests for parse_invoice covering ..."*, or run
  `/deepseek-flash:delegate`. Claude writes a brief, runs the job in the background, reports progress
  (time, step, cost so far, tokens), reviews the patch, applies what it accepts and runs your tests.
- `/deepseek-flash:usage`: what jobs cost today, this month and in total, plus your key's spend, limit
  and credit on OpenRouter.
- `/deepseek-flash:setup`: check the setup again, or replace the key.

Good jobs can be checked by a test command. Keep design decisions, unclear requirements and
security-sensitive code with Claude.

## What it sends where

Your repository's code goes to DeepSeek V4.1 Flash, hosted by **DeepInfra** (fp8, United States),
through **OpenRouter**. Every request is pinned to that host, with fallbacks off. Do not use it on code
that must not leave your machine, or on a repository with secrets in tracked files.

How a job is contained:
- **The key:** it stays in the job runner. OpenCode gets a one-time dummy token and talks to a local
  proxy, which holds the key, admits only DeepSeek V4.1 Flash on DeepInfra, never follows a redirect
  and stops at the job's cost cap (default $0.50).
- **On macOS, a sandbox** (`sandbox-exec`; the setup check warns if it is missing, and the key is then
  as exposed as on Linux): OpenCode and your tests can write only inside the job's worktree, cannot
  read `~/.ssh`, `~/.aws`, the key's folder and similar, and can connect only to the local proxy.
- **On Linux, no sandbox:** OpenCode and your tests run with your rights, so code they run could read
  your saved key and your files. Use it only on repositories you trust.
- **Your files:** the job works in a new git worktree at HEAD. Your checkout is untouched until
  Claude applies the patch.
- **Not covered:** your home folder's path (so your user name) can reach the model in tool output,
  for example in compiler warnings.

## Troubleshooting

`/deepseek-flash:setup` names the fix for each of these:

| Message | What to do |
|---|---|
| No OpenRouter key found | Make a key at https://openrouter.ai/settings/keys, copy it, run setup |
| OpenRouter does not recognise this key (401) | The key was deleted or mistyped: make a new one, run setup |
| The account has no credits / lack of credit (402) | Add credit at https://openrouter.ai/settings/credits |
| The key's spending limit is used up | Raise it at https://openrouter.ai/settings/keys |
| Settings exclude DeepInfra | Allow DeepInfra at https://openrouter.ai/settings/privacy |
| OpenCode is not installed | `npm install -g @opencode/cli@2.5.1` |
| Not inside a git repository / no commits yet | Run jobs from a git repository with at least one commit |
| Tests fail only in the job with "Operation not permitted" | The sandbox blocked a write or a connection: Claude can allow a folder or localhost |

## Update and uninstall

```
/plugin marketplace update deepseek-flash
/plugin update deepseek-flash@deepseek-flash
```

To uninstall: `/plugin uninstall deepseek-flash@deepseek-flash`, then
`/plugin marketplace remove deepseek-flash`. Uninstalling leaves your saved key and job ledger in
`~/.config/deepseek-flash/`; delete that folder too if you want them gone (the key keeps working until
you delete it on OpenRouter).

## Tests

```
python3 -m pytest -q tests
```

They need no network and spend nothing: OpenCode and OpenRouter are stubbed.

## Licence

MIT.
