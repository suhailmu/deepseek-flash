---
name: usage
description: Show what DeepSeek Flash has cost - the jobs run on this computer today, this month and in total (billed cost and tokens), plus the OpenRouter key's own spend, limit and account credit. Use when the user asks about DeepSeek or Flash spend, cost, tokens, credit or budget.
---

# DeepSeek Flash spend

Run:

```
python3 "${CLAUDE_PLUGIN_ROOT}/skills/delegate/flash_job.py" usage
```

It costs nothing. Give the user the figures in a few lines:
- **Jobs run on this computer:** today, this month and all time, with billed cost and tokens. These
  come from a local ledger that each job adds to.
- **The OpenRouter key:** spent today and this month (UTC days), the limit and what is left, and the
  account's credit. These figures cover every model used with that key, not only DeepSeek Flash.
- **The bill, per model:** https://openrouter.ai/activity.

If it says no key is set up, offer `/deepseek-flash:setup`.
