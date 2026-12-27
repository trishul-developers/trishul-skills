#!/usr/bin/env python3
"""Generate game music and sound effects with the local ACE Music CLI.

Reads a cue manifest (JSON), runs one generation per cue through
'acemusic run', saves audio (and optional ABC/MIDI/MusicXML scores), and
writes a results summary. Re-runnable: existing outputs are skipped unless
--force is given.
"""

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_EXE_CANDIDATES = [
    os.environ.get("ACEMUSIC_EXE"),
    shutil.which("acemusic"),
    r"C:\Program Files\ACE Music\acemusic.exe",
    "/Applications/ACE Music.app/Contents/MacOS/acemusic",
]
AUDIO_FORMATS = {"wav", "mp3", "flac"}
SCORE_FORMATS = {"abc", "midi", "musicxml"}
PROFILE_RUNNING_HINT = (
    "ACE Music is busy with a performance profile. Stop the benchmark in the "
    "ACE Music app (or wait for it to finish), then re-run."
)


def find_exe(explicit=None):
    """Return the acemusic executable path, or raise FileNotFoundError."""
    candidates = [explicit] if explicit else DEFAULT_EXE_CANDIDATES
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return str(candidate)
    raise FileNotFoundError(
        "Could not find the acemusic executable. Pass --exe, set ACEMUSIC_EXE, "
        "or install ACE Music."
    )


def load_manifest(path):
    """Load and validate a cue manifest, applying defaults."""
    raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if isinstance(raw, list):
        raw = {"cues": raw}
    if not isinstance(raw, dict):
        raise ValueError("Manifest must be a JSON object or a list of cues.")

    cues = raw.get("cues")
    if not isinstance(cues, list) or not cues:
        raise ValueError("Manifest needs a non-empty 'cues' list.")

    out_dir = Path(raw.get("output_dir") or "ace_out")
    default_format = (raw.get("format") or "wav").lower()
    if default_format not in AUDIO_FORMATS:
        raise ValueError(f"format must be one of {sorted(AUDIO_FORMATS)}")

    seen = set()
    normalized = []
    for index, cue in enumerate(cues):
        if not isinstance(cue, dict):
            raise ValueError(f"cue #{index} must be an object.")
        name = cue.get("name")
        prompt = cue.get("prompt")
        if not name or not prompt:
            raise ValueError(f"cue #{index} needs both 'name' and 'prompt'.")
        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in name)
        if safe in seen:
            raise ValueError(f"duplicate cue name: {name!r}")
        seen.add(safe)
        fmt = str(cue.get("format") or default_format).lower()
        if fmt not in AUDIO_FORMATS:
            raise ValueError(f"cue {name!r}: unsupported format {fmt!r}")
        score_format = cue.get("score_format")
        if score_format and score_format not in SCORE_FORMATS:
            raise ValueError(f"cue {name!r}: unsupported score_format {score_format!r}")
        normalized.append({
            "name": name,
            "safe_name": safe,
            "prompt": prompt,
            "format": fmt,
            "duration": cue.get("duration"),
            "seed": cue.get("seed"),
            "lyrics": cue.get("lyrics"),
            "lyrics_file": cue.get("lyrics_file"),
            "score_output": cue.get("score_output"),
            "score_format": score_format,
            "example": cue.get("example"),
            "cover": cue.get("cover"),
            "whole_song": bool(cue.get("whole_song", False)),
            "concurrency": cue.get("concurrency"),
        })

    return {
        "output_dir": out_dir,
        "cues": normalized,
        "manifest_path": str(Path(path).resolve()),
    }


def build_command(exe, cue, out_path):
    """Build the 'acemusic run' argv for one cue."""
    cmd = [exe, "run", cue["prompt"], "--json", "-o", str(out_path), "--format", cue["format"]]
    if cue.get("duration") is not None:
        cmd += ["--duration", str(cue["duration"])]
    if cue.get("seed") is not None:
        cmd += ["--seed", str(cue["seed"])]
    if cue.get("lyrics") is not None:
        cmd += ["--lyrics", cue["lyrics"]]
    if cue.get("lyrics_file") is not None:
        cmd += ["--lyrics-file", cue["lyrics_file"]]
    if cue.get("score_output") is not None:
        cmd += ["--score-output", cue["score_output"]]
    if cue.get("score_format") is not None:
        cmd += ["--score-format", cue["score_format"]]
    if cue.get("example") is not None:
        cmd += ["--example", str(cue["example"])]
    if cue.get("cover") is not None:
        cmd += ["--cover", str(cue["cover"])]
    if cue.get("whole_song"):
        cmd += ["--whole-song"]
    if cue.get("concurrency") is not None:
        cmd += ["--concurrency", str(cue["concurrency"])]
    return cmd


def run_cue(cmd, timeout):
    """Run one command; return (ok, exit_code, stdout, stderr, seconds)."""
    started = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        seconds = time.monotonic() - started
        return False, None, (exc.stdout or ""), (exc.stderr or "") + f"\nTimed out after {timeout}s", seconds
    seconds = time.monotonic() - started
    return proc.returncode == 0, proc.returncode, proc.stdout, proc.stderr, seconds


def tail(text, limit=2000):
    text = (text or "").strip()
    return text if len(text) <= limit else "..." + text[-limit:]


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Batch-generate game cues with ACE Music from a JSON manifest."
    )
    parser.add_argument("manifest", help="Cue manifest JSON (or '-' to read stdin).")
    parser.add_argument("--exe", help="Path to the acemusic executable.")
    parser.add_argument("--output-dir", help="Override the manifest output_dir.")
    parser.add_argument("--only", action="append", default=[], help="Only these cue names (repeatable).")
    parser.add_argument("--force", action="store_true", help="Regenerate even if the output exists.")
    parser.add_argument("--dry-run", action="store_true", help="Print commands without running them.")
    parser.add_argument("--continue-on-error", action="store_true", help="Keep going after a failed cue.")
    parser.add_argument("--timeout", type=float, default=900.0, help="Seconds per cue (default 900).")
    parser.add_argument("--results", help="Results JSON path (default: <output_dir>/ace_cues_results.json).")
    parser.add_argument("--list", action="store_true", help="List cue names and exit.")
    args = parser.parse_args(argv)

    try:
        if args.manifest == "-":
            raw = sys.stdin.read()
            tmp = Path("ace_manifest_stdin.json")
            tmp.write_text(raw, encoding="utf-8")
            manifest = load_manifest(tmp)
            tmp.unlink(missing_ok=True)
        else:
            manifest = load_manifest(args.manifest)
        exe = find_exe(args.exe)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    out_dir = Path(args.output_dir) if args.output_dir else manifest["output_dir"]
    selected = [c for c in manifest["cues"] if not args.only or c["name"] in args.only]
    if not selected:
        print("error: no cues selected.", file=sys.stderr)
        return 2
    if args.list:
        for cue in selected:
            print(cue["name"])
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    failures = 0
    for index, cue in enumerate(selected, 1):
        out_path = out_dir / f"{cue['safe_name']}.{cue['format']}"
        entry = {"name": cue["name"], "output": str(out_path)}
        if out_path.exists() and not args.force:
            entry.update(status="skipped", reason="output exists (use --force)")
            results.append(entry)
            print(f"[{index}/{len(selected)}] {cue['name']}: skipped (exists)", file=sys.stderr)
            continue

        cmd = build_command(exe, cue, out_path)
        if args.dry_run:
            print(shlex.join(cmd))
            entry.update(status="dry-run", command=cmd)
            results.append(entry)
            continue

        print(f"[{index}/{len(selected)}] {cue['name']}: generating ...", file=sys.stderr)
        ok, code, stdout, stderr, seconds = run_cue(cmd, args.timeout)
        entry.update(
            status="ok" if ok else "failed",
            exit_code=code,
            seconds=round(seconds, 1),
            stdout=tail(stdout) if args.continue_on_error or not ok else None,
            stderr=tail(stderr) if not ok else None,
        )
        if ok:
            try:
                entry["result"] = json.loads(stdout) if stdout.strip() else None
            except json.JSONDecodeError:
                entry["result"] = None
        else:
            failures += 1
            if "performance profile is running" in (stderr or "").lower():
                entry["hint"] = PROFILE_RUNNING_HINT
            print(f"  failed ({code}): {tail(stderr, 400)}", file=sys.stderr)
            if not args.continue_on_error:
                results.append(entry)
                break
        results.append(entry)

    results_path = Path(args.results) if args.results else out_dir / "ace_cues_results.json"
    results_path.write_text(
        json.dumps({"manifest": manifest["manifest_path"], "results": results}, indent=2),
        encoding="utf-8",
    )
    done = sum(1 for r in results if r["status"] == "ok")
    print(f"done: {done} generated, {failures} failed, {len(results)} cues -> {results_path}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
