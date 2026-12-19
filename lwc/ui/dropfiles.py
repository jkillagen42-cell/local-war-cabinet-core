"""Accept files dragged from Windows Explorer onto a Tk window.

Tk has no drag-and-drop of its own. Windows sends WM_DROPFILES to a window that
called DragAcceptFiles. This module hooks the window procedure, reads the dropped
paths and calls your handler. Every step is guarded: if Windows refuses the hook,
the app continues to work and the user browses for files instead.
"""
from __future__ import annotations

import ctypes

try:
    import ctypes.wintypes as wt
    user32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32
    DND_AVAILABLE = True
except (AttributeError, ImportError, OSError):
    wt = None
    user32 = None
    shell32 = None
    DND_AVAILABLE = False

WM_DROPFILES = 0x0233
GWLP_WNDPROC = -4

if DND_AVAILABLE:
    WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    # Explicit signatures keep 64-bit pointers intact. Without them ctypes truncates
    # the old window procedure and the app crashes on the next message.
    user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_void_p]
    user32.SetWindowLongPtrW.restype = ctypes.c_void_p
    user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.CallWindowProcW.restype = ctypes.c_ssize_t
    shell32.DragAcceptFiles.argtypes = [wt.HWND, wt.BOOL]
    shell32.DragQueryFileW.argtypes = [wt.HANDLE, wt.UINT, ctypes.c_wchar_p, wt.UINT]
    shell32.DragQueryFileW.restype = wt.UINT
    shell32.DragFinish.argtypes = [wt.HANDLE]
else:
    WNDPROC = None


class DropTarget:
    """Attach once per window. Keep the object alive for as long as the window."""

    def __init__(self, tk_window, handler):
        self.handler = handler
        self.hwnd = None
        self._old = None
        self._proc = None
        if not DND_AVAILABLE:
            return
        try:
            tk_window.update_idletasks()
            self.hwnd = int(tk_window.winfo_id())
            shell32.DragAcceptFiles(wt.HWND(self.hwnd), True)
            self._proc = WNDPROC(self._window_proc)
            self._old = user32.SetWindowLongPtrW(wt.HWND(self.hwnd), GWLP_WNDPROC,
                                                 ctypes.cast(self._proc, ctypes.c_void_p))
            if not self._old:
                self.hwnd = None
        except Exception:                     # noqa: BLE001 - drag and drop is optional
            self.hwnd = None

    def _window_proc(self, hwnd, msg, wparam, lparam):
        if msg == WM_DROPFILES:
            try:
                paths = self._paths(wparam)
                if paths:
                    self.handler(paths)
            except Exception:                 # noqa: BLE001
                pass
            finally:
                shell32.DragFinish(wt.HANDLE(wparam))
            return 0
        return user32.CallWindowProcW(ctypes.c_void_p(self._old), hwnd, msg, wparam, lparam)

    @staticmethod
    def _paths(handle) -> list[str]:
        count = shell32.DragQueryFileW(wt.HANDLE(handle), 0xFFFFFFFF, None, 0)
        out = []
        for index in range(count):
            length = shell32.DragQueryFileW(wt.HANDLE(handle), index, None, 0)
            buffer = ctypes.create_unicode_buffer(length + 1)
            shell32.DragQueryFileW(wt.HANDLE(handle), index, buffer, length + 1)
            out.append(buffer.value)
        return out
