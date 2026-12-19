"""Checks for window enumeration and the change detector used by monitoring."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image, ImageDraw  # noqa: E402

from lwc import capture  # noqa: E402


def _screen(colour, box=None):
    image = Image.new("RGB", (320, 180), colour)
    if box:
        draw = ImageDraw.Draw(image)
        draw.rectangle(box, fill=(240, 240, 240))
    return image


def test_windows_are_listed():
    windows = capture.list_windows()
    assert isinstance(windows, list)
    assert windows, "at least one visible window should be found while the desktop runs"
    assert all(w.size[0] > 0 and w.size[1] > 0 for w in windows)


def test_fingerprint_is_stable_for_same_picture():
    a = capture.fingerprint(_screen((30, 40, 50)))
    b = capture.fingerprint(_screen((30, 40, 50)))
    assert capture.difference(a, b) == 0.0


def test_change_is_detected():
    calm = capture.fingerprint(_screen((30, 40, 50)))
    busy = capture.fingerprint(_screen((30, 40, 50), box=(40, 40, 260, 150)))
    assert capture.difference(calm, busy) > 8, "a new panel must count as a change"


def test_small_noise_is_not_a_change():
    calm = capture.fingerprint(_screen((30, 40, 50)))
    noisy = capture.fingerprint(_screen((33, 42, 52)))
    assert capture.difference(calm, noisy) < 8, "small colour drift must not trigger the model"


def test_cache_decision():
    calm = capture.fingerprint(_screen((30, 40, 50)))
    same = capture.fingerprint(_screen((30, 40, 50)))
    busy = capture.fingerprint(_screen((30, 40, 50), box=(40, 40, 260, 150)))
    assert capture.should_reuse_cache(calm, same, 8, 10, 90) is True
    assert capture.should_reuse_cache(calm, busy, 8, 10, 90) is False, "a change must force a new read"
    assert capture.should_reuse_cache(calm, same, 8, 999, 90) is False, "an old answer must expire"
    assert capture.should_reuse_cache(b"", same, 8, 1, 90) is False, "no previous capture means no cache"


def main() -> int:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_")]
    failures = 0
    for test in tests:
        try:
            test()
            print(f"PASS {test.__name__}")
        except AssertionError as exc:
            failures += 1
            print(f"FAIL {test.__name__}: {exc}")
        except Exception as exc:                              # noqa: BLE001
            failures += 1
            print(f"ERROR {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"\n{len(tests) - failures}/{len(tests)} checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
