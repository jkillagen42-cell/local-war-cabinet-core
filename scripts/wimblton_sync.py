"""Automatic authenticated knowledge sync between Windows and Wimblton.

Uses the existing Windows OpenSSH ``Wimblton`` host entry for transport.
Only signed sync packages are copied. Each package is validated by the
receiving Local War Cabinet process before import. No remote script is executed.
The transport never shares a writable SQLite database.

Usage:
    python scripts/wimblton_sync.py --once
    python scripts/wimblton_sync.py --once --json
    python scripts/wimblton_sync.py --watch --interval 120
"""
from __future__ import annotations

import argparse
import json
import os
import posixpath
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lwc import paths, remote_worker, sync  # noqa: E402

REMOTE_SYNC_ROOT = ".local/share/LocalWarCabinet/academy/sync"
REMOTE_INBOX = posixpath.join(REMOTE_SYNC_ROOT, "inbox")
REMOTE_OUTBOX = posixpath.join(REMOTE_SYNC_ROOT, "outbox")


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _local_folders() -> tuple[Path, Path]:
    root = paths.academy_dir() / "sync"
    inbox = root / "inbox"
    outbox = root / "outbox"
    inbox.mkdir(parents=True, exist_ok=True)
    outbox.mkdir(parents=True, exist_ok=True)
    return inbox, outbox


def _ssh(host: str, command: str, timeout: float = 45.0) -> dict:
    return remote_worker.run_ssh(host, command, timeout=timeout)


def _scp(host: str, source: Path, destination: str, timeout: float = 60.0) -> dict:
    try:
        completed = subprocess_run([
            remote_worker.scp_executable(), "-q", "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=10", str(source), f"{host}:{destination}"], timeout)
        return {"ok": completed.returncode == 0, "exit_code": completed.returncode,
                "stderr": completed.stderr.strip()}
    except Exception as exc:                  # noqa: BLE001
        return {"ok": False, "exit_code": -1, "stderr": str(exc)}


def subprocess_run(command: list[str], timeout: float):
    import subprocess
    return subprocess.run(command, capture_output=True, text=True, timeout=timeout,
                          encoding="utf-8", errors="replace")


def _remote_home(host: str) -> str | None:
    result = _ssh(host, "printf '%s' \"$HOME\"", timeout=15.0)
    home = (result.get("stdout") or "").strip()
    if result.get("ok") and home.startswith("/"):
        return home
    return None


def _push_outbox(host: str, remote_home: str, local_outbox: Path,
                 remote_inbox: str, errors: list[str]) -> int:
    pushed = 0
    for path in sorted(local_outbox.glob("*.json")):
        temp_name = f"{path.name}.part-{os.getpid()}"
        remote_temp = posixpath.join(remote_inbox, temp_name)
        remote_final = posixpath.join(remote_inbox, path.name)
        upload = _scp(host, path, remote_temp)
        if not upload.get("ok"):
            errors.append(f"upload failed for {path.name}: {upload.get('stderr')}")
            continue
        rename = _ssh(host, f'mv -f "{remote_temp}" "{remote_final}"', timeout=20.0)
        if not rename.get("ok"):
            errors.append(f"remote rename failed for {path.name}: {rename.get('stderr')}")
            _ssh(host, f'rm -f "{remote_temp}"', timeout=15.0)
            continue
        try:
            path.unlink()
        except OSError:
            pass
        pushed += 1
    return pushed


def _remote_cycle(host: str, remote_home: str, errors: list[str]) -> dict:
    remote_inbox = posixpath.join(remote_home, REMOTE_INBOX)
    remote_outbox = posixpath.join(remote_home, REMOTE_OUTBOX)
    result = _ssh(
        host,
        f'mkdir -p "{remote_inbox}" "{remote_outbox}"; '
        f'"$HOME/.local/bin/lwc-worker" --json sync cycle '
        f'--inbox "{remote_inbox}" --outbox "{remote_outbox}"', timeout=60.0)
    if not result.get("ok"):
        errors.append(f"remote sync cycle failed: {result.get('stderr') or result.get('stdout')}")
        return result
    data = remote_worker._parse_json(result.get("stdout") or "")
    return data if isinstance(data, dict) else {"raw": result.get("stdout")}


def _pull_outbox(host: str, remote_home: str, local_inbox: Path,
                 errors: list[str]) -> int:
    remote_outbox = posixpath.join(remote_home, REMOTE_OUTBOX)
    listing = _ssh(
        host,
        f'if [ -d "{remote_outbox}" ]; then '
        f'find "{remote_outbox}" -maxdepth 1 -type f -name "*.json" -printf "%f\\n"; fi',
        timeout=20.0)
    if not listing.get("ok"):
        errors.append(f"remote outbox listing failed: {listing.get('stderr')}")
        return 0
    pulled = 0
    for name in sorted({line.strip() for line in (listing.get("stdout") or "").splitlines()
                        if line.strip().endswith(".json")}):
        if "/" in name or "\\" in name or name.startswith("."):
            continue
        remote_file = posixpath.join(remote_outbox, name)
        temp_path = local_inbox / f"{name}.part-{os.getpid()}"
        fetch = _scp_from_remote(host, remote_file, temp_path)
        if not fetch.get("ok"):
            errors.append(f"download failed for {name}: {fetch.get('stderr')}")
            try:
                temp_path.unlink()
            except OSError:
                pass
            continue
        try:
            json.loads(temp_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"downloaded package {name} is not complete JSON: {exc}")
            try:
                temp_path.unlink()
            except OSError:
                pass
            continue
        os.replace(temp_path, local_inbox / name)
        remove = _ssh(host, f'rm -f "{remote_file}"', timeout=20.0)
        if not remove.get("ok"):
            errors.append(f"remote cleanup failed for {name}: {remove.get('stderr')}")
        pulled += 1
    return pulled


def _scp_from_remote(host: str, remote_file: str, local_target: Path,
                     timeout: float = 60.0) -> dict:
    try:
        completed = subprocess_run([
            remote_worker.scp_executable(), "-q", "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=10", f"{host}:{remote_file}", str(local_target)], timeout)
        return {"ok": completed.returncode == 0, "exit_code": completed.returncode,
                "stderr": completed.stderr.strip()}
    except Exception as exc:                  # noqa: BLE001
        return {"ok": False, "exit_code": -1, "stderr": str(exc)}


def sync_once(host: str | None = None) -> dict:
    host = host or remote_worker.DEFAULT_HOST
    local_inbox, local_outbox = _local_folders()
    errors: list[str] = []
    summary: dict = {
        "ok": False, "host": host, "cycle_at": _now(),
        "local_inbox": str(local_inbox), "local_outbox": str(local_outbox),
        "pushed": 0, "pulled": 0, "errors": errors,
    }
    try:
        summary["local_initial"] = sync.sync_cycle(local_inbox, local_outbox)
    except Exception as exc:                  # noqa: BLE001
        errors.append(f"local sync cycle failed: {type(exc).__name__}: {exc}")
        summary["message"] = errors[-1]
        return summary
    remote_home = _remote_home(host)
    if not remote_home:
        errors.append(f"cannot connect to {host} with SSH; local training continues")
        summary["message"] = f"Windows local sync complete; {host} is offline."
        summary["ok"] = not errors
        return summary
    summary["remote_home"] = remote_home
    remote_inbox = posixpath.join(remote_home, REMOTE_INBOX)
    summary["remote_prepare"] = _ssh(
        host, f'mkdir -p "{remote_inbox}" "{posixpath.join(remote_home, REMOTE_OUTBOX)}"',
        timeout=20.0)
    summary["pushed"] = _push_outbox(host, remote_home, local_outbox, remote_inbox, errors)
    summary["remote"] = _remote_cycle(host, remote_home, errors)
    summary["pulled"] = _pull_outbox(host, remote_home, local_inbox, errors)
    try:
        summary["local_final"] = sync.sync_cycle(local_inbox, local_outbox)
    except Exception as exc:                  # noqa: BLE001
        errors.append(f"local final sync cycle failed: {type(exc).__name__}: {exc}")
    summary["ok"] = not errors
    summary["message"] = ("Sync complete." if summary["ok"]
                          else "Sync finished with errors: " + "; ".join(errors[:3]))
    return summary


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--interval", type=float, default=120.0)
    parser.add_argument("--host", default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if not args.watch:
        result = sync_once(args.host)
        if args.json:
            print(json.dumps(result, indent=2, default=str))
        else:
            print(f"WIMBLTON AUTOMATIC SYNC | host={result['host']} | ok={result['ok']} | "
                  f"pushed={result['pushed']} pulled={result['pulled']}")
            if result.get("errors"):
                for error in result["errors"]:
                    print(f"- ERROR: {error}")
        return 0 if result["ok"] else 2
    while True:
        result = sync_once(args.host)
        if args.json:
            print(json.dumps(result, default=str), flush=True)
        else:
            print(f"[{result['cycle_at']}] sync ok={result['ok']} pushed={result['pushed']} "
                  f"pulled={result['pulled']} errors={len(result.get('errors') or [])}",
                  flush=True)
        time.sleep(max(15.0, float(args.interval)))


if __name__ == "__main__":
    raise SystemExit(main())
