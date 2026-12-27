---
name: codex-wsl-headless
description: Execute OpenAI Codex (`codex exec`) inside WSL (Ubuntu) non-interactively from Windows or WSL with precise control over model (gpt-6.2-sol, gpt-6.3-astra, gpt-6.2-astra, gpt-6.1-terra, gpt-6-luna), reasoning effort (low, medium, high, xhigh, max, ultra, persistent), sandbox permissions (read-only, workspace-write, danger-full-access), structured JSON output schemas, Windows-to-WSL path translation, quote-safe `bash -l -s` stdin dispatch, git worktrees, image inputs, and thread resumption.
compatibility: Requires WSL with Ubuntu and OpenAI Codex CLI (`codex`, e.g. `~/.local/bin/codex`, `codex-cli 0.172.0+`) signed in.
tags: [codex, wsl, headless, cli, execution, multi-agent, automation]
---

# OpenAI Codex WSL Headless Runner (`codex-wsl-headless`)

Executes OpenAI Codex (`codex exec`) inside WSL (Ubuntu) from Windows PowerShell or directly inside WSL, with quote-safe `bash -l -s` dispatch, automatic Windows-to-WSL path translation, and `result.json` telemetry.

## Why a Dedicated WSL Runner?
1. **Quote-safe Windows → WSL dispatch**: Streams a generated `dispatch.sh` over `wsl -e bash -l -s` and pipes `prompt.md` directly into `codex exec ... -` via `< prompt_file_wsl`, avoiding PowerShell/bash quote mangling and `execve` argv length limits.
2. **Automatic path translation**: Windows drive paths (`E:\Projects\...`) and WSL UNC paths (`\\wsl.localhost\Ubuntu\...`) passed to `-C`, `--prompt-file`, `--add-dir`, `-i/--image`, or `--output-schema` are automatically translated to POSIX WSL paths.
3. **Windows-hosted checkout safety**: When `-C` resolves to a `/mnt/<drive>/...` Windows mount, `WSL_ENV_NOTE` is appended to the prompt (unless `--no-env-note` or `--resume`/`--fork` is used) so Codex uses `git.exe ... </dev/null` and `dotnet.exe ... </dev/null` instead of hanging or failing on Windows worktrees.

## Core Options
- `-m, --model`: `gpt-6.2-sol` (default), `gpt-6.3-astra`, `gpt-6.2-astra`, `gpt-6.1-terra`, `gpt-6-luna`
- `-e, --effort`: `low`, `medium`, `high` (default), `xhigh`, `max`, `ultra`, `persistent`
- `-s, --sandbox`: `read-only`, `workspace-write` (default), `danger-full-access` (requires `--allow-full-access`)
- `--dangerously-bypass`: Passes `--dangerously-bypass-approvals-and-sandbox`
- `-C, --cd, --cwd`: Working directory (Windows or WSL path; defaults to current directory)
- `--add-dir`, `-i/--image`, `--output-schema`, `-c/--config`, `--worktree`, `--ephemeral`
- `--resume <THREAD_ID>` / `--fork <THREAD_ID>`
- `--wsl-distro`, `--codex-bin`, `--no-env-note`, `--timeout` (default: `1800`s), `--out-dir`, `--dry-run`

## Quickstart Recipes

### 1. Read-Only Query in WSL
```bash
python "<skill-dir>/scripts/codex_wsl_headless.py" \
  -m gpt-6.2-sol \
  -e high \
  -s read-only \
  -C "<repo_dir>" \
  "Inspect the current git status and summarize recent changes."
```

### 2. Implementation via Prompt File
```bash
python "<skill-dir>/scripts/codex_wsl_headless.py" \
  -m gpt-6.2-sol \
  -e high \
  -s workspace-write \
  -C "<repo_dir>" \
  --prompt-file "briefs/task.md"
```

### 3. Dry-Run Verification (0 Quota Spent)
```bash
python "<skill-dir>/scripts/codex_wsl_headless.py" \
  -m gpt-6.2-sol -e high -C /tmp --dry-run "Test dry run"
```

## Telemetry and Artifacts
Every run records artifacts under `%TEMP%/codex-wsl-headless-runs/<stamp>-<id>/` (or `--out-dir`):
- `prompt.md`: Exact prompt submitted (including `WSL_ENV_NOTE` when applicable).
- `dispatch.sh`: Exact bash script streamed to `wsl -e bash -l -s`.
- `events.jsonl`: Raw `codex exec --json` event stream.
- `last_message.md`: Final assistant message (`-o`).
- `stderr.log`: Raw CLI stderr.
- `result.json`: Execution metadata (`status`, `exit_code`, `model`, `effort`, `sandbox`, `duration_seconds`, `thread_id`, `usage`, `cwd_wsl`, `out_dir`).
