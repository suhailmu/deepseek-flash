---
name: setup
description: Set up DeepSeek Flash for Claude Code, or check the setup. Saves the user's OpenRouter key without it ever entering the chat, and checks OpenCode, the key, credit and the DeepInfra route. Use when the user wants to set up or test DeepSeek Flash, add or replace the key, or asks how to install or use it, or when a DeepSeek Flash job reports a missing or rejected key, no credit, or a missing OpenCode.
---

# Set up DeepSeek Flash

The job runner is:

```
python3 "${CLAUDE_PLUGIN_ROOT}/skills/delegate/flash_job.py"
```

## Steps

1. **Check.** Run `doctor`. It costs nothing and prints one line per check (`ok`, `warn` or `FAIL`),
   with a `fix:` line under each problem. Show the user the result in a few lines.
2. **Key missing or rejected.** Tell the user, in one short message:
   - make a key at https://openrouter.ai/settings/keys and give it a monthly spending limit (for
     example $20; a key used only for DeepSeek Flash makes its spend easy to follow);
   - the OpenRouter account needs credit (https://openrouter.ai/settings/credits);
   - copy the key and say when it is copied. **Do not paste it into the chat.**

   When they say it is copied, run `setup --from-clipboard`. It checks the key with OpenRouter, saves
   it where only their user can read it (`~/.config/deepseek-flash/openrouter-key`), clears the
   clipboard, and runs the checks again. If the clipboard did not hold a key, it says so without
   showing what it held.

   Rules: never print, echo or read the key, the key file or the clipboard yourself, and never ask for
   the key in the chat. If the user pastes a key into the chat anyway, do not repeat it: tell them it is
   now in this conversation's history, and that they should delete it at
   https://openrouter.ai/settings/keys and make a new one.
3. **OpenCode missing.** DeepSeek Flash works through OpenCode. Ask the user before installing, since
   it installs a program globally: `npm install -g @opencode/cli@2.5.1`. If `npm` is missing, they
   need Node.js first (https://nodejs.org). A `warn` about another OpenCode version is not a blocker;
   suggest the tested version only if jobs fail.
4. **No credit, a used-up limit, privacy settings.** The user fixes these on OpenRouter's website; pass
   on the `fix:` line.
5. **Final check.** When everything else is `ok`, run `doctor --live`. It sends one tiny request
   (about $0.00002) and proves the whole route, including OpenRouter privacy settings that could block
   DeepInfra. Tell the user it costs a fraction of a cent.
6. **Done.** Tell the user how to use it:
   - ask Claude to "hand this to DeepSeek Flash: ..." for a bounded job (or `/deepseek-flash:delegate`);
   - `/deepseek-flash:usage` shows what it has cost;
   - `remove-key` deletes the saved key; uninstalling the plugin does not;
   - the step-by-step guide (install, setup, use, faults and corrections, update, removal) is online
     at https://github.com/suhailmu/deepseek-flash/blob/main/docs/install-guide.md (PDF:
     https://github.com/suhailmu/deepseek-flash/releases/latest/download/deepseek-flash-install-guide.pdf).
     When the user asks how to install or use the plugin, read the local copy,
     `${CLAUDE_PLUGIN_ROOT}/docs/install-guide.md`, and answer from it. Give the user the two links
     above, not the local path: it is inside the plugin cache, and a shortened form of it leads nowhere.

## Notes

- On macOS, jobs run in a sandbox. On Linux they run with the user's rights, and code they run could read
  the saved key; the check says so.
- Windows is not supported (WSL works as Linux).
- A key in `OPENROUTER_API_KEY` also works, but the check warns: code run in a job could read it from
  the process list. On macOS the saved key is the safer choice.
