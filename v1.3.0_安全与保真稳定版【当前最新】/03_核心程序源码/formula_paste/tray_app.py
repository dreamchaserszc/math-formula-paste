"""QuickMathPaste System Tray Companion (Ctrl + Shift + M) — Hardened v1.3.0 Architecture.

Fixes:
  - WIN-02 / WIN-03: Valid owner HWND clipboard transactions, HGLOBAL pre-allocation & error recovery,
    safe multi-format snapshot (Unicode + HTML + RTF + DIB) with GetClipboardSequenceNumber() guard,
    and zero fixed-timer clipboard wiping on synthetic keystroke fallback.
  - WIN-04 / WIN-05: Captures exact foreground EditorTarget at hotkey press; binds COM directly to that
    window; never blindly sends Ctrl+V to non-editor apps or after menu focus loss; verifies modifier release
    and SendInput return count (detecting Administrator UIPI blocks cleanly).
  - WIN-06: Dedicated background worker thread (with thread-local STA COM init), per-file batch fault
    isolation, busy-guard, user cancellation, and full _wndproc exception containment.
  - WIN-07: Idempotent startup (wakes existing instance without killing active jobs) + verified --stop / --restart
    lifecycle protocols waiting on actual window/mutex exit rather than fixed 350ms sleep.
  - WIN-08 / WIN-09: Strict config schema validation (supporting F1..F24, rejecting invalid/ambiguous hotkeys &
    string booleans), live hotkey re-registration, automatic %LOCALAPPDATA%\\QuickMathPaste fallback when running
    from a read-only directory, TaskbarCreated Explorer restart recovery, and UTF-16 surrogate-safe VBS generation.
"""

from __future__ import annotations
import ctypes as C
import datetime
import json
import math
import os
from pathlib import Path
import queue
import struct
import sys
import tempfile
import threading
import time
import traceback
from typing import Any, Optional

from . import __version__
from .cursor_probe import (
    EditorTarget,
    _com_apartment,
    capture_foreground_target,
    paste_to_target_via_com,
    probe_target_style,
)
from .docx_builder import convert_docx_to_mathtype
from .rtf_builder import build_clipboard_rtf

if sys.platform == "win32":
    from ctypes import wintypes as W
    from .winapi import (
        LRESULT,
        WNDPROC,
        comdlg32,
        gdi32,
        get_clipboard_docx_files_safe,
        kernel32,
        restore_clipboard_snapshot,
        send_ctrl_v_verified,
        shell32,
        snapshot_clipboard,
        user32,
        write_clipboard_rtf_transaction,
    )

TRAY_WND_CLASS = "QuickMathPasteTrayHiddenWnd"
TRAY_WND_TITLE = "QuickMathPaste Tray"

DEFAULT_CONFIG: dict[str, Any] = {
    "schema_version": 1,
    "hotkey": "Ctrl+Shift+M",
    "default_font_size_pt": 10.5,
    "follow_cursor_style": True,
    "auto_bare_math": True,
}

MAX_CLIPBOARD_TEXT_CHARS = 200_000
MAX_LOG_BYTES = 2 * 1024 * 1024

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
WM_HOTKEY = 0x0312
WM_TRAY = 0x0400 + 20
WM_RBUTTONUP = 0x0205
WM_LBUTTONDBLCLK = 0x0203

NIF_MESSAGE = 0x01
NIF_ICON = 0x02
NIF_TIP = 0x04
NIF_INFO = 0x10
NIM_ADD = 0x00
NIM_MODIFY = 0x01
NIM_DELETE = 0x02

ID_CMD_PASTE = 1001
ID_CMD_CONVERT_FILE = 1002
ID_CMD_OPEN_LOGS = 1003
ID_CMD_OPEN_CONFIG = 1004
ID_CMD_EXIT = 1005
ID_CMD_AUTOSTART = 1006
ID_CMD_TOGGLE_BARE = 1007
ID_CMD_CANCEL_BATCH = 1008
ID_CMD_PING_ALIVE = 1099

MF_CHECKED = 0x0008
MF_UNCHECKED = 0x0000
MF_GRAYED = 0x0001
MF_SEPARATOR = 0x0800


# ── Writable Data Directory Resolution (WIN-09) ──────────────────────────────

PROJECT_ROOT = Path(__file__).resolve().parent.parent
_PARENT_ROOT = PROJECT_ROOT.parent
_CN_DATA_DIR = _PARENT_ROOT / "02_配置与运行日志"


def _is_dir_writable(d: Path) -> bool:
    try:
        d.mkdir(parents=True, exist_ok=True)
        fd, probe = tempfile.mkstemp(prefix=".mtf_wr_", dir=str(d))
        os.close(fd)
        Path(probe).unlink(missing_ok=True)
        return True
    except Exception:
        return False


def _resolve_runtime_paths() -> tuple[Path, Path, Path, Path, bool]:
    """Return ``(config_path, fallback_log_path, runtime_log_path, launcher_vbs_path, used_appdata_fallback)``."""
    if _CN_DATA_DIR.exists():
        preferred_data = _CN_DATA_DIR
        launcher = _PARENT_ROOT / "启动_数学公式秒贴.vbs"
    elif (_PARENT_ROOT / "启动_数学公式秒贴.vbs").exists():
        preferred_data = PROJECT_ROOT
        launcher = _PARENT_ROOT / "启动_数学公式秒贴.vbs"
    else:
        preferred_data = PROJECT_ROOT
        launcher = PROJECT_ROOT / "启动_数学公式秒贴.vbs"

    if _is_dir_writable(preferred_data) and _is_dir_writable(preferred_data / "logs"):
        return (
            preferred_data / "config.json",
            preferred_data / "logs" / "fallback_cases.jsonl",
            preferred_data / "logs" / "runtime.log",
            launcher,
            False,
        )

    # Read-only folder fallback to %LOCALAPPDATA%\QuickMathPaste (WIN-09!)
    local_app = Path(os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home()))
    user_data = local_app / "QuickMathPaste"
    try:
        (user_data / "logs").mkdir(parents=True, exist_ok=True)
        # Seed config from read-only portable config.json if present and user config doesn't exist yet
        ro_cfg = preferred_data / "config.json"
        rw_cfg = user_data / "config.json"
        if ro_cfg.exists() and not rw_cfg.exists():
            rw_cfg.write_bytes(ro_cfg.read_bytes())
    except Exception:
        pass
    return (
        user_data / "config.json",
        user_data / "logs" / "fallback_cases.jsonl",
        user_data / "logs" / "runtime.log",
        launcher,
        True,
    )


CONFIG_PATH, FALLBACK_LOG_PATH, RUNTIME_LOG_PATH, LAUNCHER_VBS_PATH, USING_APPDATA_FALLBACK = _resolve_runtime_paths()


def log_runtime_event(level: str, event: str, detail: str = "") -> None:
    """Append structured diagnostic line to runtime.log with 2 MB size rotation. Never raises."""
    try:
        RUNTIME_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        if RUNTIME_LOG_PATH.exists() and RUNTIME_LOG_PATH.stat().st_size > MAX_LOG_BYTES:
            bak = RUNTIME_LOG_PATH.with_suffix(".log.1")
            bak.unlink(missing_ok=True)
            os.replace(str(RUNTIME_LOG_PATH), str(bak))
        ts = datetime.datetime.now().isoformat(timespec="milliseconds")
        line = f"[{ts}] [{level}] [pid={os.getpid()}] {event}"
        if detail:
            line += f" | {detail}"
        with RUNTIME_LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


# ── UTF-16 Surrogate-Safe VBScript Literal Builder (Page 9 Emoji Fix) ────────

def vbs_utf16_str_expr(s: str) -> str:
    """Encode arbitrary Unicode string (including non-BMP Emoji / Extension-B CJK) into pure-ASCII VBScript."""
    chunks: list[str] = []
    buf = ""
    for ch in s:
        cp = ord(ch)
        if 32 <= cp <= 126 and ch != '"':
            buf += ch
        else:
            if buf:
                chunks.append(f'"{buf}"')
                buf = ""
            if ch == '"':
                chunks.append('""""')
            else:
                u16 = ch.encode("utf-16-le")
                for off in range(0, len(u16), 2):
                    (s16,) = struct.unpack_from("<h", u16, off)
                    chunks.append(f"ChrW({s16})")
    if buf:
        chunks.append(f'"{buf}"')
    return " & ".join(chunks) if chunks else '""'


def _startup_vbs_path() -> Path:
    appdata = os.environ.get("APPDATA", "")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "QuickMathPaste_AutoStart.vbs"


def is_autostart_enabled() -> bool:
    try:
        return _startup_vbs_path().exists()
    except Exception:
        return False


def set_autostart_enabled(enable: bool) -> bool:
    p = _startup_vbs_path()
    if not enable:
        try:
            p.unlink(missing_ok=True)
            return True
        except Exception as exc:
            log_runtime_event("WARN", "autostart_disable_failed", str(exc))
            return False
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        launcher = LAUNCHER_VBS_PATH
        if "【当前最新】" in _PARENT_ROOT.name:
            repo_dir_expr = vbs_utf16_str_expr(str(_PARENT_ROOT.parent))
            tag_expr = vbs_utf16_str_expr("【当前最新】")
            vbs_name_expr = vbs_utf16_str_expr("\\启动_数学公式秒贴.vbs")
            vbs_code = (
                'Set fso = CreateObject("Scripting.FileSystemObject")\r\n'
                'Set sh = CreateObject("WScript.Shell")\r\n'
                f"repoDir = {repo_dir_expr}\r\n"
                'If fso.FolderExists(repoDir) Then\r\n'
                '    For Each subDir In fso.GetFolder(repoDir).SubFolders\r\n'
                f"        If InStr(subDir.Name, {tag_expr}) > 0 Then\r\n"
                f"            target = subDir.Path & {vbs_name_expr}\r\n"
                '            If fso.FileExists(target) Then\r\n'
                '                sh.Run "wscript.exe """ & target & """ --silent", 0, False\r\n'
                '                WScript.Quit 0\r\n'
                '            End If\r\n'
                '        End If\r\n'
                '    Next\r\n'
                'End If\r\n'
            )
        else:
            vbs_code = (
                'Set fso = CreateObject("Scripting.FileSystemObject")\r\n'
                'Set sh = CreateObject("WScript.Shell")\r\n'
                f"target = {vbs_utf16_str_expr(str(launcher))}\r\n"
                'If fso.FileExists(target) Then\r\n'
                '    sh.Run "wscript.exe """ & target & """ --silent", 0, False\r\n'
                'End If\r\n'
            )
        p.write_bytes(vbs_code.encode("ascii"))
        return True
    except Exception as exc:
        log_runtime_event("WARN", "autostart_enable_failed", str(exc))
        return False


# ── Strict Hotkey & Config Schema Validation (WIN-08) ────────────────────────

SPECIAL_KEY_VKS: dict[str, int] = {
    "space": 0x20,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "ins": 0x2D,
    "insert": 0x2D,
    "del": 0x2E,
    "delete": 0x2E,
    "home": 0x24,
    "end": 0x23,
    "pgup": 0x21,
    "pageup": 0x21,
    "pgdn": 0x22,
    "pagedown": 0x22,
    "`": 0xC0,
    "~": 0xC0,
    "oem3": 0xC0,
}


def parse_hotkey_spec(spec: str) -> tuple[int, int]:
    """Strictly parse hotkey spec like 'Ctrl+Shift+M' or 'Ctrl+F8' into (fsModifiers, vk).

    Raises ``ValueError`` on unknown tokens, missing main key, multiple main keys,
    or bare alphanumeric keys without a modifier (preventing silent fallback to 'M'!).
    """
    if not isinstance(spec, str) or not spec.strip():
        raise ValueError("快捷键不能为空")

    mods = 0x4000  # MOD_NOREPEAT
    has_modifier = False
    main_vks: list[int] = []
    is_function_key = False

    parts = [p.strip() for p in spec.split("+") if p.strip()]
    if not parts:
        raise ValueError(f"无效快捷键格式: {spec!r}")

    for part in parts:
        low = part.lower()
        if low in ("ctrl", "control"):
            mods |= 0x0002
            has_modifier = True
        elif low == "shift":
            mods |= 0x0004
            has_modifier = True
        elif low == "alt":
            mods |= 0x0001
            has_modifier = True
        elif low in ("win", "super", "meta"):
            mods |= 0x0008
            has_modifier = True
        elif len(low) >= 2 and low[0] == "f" and low[1:].isdigit():
            fn_num = int(low[1:])
            if 1 <= fn_num <= 24:
                main_vks.append(0x70 + (fn_num - 1))
                is_function_key = True
            else:
                raise ValueError(f"不支持的功能键: {part!r}（仅支持 F1..F24）")
        elif low in SPECIAL_KEY_VKS:
            main_vks.append(SPECIAL_KEY_VKS[low])
        elif len(part) == 1 and part.isascii() and (part.isalpha() or part.isdigit()):
            main_vks.append(ord(part.upper()))
        else:
            raise ValueError(f"无法识别的快捷键词元: {part!r}")

    if len(main_vks) == 0:
        raise ValueError(f"快捷键缺少主键: {spec!r}")
    if len(main_vks) > 1:
        raise ValueError(f"快捷键包含多个主键: {spec!r}")
    # Prevent intercepting bare typing keys like 'M' or 'Shift+M'!
    if not is_function_key and (mods & (0x0002 | 0x0001 | 0x0008)) == 0:
        raise ValueError(f"普通字母/数字快捷键必须包含 Ctrl、Alt 或 Win 修饰键: {spec!r}")

    return mods, main_vks[0]


def save_config_atomic(cfg: dict[str, Any], path: Path = CONFIG_PATH) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        clean = {
            "schema_version": 1,
            "hotkey": str(cfg.get("hotkey", DEFAULT_CONFIG["hotkey"])),
            "default_font_size_pt": float(cfg.get("default_font_size_pt", DEFAULT_CONFIG["default_font_size_pt"])),
            "follow_cursor_style": bool(cfg.get("follow_cursor_style", DEFAULT_CONFIG["follow_cursor_style"])),
            "auto_bare_math": bool(cfg.get("auto_bare_math", DEFAULT_CONFIG["auto_bare_math"])),
        }
        payload = json.dumps(clean, ensure_ascii=False, indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(prefix=".cfg_", suffix=".json", dir=str(path.parent))
        os.close(fd)
        tmp_p = Path(tmp_name)
        try:
            tmp_p.write_text(payload, encoding="utf-8")
            os.replace(str(tmp_p), str(path))
        finally:
            tmp_p.unlink(missing_ok=True)
        return True
    except Exception as exc:
        log_runtime_event("WARN", "save_config_failed", str(exc))
        return False


def load_config_validated(path: Path = CONFIG_PATH) -> tuple[dict[str, Any], list[str]]:
    """Load and strictly validate config.json, returning ``(clean_cfg, warnings)``."""
    warnings: list[str] = []
    if not path.exists():
        save_config_atomic(DEFAULT_CONFIG, path)
        return dict(DEFAULT_CONFIG), warnings

    try:
        raw_txt = path.read_text(encoding="utf-8-sig")
        raw = json.loads(raw_txt)
        if not isinstance(raw, dict):
            raise ValueError("JSON 根节点必须是对象")
    except Exception as exc:
        # Backup corrupt config so user doesn't lose edits silently
        try:
            bak = path.with_suffix(".corrupt.bak.json")
            if not bak.exists():
                bak.write_bytes(path.read_bytes())
        except Exception:
            pass
        warnings.append(f"配置文件损坏已回退默认设置（原文件已备份）：{exc}")
        log_runtime_event("WARN", "corrupt_config", str(exc))
        return dict(DEFAULT_CONFIG), warnings

    out = dict(DEFAULT_CONFIG)

    # 1. Validate hotkey
    if "hotkey" in raw:
        hk = raw["hotkey"]
        try:
            if not isinstance(hk, str):
                raise ValueError("hotkey 必须是字符串")
            parse_hotkey_spec(hk)
            out["hotkey"] = hk.strip()
        except Exception as exc:
            warnings.append(f"热键配置无效（已回退为 {DEFAULT_CONFIG['hotkey']}）：{exc}")

    # 2. Validate default_font_size_pt (reject bool, NaN, inf, <=0, >72)
    if "default_font_size_pt" in raw:
        sz = raw["default_font_size_pt"]
        if isinstance(sz, (int, float)) and not isinstance(sz, bool) and math.isfinite(float(sz)) and 5.0 <= float(sz) <= 72.0:
            out["default_font_size_pt"] = float(sz)
        else:
            warnings.append(f"默认字号 {sz!r} 无效（需为 5~72 之间的数字），已回退为 10.5pt")

    # 3. Validate strict booleans (reject "false" string!)
    for bkey in ("follow_cursor_style", "auto_bare_math"):
        if bkey in raw:
            val = raw[bkey]
            if isinstance(val, bool):
                out[bkey] = val
            else:
                warnings.append(f"配置项 {bkey}={val!r} 类型错误（需为布尔 true/false），已回退默认")

    return out, warnings


def load_config() -> dict[str, Any]:
    cfg, _ = load_config_validated()
    return cfg


# ── Win32 Structures & Icon Builder ──────────────────────────────────────────

if sys.platform == "win32":

    class NOTIFYICONDATAW(C.Structure):
        _fields_ = [
            ("cbSize", W.DWORD),
            ("hWnd", W.HWND),
            ("uID", W.UINT),
            ("uFlags", W.UINT),
            ("uCallbackMessage", W.UINT),
            ("hIcon", W.HICON),
            ("szTip", W.WCHAR * 128),
            ("dwState", W.DWORD),
            ("dwStateMask", W.DWORD),
            ("szInfo", W.WCHAR * 256),
            ("uTimeoutOrVersion", W.UINT),
            ("szInfoTitle", W.WCHAR * 64),
            ("dwInfoFlags", W.DWORD),
            ("guidItem", C.c_byte * 16),
            ("hBalloonIcon", W.HICON),
        ]

    class WNDCLASSW(C.Structure):
        _fields_ = [
            ("style", W.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", C.c_int),
            ("cbWndExtra", C.c_int),
            ("hInstance", W.HINSTANCE),
            ("hIcon", W.HICON),
            ("hCursor", W.HANDLE),
            ("hbrBackground", W.HBRUSH),
            ("lpszMenuName", W.LPCWSTR),
            ("lpszClassName", W.LPCWSTR),
        ]

    class ICONINFO(C.Structure):
        _fields_ = [
            ("fIcon", W.BOOL),
            ("xHotspot", W.DWORD),
            ("yHotspot", W.DWORD),
            ("hbmMask", W.HBITMAP),
            ("hbmColor", W.HBITMAP),
        ]

    class OPENFILENAMEW(C.Structure):
        _fields_ = [
            ("lStructSize", W.DWORD),
            ("hwndOwner", W.HWND),
            ("hInstance", W.HINSTANCE),
            ("lpstrFilter", W.LPCWSTR),
            ("lpstrCustomFilter", W.LPWSTR),
            ("nMaxCustFilter", W.DWORD),
            ("nFilterIndex", W.DWORD),
            ("lpstrFile", W.LPWSTR),
            ("nMaxFile", W.DWORD),
            ("lpstrFileTitle", W.LPWSTR),
            ("nMaxFileTitle", W.DWORD),
            ("lpstrInitialDir", W.LPCWSTR),
            ("lpstrTitle", W.LPCWSTR),
            ("Flags", W.DWORD),
            ("nFileOffset", W.WORD),
            ("nFileExtension", W.WORD),
            ("lpstrDefExt", W.LPCWSTR),
            ("lCustData", W.LPARAM),
            ("lpfnHook", C.c_void_p),
            ("lpTemplateName", W.LPCWSTR),
            ("pvReserved", C.c_void_p),
            ("dwReserved", W.DWORD),
            ("FlagsEx", W.DWORD),
        ]


def create_mt_tray_icon() -> int:
    """Create a crisp 32x32 emerald-green 'MT' badge HICON using pure Win32 GDI."""
    user32.GetDC.argtypes = [W.HWND]; user32.GetDC.restype = W.HDC
    user32.ReleaseDC.argtypes = [W.HWND, W.HDC]; user32.ReleaseDC.restype = C.c_int
    user32.DrawTextW.argtypes = [W.HDC, W.LPCWSTR, C.c_int, C.POINTER(W.RECT), W.UINT]; user32.DrawTextW.restype = C.c_int
    user32.CreateIconIndirect.argtypes = [C.POINTER(ICONINFO)]; user32.CreateIconIndirect.restype = W.HICON
    gdi32.CreateCompatibleDC.argtypes = [W.HDC]; gdi32.CreateCompatibleDC.restype = W.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [W.HDC, C.c_int, C.c_int]; gdi32.CreateCompatibleBitmap.restype = W.HBITMAP
    gdi32.CreateBitmap.argtypes = [C.c_int, C.c_int, W.UINT, W.UINT, C.c_void_p]; gdi32.CreateBitmap.restype = W.HBITMAP
    gdi32.SelectObject.argtypes = [W.HDC, W.HANDLE]; gdi32.SelectObject.restype = W.HANDLE
    gdi32.CreateSolidBrush.argtypes = [W.DWORD]; gdi32.CreateSolidBrush.restype = W.HBRUSH
    gdi32.CreatePen.argtypes = [C.c_int, C.c_int, W.DWORD]; gdi32.CreatePen.restype = W.HPEN
    gdi32.RoundRect.argtypes = [W.HDC, C.c_int, C.c_int, C.c_int, C.c_int, C.c_int, C.c_int]; gdi32.RoundRect.restype = W.BOOL
    gdi32.SetBkMode.argtypes = [W.HDC, C.c_int]; gdi32.SetBkMode.restype = C.c_int
    gdi32.SetTextColor.argtypes = [W.HDC, W.DWORD]; gdi32.SetTextColor.restype = W.DWORD
    gdi32.CreateFontW.argtypes = [C.c_int] * 5 + [W.DWORD] * 8 + [W.LPCWSTR]; gdi32.CreateFontW.restype = W.HFONT
    gdi32.DeleteObject.argtypes = [W.HANDLE]; gdi32.DeleteObject.restype = W.BOOL
    gdi32.DeleteDC.argtypes = [W.HDC]; gdi32.DeleteDC.restype = W.BOOL

    size = 32
    hdc_screen = user32.GetDC(0)
    hdc = gdi32.CreateCompatibleDC(hdc_screen)
    hbm_color = gdi32.CreateCompatibleBitmap(hdc_screen, size, size)
    hbm_mask = gdi32.CreateBitmap(size, size, 1, 1, None)
    old_bm = gdi32.SelectObject(hdc, hbm_color)

    brush = gdi32.CreateSolidBrush(0x005C8012)
    pen = gdi32.CreatePen(0, 1, 0x0045630D)
    old_br = gdi32.SelectObject(hdc, brush)
    old_pn = gdi32.SelectObject(hdc, pen)
    gdi32.RoundRect(hdc, 1, 1, size - 1, size - 1, 8, 8)

    gdi32.SetBkMode(hdc, 1)
    gdi32.SetTextColor(hdc, 0x00FFFFFF)
    hfont = gdi32.CreateFontW(-17, 0, 0, 0, 800, 0, 0, 0, 0, 0, 0, 4, 0, "Arial")
    old_fn = gdi32.SelectObject(hdc, hfont)
    rc = W.RECT(0, 7, size, size)
    user32.DrawTextW(hdc, "MT", 2, C.byref(rc), 0x01 | 0x20)

    gdi32.SelectObject(hdc, old_fn)
    gdi32.SelectObject(hdc, old_br)
    gdi32.SelectObject(hdc, old_pn)
    gdi32.SelectObject(hdc, old_bm)
    gdi32.DeleteObject(hfont)
    gdi32.DeleteObject(brush)
    gdi32.DeleteObject(pen)
    gdi32.DeleteDC(hdc)
    user32.ReleaseDC(0, hdc_screen)

    ii = ICONINFO(True, 0, 0, hbm_mask, hbm_color)
    hicon = user32.CreateIconIndirect(C.byref(ii))
    gdi32.DeleteObject(hbm_color)
    gdi32.DeleteObject(hbm_mask)
    return int(hicon or user32.LoadIconW(None, C.c_void_p(32512)))


def unique_output_docx(src: Path) -> Path:
    cand = src.with_name(f"{src.stem}_公式版.docx")
    idx = 2
    while cand.exists():
        cand = src.with_name(f"{src.stem}_公式版_{idx}.docx")
        idx += 1
    return cand


def _desktop_mutex_name() -> str:
    dbuf = C.create_unicode_buffer(128)
    dlen = W.DWORD()
    user32.GetUserObjectInformationW(
        user32.GetThreadDesktop(kernel32.GetCurrentThreadId()), 2, dbuf, C.sizeof(dbuf), C.byref(dlen)
    )
    desk_tag = "".join(ch if ch.isalnum() else "_" for ch in (dbuf.value or "Default"))
    return f"Local\\QuickMathPasteTray_{desk_tag}"


def stop_running_daemon(timeout_s: float = 8.0) -> int:
    """Verified stop protocol (WIN-07): returns 0 if stopped, 1 if not running, 2 if timed out."""
    hwnd = int(user32.FindWindowW(TRAY_WND_CLASS, TRAY_WND_TITLE) or 0)
    if not hwnd:
        return 1
    user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        cur = int(user32.FindWindowW(TRAY_WND_CLASS, TRAY_WND_TITLE) or 0)
        if not cur or not user32.IsWindow(cur):
            # Also confirm mutex is released
            mname = _desktop_mutex_name()
            hm = kernel32.OpenMutexW(0x00100000, False, mname)  # SYNCHRONIZE
            if not hm:
                return 0
            kernel32.CloseHandle(hm)
        time.sleep(0.05)
    return 2


# ── Main Tray Daemon with Dedicated Background Worker Queue ──────────────────

class TrayDaemon:
    def __init__(self) -> None:
        self.cfg, self._boot_warnings = load_config_validated()
        self.hwnd: int = 0
        self.hicon: int = 0
        self._mutex: int = 0
        self._owns_icon: bool = False
        self._registered_hotkey: str = ""
        self._hotkey_ok: bool = False
        self._msg_taskbar_created: int = 0
        self.nid = NOTIFYICONDATAW()
        self._wndproc_ref = WNDPROC(self._wndproc)

        # Worker queue & concurrency guards (WIN-06)
        self._task_queue: queue.Queue[Optional[tuple[str, Any]]] = queue.Queue(maxsize=4)
        self._busy_lock = threading.Lock()
        self._is_busy: bool = False
        self._in_batch: bool = False
        self._cancel_event = threading.Event()
        self._worker = threading.Thread(target=self._worker_loop, name="QuickMathPasteWorker", daemon=True)

    def notify(self, title: str, msg: str, flags: int = 0x01) -> None:
        try:
            if not self.hwnd:
                return
            self.nid.uFlags = NIF_INFO
            self.nid.szInfoTitle = title[:63]
            self.nid.szInfo = msg[:255]
            self.nid.dwInfoFlags = flags
            shell32.Shell_NotifyIconW(NIM_MODIFY, C.byref(self.nid))
        except Exception as exc:
            log_runtime_event("WARN", "notify_failed", str(exc))

    def _write_status_file(self, running: bool) -> None:
        try:
            FALLBACK_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            status_path = FALLBACK_LOG_PATH.parent / "tray_status.json"
            payload = {
                "version": __version__,
                "running": running,
                "pid": os.getpid(),
                "hwnd": int(self.hwnd or 0),
                "hotkeyRegistered": self._hotkey_ok,
                "hotkey": self._registered_hotkey or self.cfg.get("hotkey", ""),
                "usingAppDataFallback": USING_APPDATA_FALLBACK,
                "updatedAt": datetime.datetime.now().isoformat(timespec="seconds"),
            }
            status_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:
            log_runtime_event("WARN", "status_write_failed", str(exc))

    def _sync_hotkey_registration(self, desired_spec: str) -> bool:
        """Dynamically re-register hotkey only when changed; keep previous hotkey on failure (WIN-08) Main Thread."""
        if not self.hwnd:
            return False
        if desired_spec == self._registered_hotkey and self._hotkey_ok:
            return True

        try:
            mods, vk = parse_hotkey_spec(desired_spec)
        except Exception as exc:
            self.notify("快捷键格式无效", str(exc)[:220], flags=0x02)
            return False

        # Probe registration on temporary ID 2 first so existing ID 1 isn't lost if occupied!
        if not user32.RegisterHotKey(self.hwnd, 2, mods, vk):
            self.notify(
                "新快捷键被其他软件占用",
                f"无法注册 {desired_spec}，已保留原快捷键 {self._registered_hotkey or '无'}。",
                flags=0x02,
            )
            return False

        user32.UnregisterHotKey(self.hwnd, 2)
        if self._hotkey_ok:
            user32.UnregisterHotKey(self.hwnd, 1)
        ok = bool(user32.RegisterHotKey(self.hwnd, 1, mods, vk))
        self._hotkey_ok = ok
        if ok:
            self._registered_hotkey = desired_spec
            self.nid.uFlags = NIF_TIP
            self.nid.szTip = f"数学公式秒贴 v{__version__} ({desired_spec})"
            shell32.Shell_NotifyIconW(NIM_MODIFY, C.byref(self.nid))
            self._write_status_file(running=True)
        return ok

    def _enqueue_task(self, kind: str, payload: Any) -> None:
        with self._busy_lock:
            if self._is_busy:
                if self._in_batch:
                    self.notify("正在后台批量转换文档", "请等待当前批次完成，或右键托盘图标点击「取消当前批量转换」。", flags=0x02)
                else:
                    self.notify("正在处理上一条公式", "请稍候片刻再试。", flags=0x01)
                return
            self._is_busy = True
            self._cancel_event.clear()

        try:
            self._task_queue.put_nowait((kind, payload))
        except queue.Full:
            with self._busy_lock:
                self._is_busy = False
            self.notify("任务队列已满", "请稍候再试。", flags=0x02)

    def _worker_loop(self) -> None:
        with _com_apartment():
            while True:
                task = self._task_queue.get()
                if task is None:
                    self._task_queue.task_done()
                    break
                kind, payload = task
                try:
                    if kind == "magic":
                        target, clipboard_only = payload
                        self._run_magic_action_worker(target, clipboard_only=clipboard_only)
                    elif kind == "batch_docx":
                        self._run_convert_files_batch_worker(payload)
                except Exception as exc:
                    tb = traceback.format_exc()
                    log_runtime_event("ERROR", f"worker_{kind}_exception", f"{exc}\n{tb}")
                    self.notify("数学公式秒贴 · 运行异常", f"{exc}（详情已记录至 runtime.log）", flags=0x03)
                finally:
                    with self._busy_lock:
                        self._is_busy = False
                        self._in_batch = False
                    self._task_queue.task_done()

    def _run_convert_files_batch_worker(self, docx_files: list[Path]) -> None:
        """WIN-06 fix: Per-file try/except isolation + cancellation + preserved/failed summary!"""
        with self._busy_lock:
            self._in_batch = True

        t0 = time.perf_counter()
        total_eq = 0
        total_preserved = 0
        succeeded: list[Path] = []
        failed: list[tuple[str, str]] = []
        canceled = False
        default_sz = float(self.cfg.get("default_font_size_pt", 10.5))

        for src in docx_files:
            if self._cancel_event.is_set():
                canceled = True
                break
            try:
                out_p = unique_output_docx(src)
                res = convert_docx_to_mathtype(src, out_p, default_size_pt=default_sz)
                total_eq += int(res.get("totalMathTypeObjects", 0))
                total_preserved += int(res.get("totalPreserved", 0))
                succeeded.append(out_p)
                if res.get("diagnostics"):
                    log_runtime_event(
                        "INFO",
                        "docx_preserved_items",
                        json.dumps({"file": src.name, "items": res["diagnostics"][:10]}, ensure_ascii=False),
                    )
            except Exception as exc:
                failed.append((src.name, f"{type(exc).__name__}: {exc}"))
                log_runtime_event("WARN", "docx_convert_failed", f"{src}: {exc}")

        ms = (time.perf_counter() - t0) * 1000
        pres_note = f"（另有 {total_preserved} 处超纲公式已原样保留）" if total_preserved > 0 else ""

        if canceled:
            self.notify(
                "批量转换已取消",
                f"已完成 {len(succeeded)}/{len(docx_files)} 份文档（共 {total_eq} 个公式）{pres_note}。",
                flags=0x02,
            )
            return

        if failed and not succeeded:
            first_name, first_err = failed[0]
            self.notify(
                "文档转换失败",
                f"{first_name}：{first_err[:160]}",
                flags=0x03,
            )
            return

        if failed:
            fail_names = "、".join(n for n, _ in failed[:3])
            self.notify(
                "批量转换部分完成",
                f"成功 {len(succeeded)} 份（{total_eq} 个公式），失败 {len(failed)} 份（{fail_names}，详见日志）{pres_note}。",
                flags=0x02,
            )
            return

        if len(succeeded) == 1:
            self.notify(
                "数学公式秒贴 · 整卷转换完成",
                f"已生成：{succeeded[0].name}\n共转换 {total_eq} 个公式{pres_note}（耗时 {ms:.0f} ms）",
            )
        else:
            self.notify(
                "数学公式秒贴 · 批量转换完成",
                f"成功转换 {len(succeeded)} 份文档、共 {total_eq} 个公式{pres_note}（耗时 {ms:.0f} ms）",
            )

    def _run_magic_action_worker(self, target: EditorTarget, *, clipboard_only: bool = False) -> None:
        # 1. Check if clipboard holds copied .docx file(s)
        raw_paths = get_clipboard_docx_files_safe(self.hwnd)
        docx_files = [Path(p) for p in raw_paths if p.lower().endswith(".docx") and Path(p).exists()]
        if docx_files:
            self._run_convert_files_batch_worker(docx_files)
            return

        # 2. Snapshot clipboard safely (preserving Unicode, HTML, RTF, DIB + sequence number)
        snap = snapshot_clipboard(self.hwnd)
        if snap is None:
            self.notify("剪贴板正忙", "无法读取剪贴板，请稍后重试。", flags=0x02)
            return

        raw_text = snap.plain_text
        if not raw_text.strip():
            self.notify("剪贴板无可用文本", "请先复制带公式的题目文字或 .docx 文件后再按快捷键。", flags=0x02)
            return

        if len(raw_text) > MAX_CLIPBOARD_TEXT_CHARS:
            self.notify(
                "复制内容过长",
                f"单次剪贴板文本超过上限（{MAX_CLIPBOARD_TEXT_CHARS} 字符），请分段复制或使用 .docx 整卷转换。",
                flags=0x02,
            )
            return

        default_sz = float(self.cfg.get("default_font_size_pt", 10.5))
        is_editor = (not clipboard_only) and target.is_supported_editor

        if is_editor and bool(self.cfg.get("follow_cursor_style", True)):
            sz, rgb = probe_target_style(target, default_size_pt=default_sz)
        else:
            sz, rgb = default_sz, (0, 0, 0)

        rtf_bytes, stats = build_clipboard_rtf(
            raw_text,
            size_pt=sz,
            rgb=rgb,
            fallback_log_path=FALLBACK_LOG_PATH,
            auto_bare_math=bool(self.cfg.get("auto_bare_math", True)),
        )

        # 3. Transactional clipboard write with valid owner HWND (WIN-02!)
        ok_write, seq_after_write, write_err = write_clipboard_rtf_transaction(
            self.hwnd, rtf_bytes, raw_text, backup=snap
        )
        if not ok_write:
            log_runtime_event("WARN", "clipboard_write_failed", write_err)
            self.notify("剪贴板写入失败（未执行粘贴）", write_err, flags=0x03)
            return

        # 4. If triggered from tray menu or outside Word/WPS, NEVER blindly fire Ctrl+V (WIN-04)!
        if not is_editor:
            fb_msg = f"（含 {stats['fallbacks']} 处异常语法已标黄）" if stats["fallbacks"] > 0 else ""
            self.notify(
                "公式已在剪贴板就绪",
                f"已转换 {stats['equations']} 个公式{fb_msg}，请切回 Word 或 WPS 按 Ctrl+V 粘贴。",
            )
            return

        # 5. Inside verified Word / WPS target: try synchronous Window-bound COM Paste first!
        pasted_com = paste_to_target_via_com(target)
        if pasted_com:
            # Synchronous COM Paste has already consumed CF_RTF!
            # Restore original clipboard formats ONLY if sequence number hasn't changed (WIN-03!).
            restore_clipboard_snapshot(self.hwnd, snap, expected_seq=seq_after_write)
        else:
            # Verified keyboard fallback: checks target HWND still focused, modifiers released, and UIPI!
            # Note (WIN-03): Do NOT wipe CF_RTF on a blind 180ms timer — leaving CF_RTF + CF_UNICODETEXT
            # ensures busy editors never paste raw LaTeX and manual Ctrl+V works if UIPI blocked SendInput!
            sent_ok, kb_err = send_ctrl_v_verified(target.hwnd)
            if not sent_ok:
                self.notify("已转换至剪贴板（请手动粘贴）", kb_err, flags=0x02)
                return

        if stats["fallbacks"] > 0:
            self.notify(
                "存在需人工核对的公式语法",
                f"已粘贴 {stats['equations']} 个公式；有 {stats['fallbacks']} 处不支持/异常语法已标黄保留并记入日志。",
                flags=0x02,
            )

    def pick_and_convert_docx(self) -> None:
        buf_cap = 32768  # Supports multi-path / long Unicode paths cleanly
        buf = C.create_unicode_buffer(buf_cap)
        ofn = OPENFILENAMEW()
        ofn.lStructSize = C.sizeof(OPENFILENAMEW)
        ofn.hwndOwner = self.hwnd
        ofn.lpstrFilter = "Word 文档 (*.docx)\x00*.docx\x00\x00"
        ofn.lpstrFile = C.cast(buf, W.LPWSTR)
        ofn.nMaxFile = buf_cap
        ofn.lpstrTitle = "选择需要转为真 MathType 公式的 Word 文档（原件不会覆盖）"
        ofn.Flags = 0x00080000 | 0x00001000 | 0x00000008  # OFN_EXPLORER | OFN_FILEMUSTEXIST | OFN_NOCHANGEDIR
        if comdlg32.GetOpenFileNameW(C.byref(ofn)) and buf.value:
            self._enqueue_task("batch_docx", [Path(buf.value)])

    def show_context_menu(self) -> None:
        hmenu = user32.CreatePopupMenu()
        if not hmenu:
            return
        try:
            hk = self._registered_hotkey or self.cfg.get("hotkey", "Ctrl+Shift+M")
            bare_flag = MF_CHECKED if self.cfg.get("auto_bare_math", True) else MF_UNCHECKED
            auto_flag = MF_CHECKED if is_autostart_enabled() else MF_UNCHECKED

            user32.AppendMenuW(hmenu, MF_GRAYED, 0, f"🏷️ 数学公式秒贴 (QuickMathPaste) v{__version__}")
            user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(hmenu, 0x0000, ID_CMD_PASTE, f"⚡ 转换剪贴板公式供粘贴 ({hk})")
            user32.AppendMenuW(hmenu, 0x0000, ID_CMD_CONVERT_FILE, "📄 选择 .docx 整卷转真 MathType...")
            with self._busy_lock:
                if self._in_batch:
                    user32.AppendMenuW(hmenu, 0x0000, ID_CMD_CANCEL_BATCH, "⏹️ 取消当前批量转换")
            user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(hmenu, bare_flag, ID_CMD_TOGGLE_BARE, "✨ 智能识别无 $ 纯文本公式")
            user32.AppendMenuW(hmenu, auto_flag, ID_CMD_AUTOSTART, "🚀 开机自动启动")
            user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(hmenu, 0x0000, ID_CMD_OPEN_LOGS, "📋 查看诊断与兜底日志目录")
            user32.AppendMenuW(hmenu, 0x0000, ID_CMD_OPEN_CONFIG, "⚙️ 打开配置文件 (config.json)")
            user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(hmenu, 0x0000, ID_CMD_EXIT, "❌ 退出 数学公式秒贴")

            pt = W.POINT()
            user32.GetCursorPos(C.byref(pt))
            user32.SetForegroundWindow(self.hwnd)
            user32.TrackPopupMenu(hmenu, 0x0002, pt.x, pt.y, 0, self.hwnd, None)
            user32.PostMessageW(self.hwnd, 0, 0, 0)
        finally:
            user32.DestroyMenu(hmenu)

    def _reload_config_live(self) -> None:
        new_cfg, warns = load_config_validated()
        self.cfg = new_cfg
        self._sync_hotkey_registration(new_cfg["hotkey"])
        if warns:
            self.notify("配置校验提示", warns[0][:220], flags=0x02)

    def _wndproc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        # Top-level exception firewall: NEVER allow Python exceptions to escape WNDPROC (WIN-06)!
        try:
            if self._msg_taskbar_created and msg == self._msg_taskbar_created:
                # Re-add tray icon automatically when Windows Explorer restarts!
                self.nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
                shell32.Shell_NotifyIconW(NIM_ADD, C.byref(self.nid))
                return 0

            if msg == WM_HOTKEY and wparam == 1:
                # Capture exact user foreground window IMMEDIATELY before any work!
                target = capture_foreground_target()
                self._reload_config_live()
                self._enqueue_task("magic", (target, False))
                return 0

            if msg == WM_TRAY:
                if lparam == WM_RBUTTONUP:
                    self.show_context_menu()
                elif lparam == WM_LBUTTONDBLCLK:
                    self.pick_and_convert_docx()
                return 0

            if msg == WM_COMMAND:
                cmd_id = wparam & 0xFFFF
                if cmd_id == ID_CMD_PASTE:
                    self._reload_config_live()
                    # Menu click already stole focus from editor -> convert clipboard safely without blind Ctrl+V!
                    self._enqueue_task("magic", (EditorTarget(0, 0, 0, ""), True))
                elif cmd_id == ID_CMD_CONVERT_FILE:
                    self.pick_and_convert_docx()
                elif cmd_id == ID_CMD_CANCEL_BATCH:
                    self._cancel_event.set()
                    self.notify("正在取消批量转换", "将在当前文档处理完毕后停止后续任务。")
                elif cmd_id == ID_CMD_TOGGLE_BARE:
                    cur = bool(self.cfg.get("auto_bare_math", True))
                    self.cfg["auto_bare_math"] = not cur
                    if save_config_atomic(self.cfg):
                        state_str = "已开启" if not cur else "已关闭"
                        self.notify(
                            "智能裸公式识别" + state_str,
                            "现在直接复制 y=2x+1 等纯文本算式也会自动转为 MathType。"
                            if not cur
                            else "现在仅转换带 $...$ 标记的公式。",
                        )
                    else:
                        self.notify("保存配置失败", "无法写入配置文件，本次切换仅在当前会话生效。", flags=0x02)
                elif cmd_id == ID_CMD_AUTOSTART:
                    want = not is_autostart_enabled()
                    if set_autostart_enabled(want):
                        self.notify(
                            "开机自动启动已开启" if want else "开机自动启动已关闭",
                            "下次开机将静默在右下角就绪（移动本文件夹后请重新勾选一次）。"
                            if want
                            else "已从系统启动目录移除。",
                        )
                    else:
                        self.notify("开机自启设置失败", "无法写入系统启动目录，请检查安全软件拦截设置。", flags=0x02)
                elif cmd_id == ID_CMD_OPEN_LOGS:
                    FALLBACK_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
                    if not FALLBACK_LOG_PATH.exists():
                        FALLBACK_LOG_PATH.write_text("", encoding="utf-8")
                    os.startfile(str(FALLBACK_LOG_PATH.parent))
                elif cmd_id == ID_CMD_OPEN_CONFIG:
                    if not CONFIG_PATH.exists():
                        save_config_atomic(self.cfg)
                    os.startfile(str(CONFIG_PATH))
                elif cmd_id == ID_CMD_EXIT:
                    self._cancel_event.set()
                    user32.DestroyWindow(hwnd)
                elif cmd_id == ID_CMD_PING_ALIVE:
                    self._reload_config_live()
                    hk = self._registered_hotkey or self.cfg.get("hotkey", "Ctrl+Shift+M")
                    self.notify("数学公式秒贴 已在后台运行", f"直接使用快捷键 {hk} 即可粘贴公式或转换 .docx 文件。")
                return 0

            if msg == WM_CLOSE:
                self._cancel_event.set()
                user32.DestroyWindow(hwnd)
                return 0

            if msg == WM_DESTROY:
                if self._hotkey_ok:
                    user32.UnregisterHotKey(hwnd, 1)
                    self._hotkey_ok = False
                shell32.Shell_NotifyIconW(NIM_DELETE, C.byref(self.nid))
                self._write_status_file(running=False)
                user32.PostQuitMessage(0)
                return 0

        except Exception as exc:
            tb = traceback.format_exc()
            log_runtime_event("ERROR", "wndproc_exception", f"msg=0x{msg:04X}: {exc}\n{tb}")
            self.notify("数学公式秒贴 · 操作提示", str(exc)[:220], flags=0x03)
            return 0

        return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

    def _is_same_version_running(self, existing_hwnd: int) -> bool:
        """Return True iff the active tray window belongs to this exact version & directory."""
        if not existing_hwnd:
            return False
        try:
            status_path = FALLBACK_LOG_PATH.parent / "tray_status.json"
            if not status_path.exists():
                return False
            st = json.loads(status_path.read_text(encoding="utf-8"))
            return (
                bool(st.get("running"))
                and st.get("version") == __version__
                and int(st.get("hwnd") or 0) == int(existing_hwnd)
            )
        except Exception:
            return False

    def run(self, *, silent_boot: bool = False) -> int:
        mutex_name = _desktop_mutex_name()
        self._mutex = int(kernel32.CreateMutexW(None, True, mutex_name) or 0)
        if C.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            existing_hwnd = int(user32.FindWindowW(TRAY_WND_CLASS, TRAY_WND_TITLE) or 0)
            if self._mutex:
                kernel32.CloseHandle(self._mutex)
                self._mutex = 0
            # Same version already active -> 100% idempotent wakeup (never interrupts active conversions!)
            if self._is_same_version_running(existing_hwnd):
                if existing_hwnd:
                    user32.PostMessageW(existing_hwnd, WM_COMMAND, ID_CMD_PING_ALIVE, 0)
                return 0
            # Older version active -> execute verified stop-and-wait handoff before taking over!
            rc_stop = stop_running_daemon(timeout_s=8.0)
            if rc_stop == 2:
                return 2
            self._mutex = int(kernel32.CreateMutexW(None, True, mutex_name) or 0)
            if C.get_last_error() == 183:
                if self._mutex:
                    kernel32.CloseHandle(self._mutex)
                    self._mutex = 0
                return 0

        try:
            self.hicon = create_mt_tray_icon()
            self._owns_icon = bool(self.hicon)
            self._msg_taskbar_created = int(user32.RegisterWindowMessageW("TaskbarCreated") or 0)

            hinst = kernel32.GetModuleHandleW(None)
            user32.RegisterClassW.argtypes = [C.POINTER(WNDCLASSW)]
            user32.RegisterClassW.restype = W.ATOM
            shell32.Shell_NotifyIconW.argtypes = [W.DWORD, C.POINTER(NOTIFYICONDATAW)]
            shell32.Shell_NotifyIconW.restype = W.BOOL
            comdlg32.GetOpenFileNameW.argtypes = [C.POINTER(OPENFILENAMEW)]
            comdlg32.GetOpenFileNameW.restype = W.BOOL

            wc = WNDCLASSW()
            wc.lpfnWndProc = self._wndproc_ref
            wc.hInstance = hinst
            wc.lpszClassName = TRAY_WND_CLASS
            user32.RegisterClassW(C.byref(wc))

            self.hwnd = int(
                user32.CreateWindowExW(0, TRAY_WND_CLASS, TRAY_WND_TITLE, 0, 0, 0, 0, 0, 0, 0, hinst, None) or 0
            )
            if not self.hwnd:
                log_runtime_event("ERROR", "create_window_failed", f"err={C.get_last_error()}")
                return 1

            hk_str = self.cfg.get("hotkey", "Ctrl+Shift+M")
            mods, vk = parse_hotkey_spec(hk_str)
            self._hotkey_ok = bool(user32.RegisterHotKey(self.hwnd, 1, mods, vk))
            if self._hotkey_ok:
                self._registered_hotkey = hk_str

            self.nid.cbSize = C.sizeof(NOTIFYICONDATAW)
            self.nid.hWnd = self.hwnd
            self.nid.uID = 1
            self.nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
            self.nid.uCallbackMessage = WM_TRAY
            self.nid.hIcon = self.hicon
            self.nid.szTip = f"数学公式秒贴 v{__version__} ({hk_str})"
            tray_ok = bool(shell32.Shell_NotifyIconW(NIM_ADD, C.byref(self.nid)))

            self._worker.start()
            self._write_status_file(running=True)
            log_runtime_event(
                "INFO",
                "daemon_started",
                f"ver={__version__} tray={tray_ok} hotkey_ok={self._hotkey_ok} hk={hk_str} appdata_fb={USING_APPDATA_FALLBACK}",
            )

            if self._boot_warnings:
                self.notify("配置文件已自动修正", self._boot_warnings[0][:220], flags=0x02)
            elif not self._hotkey_ok:
                self.notify(
                    "快捷键被其他软件占用",
                    f"无法注册 {hk_str}，请右键右下角绿标打开 config.json 修改快捷键（保存后按一次菜单即刻生效）。",
                    flags=0x02,
                )
            elif not silent_boot:
                ro_note = "（当前目录只读，日志与配置已自动存入用户目录）" if USING_APPDATA_FALLBACK else ""
                self.notify(
                    f"数学公式秒贴 v{__version__} 已就绪",
                    f"复制题目回 Word/WPS 按 {hk_str} 即可粘为真 MathType；复制 .docx 按 {hk_str} 转整卷。{ro_note}",
                )

            msg = W.MSG()
            while user32.GetMessageW(C.byref(msg), 0, 0, 0) > 0:
                user32.TranslateMessage(C.byref(msg))
                user32.DispatchMessageW(C.byref(msg))
            return 0
        finally:
            try:
                self._task_queue.put_nowait(None)
            except Exception:
                pass
            if self._owns_icon and self.hicon:
                user32.DestroyIcon(self.hicon)
                self.hicon = 0
            if self._mutex:
                kernel32.ReleaseMutex(self._mutex)
                kernel32.CloseHandle(self._mutex)
                self._mutex = 0


def main(argv: Optional[list[str]] = None) -> int:
    if sys.platform != "win32":
        print("QuickMathPaste tray companion requires Windows.", file=sys.stderr)
        return 1

    args = sys.argv[1:] if argv is None else argv
    if "--stop" in args:
        return stop_running_daemon(timeout_s=8.0)

    if "--restart" in args:
        rc = stop_running_daemon(timeout_s=8.0)
        if rc == 2:
            log_runtime_event("WARN", "restart_stop_timeout", "Existing instance busy > 8s; keeping existing instance")
            return 2

    if "--selfcheck" in args:
        from .cli import run_doctor
        info = run_doctor()
        return 0 if info.get("abiOk") and info.get("smokeCompileOk") else 1

    return TrayDaemon().run(silent_boot=("--silent" in args))


if __name__ == "__main__":
    raise SystemExit(main())
