"""Command-line entry point for the portable offline Training Worker.

Examples:
    python -m lwc.worker_cli --data-dir ~/.local/share/LocalWarCabinet verify
    python -m lwc.worker_cli authorize --token MY-LOCAL-TOKEN
    python -m lwc.worker_cli run-forever --no-idle --max-cpu 25
    python -m lwc.worker_cli status
    python -m lwc.worker_cli pause | resume | stop | recover

It runs only local files and SQLite. It opens no sockets and installs no
services. The Linux launcher ``lwc-worker`` calls this module.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import maintenance, sync, training, worker_protocol, worker_runtime


def _set_data_dir(value: str | None) -> None:
    if not value:
        return
    path = Path(value).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    os.environ["LWC_DATA_DIR"] = str(path)
    os.environ["LWC_EVIDENCE_DIR"] = str(path / "live_evidence")


def _print(data, as_json: bool = False) -> None:
    if as_json:
        print(json.dumps(data, indent=2, sort_keys=True, default=str))
    else:
        if isinstance(data, str):
            print(data)
        else:
            print(json.dumps(data, indent=2, sort_keys=True, default=str))


def _config(args) -> dict:
    cfg = {
        "train_only_when_idle": not args.no_idle,
        "speed": args.speed,
        "max_cpu_percent": args.max_cpu,
        "max_ram_mb": args.max_ram,
        "max_daily_minutes": args.max_daily,
        "max_iterations_per_run": args.iterations,
        "iteration_sleep_s": args.iteration_sleep,
    }
    if getattr(args, "owner_id", None) is not None:
        cfg["owner_id"] = args.owner_id
    return cfg


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="lwc-worker",
                                     description="Local War Cabinet portable offline Training Worker")
    parser.add_argument("--data-dir", default=None,
                        help="Local data folder (default: platform app data folder).")
    parser.add_argument("--json", action="store_true", help="Print JSON output.")
    sub = parser.add_subparsers(dest="command")
    auth = sub.add_parser("authorize", help="Explicitly authorize this local worker.")
    auth.add_argument("--token", default=None, help="Local authorization token (8+ chars).")
    auth.add_argument("--note", default="", help="Optional local note.")
    sub.add_parser("status", help="Show worker status, resources, sync and recovery state.")
    sub.add_parser("verify", help="Verify the local worker in an isolated temporary folder.")
    start = sub.add_parser("start", help="Start one worker cycle in the background of this process.")
    start.add_argument("--iterations", type=int, default=0, help="0 means run until stopped.")
    start.add_argument("--owner-id", type=int, default=None)
    start.add_argument("--speed", default="accelerated", choices=["normal", "accelerated"])
    start.add_argument("--max-cpu", type=float, default=25.0)
    start.add_argument("--max-ram", type=float, default=300.0)
    start.add_argument("--max-daily", type=float, default=60.0)
    start.add_argument("--iteration-sleep", type=float, default=2.0)
    start.add_argument("--no-idle", action="store_true", help="Do not wait for desktop idle.")
    start.add_argument("--sync-inbox", default=None, help="Local folder for incoming signed packages.")
    start.add_argument("--sync-outbox", default=None, help="Local folder for outgoing signed packages.")
    start.add_argument("--sync-interval", type=float, default=120.0,
                       help="Seconds between automatic local sync folder cycles.")
    start.add_argument("--authorize-token", default=None,
                       help="Authorize and start in one explicit action.")
    run = sub.add_parser("run-forever", help="Start and stay running until stop or SIGTERM.")
    run.add_argument("--iterations", type=int, default=0)
    run.add_argument("--owner-id", type=int, default=None)
    run.add_argument("--speed", default="accelerated", choices=["normal", "accelerated"])
    run.add_argument("--max-cpu", type=float, default=25.0)
    run.add_argument("--max-ram", type=float, default=300.0)
    run.add_argument("--max-daily", type=float, default=60.0)
    run.add_argument("--iteration-sleep", type=float, default=2.0)
    run.add_argument("--no-idle", action="store_true")
    run.add_argument("--sync-inbox", default=None, help="Local folder for incoming signed packages.")
    run.add_argument("--sync-outbox", default=None, help="Local folder for outgoing signed packages.")
    run.add_argument("--sync-interval", type=float, default=120.0)
    run.add_argument("--authorize-token", default=None)
    for name in ("pause", "resume", "stop", "recover"):
        cmd = sub.add_parser(name, help=f"{name.capitalize()} the local Training Worker.")
        if name == "recover":
            cmd.add_argument("--resume", action="store_true",
                             help="Resume interrupted cycles after recovery.")
    sync_cmd = sub.add_parser("sync", help="Manage controlled local exchange packages.")
    sync_sub = sync_cmd.add_subparsers(dest="sync_action")
    sync_sub.add_parser("status", help="Show sync peers, pending packages and findings.")
    ident = sync_sub.add_parser("identity", help="Set the local sync identity and pairing code.")
    ident.add_argument("--peer-id", required=True)
    ident.add_argument("--role", choices=list(sync.ROLES), required=True)
    ident.add_argument("--pairing-code", required=True)
    peer = sync_sub.add_parser("authorize-peer", help="Authorize the other machine.")
    peer.add_argument("--peer-id", required=True)
    peer.add_argument("--role", choices=list(sync.ROLES), required=True)
    peer.add_argument("--pairing-code", required=True)
    peer.add_argument("--note", default="")
    export = sync_sub.add_parser("export", help="Export signed packages to an exchange folder.")
    export.add_argument("--to", required=True)
    export.add_argument("--folder", default=None)
    export.add_argument("--type", dest="package_types", action="append",
                        choices=list(sync.PACKAGE_TYPES))
    export.add_argument("--evidence-id", dest="evidence_ids", type=int, action="append")
    export.add_argument("--changed-only", action="store_true",
                        help="Export only package types whose payload changed.")
    imp = sync_sub.add_parser("import", help="Validate and import pending packages.")
    imp.add_argument("--folder", default=None)
    cycle = sync_sub.add_parser("cycle", help="Import inbox and export changed outbox packages.")
    cycle.add_argument("--inbox", default=None)
    cycle.add_argument("--outbox", default=None)
    cycle.add_argument("--recipient", default=None)
    sync_sub.add_parser("pending", help="List validated lessons awaiting import.")
    retain = sub.add_parser("retention", help="Show or apply retention and archival controls.")
    retain.add_argument("--apply", action="store_true")
    retain.add_argument("--keep-iterations", type=int, default=None)
    retain.add_argument("--keep-campaigns", type=int, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    raw = list(argv if argv is not None else sys.argv[1:])
    # Allow --json at any position for convenient shell use.
    if "--json" in raw:
        raw = [item for item in raw if item != "--json"]
        raw.insert(0, "--json")
    if "--data-dir" in raw:
        index = raw.index("--data-dir")
        if index > 0 and index + 1 < len(raw):
            raw = ["--data-dir", raw[index + 1]] + raw[:index] + raw[index + 2:]
    args = parser.parse_args(raw)
    _set_data_dir(args.data_dir)
    command = args.command or "status"
    try:
        if command == "authorize":
            result = worker_runtime.authorize_worker(args.token, note=args.note)
            _print(result, args.json)
            return 0
        if command == "status":
            status = worker_runtime.worker_status()
            if args.json:
                _print(status, True)
            else:
                print(worker_runtime.worker_text(status))
            return 0
        if command == "verify":
            report = worker_protocol.verify_local_worker()
            if args.json:
                _print(report, True)
            else:
                print(worker_protocol.protocol_text(report))
                print()
                print(worker_runtime.runtime_text(report.get("runtime")))
            return 0 if report.get("passed") else 1
        if command == "start":
            result = worker_runtime.start_worker(
                config=_config(args), owner_id=args.owner_id,
                max_iterations=args.iterations, authorize_token=args.authorize_token,
                sync_inbox=args.sync_inbox, sync_outbox=args.sync_outbox,
                sync_interval=args.sync_interval)
            _print(result, args.json)
            if not args.json and result.get("started"):
                print("Worker runs inside this process now. Use 'status', 'pause', 'resume' "
                      "or 'stop' in another command or process.")
            return 0 if result.get("started") else 2
        if command == "run-forever":
            result = worker_runtime.run_worker_forever(
                config=_config(args), owner_id=args.owner_id,
                authorize_token=args.authorize_token,
                sync_inbox=args.sync_inbox, sync_outbox=args.sync_outbox,
                sync_interval=args.sync_interval)
            _print(result, args.json)
            return 0 if result.get("started") or result.get("stopped") else 2
        if command == "pause":
            result = worker_runtime.pause_worker()
            _print(result, args.json)
            return 0 if result.get("paused") else 2
        if command == "resume":
            result = worker_runtime.resume_worker()
            _print(result, args.json)
            return 0 if result.get("resumed") else 2
        if command == "stop":
            result = worker_runtime.stop_worker()
            _print(result, args.json)
            return 0 if result.get("stopped") else 2
        if command == "recover":
            result = worker_runtime.recover_worker(resume=bool(args.resume))
            _print(result, args.json)
            return 0
        if command == "sync":
            action = getattr(args, "sync_action", None) or "status"
            if action == "identity":
                result = sync.configure_identity(args.peer_id, args.role, args.pairing_code)
                _print(result, args.json)
                return 0
            if action == "authorize-peer":
                result = sync.authorize_peer(args.peer_id, args.role, args.pairing_code,
                                             note=args.note)
                _print(result, args.json)
                return 0
            if action == "export":
                identity = sync.local_identity(create=True)
                if args.changed_only:
                    result = sync.export_changes(args.to, args.folder,
                                                 evidence_ids=args.evidence_ids,
                                                 package_types=args.package_types)
                else:
                    result = sync.export_all(args.to, args.folder,
                                             evidence_ids=args.evidence_ids,
                                             package_types=args.package_types)
                if not args.json:
                    print(sync.sync_text(args.folder))
                    print()
                _print(result, args.json)
                return 0 if result.get("exported") or result.get("unchanged") else 2
            if action == "import":
                result = sync.import_packages(args.folder)
                _print(result, args.json)
                return 0
            if action == "cycle":
                result = sync.sync_cycle(args.inbox, args.outbox, recipient=args.recipient)
                _print(result, args.json)
                return 0
            if action == "pending":
                _print(sync.pending_imports(args.folder), args.json)
                return 0
            status = sync.sync_status(args.folder)
            if args.json:
                _print(status, True)
            else:
                print(sync.sync_text(args.folder))
            return 0
        if command == "retention":
            if args.apply:
                result = maintenance.run_retention(
                    keep_cycle_iterations=args.keep_iterations,
                    keep_campaign_files=args.keep_campaigns)
                _print(result, args.json)
                if not args.json:
                    print()
                    print(maintenance.retention_text(result))
            else:
                status = maintenance.retention_status()
                _print(status if args.json else maintenance.retention_text(status), args.json)
            return 0
        parser.print_help()
        return 1
    except Exception as exc:                  # noqa: BLE001
        if args.json:
            _print({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, True)
        else:
            print(f"Worker command failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
