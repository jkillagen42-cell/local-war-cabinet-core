"""Build and locally verify the portable Linux Training Worker package.

Creates a self-contained tar.gz with the Local War Cabinet Python modules, a
simple ``lwc-worker`` launcher, install notes and a manifest with checksums.
No network, cloud service, installer or system service is used. Deployment to
Wimblton is not performed; the script only builds and verifies locally.

Usage:
    python scripts/build_linux_worker_package.py
    python scripts/build_linux_worker_package.py --verify-only dist/<package>.tar.gz
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PACKAGE_PREFIX = "lwc-worker-linux"
INCLUDE_DIRS = ("lwc",)
INCLUDE_FILES = ("README.md", "requirements.txt", "run_tests.py")
LAUNCHER = """#!/usr/bin/env bash
# Local War Cabinet portable Training Worker launcher (user-run only).
# Installs no service and changes no system configuration.
set -euo pipefail
HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
export LWC_DATA_DIR="${LWC_DATA_DIR:-$HOME/.local/share/LocalWarCabinet}"
export PYTHONPATH="$HERE${PYTHONPATH:+:$PYTHONPATH}"
exec "${PYTHON:-python3}" -m lwc.worker_cli --data-dir "$LWC_DATA_DIR" "$@"
"""

INSTALL_TEXT = """LOCAL WAR CABINET - PORTABLE LINUX TRAINING WORKER
==================================================
This package is for the Zorin OS computer named Wimblton. It is not installed
automatically and no system service or system setting is changed.

Requirements
- Linux (Zorin OS) with Python 3.10 or newer. Standard library only.
- Optional local idle tools: xprintidle or GNOME/Mutter D-Bus tools.
- Optional GPU detection uses nvidia-smi if present. No GPU model is loaded.

Steps (run by you on Wimblton)
1. Extract the package to a folder you own:
       tar -xzf lwc-worker-linux-<version>.tar.gz
       cd lwc-worker-linux-<version>
2. Verify the worker locally in an isolated temporary data folder:
       ./lwc-worker verify
3. Authorize this worker explicitly (keep the token local):
       ./lwc-worker authorize --token YOUR-LOCAL-TOKEN
4. Check resources, sync state and status:
       ./lwc-worker status
5. Start persistent offline training:
       ./lwc-worker --data-dir "$HOME/.local/share/LocalWarCabinet" run-forever --no-idle --max-cpu 25
   Use Ctrl+C or SIGTERM for a clean shutdown. Checkpoints are saved every iteration.
   Idle-only mode works when xprintidle or GNOME/Mutter idle D-Bus is available:
       ./lwc-worker --data-dir "$HOME/.local/share/LocalWarCabinet" run-forever --max-cpu 25
6. To synchronize with the Windows Campaign Advisor, use a local-network shared
   folder that you choose. Both machines must configure an identity and
   explicitly authorize each other with the same pairing code:
       ./lwc-worker sync identity --peer-id linux-wimblton --role training_worker --pairing-code YOUR-CODE
       ./lwc-worker sync authorize-peer --peer-id windows-advisor --role campaign_advisor --pairing-code YOUR-CODE
   Then place packages in the shared folder and import:
       ./lwc-worker sync export --to windows-advisor --folder /path/to/shared-folder
       ./lwc-worker sync import --folder /path/to/shared-folder

Security
- No network service, port or public endpoint is opened.
- No writable SQLite database is shared over the network.
- Received packages are signature-checked and checksum-checked.
- Received scripts or code are never executed.
- Only validated strategic lessons can enter trusted Campaign Advisor knowledge.
- Existing Linux projects, services and system settings are left unchanged.

Data
- Default live data: ~/.local/share/LocalWarCabinet (override with --data-dir or LWC_DATA_DIR).
- Archive and retention: ./lwc-worker retention --apply
"""


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _add_bytes(tar: tarfile.TarFile, name: str, data: bytes, mode: int = 0o644) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = mode
    info.mtime = 0
    info.uid = 0
    info.gid = 0
    info.uname = "root"
    info.gname = "root"
    tar.addfile(info, io.BytesIO(data))


def collect_files() -> list[tuple[str, Path]]:
    files: list[tuple[str, Path]] = []
    for dirname in INCLUDE_DIRS:
        base = ROOT / dirname
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            if "__pycache__" in path.parts or path.suffix in (".pyc", ".pyo"):
                continue
            rel = path.relative_to(ROOT).as_posix()
            files.append((rel, path))
    for name in INCLUDE_FILES:
        candidate = ROOT / name
        if candidate.is_file():
            files.append((name, candidate))
    return files


def build_package(output_dir: Path | None = None) -> dict:
    import lwc.worker_protocol as protocol
    version = protocol.CANONICAL_VERSION
    base_name = f"{PACKAGE_PREFIX}-{version}"
    target_dir = Path(output_dir) if output_dir else ROOT / "dist"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{base_name}.tar.gz"
    files = collect_files()
    manifest_files = []
    temp = target_dir / (target.name + ".part")
    with tarfile.open(temp, "w:gz", format=tarfile.PAX_FORMAT) as tar:
        for rel, path in files:
            data = path.read_bytes()
            arcname = f"{base_name}/{rel}"
            _add_bytes(tar, arcname, data, 0o755 if rel.endswith(".sh") else 0o644)
            manifest_files.append({"path": rel, "bytes": len(data),
                                   "sha256": hashlib.sha256(data).hexdigest()})
        manifest = {
            "kind": "lwc_linux_worker_package", "package_name": base_name,
            "canonical_version": version,
            "knowledge_format_version": protocol.KNOWLEDGE_FORMAT_VERSION,
            "protocol_version": protocol.PROTOCOL_VERSION,
            "target_machine": protocol.TARGET_LINUX_MACHINE,
            "built_at": _now(), "files": manifest_files, "file_count": len(manifest_files),
            "launcher": "lwc-worker", "installer": "none (manual extract)",
            "system_changes": False, "service_installed": False, "remote_deployed": False,
            "network_used": False,
        }
        manifest_bytes = json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8")
        _add_bytes(tar, f"{base_name}/manifest.json", manifest_bytes)
        _add_bytes(tar, f"{base_name}/lwc-worker", LAUNCHER.encode("utf-8"), 0o755)
        _add_bytes(tar, f"{base_name}/INSTALL_LINUX.txt", INSTALL_TEXT.encode("utf-8"), 0o644)
    os.replace(temp, target)
    digest = _sha256_file(target)
    (target_dir / f"{base_name}.tar.gz.sha256").write_text(
        f"{digest}  {target.name}\n", encoding="utf-8")
    return {
        "built": True, "package": str(target), "package_name": target.name,
        "bytes": target.stat().st_size, "sha256": digest, "file_count": len(files) + 3,
        "launcher": "lwc-worker", "manifest": str(target_dir / f"{base_name}.manifest.json"),
        "remote_deployed": False, "system_changes": False, "no_network": True,
    }


def verify_package(package_path: str | Path, run_smoke: bool = True) -> dict:
    """Extract safely to a temp folder and verify manifest, launcher and worker."""
    import lwc.worker_protocol as protocol
    target = Path(package_path)
    checks = []

    def check(name: str, condition: bool, detail: str = ""):
        checks.append({"name": name, "passed": bool(condition), "detail": detail})

    check("package file exists", target.is_file())
    if not target.is_file():
        return {"passed": False, "checks": checks, "package": str(target)}
    checksum_path = target.with_name(target.name + ".sha256")
    if checksum_path.exists():
        expected = checksum_path.read_text(encoding="utf-8").split()[0]
        check("package SHA-256 matches sidecar file", _sha256_file(target) == expected)
    else:
        check("package SHA-256 sidecar exists", False)
    temp = Path(tempfile.mkdtemp(prefix="lwc_linux_package_verify_"))
    try:
        unsafe = []
        entries = []
        launcher_mode = 0
        with tarfile.open(target, "r:gz") as tar:
            for member in tar.getmembers():
                name = member.name.replace("\\", "/")
                if (member.name.startswith("/") or ".." in Path(name).parts
                        or (member.issym() or member.islnk() or member.isdev())):
                    unsafe.append(name)
                if name.endswith("/lwc-worker"):
                    launcher_mode = int(member.mode)
                entries.append(member)
            check("archive has no absolute paths, links or traversal entries", not unsafe,
                  str(unsafe[:5]))
            if not unsafe:
                tar.extractall(temp, filter="data")
        top = next((folder for folder in temp.iterdir() if folder.is_dir()), None)
        check("package has one top-level folder", top is not None)
        if top is not None:
            manifest_path = top / "manifest.json"
            check("manifest exists", manifest_path.is_file())
            manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
            mismatched = []
            for item in manifest.get("files") or []:
                path = top / item["path"]
                if not path.is_file() or _sha256_file(path) != item["sha256"]:
                    mismatched.append(item["path"])
            check("every manifest file checksum matches", not mismatched, str(mismatched[:5]))
            check("canonical version and knowledge format are pinned",
                  manifest.get("canonical_version") == protocol.CANONICAL_VERSION
                  and manifest.get("knowledge_format_version") == protocol.KNOWLEDGE_FORMAT_VERSION)
            check("launcher exists and is executable",
                  (top / "lwc-worker").is_file()
                  and bool(launcher_mode & stat.S_IXUSR))
            check("launcher installs no service and no system changes",
                  "systemctl" not in LAUNCHER and "sudo" not in LAUNCHER
                  and manifest.get("service_installed") is False
                  and manifest.get("system_changes") is False)
            check("installation notes exist", (top / "INSTALL_LINUX.txt").is_file())
            if run_smoke:
                data_dir = temp / "worker_data"
                env = dict(os.environ)
                env.update({"LWC_DATA_DIR": str(data_dir),
                            "LWC_EVIDENCE_DIR": str(data_dir / "live_evidence"),
                            "PYTHONPATH": str(top)})
                env.pop("PYTHONHOME", None)
                run = subprocess.run(
                    [sys.executable, "-m", "lwc.worker_cli", "verify"],
                    cwd=str(top), env=env, capture_output=True, text=True, timeout=180)
                check("extracted package runs local worker verification",
                      run.returncode == 0 and "Overall local verification: PASS" in run.stdout,
                      (run.stdout + run.stderr)[-500:])
                # Verify no network imports in new worker and sync modules.
                banned = ("import socket", "import requests", "import urllib", "http.client",
                          "websocket", "import paramiko", "import ftplib")
                offenders = []
                for rel in ("lwc/worker_protocol.py", "lwc/worker_runtime.py", "lwc/sync.py",
                            "lwc/worker_cli.py", "lwc/resource_monitor.py"):
                    text = (top / rel).read_text(encoding="utf-8") if (top / rel).exists() else ""
                    if any(token in text for token in banned):
                        offenders.append(rel)
                check("worker and sync modules contain no network client or server code",
                      not offenders, str(offenders))
        passed = all(item["passed"] for item in checks)
        return {"passed": passed, "checks": checks, "package": str(target),
                "sha256": _sha256_file(target), "bytes": target.stat().st_size,
                "remote_deployed": False, "system_changes": False,
                "note": ("Verified locally by extracting to a temporary folder. "
                         "No deployment or system change was made.")}
    finally:
        shutil.rmtree(temp, ignore_errors=True)


def verify_text(report: dict) -> str:
    lines = ["LINUX TRAINING WORKER PACKAGE VERIFICATION (LOCAL ONLY)",
             f"Package: {report.get('package')}",
             f"SHA-256: {report.get('sha256')} | bytes: {report.get('bytes')}",
             f"Remote deployed: NO | System changes: NO"]
    for item in report.get("checks") or []:
        lines.append(f"- [{'PASS' if item['passed'] else 'FAIL'}] {item['name']}"
                     + (f" :: {item.get('detail')}" if item.get("detail") and not item["passed"] else ""))
    lines.append(f"Overall package verification: {'PASS' if report.get('passed') else 'FAIL'}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", default=None)
    parser.add_argument("--verify-only", default=None)
    parser.add_argument("--no-smoke", action="store_true")
    args = parser.parse_args(argv)
    if args.verify_only:
        report = verify_package(args.verify_only, run_smoke=not args.no_smoke)
        print(verify_text(report))
        return 0 if report["passed"] else 1
    built = build_package(Path(args.output_dir) if args.output_dir else None)
    report = verify_package(built["package"], run_smoke=not args.no_smoke)
    output = {"build": built, "verification": report}
    manifest_target = Path(built["manifest"])
    manifest_target.write_text(json.dumps(output, indent=2, sort_keys=True, default=str),
                               encoding="utf-8")
    print(verify_text(report))
    print(f"Built package: {built['package']} ({built['bytes']} bytes, {built['file_count']} files)")
    print(f"Manifest report: {manifest_target}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
