#!/usr/bin/env python3
r"""WSL Headless OpenAI Codex Runner.

Executes OpenAI Codex (`codex exec`) inside WSL (Ubuntu) from Windows or WSL,
supporting Windows-to-WSL path translation, quote-safe `bash -l -s` stdin
dispatch, Linux `timeout -k 10s` + process tree cleanup, `events.jsonl`
parsing, and `result.json` telemetry.

Exit codes:
  0: Success
  1: Codex execution failed
  2: Configuration or usage error
  124: Execution timed out
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

DEFAULT_MODEL = "gpt-6.2-sol"
DEFAULT_EFFORT = "high"
DEFAULT_SANDBOX = "workspace-write"
DEFAULT_TIMEOUT = 1800
EFFORTS = ("low", "medium", "high", "xhigh", "max", "ultra", "persistent")
SANDBOXES = ("read-only", "workspace-write", "danger-full-access")

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_TIMEOUT = 124

WSL_ENV_NOTE = """## Environment note (WSL runner)

You run inside WSL on a Windows-hosted checkout under /mnt. Native WSL `git` cannot read
Windows worktrees (their gitdir paths are Windows paths) and WSL has no git-lfs or dotnet.
- Run every git command as `git.exe` (for example `git.exe status`, `git.exe add -A`, `git.exe commit`).
- If you need dotnet, use `"/mnt/c/Program Files/dotnet/dotnet.exe"`.
- ALWAYS redirect stdin of every Windows executable: `git.exe status </dev/null`, `"/mnt/c/Program Files/dotnet/dotnet.exe" --version </dev/null`. Without it they wait for stdin to close and hang your shell (minutes) when stdin is a pipe.
- Edit files in place and keep each file's existing line endings; do not reformat unrelated files.
- Do not change WSL configuration.
"""


def fail(message: str, code: int = EXIT_USAGE) -> None:
    print(f"codex_wsl_headless: ERROR: {message}", file=sys.stderr)
    sys.exit(code)


def windows_to_wsl_path(raw_path: str) -> str:
    """Convert a Windows drive or WSL UNC path to a POSIX WSL path."""
    if raw_path.startswith("/"):
        return raw_path
    p = raw_path.replace("\\", "/")
    for prefix in ("//wsl.localhost/", "//wsl$/"):
        if p.lower().startswith(prefix):
            rest = p[len(prefix):]
            if "/" in rest:
                _, _, posix_tail = rest.partition("/")
                return "/" + posix_tail.lstrip("/")
            return "/"
    if len(p) >= 2 and p[1] == ":" and p[0].isalpha():
        drive = p[0].lower()
        rest = p[2:]
        if not rest.startswith("/"):
            rest = "/" + rest
        return f"/mnt/{drive}{rest}"
    resolved = str(Path(raw_path).resolve()).replace("\\", "/")
    if len(resolved) >= 2 and resolved[1] == ":" and resolved[0].isalpha():
        return f"/mnt/{resolved[0].lower()}{resolved[2:]}"
    return resolved


def cwd_is_windows_mount(cwd_wsl: str) -> bool:
    return cwd_wsl.startswith("/mnt/") and len(cwd_wsl) > 5 and cwd_wsl[5].isalpha()


def kill_process_tree(proc: subprocess.Popen) -> None:
    """Recursively terminate process tree on timeout."""
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            capture_output=True,
            check=False,
        )
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (OSError, AttributeError):
            proc.kill()


def read_prompt(args: argparse.Namespace) -> str:
    """Extract prompt from --prompt-file, inline argument, or stdin ('-')."""
    if args.prompt_file:
        p = Path(args.prompt_file)
        if not p.is_file():
            fail(f"Prompt file does not exist: {p}")
        return p.read_text(encoding="utf-8")
    if args.prompt == "-":
        return sys.stdin.read()
    if args.prompt:
        return args.prompt
    fail("No prompt provided. Specify inline text, --prompt-file FILE, or '-' for stdin.")
    return ""


def parse_events(events_path: Path) -> Tuple[Optional[str], Optional[Dict]]:
    """Extract thread_id and token usage from codex --json stream."""
    thread_id = None
    usage = None
    if not events_path.exists():
        return thread_id, usage
    with open(events_path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                evt = json.loads(line)
            except json.JSONDecodeError:
                continue
            if thread_id is None:
                thread_id = evt.get("thread_id") or evt.get("session_id")
            if isinstance(evt.get("usage"), dict):
                usage = evt["usage"]
    return thread_id, usage


def build_dispatch_script(
    args: argparse.Namespace,
    prompt_file_wsl: str,
    last_msg_wsl: str,
    cwd_wsl: str,
) -> str:
    """Build a quote-safe bash script streamed to `bash -l -s`."""
    lines = [
        "#!/usr/bin/env bash",
        "set -euo pipefail",
        'export PATH="$HOME/.local/bin:$PATH"',
        f"cd {shlex.quote(cwd_wsl)}",
        "EXTRA_ARGS=()",
        'if ! git rev-parse --is-inside-work-tree >/dev/null 2>&1; then EXTRA_ARGS+=(--skip-git-repo-check); fi',
    ]

    codex_bin = shlex.quote(args.codex_bin) if args.codex_bin else "codex"
    cmd_parts: List[str] = [codex_bin, "exec"]

    if not (args.resume or args.fork):
        cmd_parts.extend(["-s", shlex.quote(args.sandbox)])
    cmd_parts.extend(["-C", shlex.quote(cwd_wsl), '"${EXTRA_ARGS[@]}"'])

    for extra_dir in args.add_dir or []:
        cmd_parts.extend(["--add-dir", shlex.quote(windows_to_wsl_path(extra_dir))])

    if args.resume:
        cmd_parts.extend(["resume", shlex.quote(args.resume)])
    elif args.fork:
        cmd_parts.extend(["fork", shlex.quote(args.fork)])

    if args.model:
        cmd_parts.extend(["-m", shlex.quote(args.model)])
    if args.effort:
        cmd_parts.extend(["-c", shlex.quote(f'model_reasoning_effort="{args.effort}"')])
    for cfg in args.config or []:
        cmd_parts.extend(["-c", shlex.quote(cfg)])
    if args.worktree and not (args.resume or args.fork):
        cmd_parts.append("--worktree")
    for img in args.image or []:
        cmd_parts.extend(["-i", shlex.quote(windows_to_wsl_path(img))])
    if args.output_schema:
        cmd_parts.extend(["--output-schema", shlex.quote(windows_to_wsl_path(args.output_schema))])
    if args.dangerously_bypass:
        cmd_parts.append("--dangerously-bypass-approvals-and-sandbox")
    if args.ephemeral:
        cmd_parts.append("--ephemeral")

    cmd_parts.extend(["--json", "-o", shlex.quote(last_msg_wsl), "-"])
    codex_line = " ".join(cmd_parts) + f" < {shlex.quote(prompt_file_wsl)}"

    if args.timeout and args.timeout > 0:
        # Run codex under Linux `timeout -k 10s` directly (same shell so EXTRA_ARGS expands)
        lines.append(f"timeout -k 10s {int(args.timeout)}s {codex_line}")
    else:
        lines.append(codex_line)

    return "\n".join(lines) + "\n"


def build_wsl_command(wsl_distro: Optional[str] = None) -> List[str]:
    """Return the outer command used to stream dispatch.sh into WSL bash."""
    if os.name == "nt":
        wsl_bin = shutil.which("wsl.exe") or shutil.which("wsl")
        if not wsl_bin:
            fail("wsl.exe not found on PATH.")
        cmd = [wsl_bin]
        if wsl_distro:
            cmd.extend(["-d", wsl_distro])
        cmd.extend(["-e", "bash", "-l", "-s"])
        return cmd
    return ["bash", "-l", "-s"]


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="Run OpenAI Codex (`codex exec`) inside WSL with Windows-to-WSL path translation.",
    )
    ap.add_argument("prompt", nargs="?", help="Prompt text, or '-' to read from stdin.")
    ap.add_argument("--prompt-file", help="Path to a prompt markdown/text file.")
    ap.add_argument("-m", "--model", default=DEFAULT_MODEL, help=f"Codex model (default: {DEFAULT_MODEL}).")
    ap.add_argument("-e", "--effort", choices=EFFORTS, default=DEFAULT_EFFORT, help=f"Reasoning effort (default: {DEFAULT_EFFORT}).")
    ap.add_argument("-s", "--sandbox", choices=SANDBOXES, default=DEFAULT_SANDBOX, help=f"Sandbox policy (default: {DEFAULT_SANDBOX}).")
    ap.add_argument("--allow-full-access", action="store_true", help="Required guard to use danger-full-access sandbox.")
    ap.add_argument("--dangerously-bypass", action="store_true", help="Pass --dangerously-bypass-approvals-and-sandbox.")
    ap.add_argument("-C", "--cd", "--cwd", dest="cwd", default=".", help="Working directory (Windows or WSL path).")
    ap.add_argument("--add-dir", action="append", help="Additional writable directory (repeatable).")
    ap.add_argument("--worktree", action="store_true", help="Run inside an isolated git worktree.")
    ap.add_argument("--ephemeral", action="store_true", help="Disable session persistence.")
    ap.add_argument("-i", "--image", action="append", help="Image file to attach (repeatable).")
    ap.add_argument("--output-schema", help="JSON schema file path.")
    ap.add_argument("-c", "--config", action="append", help="Additional Codex config key=value overrides.")

    session_group = ap.add_mutually_exclusive_group()
    session_group.add_argument("--resume", metavar="THREAD_ID", help="Resume an existing Codex thread ID.")
    session_group.add_argument("--fork", metavar="THREAD_ID", help="Fork an existing Codex thread ID.")

    ap.add_argument("--wsl-distro", help="Optional WSL distribution name (e.g. Ubuntu).")
    ap.add_argument("--codex-bin", help="Override codex binary path inside WSL (default: codex on PATH).")
    ap.add_argument("--no-env-note", action="store_true", help="Do not prepend WSL_ENV_NOTE on /mnt/* checkouts.")
    ap.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help=f"Timeout in seconds (default: {DEFAULT_TIMEOUT}).")
    ap.add_argument("--out-dir", help="Artifact output directory.")
    ap.add_argument("--dry-run", action="store_true", help="Write dispatch.sh and print command without executing.")
    return ap.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    args = parse_args(argv)
    if args.sandbox == "danger-full-access" and not args.allow_full_access:
        fail("danger-full-access requires explicit --allow-full-access flag.")

    if not args.cwd.startswith("/") and not args.cwd.startswith("\\\\"):
        cwd_path = Path(args.cwd)
        if not cwd_path.is_dir():
            fail(f"Working directory does not exist: {cwd_path}")
    cwd_wsl = windows_to_wsl_path(args.cwd)

    prompt_text = read_prompt(args)
    if (
        not args.no_env_note
        and not (args.resume or args.fork)
        and cwd_is_windows_mount(cwd_wsl)
        and "Environment note (WSL runner)" not in prompt_text
    ):
        prompt_text = prompt_text.rstrip() + "\n\n" + WSL_ENV_NOTE

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_id = uuid.uuid4().hex[:6]
    out_dir = Path(args.out_dir).resolve() if args.out_dir else Path(tempfile.gettempdir()) / "codex-wsl-headless-runs" / f"{stamp}-{run_id}"
    out_dir.mkdir(parents=True, exist_ok=True)

    prompt_file = out_dir / "prompt.md"
    prompt_file.write_text(prompt_text, encoding="utf-8", newline="\n")
    last_msg_file = out_dir / "last_message.md"
    events_file = out_dir / "events.jsonl"
    stderr_file = out_dir / "stderr.log"

    prompt_file_wsl = windows_to_wsl_path(str(prompt_file))
    last_msg_wsl = windows_to_wsl_path(str(last_msg_file))
    dispatch_script = build_dispatch_script(args, prompt_file_wsl, last_msg_wsl, cwd_wsl)
    dispatch_file = out_dir / "dispatch.sh"
    dispatch_file.write_text(dispatch_script, encoding="utf-8", newline="\n")

    outer_cmd = build_wsl_command(args.wsl_distro)

    if args.dry_run:
        print(f"OUT_DIR={out_dir}")
        print("CMD=" + " ".join(outer_cmd))
        print("--- dispatch.sh ---")
        print(dispatch_script, end="")
        return EXIT_OK

    started = time.monotonic()
    timed_out = False
    popen_kwargs: Dict = {
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(outer_cmd, **popen_kwargs)
    try:
        stdout_bytes, stderr_bytes = proc.communicate(input=dispatch_script.encode("utf-8"), timeout=args.timeout)
        rc = proc.returncode
        if rc == 124:
            timed_out = True
    except subprocess.TimeoutExpired:
        timed_out = True
        kill_process_tree(proc)
        stdout_bytes, stderr_bytes = proc.communicate()
        rc = EXIT_TIMEOUT

    stdout_text = (stdout_bytes or b"").decode("utf-8", errors="replace")
    stderr_text = (stderr_bytes or b"").decode("utf-8", errors="replace")

    duration = round(time.monotonic() - started, 3)
    events_file.write_text(stdout_text or "", encoding="utf-8")
    stderr_file.write_text(stderr_text or "", encoding="utf-8")

    final_message = ""
    if last_msg_file.is_file():
        final_message = last_msg_file.read_text(encoding="utf-8", errors="replace").strip()

    thread_id, usage = parse_events(events_file)
    status = "timeout" if timed_out else ("success" if rc == 0 else "error")

    result = {
        "status": status,
        "exit_code": rc,
        "model": args.model,
        "effort": args.effort,
        "sandbox": None if (args.resume or args.fork) else args.sandbox,
        "duration_seconds": duration,
        "thread_id": thread_id,
        "usage": usage,
        "cwd_wsl": cwd_wsl,
        "out_dir": str(out_dir),
    }
    (out_dir / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")

    if final_message:
        print(final_message)
    if rc != 0:
        print(f"codex_wsl_headless: {status} (exit={rc}, duration={duration}s, dir={out_dir})", file=sys.stderr)
        if stderr_text:
            print(stderr_text.strip(), file=sys.stderr)

    return EXIT_OK if rc == 0 else (EXIT_TIMEOUT if timed_out else EXIT_FAILED)


if __name__ == "__main__":
    sys.exit(main())
