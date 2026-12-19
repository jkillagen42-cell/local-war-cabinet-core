"""Windows-side management of the authenticated Linux Training Worker on Wimblton.

This module uses the existing Windows OpenSSH client and the configured
``Wimblton`` host entry. It sends only fixed worker control commands over SSH.
It never copies or executes code from the remote computer. Knowledge moves as
signed sync packages through ``scripts/wimblton_sync.py``.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

DEFAULT_HOST = os.environ.get("LWC_WIMBLTON_HOST", "Wimblton")
REMOTE_LAUNCHER = "$HOME/.local/bin/lwc-worker"
REMOTE_SERVICE = "lwc-worker.service"
WINDOWS_SSH = Path("C:/Windows/System32/OpenSSH/ssh.exe")
WINDOWS_SCP = Path("C:/Windows/System32/OpenSSH/scp.exe")


def ssh_executable() -> str:
    configured = os.environ.get("LWC_SSH_EXE")
    if configured and Path(configured).exists():
        return configured
    if os.name == "nt" and WINDOWS_SSH.exists():
        return str(WINDOWS_SSH)
    return shutil.which("ssh") or "ssh"


def scp_executable() -> str:
    configured = os.environ.get("LWC_SCP_EXE")
    if configured and Path(configured).exists():
        return configured
    if os.name == "nt" and WINDOWS_SCP.exists():
        return str(WINDOWS_SCP)
    return shutil.which("scp") or "scp"


def _ssh_base(host: str) -> list[str]:
    return [ssh_executable(), "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host]


def run_ssh(host: str, command: str, timeout: float = 45.0) -> dict:
    """Run one fixed remote command. Never raises for network failures."""
    try:
        completed = subprocess.run(_ssh_base(host) + [command], capture_output=True,
                                   text=True, timeout=timeout, encoding="utf-8",
                                   errors="replace")
        return {"ok": completed.returncode == 0, "exit_code": completed.returncode,
                "stdout": completed.stdout.strip(), "stderr": completed.stderr.strip()}
    except subprocess.TimeoutExpired:
        return {"ok": False, "exit_code": -1, "stdout": "",
                "stderr": f"SSH command timed out after {timeout:.0f}s"}
    except OSError as exc:
        return {"ok": False, "exit_code": -1, "stdout": "", "stderr": str(exc)}


def _parse_json(text: str):
    text = (text or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # The launcher may print a short line before JSON; try the last JSON object.
    for index, char in enumerate(text):
        if char == "{":
            try:
                return json.loads(text[index:])
            except json.JSONDecodeError:
                continue
    return None


def remote_command(action: str) -> str:
    """Return the fixed shell command for a remote worker control action."""
    launcher = REMOTE_LAUNCHER
    service = REMOTE_SERVICE
    if action == "status":
        return f'{launcher} --json status'
    if action == "verify":
        return f'{launcher} --json verify'
    if action == "start":
        return (f'systemctl --user start {service}; sleep 1; '
                f'{launcher} --json status')
    if action == "pause":
        return f'{launcher} --json pause'
    if action == "resume":
        return f'{launcher} --json resume'
    if action == "stop":
        return f'{launcher} --json stop; systemctl --user stop {service}'
    if action == "recover":
        return (f'systemctl --user stop {service}; '
                f'{launcher} --json recover --resume; '
                f'systemctl --user start {service}; sleep 1; '
                f'{launcher} --json status')
    if action == "retention":
        return f'{launcher} --json retention --apply'
    if action == "sync":
        return (f'{launcher} --json sync cycle --inbox '
                f'"$HOME/.local/share/LocalWarCabinet/academy/sync/inbox" '
                f'--outbox "$HOME/.local/share/LocalWarCabinet/academy/sync/outbox"')
    raise ValueError(f"Unknown remote worker action: {action}")


def run_remote_action(action: str, host: str | None = None, runner=None,
                      timeout: float = 45.0) -> dict:
    """Run one remote action and parse its JSON result when present."""
    host = host or DEFAULT_HOST
    command = remote_command(action)
    result = runner(host, command, timeout) if runner else run_ssh(host, command, timeout)
    result = dict(result)
    result.update({"host": host, "action": action, "command": command})
    parsed = _parse_json(result.get("stdout") or "")
    if parsed is not None:
        result["data"] = parsed
    result["ok"] = bool(result.get("ok"))
    if not result["ok"] and result.get("stderr"):
        result["message"] = result["stderr"][:300]
    else:
        result["message"] = f"Remote worker action '{action}' completed."
    return result


def remote_worker_status(host: str | None = None, runner=None) -> dict:
    return run_remote_action("status", host=host, runner=runner)


def remote_worker_action(action: str, host: str | None = None, runner=None) -> dict:
    action = str(action or "").lower()
    if action == "sync":
        return sync_now(host=host)
    return run_remote_action(action, host=host, runner=runner)


def remote_worker_text(result: dict | None) -> str:
    data = result or {}
    phone = data.get("data") or {}
    lines = ["WIMBLTON REMOTE TRAINING WORKER (WINDOWS-SIDE CONTROL)",
             f"Host: {data.get('host') or DEFAULT_HOST} | Last action: "
             f"{data.get('action') or 'none'} | Result: {'OK' if data.get('ok') else 'FAILED'}"]
    if phone:
        cycle = phone.get("cycle") or {}
        resources = phone.get("resources") or {}
        metrics = phone.get("metrics") or {}
        lines.extend([
            f"Availability: {phone.get('availability')} | Worker status: {phone.get('status')} | "
            f"Authorized: {'YES' if phone.get('authorized') else 'NO'} | "
            f"Platform: {phone.get('platform')} | Host name: {phone.get('host')}",
            f"Training: cycle #{cycle.get('id') or '-'} status={cycle.get('status') or 'idle'} | "
            f"iterations={cycle.get('iterations', 0)} | checkpoints={cycle.get('checkpoints', 0)}",
            f"Resources: CPU {metrics.get('avg_cpu_percent_of_total', 0)}% of total system | "
            f"RAM {resources.get('ram_mb')} MB | GPU models loaded: "
            f"{(resources.get('gpu') or {}).get('models_loaded')}",
            f"Sync: last import {phone.get('last_import_at') or 'never'} | last export "
            f"{phone.get('last_export_at') or 'never'} | awaiting lessons "
            f"{phone.get('validated_lessons_awaiting_import', 0)} | "
            f"sync error {phone.get('last_sync_error') or 'none'}",
            f"Recovery: {phone.get('recovery') or {}} | errors: "
            f"{'; '.join(str(item) for item in phone.get('errors') or []) or 'none'}",
        ])
    if not data.get("ok"):
        lines.append(f"Error: {data.get('message') or data.get('stderr') or 'remote call failed'}")
    return "\n".join(lines)


def sync_now(host: str | None = None, timeout: float = 120.0) -> dict:
    """Run one authenticated Windows <-> Wimblton package sync cycle."""
    host = host or DEFAULT_HOST
    script = Path(__file__).resolve().parents[1] / "scripts" / "wimblton_sync.py"
    if not script.is_file():
        return {"ok": False, "host": host, "action": "sync", "exit_code": -1,
                "message": f"Sync script not found: {script}"}
    try:
        completed = subprocess.run(
            [sys.executable, str(script), "--once", "--json", "--host", host],
            capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return {"ok": False, "host": host, "action": "sync", "exit_code": -1,
                "message": f"Sync timed out after {timeout:.0f}s"}
    except OSError as exc:
        return {"ok": False, "host": host, "action": "sync", "exit_code": -1,
                "message": str(exc)}
    parsed = _parse_json(completed.stdout) or {}
    parsed = dict(parsed) if isinstance(parsed, dict) else {}
    parsed.setdefault("host", host)
    parsed["action"] = "sync"
    parsed["ok"] = bool(completed.returncode == 0 and parsed.get("ok"))
    parsed["exit_code"] = completed.returncode
    if not parsed["ok"]:
        parsed["message"] = (parsed.get("message") or completed.stderr.strip()
                             or completed.stdout.strip() or "Sync failed")[:300]
    else:
        parsed["message"] = (f"Sync complete: pushed {parsed.get('pushed', 0)} package(s), "
                             f"pulled {parsed.get('pulled', 0)} package(s).")
    return parsed
