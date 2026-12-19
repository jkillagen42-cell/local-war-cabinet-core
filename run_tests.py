"""Run every check in the project and print one total.

Usage: python run_tests.py
No test needs a game window. The vision model is not called.
"""
from __future__ import annotations

import gc
import importlib.util
import io
import sys
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FILES = ["tests/test_engine.py", "tests/test_parsing.py",
         "tests/test_capture.py", "tests/test_intel.py",
         "tests/test_app_quality.py", "tests/test_app_intel.py",
         "tests/test_m1.py", "tests/test_phase0.py", "tests/test_live.py",
         "tests/test_phase2.py", "tests/test_phase3.py", "tests/test_phase4.py",
         "tests/test_workspace.py", "tests/test_command_center.py",
         "tests/test_military_intel.py", "tests/test_army_detail.py",
         "tests/test_geography.py", "tests/test_economy.py",
         "tests/test_strategy.py", "tests/test_training.py",
         "tests/test_autonomous.py", "tests/test_worker.py",
         "tests/test_hidden_subprocess.py", "tests/test_collection.py",
         "tests/test_api.py", "tests/test_workspace_api.py",
         "tests/test_adapter.py", "tests/test_cycle.py"]


def main() -> int:
    total = passed = 0
    details = []
    for name in FILES:
        path = ROOT / name
        spec = importlib.util.spec_from_file_location(path.stem, path)
        module = importlib.util.module_from_spec(spec)
        buffer = io.StringIO()
        try:
            with redirect_stdout(buffer):
                spec.loader.exec_module(module)
                code = module.main()
        except SystemExit as exc:
            code = int(exc.code or 0)
        # Collect destroyed Tk objects on the main thread before later tests use workers.
        gc.collect()
        output = buffer.getvalue().strip().splitlines()
        summary = next((line for line in reversed(output) if "checks passed" in line), "0/0 checks passed")
        count, rest = summary.split(" checks passed")[0].split("/")
        passed += int(count)
        total += int(rest)
        status = "PASS" if code == 0 else "FAIL"
        details.append(f"{status}  {name:<30} {summary.strip()}")
        if code != 0:
            for line in output:
                details.append("      " + line)
    print("\n".join(details))
    print(f"\nTOTAL {passed}/{total} checks passed")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
