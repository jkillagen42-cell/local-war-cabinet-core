"""Portable resource monitoring for Windows and Linux training workers.

CPU-first by design: optional GPU detection only reports whether a GPU and
``nvidia-smi`` exist. It never loads a GPU model. Linux idle detection uses
local desktop tools (xprintidle, GNOME/Mutter D-Bus); it never opens a network
connection and never changes system configuration.
"""
from __future__ import annotations

import ctypes
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import reliability

_LAST_SYSTEM = {"cpu_total": None, "cpu_idle": None, "time": None}
_IDLE_CACHE = {"value": None, "source": "not checked", "at": 0.0}


def _now() -> float:
    return time.monotonic()


def linux_idle_seconds() -> tuple[float | None, str]:
    """Return desktop idle seconds on Linux, or (None, reason). No network."""
    if not sys.platform.startswith("linux"):
        return None, "not Linux"
    env = dict(os.environ)
    if not env.get("DISPLAY") and not env.get("WAYLAND_DISPLAY"):
        return None, "no desktop display session (DISPLAY/WAYLAND_DISPLAY missing)"
    if shutil.which("xprintidle"):
        try:
            run = subprocess.run(["xprintidle"], capture_output=True, text=True,
                                 timeout=2.0, env=env)
            if run.returncode == 0 and run.stdout.strip().isdigit():
                return int(run.stdout.strip()) / 1000.0, "xprintidle"
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    # GNOME/Mutter idle monitor (Zorin OS desktop family).
    if shutil.which("gdbus"):
        try:
            run = subprocess.run(
                ["gdbus", "call", "--session", "--dest", "org.gnome.Mutter.IdleMonitor",
                 "--object-path", "/org/gnome/Mutter/IdleMonitor/Core",
                 "--method", "org.gnome.Mutter.IdleMonitor.GetIdletime"],
                capture_output=True, text=True, timeout=2.0, env=env)
            if run.returncode == 0:
                match = re.search(r"(\d+)\s*,?\s*\)", run.stdout)
                if match:
                    return int(match.group(1)) / 1000.0, "gnome-mutter-idle-monitor"
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    if shutil.which("dbus-send"):
        try:
            run = subprocess.run(
                ["dbus-send", "--session", "--print-reply",
                 "--dest=org.gnome.ScreenSaver", "/org/gnome/ScreenSaver",
                 "org.gnome.ScreenSaver.GetActiveTime"],
                capture_output=True, text=True, timeout=2.0, env=env)
            if run.returncode == 0:
                lines = [line.strip() for line in run.stdout.splitlines() if line.strip().isdigit()]
                if lines:
                    return float(lines[-1]), "gnome-screensaver-active-time"
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    return None, "no Linux idle source found (install xprintidle or use a GNOME-compatible desktop)"


def platform_idle_seconds(use_cache: bool = True) -> tuple[float | None, str]:
    """Idle seconds on the current platform with the measurement source."""
    if sys.platform.startswith("linux"):
        if use_cache and _IDLE_CACHE["at"] and _now() - _IDLE_CACHE["at"] < 1.0:
            return _IDLE_CACHE["value"], _IDLE_CACHE["source"]
        value, source = linux_idle_seconds()
        _IDLE_CACHE.update({"value": value, "source": source, "at": _now()})
        return value, source
    if os.name == "nt":
        try:
            from . import autonomous
            value = autonomous._idle_seconds_windows()
            return value, "Windows GetLastInputInfo"
        except Exception as exc:              # noqa: BLE001
            return None, f"Windows idle unavailable: {exc}"
    return None, f"idle source unavailable on platform {sys.platform}"


def cpu_seconds() -> float:
    stats = reliability.process_stats() or {}
    try:
        return float(stats.get("cpu_seconds") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def system_cpu_percent() -> dict:
    """Short one-shot system CPU percentage from /proc/stat when available."""
    out = {"percent": None, "source": "unavailable", "load_average": None}
    try:
        load = os.getloadavg()
        out["load_average"] = [round(value, 2) for value in load]
    except (AttributeError, OSError):
        pass
    if sys.platform.startswith("linux") and Path("/proc/stat").exists():
        try:
            first = Path("/proc/stat").read_text(encoding="utf-8").splitlines()[0].split()
            values = [int(value) for value in first[1:]]
            total = sum(values)
            idle = values[3] + (values[4] if len(values) > 4 else 0)
            previous = _LAST_SYSTEM.get("cpu_total")
            if previous is not None:
                total_delta = total - previous
                idle_delta = idle - _LAST_SYSTEM["cpu_idle"]
                if total_delta > 0:
                    out["percent"] = round(max(0.0, min(100.0, 100.0 * (1.0 - idle_delta / total_delta))), 1)
                    out["source"] = "/proc/stat delta"
            _LAST_SYSTEM.update({"cpu_total": total, "cpu_idle": idle, "time": _now()})
            if out["percent"] is None and out["load_average"]:
                cpus = os.cpu_count() or 1
                out["percent"] = round(min(100.0, out["load_average"][0] / cpus * 100.0), 1)
                out["source"] = "load average estimate"
        except (OSError, ValueError, IndexError):
            pass
    elif out["load_average"]:
        cpus = os.cpu_count() or 1
        out["percent"] = round(min(100.0, out["load_average"][0] / cpus * 100.0), 1)
        out["source"] = "load average estimate"
    return out


def process_priority() -> dict:
    """Read the current process priority. Never raises."""
    out = {"priority": None, "nice": None, "source": "unavailable"}
    if os.name == "nt":
        try:
            kernel32 = ctypes.windll.kernel32
            value = kernel32.GetPriorityClass(kernel32.GetCurrentProcess())
            names = {0x40: "idle", 0x4000: "below_normal", 0x20: "normal",
                     0x8000: "above_normal", 0x80: "high"}
            out.update({"priority": names.get(int(value), hex(int(value))),
                        "source": "Windows GetPriorityClass"})
        except Exception:                     # noqa: BLE001
            pass
        return out
    try:
        nice = os.getpriority(os.PRIO_PROCESS, 0)
        out.update({"nice": int(nice), "priority": f"nice {nice}", "source": "os.getpriority"})
    except (AttributeError, OSError):
        pass
    return out


def set_low_priority(nice_increment: int = 10) -> dict:
    """Request below-normal priority for the current process on Linux/Windows."""
    before = process_priority()
    changed = False
    message = ""
    if os.name == "nt":
        try:
            # BELOW_NORMAL_PRIORITY_CLASS = 0x4000
            kernel32 = ctypes.windll.kernel32
            changed = bool(kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), 0x4000))
            message = "Windows process set below normal" if changed else "SetPriorityClass failed"
        except Exception as exc:              # noqa: BLE001
            message = str(exc)
    else:
        try:
            increment = max(0, min(19, int(nice_increment)))
            current = os.getpriority(os.PRIO_PROCESS, 0)
            if current < 19 and increment:
                os.nice(increment)
            changed = os.getpriority(os.PRIO_PROCESS, 0) >= current
            message = f"nice {current} -> {os.getpriority(os.PRIO_PROCESS, 0)}"
        except Exception as exc:              # noqa: BLE001
            message = str(exc)
    return {"changed": changed, "before": before, "after": process_priority(), "message": message}


def gpu_availability() -> dict:
    """Optional one-shot GPU presence check. Never loads a GPU model."""
    result = {
        "available": False, "gpu": None, "memory_total_mb": None, "driver": None,
        "source": "nvidia-smi", "models_loaded": False, "cpu_first": True,
        "note": "Detection only. Training uses the CPU and loads no GPU model.",
    }
    if str(os.environ.get("LWC_DISABLE_GPU", "")).strip().lower() in ("1", "true", "yes", "on"):
        result["gpu_inference"] = "disabled"
        result["note"] = ("GPU inference is disabled by LWC_DISABLE_GPU. "
                          "Training uses the CPU and loads no GPU model.")
        return result
    executable = shutil.which("nvidia-smi")
    if not executable:
        result["note"] += " nvidia-smi is not installed or not on PATH."
        return result
    try:
        run = subprocess.run(
            [executable, "--query-gpu=name,memory.total,driver_version",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=4.0)
        if run.returncode == 0 and run.stdout.strip():
            parts = [part.strip() for part in run.stdout.strip().splitlines()[0].split(",")]
            result["available"] = True
            if parts:
                result["gpu"] = parts[0]
            if len(parts) > 1:
                try:
                    result["memory_total_mb"] = int(float(parts[1]))
                except ValueError:
                    pass
            if len(parts) > 2:
                result["driver"] = parts[2]
            result["note"] = ("GPU detected for optional future use. No GPU model is loaded; "
                              "simulation remains CPU-first.")
        else:
            result["note"] = "GPU query returned no data. CPU training continues normally."
    except (OSError, subprocess.SubprocessError) as exc:
        result["note"] = f"GPU detection unavailable: {exc}. CPU training continues normally."
    return result


def resource_snapshot(idle_threshold: float | None = None) -> dict:
    """Combined, read-only resource and health snapshot for a worker."""
    stats = dict(reliability.process_stats() or {})
    idle_value, idle_source = platform_idle_seconds()
    gpu = gpu_availability()
    system = system_cpu_percent()
    ram_mb = stats.get("working_set_mb")
    cpu_s = stats.get("cpu_seconds")
    warnings = []
    if ram_mb is None:
        warnings.append("RAM measurement unavailable")
    if cpu_s is None:
        warnings.append("CPU measurement unavailable")
    if idle_value is None and idle_threshold is not None:
        warnings.append(f"Idle detection unavailable: {idle_source}")
    return {
        "platform": sys.platform, "os": platform.platform(), "host": platform.node(),
        "cpu_first": True, "gpu_models_loaded": False,
        "cpu_seconds": cpu_s, "working_set_mb": ram_mb,
        "peak_working_set_mb": stats.get("peak_working_set_mb"),
        "cpu_percent_system": system.get("percent"), "cpu_source": system.get("source"),
        "load_average": system.get("load_average"), "threads": stats.get("threads"),
        "measurement": stats.get("measurement"),
        "ram_mb": ram_mb, "idle_seconds": idle_value, "idle_source": idle_source,
        "idle_measurable": idle_value is not None,
        "priority": process_priority(), "gpu": gpu,
        "warnings": warnings, "healthy": len(warnings) == 0 or idle_threshold is None,
        "read_only": True, "network_used": False,
    }


def health_check(config: dict | None = None, heartbeat_age_s: float | None = None) -> dict:
    """Worker health from measured resources, heartbeat age and guard limits."""
    config = config or {}
    snapshot = resource_snapshot(float(config.get("idle_seconds") or 0)
                                 if config.get("train_only_when_idle") else None)
    issues = list(snapshot.get("warnings") or [])
    ram = snapshot.get("ram_mb")
    max_ram = config.get("max_ram_mb")
    if ram is not None and max_ram is not None and float(ram) > float(max_ram):
        issues.append(f"RAM {ram} MB is above the limit {max_ram} MB (worker waits)")
    if heartbeat_age_s is not None and heartbeat_age_s > 120.0:
        issues.append(f"Worker heartbeat is stale ({heartbeat_age_s:.0f}s)")
    snapshot["heartbeat_age_s"] = None if heartbeat_age_s is None else round(float(heartbeat_age_s), 1)
    snapshot["issues"] = issues
    snapshot["status"] = "degraded" if issues else "healthy"
    snapshot["healthy"] = not issues
    return snapshot
