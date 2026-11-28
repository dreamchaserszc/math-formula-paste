"""Centralized Win32 / COM / Clipboard / Input ctypes bindings with strict x86/x64 ABI verification.

Safe to import on non-Windows platforms for AST/ABI inspection tests; Win32 DLLs are loaded
only when ``sys.platform == 'win32'``.
"""

from __future__ import annotations
import ctypes as C
from dataclasses import dataclass, field
import sys
import time
from typing import Optional

# ── Cross-platform ABI-exact COM structures (verified for both x86 and x64) ──

HRESULT = C.c_int32
POINTER_SIZE = C.sizeof(C.c_void_p)


class GUID(C.Structure):
    _fields_ = [
        ("Data1", C.c_uint32),
        ("Data2", C.c_uint16),
        ("Data3", C.c_uint16),
        ("Data4", C.c_uint8 * 8),
    ]


class BRECORD(C.Structure):
    _fields_ = [
        ("pvRecord", C.c_void_p),
        ("pRecInfo", C.c_void_p),
    ]


class DECIMAL(C.Structure):
    _fields_ = [
        ("wReserved", C.c_uint16),
        ("scale", C.c_uint8),
        ("sign", C.c_uint8),
        ("Hi32", C.c_uint32),
        ("Lo64", C.c_uint64),
    ]


class _VariantValUnion(C.Union):
    _fields_ = [
        ("llVal", C.c_int64),
        ("lVal", C.c_int32),
        ("bVal", C.c_uint8),
        ("iVal", C.c_int16),
        ("fltVal", C.c_float),
        ("dblVal", C.c_double),
        ("boolVal", C.c_int16),
        ("scode", C.c_int32),
        ("ullVal", C.c_uint64),
        ("ulVal", C.c_uint32),
        ("uiVal", C.c_uint16),
        ("bstrVal", C.c_void_p),
        ("punkVal", C.c_void_p),
        ("pdispVal", C.c_void_p),
        ("parray", C.c_void_p),
        ("brecVal", BRECORD),
    ]


class _VariantTagVar(C.Structure):
    _fields_ = [
        ("vt", C.c_uint16),
        ("wReserved1", C.c_uint16),
        ("wReserved2", C.c_uint16),
        ("wReserved3", C.c_uint16),
        ("u", _VariantValUnion),
    ]


class _VariantOuterUnion(C.Union):
    _anonymous_ = ("v",)
    _fields_ = [
        ("v", _VariantTagVar),
        ("decVal", DECIMAL),
    ]


class VARIANT(C.Structure):
    """Official Windows SDK tagVARIANT layout: 24 bytes on x64, 16 bytes on x86."""

    _anonymous_ = ("_outer",)
    _fields_ = [("_outer", _VariantOuterUnion)]


class DISPPARAMS(C.Structure):
    _fields_ = [
        ("rgvarg", C.POINTER(VARIANT)),
        ("rgdispidNamedArgs", C.POINTER(C.c_int32)),
        ("cArgs", C.c_uint32),
        ("cNamedArgs", C.c_uint32),
    ]


EXPECTED_VARIANT_SIZE = 24 if POINTER_SIZE == 8 else 16
assert C.sizeof(VARIANT) == EXPECTED_VARIANT_SIZE, (
    f"CRITICAL ABI ERROR: sizeof(VARIANT)={C.sizeof(VARIANT)}, expected {EXPECTED_VARIANT_SIZE}"
)
assert C.sizeof(GUID) == 16


IID_NULL = GUID(0, 0, 0, (C.c_uint8 * 8)(0, 0, 0, 0, 0, 0, 0, 0))
IID_IDispatch = GUID(
    0x00020400, 0x0000, 0x0000, (C.c_uint8 * 8)(0xC0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x46)
)
OBJID_NATIVEOM = 0xFFFFFFF0  # Unsigned DWORD -16 for AccessibleObjectFromWindow -> Word.Window


# ── Win32 DLLs & Function Prototypes (Windows only) ─────────────────────────

CF_UNICODETEXT = 13
CF_DIB = 8
CF_DIBV5 = 17
CF_HDROP = 15
GMEM_MOVEABLE_ZEROINIT = 0x0042

VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_LSHIFT = 0xA0
VK_RSHIFT = 0xA1
VK_LCONTROL = 0xA2
VK_RCONTROL = 0xA3
VK_LMENU = 0xA4
VK_RMENU = 0xA5
VK_LWIN = 0x5B
VK_RWIN = 0x5C

if sys.platform == "win32":
    from ctypes import wintypes as W

    LRESULT = C.c_ssize_t
    WNDPROC = C.WINFUNCTYPE(LRESULT, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
    WNDENUMPROC = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)

    user32 = C.WinDLL("user32", use_last_error=True)
    kernel32 = C.WinDLL("kernel32", use_last_error=True)
    gdi32 = C.WinDLL("gdi32", use_last_error=True)
    shell32 = C.WinDLL("shell32", use_last_error=True)
    comdlg32 = C.WinDLL("comdlg32", use_last_error=True)
    ole32 = C.WinDLL("ole32", use_last_error=True)
    oleaut32 = C.WinDLL("oleaut32", use_last_error=True)
    oleacc = C.WinDLL("oleacc", use_last_error=True)

    class GUITHREADINFO(C.Structure):
        _fields_ = [
            ("cbSize", W.DWORD),
            ("flags", W.DWORD),
            ("hwndActive", W.HWND),
            ("hwndFocus", W.HWND),
            ("hwndCapture", W.HWND),
            ("hwndMenuOwner", W.HWND),
            ("hwndMoveSize", W.HWND),
            ("hwndCaret", W.HWND),
            ("rcCaret", W.RECT),
        ]

    class KEYBDINPUT(C.Structure):
        _fields_ = [
            ("wVk", W.WORD),
            ("wScan", W.WORD),
            ("dwFlags", W.DWORD),
            ("time", W.DWORD),
            ("dwExtraInfo", C.c_size_t),
        ]

    class MOUSEINPUT(C.Structure):
        _fields_ = [
            ("dx", W.LONG),
            ("dy", W.LONG),
            ("mouseData", W.DWORD),
            ("dwFlags", W.DWORD),
            ("time", W.DWORD),
            ("dwExtraInfo", C.c_size_t),
        ]

    class HARDWAREINPUT(C.Structure):
        _fields_ = [
            ("uMsg", W.DWORD),
            ("wParamL", W.WORD),
            ("wParamH", W.WORD),
        ]

    class INPUT(C.Structure):
        class _U(C.Union):
            _fields_ = [
                ("mi", MOUSEINPUT),
                ("ki", KEYBDINPUT),
                ("hi", HARDWAREINPUT),
            ]

        _fields_ = [("type", W.DWORD), ("u", _U)]

    # kernel32
    kernel32.GetModuleHandleW.argtypes = [W.LPCWSTR]
    kernel32.GetModuleHandleW.restype = W.HMODULE
    kernel32.CreateMutexW.argtypes = [C.c_void_p, W.BOOL, W.LPCWSTR]
    kernel32.CreateMutexW.restype = W.HANDLE
    kernel32.OpenMutexW.argtypes = [W.DWORD, W.BOOL, W.LPCWSTR]
    kernel32.OpenMutexW.restype = W.HANDLE
    kernel32.ReleaseMutex.argtypes = [W.HANDLE]
    kernel32.ReleaseMutex.restype = W.BOOL
    kernel32.CloseHandle.argtypes = [W.HANDLE]
    kernel32.CloseHandle.restype = W.BOOL
    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = W.DWORD
    kernel32.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
    kernel32.OpenProcess.restype = W.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [W.HANDLE, W.DWORD, W.LPWSTR, C.POINTER(W.DWORD)]
    kernel32.QueryFullProcessImageNameW.restype = W.BOOL
    kernel32.GlobalAlloc.argtypes = [W.UINT, C.c_size_t]
    kernel32.GlobalAlloc.restype = W.HGLOBAL
    kernel32.GlobalFree.argtypes = [W.HGLOBAL]
    kernel32.GlobalFree.restype = W.HGLOBAL
    kernel32.GlobalLock.argtypes = [W.HGLOBAL]
    kernel32.GlobalLock.restype = C.c_void_p
    kernel32.GlobalUnlock.argtypes = [W.HGLOBAL]
    kernel32.GlobalUnlock.restype = W.BOOL
    kernel32.GlobalSize.argtypes = [W.HGLOBAL]
    kernel32.GlobalSize.restype = C.c_size_t

    # user32 window & message management
    user32.DefWindowProcW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.CreateWindowExW.argtypes = [
        W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD,
        C.c_int, C.c_int, C.c_int, C.c_int,
        W.HWND, W.HMENU, W.HINSTANCE, W.LPVOID,
    ]
    user32.CreateWindowExW.restype = W.HWND
    user32.DestroyWindow.argtypes = [W.HWND]
    user32.DestroyWindow.restype = W.BOOL
    user32.IsWindow.argtypes = [W.HWND]
    user32.IsWindow.restype = W.BOOL
    user32.FindWindowW.argtypes = [W.LPCWSTR, W.LPCWSTR]
    user32.FindWindowW.restype = W.HWND
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = W.HWND
    user32.SetForegroundWindow.argtypes = [W.HWND]
    user32.SetForegroundWindow.restype = W.BOOL
    user32.GetWindowThreadProcessId.argtypes = [W.HWND, C.POINTER(W.DWORD)]
    user32.GetWindowThreadProcessId.restype = W.DWORD
    user32.GetClassNameW.argtypes = [W.HWND, W.LPWSTR, C.c_int]
    user32.GetClassNameW.restype = C.c_int
    user32.EnumChildWindows.argtypes = [W.HWND, WNDENUMPROC, W.LPARAM]
    user32.EnumChildWindows.restype = W.BOOL
    user32.GetGUIThreadInfo.argtypes = [W.DWORD, C.POINTER(GUITHREADINFO)]
    user32.GetGUIThreadInfo.restype = W.BOOL
    user32.RegisterWindowMessageW.argtypes = [W.LPCWSTR]
    user32.RegisterWindowMessageW.restype = W.UINT
    user32.RegisterHotKey.argtypes = [W.HWND, C.c_int, W.UINT, W.UINT]
    user32.RegisterHotKey.restype = W.BOOL
    user32.UnregisterHotKey.argtypes = [W.HWND, C.c_int]
    user32.UnregisterHotKey.restype = W.BOOL
    user32.GetMessageW.argtypes = [C.POINTER(W.MSG), W.HWND, W.UINT, W.UINT]
    user32.GetMessageW.restype = W.BOOL
    user32.TranslateMessage.argtypes = [C.POINTER(W.MSG)]
    user32.TranslateMessage.restype = W.BOOL
    user32.DispatchMessageW.argtypes = [C.POINTER(W.MSG)]
    user32.DispatchMessageW.restype = LRESULT
    user32.PostMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    user32.PostMessageW.restype = W.BOOL
    user32.PostQuitMessage.argtypes = [C.c_int]
    user32.PostQuitMessage.restype = None
    user32.GetCursorPos.argtypes = [C.POINTER(W.POINT)]
    user32.GetCursorPos.restype = W.BOOL
    user32.CreatePopupMenu.argtypes = []
    user32.CreatePopupMenu.restype = W.HMENU
    user32.AppendMenuW.argtypes = [W.HMENU, W.UINT, C.c_size_t, W.LPCWSTR]
    user32.AppendMenuW.restype = W.BOOL
    user32.TrackPopupMenu.argtypes = [W.HMENU, W.UINT, C.c_int, C.c_int, C.c_int, W.HWND, C.c_void_p]
    user32.TrackPopupMenu.restype = W.BOOL
    user32.DestroyMenu.argtypes = [W.HMENU]
    user32.DestroyMenu.restype = W.BOOL
    user32.DestroyIcon.argtypes = [W.HICON]
    user32.DestroyIcon.restype = W.BOOL
    user32.LoadIconW.argtypes = [W.HINSTANCE, C.c_void_p]
    user32.LoadIconW.restype = W.HICON
    user32.GetThreadDesktop.argtypes = [W.DWORD]
    user32.GetThreadDesktop.restype = W.HANDLE
    user32.GetUserObjectInformationW.argtypes = [W.HANDLE, C.c_int, C.c_void_p, W.DWORD, C.POINTER(W.DWORD)]
    user32.GetUserObjectInformationW.restype = W.BOOL

    # user32 clipboard & input
    user32.OpenClipboard.argtypes = [W.HWND]
    user32.OpenClipboard.restype = W.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = W.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = W.BOOL
    user32.GetClipboardData.argtypes = [W.UINT]
    user32.GetClipboardData.restype = W.HANDLE
    user32.SetClipboardData.argtypes = [W.UINT, W.HANDLE]
    user32.SetClipboardData.restype = W.HANDLE
    user32.IsClipboardFormatAvailable.argtypes = [W.UINT]
    user32.IsClipboardFormatAvailable.restype = W.BOOL
    user32.EnumClipboardFormats.argtypes = [W.UINT]
    user32.EnumClipboardFormats.restype = W.UINT
    user32.GetClipboardSequenceNumber.argtypes = []
    user32.GetClipboardSequenceNumber.restype = W.DWORD
    user32.GetClipboardOwner.argtypes = []
    user32.GetClipboardOwner.restype = W.HWND
    user32.RegisterClipboardFormatW.argtypes = [W.LPCWSTR]
    user32.RegisterClipboardFormatW.restype = W.UINT
    user32.GetAsyncKeyState.argtypes = [C.c_int]
    user32.GetAsyncKeyState.restype = C.c_short
    user32.SendInput.argtypes = [W.UINT, C.POINTER(INPUT), C.c_int]
    user32.SendInput.restype = W.UINT

    # shell32
    shell32.DragQueryFileW.argtypes = [W.HANDLE, W.UINT, W.LPWSTR, W.UINT]
    shell32.DragQueryFileW.restype = W.UINT

    # ole32 / oleaut32 / oleacc
    ole32.CoInitializeEx.argtypes = [C.c_void_p, W.DWORD]
    ole32.CoInitializeEx.restype = HRESULT
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    ole32.CLSIDFromProgID.argtypes = [W.LPCWSTR, C.POINTER(GUID)]
    ole32.CLSIDFromProgID.restype = HRESULT
    oleaut32.GetActiveObject.argtypes = [C.POINTER(GUID), C.c_void_p, C.POINTER(C.c_void_p)]
    oleaut32.GetActiveObject.restype = HRESULT
    oleaut32.VariantInit.argtypes = [C.POINTER(VARIANT)]
    oleaut32.VariantInit.restype = None
    oleaut32.VariantClear.argtypes = [C.POINTER(VARIANT)]
    oleaut32.VariantClear.restype = HRESULT
    oleacc.AccessibleObjectFromWindow.argtypes = [
        W.HWND, W.DWORD, C.POINTER(GUID), C.POINTER(C.c_void_p)
    ]
    oleacc.AccessibleObjectFromWindow.restype = HRESULT

    CF_RTF = user32.RegisterClipboardFormatW("Rich Text Format")
    CF_HTML = user32.RegisterClipboardFormatW("HTML Format")
    SAFE_HGLOBAL_FORMATS: tuple[int, ...] = tuple(
        fmt for fmt in (CF_UNICODETEXT, CF_RTF, CF_HTML, CF_DIB, CF_DIBV5) if fmt
    )
else:
    CF_RTF = 0
    CF_HTML = 0
    SAFE_HGLOBAL_FORMATS = ()


# ── Transactional Clipboard Helpers (WIN-02 / WIN-03) ────────────────────────

@dataclass
class ClipboardSnapshot:
    """Safe HGLOBAL-backed clipboard snapshot with sequence-number concurrency guard."""
    seq_number: int = 0
    formats: list[tuple[int, bytes]] = field(default_factory=list)
    plain_text: str = ""


def open_clipboard_retry(hwnd: int = 0, retries: int = 12, delay_s: float = 0.015) -> bool:
    if sys.platform != "win32":
        return False
    for _ in range(retries):
        if user32.OpenClipboard(hwnd):
            return True
        time.sleep(delay_s)
    return False


def _alloc_hglobal_bytes(payload: bytes) -> Optional[int]:
    """Allocate GMEM_MOVEABLE HGLOBAL and copy payload bytes safely, returning handle or None."""
    n = max(1, len(payload))
    hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE_ZEROINIT, n)
    if not hmem:
        return None
    ptr = kernel32.GlobalLock(hmem)
    if not ptr:
        kernel32.GlobalFree(hmem)
        return None
    try:
        if payload:
            C.memmove(ptr, payload, len(payload))
    finally:
        kernel32.GlobalUnlock(hmem)
    return int(hmem)


def snapshot_clipboard(read_hwnd: int = 0) -> Optional[ClipboardSnapshot]:
    """Capture safe HGLOBAL formats + plain Unicode text + current sequence number."""
    if sys.platform != "win32":
        return None
    if not open_clipboard_retry(read_hwnd):
        return None
    try:
        seq = int(user32.GetClipboardSequenceNumber())
        saved: list[tuple[int, bytes]] = []
        plain = ""

        # Read CF_UNICODETEXT safely
        if user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            hu = user32.GetClipboardData(CF_UNICODETEXT)
            if hu:
                pu = kernel32.GlobalLock(hu)
                if pu:
                    try:
                        plain = C.wstring_at(pu)
                    finally:
                        kernel32.GlobalUnlock(hu)

        for fmt in SAFE_HGLOBAL_FORMATS:
            if not user32.IsClipboardFormatAvailable(fmt):
                continue
            h = user32.GetClipboardData(fmt)
            if not h:
                continue
            sz = int(kernel32.GlobalSize(h))
            if sz <= 0 or sz > 64 * 1024 * 1024:  # Cap snapshot per format at 64 MB
                continue
            ptr = kernel32.GlobalLock(h)
            if not ptr:
                continue
            try:
                raw = C.string_at(ptr, sz)
                saved.append((fmt, raw))
            finally:
                kernel32.GlobalUnlock(h)

        if not saved and plain:
            saved.append((CF_UNICODETEXT, plain.encode("utf-16-le") + b"\x00\x00"))

        return ClipboardSnapshot(seq_number=seq, formats=saved, plain_text=plain)
    finally:
        user32.CloseClipboard()


def _write_formats_while_open(formats: list[tuple[int, bytes]]) -> tuple[bool, str]:
    """Pre-allocate all HGLOBALs, EmptyClipboard, and SetClipboardData atomically."""
    prepared: list[tuple[int, int]] = []
    for fmt_id, data in formats:
        if not fmt_id:
            continue
        h = _alloc_hglobal_bytes(data)
        if not h:
            for _, prev_h in prepared:
                kernel32.GlobalFree(prev_h)
            return False, "剪贴板内存分配失败 (GlobalAlloc/GlobalLock)"
        prepared.append((fmt_id, h))

    if not user32.EmptyClipboard():
        for _, h in prepared:
            kernel32.GlobalFree(h)
        return False, "无法清空剪贴板 (EmptyClipboard 失败)"

    transferred: set[int] = set()
    for idx, (fmt_id, h) in enumerate(prepared):
        res = user32.SetClipboardData(fmt_id, h)
        if not res:
            # Free ONLY handles that have NOT been transferred to the system!
            for rem_idx in range(idx, len(prepared)):
                if rem_idx not in transferred:
                    kernel32.GlobalFree(prepared[rem_idx][1])
            return False, f"写入剪贴板格式 {fmt_id} 失败 (SetClipboardData)"
        transferred.add(idx)

    return True, ""


def write_clipboard_rtf_transaction(
    owner_hwnd: int,
    rtf_bytes: bytes,
    plain_text: str,
    backup: Optional[ClipboardSnapshot] = None,
) -> tuple[bool, int, str]:
    """Atomically write CF_RTF + CF_UNICODETEXT with a valid owner HWND.

    If writing fails mid-way and ``backup`` is provided, best-effort restores ``backup``
    so the user's clipboard is never left empty.
    Returns ``(ok, seq_after_write, error_message)``.
    """
    if sys.platform != "win32":
        return False, 0, "非 Windows 环境"
    if not owner_hwnd or not user32.IsWindow(owner_hwnd):
        return False, 0, "剪贴板所属窗口句柄无效 (Invalid owner HWND)"

    u16 = plain_text.encode("utf-16-le") + b"\x00\x00"
    # Pre-check allocations BEFORE opening clipboard so failure leaves clipboard 100% untouched!
    h_rtf = _alloc_hglobal_bytes(rtf_bytes)
    if not h_rtf:
        return False, 0, "RTF 剪贴板内存分配失败"
    h_txt = _alloc_hglobal_bytes(u16)
    if not h_txt:
        kernel32.GlobalFree(h_rtf)
        return False, 0, "文本剪贴板内存分配失败"

    if not open_clipboard_retry(owner_hwnd):
        kernel32.GlobalFree(h_rtf)
        kernel32.GlobalFree(h_txt)
        return False, 0, "剪贴板正被其他软件占用，请稍后重试"

    rtf_transferred = False
    txt_transferred = False
    try:
        if not user32.EmptyClipboard():
            return False, 0, "无法清空剪贴板 (EmptyClipboard 失败)"

        if not user32.SetClipboardData(CF_RTF, h_rtf):
            if backup and backup.formats:
                _write_formats_while_open(backup.formats)
            return False, 0, "写入 RTF 公式格式失败"
        rtf_transferred = True

        if not user32.SetClipboardData(CF_UNICODETEXT, h_txt):
            if backup and backup.formats:
                _write_formats_while_open(backup.formats)
            return False, 0, "写入纯文本剪贴板格式失败"
        txt_transferred = True
    finally:
        if not rtf_transferred:
            kernel32.GlobalFree(h_rtf)
        if not txt_transferred:
            kernel32.GlobalFree(h_txt)
        user32.CloseClipboard()

    seq_after = int(user32.GetClipboardSequenceNumber())
    return True, seq_after, ""


def restore_clipboard_snapshot(
    owner_hwnd: int,
    snapshot: Optional[ClipboardSnapshot],
    expected_seq: int,
) -> bool:
    """Restore original clipboard formats ONLY if sequence number has not changed since our write."""
    if sys.platform != "win32" or snapshot is None or not snapshot.formats:
        return False
    if not owner_hwnd or not user32.IsWindow(owner_hwnd):
        return False
    if int(user32.GetClipboardSequenceNumber()) != expected_seq:
        # User or another app copied new data during paste — NEVER overwrite it!
        return False

    if not open_clipboard_retry(owner_hwnd, retries=6, delay_s=0.01):
        return False
    try:
        # Re-verify sequence number inside clipboard lock to close TOCTOU window!
        if int(user32.GetClipboardSequenceNumber()) != expected_seq:
            return False
        ok, _ = _write_formats_while_open(snapshot.formats)
        return ok
    finally:
        user32.CloseClipboard()


def get_clipboard_docx_files_safe(read_hwnd: int = 0) -> list[str]:
    """Read copied .docx file paths from CF_HDROP using dynamic path buffer lengths."""
    if sys.platform != "win32":
        return []
    if not user32.IsClipboardFormatAvailable(CF_HDROP):
        return []
    if not open_clipboard_retry(read_hwnd):
        return []
    paths: list[str] = []
    try:
        hdrop = user32.GetClipboardData(CF_HDROP)
        if hdrop:
            cnt = int(shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0))
            for i in range(cnt):
                req_len = int(shell32.DragQueryFileW(hdrop, i, None, 0))
                if req_len <= 0:
                    continue
                buf = C.create_unicode_buffer(req_len + 2)
                if shell32.DragQueryFileW(hdrop, i, buf, req_len + 2):
                    paths.append(buf.value)
    finally:
        user32.CloseClipboard()
    return paths


def send_ctrl_v_verified(expected_fg_hwnd: int) -> tuple[bool, str]:
    """Send clean synthetic Ctrl+V ONLY after verifying target HWND & modifier release."""
    if sys.platform != "win32":
        return False, "非 Windows 环境"
    if not expected_fg_hwnd or not user32.IsWindow(expected_fg_hwnd):
        return False, "目标编辑器窗口已关闭"

    # Wait up to 400ms for Shift / Alt / Win modifiers to be physically released
    blocking_vks = (VK_SHIFT, VK_LSHIFT, VK_RSHIFT, VK_MENU, VK_LMENU, VK_RMENU, VK_LWIN, VK_RWIN)
    t0 = time.monotonic()
    while time.monotonic() - t0 < 0.40:
        if not any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in blocking_vks):
            break
        time.sleep(0.015)

    if any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in blocking_vks):
        return False, "检测到 Shift/Alt/Win 仍被按住，为防误触其他快捷键已取消自动按键；请直接按 Ctrl+V 粘贴"

    # Re-verify foreground window right before sending keystrokes!
    if int(user32.GetForegroundWindow() or 0) != int(expected_fg_hwnd):
        return False, "焦点窗口已切换，公式已保留在剪贴板，请切回编辑器按 Ctrl+V 粘贴"

    def _key_input(vk: int, key_up: bool = False) -> INPUT:
        inp = INPUT()
        inp.type = 1  # INPUT_KEYBOARD
        inp.u.ki = KEYBDINPUT(vk, 0, 0x0002 if key_up else 0, 0, 0)
        return inp

    seq = (INPUT * 4)(
        _key_input(VK_CONTROL, key_up=False),
        _key_input(ord("V"), key_up=False),
        _key_input(ord("V"), key_up=True),
        _key_input(VK_CONTROL, key_up=True),
    )
    sent = int(user32.SendInput(4, seq, C.sizeof(INPUT)))
    if sent != 4:
        return False, "目标窗口权限较高（如以管理员运行），系统阻止了自动粘贴；公式已在剪贴板就绪，请直接按 Ctrl+V"
    return True, ""
