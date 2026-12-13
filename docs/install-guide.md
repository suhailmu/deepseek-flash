# DeepSeek Flash plugin for Claude Code: installation and use

This guide uses the rules of ASD-STE100 Simplified Technical English.

## 1. General

This plugin adds three commands to Claude Code:

| Command | Function |
|---|---|
| `/deepseek-flash:setup` | Prepares the plugin and examines each part of the installation. |
| `/deepseek-flash:delegate` | Sends a task to the DeepSeek V4.1 Flash model. |
| `/deepseek-flash:usage` | Shows the cost of your tasks. |

Claude writes each task and sends it to DeepSeek Flash. DeepSeek Flash makes the changes in a separate
copy of your repository. Claude then examines the changes. Claude applies only the changes that are
correct.

A small task costs less than US$0.01. Each task stops at a cost limit. The default limit is US$0.50.

DeepSeek Flash operates on the computers of the company DeepInfra, in the United States. The plugin
sends your code to DeepInfra through OpenRouter.

> **CAUTION:** Do not use this plugin on code that must remain on your computer. The plugin sends the
> code of your repository to OpenRouter and DeepInfra.

## 2. Terms

- **OpenRouter:** A service that sends your requests to AI models. You pay OpenRouter for each request.
- **DeepInfra:** The company that operates the DeepSeek Flash model for this plugin.
- **OpenCode:** The program that DeepSeek Flash uses to read and change your code.
- **Key:** A secret text from OpenRouter. The plugin uses the key to send requests. Each key starts
  with `sk-or-`.
- **Sandbox:** A Mac function that limits what a program can read, write and connect to.
- **Clipboard:** The area of the computer that holds the text that you copy.

## 3. Before you start

Make sure that you have these items:

- Claude Code.
- A Mac or a Linux computer. The plugin does not operate on Windows. On Windows, use WSL (Windows
  Subsystem for Linux).
- Python 3.9 or a later version.
- git.
- Node.js and npm, from https://nodejs.org. The setup uses npm to install OpenCode.
- An OpenRouter account.
- A git repository with one or more commits.

> **NOTE:** On a Mac, each task operates in a sandbox. Code in the task cannot read your key. On Linux,
> there is no sandbox. Code in the task can read your key and your files. On Linux, use the plugin only
> on repositories that you trust.

## 4. Make an OpenRouter key

1. Open https://openrouter.ai/settings/credits in your web browser.
2. Add credit to your OpenRouter account. US$5 is enough for many tasks.
3. Open https://openrouter.ai/settings/keys.
4. Make a new key.
5. Give the key a monthly limit, for example US$20.
6. Keep this web page open. You will copy the key in Section 6.

> **NOTE:** Use this key only for DeepSeek Flash. Then the OpenRouter page for this key shows only the
> cost of DeepSeek Flash.

> **CAUTION:** Do not paste the key into the Claude Code chat. The chat history keeps all the text that
> you paste. If you paste the key into the chat, delete the key on OpenRouter. Then make a new key.

## 5. Install the plugin

1. Open a terminal in the folder of your git repository.
2. Start Claude Code.
3. Type this command and press Enter:

   ```
   /plugin marketplace add suhailmu/deepseek-flash
   ```

   Result: Claude Code adds the marketplace `deepseek-flash` from
   https://github.com/suhailmu/deepseek-flash.

4. Type this command and press Enter:

   ```
   /plugin install deepseek-flash@deepseek-flash
   ```

   Result: Claude Code installs the plugin.

5. Stop Claude Code. Then start Claude Code again. This makes the new commands available.

## 6. Do the setup

1. Type this command and press Enter:

   ```
   /deepseek-flash:setup
   ```

   Result: Claude examines each part of the installation and tells you the result. For each fault,
   Claude tells you what to do.

2. If Claude tells you that there is no key, do these steps:
   1. Go to the OpenRouter page from Section 4.
   2. Copy your key.
   3. Tell Claude that the key is in the clipboard. Do not paste the key.

   Result: The plugin reads the key from the clipboard. It makes sure that OpenRouter accepts the key.
   It saves the key in the file `~/.config/deepseek-flash/openrouter-key`. Only your user account can
   read this file. Then the plugin removes the key from the clipboard.

3. If Claude tells you that OpenCode is not installed, tell Claude to install it. Claude asks you
   before it installs OpenCode. Claude uses this command:

   ```
   npm install -g @opencode/cli@2.5.1
   ```

   If npm is not available, install Node.js from https://nodejs.org. Then do this step again.

4. If Claude tells you about the credit, the key limit or DeepInfra, correct this on the OpenRouter
   website. Use the table in Section 9. Then do step 1 again.
5. When all parts are correct, Claude sends one small test request to DeepSeek Flash. This request
   costs approximately US$0.00002.

   Result: Claude tells you that the setup is complete.

## 7. Send a task to DeepSeek Flash

1. Tell Claude the task. Start the message with "hand this to DeepSeek Flash:". For example:

   ```
   hand this to DeepSeek Flash: add tests for parse_invoice in tests/test_invoice.py
   ```

   You can also use the command `/deepseek-flash:delegate`.

2. Claude writes a description of the task and starts the task.

   Result: Approximately each minute, Claude shows the progress of the task. The progress shows the
   time, the step, the cost and the tokens. For example:

   ```
   [flash] 0:06  step 4  billed $0.0008  tokens in 12.4k (77% cached), out 639, reasoning 326
   ```

3. When the task is complete, Claude examines the changes.

   Result: Claude applies only the changes that are correct. Then Claude runs your tests and tells you
   the result.

> **NOTE:** Give DeepSeek Flash tasks that a test command can examine. For example: new tests for a
> module, the repair of a bug that a test shows, or the same change in many files. Do not give it
> design decisions, tasks with unclear requirements, or security code.

## 8. Monitor the cost

1. Type this command and press Enter:

   ```
   /deepseek-flash:usage
   ```

   Result: Claude shows the cost of your tasks for today, for this month and for all time. Claude also
   shows the cost of your OpenRouter key, its limit and the credit on your account.

2. To see the cost of each request, open https://openrouter.ai/activity.

## 9. Faults and corrections

| Message | Cause | Correction |
|---|---|---|
| No OpenRouter key found | There is no saved key. | Do Section 4 and Section 6 again. |
| OpenRouter does not recognise this key (401), or OpenRouter rejected the key (401) | You deleted or disabled the key, or the key has an error. | Make a new key at https://openrouter.ai/settings/keys. Then do Section 6 again. |
| Your OpenRouter account has no credits left, or lack of credit (402) | Your account has no credit. | Add credit at https://openrouter.ai/settings/credits. |
| The key's spending limit is used up | The key used all of its monthly limit. | Increase the limit at https://openrouter.ai/settings/keys. |
| Your OpenRouter settings exclude DeepInfra | Your OpenRouter settings stop requests to DeepInfra. | Permit DeepInfra at https://openrouter.ai/settings/privacy. |
| OpenCode is not installed | OpenCode is not on your computer. | Do Section 6, step 3. |
| … is not inside a git repository | Claude Code does not operate in a git repository. | Start Claude Code in a git repository. |
| the repository has no commits yet | The repository has no commits. | Make one commit. Then do the task again. |
| Rate-limited by OpenRouter or DeepInfra (429) | There were too many requests in a short time. | Wait one minute. Then do the task again. |
| Operation not permitted (only in a task) | The sandbox stopped a write or a connection. | Tell Claude. Claude can permit a folder or a local connection. |

## 10. Update the plugin

1. Type these commands. Press Enter after each command:

   ```
   /plugin marketplace update deepseek-flash
   /plugin update deepseek-flash@deepseek-flash
   ```

2. Stop Claude Code. Then start Claude Code again.

## 11. Remove the plugin

1. Type these commands. Press Enter after each command:

   ```
   /plugin uninstall deepseek-flash@deepseek-flash
   /plugin marketplace remove deepseek-flash
   ```

   Result: Claude Code removes the plugin. Your saved key and the cost record remain in the folder
   `~/.config/deepseek-flash`.

2. To remove the saved key and the cost record, type this command in a terminal:

   ```
   rm -r ~/.config/deepseek-flash
   ```

3. The key continues to operate on OpenRouter. To stop the key, delete it at
   https://openrouter.ai/settings/keys.
