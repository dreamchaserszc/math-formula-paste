"""Window-Bound Active Word / WPS Cursor Style Probe & Direct COM Paste Helper.

Fixes:
  - WIN-01: Uses full 24-byte x64 / 16-byte x86 ABI-verified VARIANT from winapi.py.
  - WIN-04: Binds directly to the exact foreground document window via AccessibleObjectFromWindow
    (OBJID_NATIVEOM on _WwG) instead of blindly picking the first ROT instance, and NEVER falls
    back from WPS to a background Microsoft Word process.
  - Balances CoInitializeEx / CoUninitialize and cleans every returned VARIANT safely.
"""

from __future__ import annotations
from contextlib import contextmanager
import ctypes as C
from dataclasses import dataclass
import sys
from typing import Iterator, Optional

from .winapi import (
    DISPPARAMS,
    GUID,
    IID_IDispatch,
    IID_NULL,
    OBJID_NATIVEOM,
    VARIANT,
)

if sys.platform == "win32":
    from ctypes import wintypes as W
    from .winapi import (
        GUITHREADINFO,
        WNDENUMPROC,
        kernel32,
        ole32,
        oleacc,
        oleaut32,
        user32,
    )

DISPATCH_METHOD = 0x1
DISPATCH_PROPERTYGET = 0x2
SUPPORTED_EDITOR_EXES = frozenset({"winword.exe", "wps.exe"})


@dataclass(frozen=True)
class EditorTarget:
    """Snapshot of the exact user foreground window at hotkey trigger time."""
    hwnd: int
    doc_hwnd: int
    pid: int
    exe: str

    @property
    def is_supported_editor(self) -> bool:
        return bool(self.hwnd and self.pid and self.exe in SUPPORTED_EDITOR_EXES)


@contextmanager
def _com_apartment() -> Iterator[bool]:
    """Balanced STA COM initialization for the calling thread."""
    if sys.platform != "win32":
        yield False
        return
    hr = ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
    need_uninit = hr in (0, 1)  # S_OK or S_FALSE
    RPC_E_CHANGED_MODE = -2147417850  # 0x80010106 (already MTA)
    ok = need_uninit or (hr == RPC_E_CHANGED_MODE)
    try:
        yield ok
    finally:
        if need_uninit:
            ole32.CoUninitialize()


def _iunk_release(ptr: Optional[C.c_void_p]) -> None:
    if ptr and ptr.value:
        vtbl = C.cast(C.cast(ptr, C.POINTER(C.c_void_p))[0], C.POINTER(C.c_void_p))
        fn = C.WINFUNCTYPE(C.c_uint32, C.c_void_p)(vtbl[2])
        fn(ptr)


def _iunk_qi_dispatch(ptr: Optional[C.c_void_p]) -> Optional[C.c_void_p]:
    if not ptr or not ptr.value:
        return None
    vtbl = C.cast(C.cast(ptr, C.POINTER(C.c_void_p))[0], C.POINTER(C.c_void_p))
    fn = C.WINFUNCTYPE(C.c_int32, C.c_void_p, C.POINTER(GUID), C.POINTER(C.c_void_p))(vtbl[0])
    out = C.c_void_p()
    hr = fn(ptr, C.byref(IID_IDispatch), C.byref(out))
    return out if hr == 0 and out.value else None


def _disp_invoke(disp: C.c_void_p, name: str, flags: int) -> Optional[VARIANT]:
    if not disp or not disp.value:
        return None
    vtbl = C.cast(C.cast(disp, C.POINTER(C.c_void_p))[0], C.POINTER(C.c_void_p))
    get_ids = C.WINFUNCTYPE(
        C.c_int32,
        C.c_void_p,
        C.POINTER(GUID),
        C.POINTER(W.LPWSTR),
        W.UINT,
        W.DWORD,
        C.POINTER(C.c_int32),
    )(vtbl[5])
    invoke = C.WINFUNCTYPE(
        C.c_int32,
        C.c_void_p,
        C.c_int32,
        C.POINTER(GUID),
        W.DWORD,
        W.WORD,
        C.POINTER(DISPPARAMS),
        C.POINTER(VARIANT),
        C.c_void_p,
        C.c_void_p,
    )(vtbl[6])

    nm = W.LPWSTR(name)
    dispid = C.c_int32()
    if get_ids(disp, C.byref(IID_NULL), C.byref(nm), 1, 0x0400, C.byref(dispid)) != 0:
        return None
    dp = DISPPARAMS(None, None, 0, 0)
    res = VARIANT()
    oleaut32.VariantInit(C.byref(res))
    if invoke(disp, dispid.value, C.byref(IID_NULL), 0x0400, flags, C.byref(dp), C.byref(res), None, None) != 0:
        oleaut32.VariantClear(C.byref(res))
        return None
    return res


def _take_dispatch_from_variant(v: Optional[VARIANT]) -> Optional[C.c_void_p]:
    """Extract VT_DISPATCH pointer taking ownership, or clear any other VARIANT cleanly."""
    if v is None:
        return None
    if v.vt == 9 and v.u.pdispVal:  # VT_DISPATCH
        ptr = C.c_void_p(v.u.pdispVal)
        v.vt = 0  # Transfer ownership so VariantClear won't Release it prematurely
        v.u.pdispVal = None
        return ptr
    oleaut32.VariantClear(C.byref(v))
    return None


def _hwnd_class_name(hwnd: int) -> str:
    if sys.platform != "win32" or not hwnd:
        return ""
    buf = C.create_unicode_buffer(64)
    n = user32.GetClassNameW(hwnd, buf, 64)
    return buf.value if n > 0 else ""


def _pid_exe_name(pid: int) -> str:
    if sys.platform != "win32" or not pid:
        return ""
    hproc = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not hproc:
        return ""
    try:
        buf = C.create_unicode_buffer(1024)
        sz = W.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, C.byref(sz)):
            return buf.value.replace("/", "\\").rsplit("\\", 1)[-1].lower()
    finally:
        kernel32.CloseHandle(hproc)
    return ""


def _find_document_pane_hwnd(top_hwnd: int, tid: int) -> int:
    """Locate the active _WwG document pane inside a Word/WPS top-level window."""
    if sys.platform != "win32" or not top_hwnd:
        return 0

    # 1. Check exact GUI focus window first (handles split-pane / multi-pane editors accurately)
    if tid:
        gti = GUITHREADINFO()
        gti.cbSize = C.sizeof(GUITHREADINFO)
        if user32.GetGUIThreadInfo(tid, C.byref(gti)):
            for cand in (gti.hwndFocus, gti.hwndCaret, gti.hwndActive):
                if cand and _hwnd_class_name(int(cand)) == "_WwG":
                    return int(cand)

    # 2. Enumerate child windows of top_hwnd to find _WwG
    found: list[int] = []

    def _cb(child_hwnd: int, _lparam: int) -> bool:
        if _hwnd_class_name(int(child_hwnd)) == "_WwG":
            found.append(int(child_hwnd))
            return False
        return True

    enum_proc = WNDENUMPROC(_cb)
    user32.EnumChildWindows(top_hwnd, enum_proc, 0)
    return found[0] if found else 0


def capture_foreground_target() -> EditorTarget:
    """Capture exact foreground HWND, focused _WwG child pane, PID, and process executable name."""
    if sys.platform != "win32":
        return EditorTarget(0, 0, 0, "")
    hwnd = int(user32.GetForegroundWindow() or 0)
    if not hwnd:
        return EditorTarget(0, 0, 0, "")
    pid = W.DWORD(0)
    tid = int(user32.GetWindowThreadProcessId(hwnd, C.byref(pid)) or 0)
    if not pid.value:
        return EditorTarget(hwnd, 0, 0, "")
    exe = _pid_exe_name(int(pid.value))
    doc_hwnd = _find_document_pane_hwnd(hwnd, tid) if exe in SUPPORTED_EDITOR_EXES else 0
    return EditorTarget(hwnd=hwnd, doc_hwnd=doc_hwnd, pid=int(pid.value), exe=exe)


def verify_target_unchanged(target: EditorTarget) -> bool:
    """Verify the user is still inside the exact captured foreground window and process."""
    if sys.platform != "win32" or not target.is_supported_editor:
        return False
    if not user32.IsWindow(target.hwnd):
        return False
    cur_fg = int(user32.GetForegroundWindow() or 0)
    if cur_fg != target.hwnd:
        return False
    pid = W.DWORD(0)
    user32.GetWindowThreadProcessId(cur_fg, C.byref(pid))
    return int(pid.value) == target.pid


def foreground_exe_name() -> str:
    """Return lowercase executable filename of current foreground window."""
    return capture_foreground_target().exe


def _bind_selection_for_target(target: EditorTarget) -> Optional[C.c_void_p]:
    """Obtain the IDispatch for Selection strictly bound to ``target`` (never a background window!)."""
    if sys.platform != "win32" or not target.is_supported_editor:
        return None

    # Primary exact path: AccessibleObjectFromWindow(doc_hwnd, OBJID_NATIVEOM) -> Window -> Selection
    pane_hwnd = target.doc_hwnd
    if not pane_hwnd or not user32.IsWindow(pane_hwnd):
        pid_tmp = W.DWORD(0)
        tid_tmp = int(user32.GetWindowThreadProcessId(target.hwnd, C.byref(pid_tmp)) or 0)
        pane_hwnd = _find_document_pane_hwnd(target.hwnd, tid_tmp)

    if pane_hwnd and user32.IsWindow(pane_hwnd):
        win_disp = C.c_void_p()
        hr = oleacc.AccessibleObjectFromWindow(
            pane_hwnd, OBJID_NATIVEOM, C.byref(IID_IDispatch), C.byref(win_disp)
        )
        if hr == 0 and win_disp.value:
            try:
                # Directly query Window.Selection (guaranteed to belong to this exact HWND!)
                sel = _take_dispatch_from_variant(_disp_invoke(win_disp, "Selection", DISPATCH_PROPERTYGET))
                if sel:
                    return sel
                # Some WPS versions expose Application on the native OM object
                app = _take_dispatch_from_variant(_disp_invoke(win_disp, "Application", DISPATCH_PROPERTYGET))
                if app:
                    try:
                        sel = _take_dispatch_from_variant(_disp_invoke(app, "Selection", DISPATCH_PROPERTYGET))
                        if sel:
                            return sel
                    finally:
                        _iunk_release(app)
            finally:
                _iunk_release(win_disp)

    # Secondary verified ROT fallback:
    # CRITICAL (WIN-04): WPS NEVER falls back to 'Word.Application'!
    prog_ids = ["Word.Application"] if target.exe == "winword.exe" else ["KWPS.Application", "wps.Application"]
    for prog_id in prog_ids:
        clsid = GUID()
        if ole32.CLSIDFromProgID(prog_id, C.byref(clsid)) != 0:
            continue
        unk = C.c_void_p()
        if oleaut32.GetActiveObject(C.byref(clsid), None, C.byref(unk)) != 0 or not unk.value:
            continue
        app_disp = _iunk_qi_dispatch(unk)
        _iunk_release(unk)
        if not app_disp:
            continue
        try:
            # Verify ActiveWindow.Hwnd matches target.hwnd so we NEVER touch a background editor instance!
            act_win = _take_dispatch_from_variant(_disp_invoke(app_disp, "ActiveWindow", DISPATCH_PROPERTYGET))
            if not act_win:
                continue
            hwnd_match = False
            try:
                v_hwnd = _disp_invoke(act_win, "Hwnd", DISPATCH_PROPERTYGET)
                if v_hwnd is not None:
                    win_h = None
                    if v_hwnd.vt in (2, 3, 19):  # VT_I2, VT_I4, VT_UI4
                        win_h = int(v_hwnd.u.lVal) & 0xFFFFFFFF
                    elif v_hwnd.vt in (20, 21):  # VT_I8, VT_UI8
                        win_h = int(v_hwnd.u.llVal)
                    oleaut32.VariantClear(C.byref(v_hwnd))
                    if win_h is not None and int(win_h) == int(target.hwnd):
                        hwnd_match = True
            finally:
                _iunk_release(act_win)

            if hwnd_match:
                sel = _take_dispatch_from_variant(_disp_invoke(app_disp, "Selection", DISPATCH_PROPERTYGET))
                if sel:
                    return sel
        finally:
            _iunk_release(app_disp)

    return None


def probe_target_style(
    target: EditorTarget,
    default_size_pt: float = 10.5,
) -> tuple[float, tuple[int, int, int]]:
    """Read Selection.Font.Size & Color from the bound EditorTarget. Never raises."""
    size_pt = default_size_pt
    rgb = (0, 0, 0)
    if not target.is_supported_editor:
        return size_pt, rgb

    with _com_apartment() as com_ok:
        if not com_ok:
            return size_pt, rgb
        sel_disp = fnt_disp = None
        try:
            sel_disp = _bind_selection_for_target(target)
            if not sel_disp:
                return size_pt, rgb
            fnt_disp = _take_dispatch_from_variant(_disp_invoke(sel_disp, "Font", DISPATCH_PROPERTYGET))
            if not fnt_disp:
                return size_pt, rgb

            v_sz = _disp_invoke(fnt_disp, "Size", DISPATCH_PROPERTYGET)
            if v_sz is not None:
                val = None
                if v_sz.vt == 4:  # VT_R4
                    val = float(v_sz.u.fltVal)
                elif v_sz.vt == 5:  # VT_R8
                    val = float(v_sz.u.dblVal)
                elif v_sz.vt in (2, 3):  # VT_I2 / VT_I4
                    val = float(v_sz.u.lVal)
                oleaut32.VariantClear(C.byref(v_sz))
                if val is not None and 5.0 <= val <= 72.0:
                    size_pt = round(val * 2.0) / 2.0

            v_col = _disp_invoke(fnt_disp, "Color", DISPATCH_PROPERTYGET)
            if v_col is not None:
                if v_col.vt in (2, 3, 19):
                    raw_c = int(v_col.u.lVal) & 0xFFFFFFFF
                    if 0 <= raw_c <= 0x00FFFFFF:
                        rgb = (raw_c & 0xFF, (raw_c >> 8) & 0xFF, (raw_c >> 16) & 0xFF)
                oleaut32.VariantClear(C.byref(v_col))
        except Exception:
            pass
        finally:
            _iunk_release(fnt_disp)
            _iunk_release(sel_disp)

    return size_pt, rgb


def paste_to_target_via_com(target: EditorTarget) -> bool:
    """Invoke Selection.Paste() strictly on ``target`` after re-verifying window focus & PID."""
    if not verify_target_unchanged(target):
        return False

    with _com_apartment() as com_ok:
        if not com_ok:
            return False
        sel_disp = None
        try:
            sel_disp = _bind_selection_for_target(target)
            if not sel_disp:
                return False
            if not verify_target_unchanged(target):
                return False
            v_res = _disp_invoke(sel_disp, "Paste", DISPATCH_METHOD)
            if v_res is not None:
                oleaut32.VariantClear(C.byref(v_res))
                return True
        except Exception:
            return False
        finally:
            _iunk_release(sel_disp)
    return False


# ── Backward-compatible wrappers ─────────────────────────────────────────────

def probe_cursor_style(default_size_pt: float = 10.5) -> tuple[float, tuple[int, int, int], str]:
    target = capture_foreground_target()
    sz, rgb = probe_target_style(target, default_size_pt=default_size_pt)
    return sz, rgb, target.exe


def paste_via_com(fg_exe: str) -> bool:
    target = capture_foreground_target()
    if target.exe != fg_exe:
        return False
    return paste_to_target_via_com(target)
