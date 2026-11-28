"""Flat Version-Folder Release Builder for D:\\数学公式秒贴 (QuickMathPaste).

Upgrades in v1.3.0:
  - UTF-16 surrogate-safe VBScript string encoding (supports non-BMP / Emoji installation paths).
  - Idempotent launcher (启动_数学公式秒贴.vbs) that wakes existing daemon without killing active batch jobs,
    plus pre-flight environment selfcheck with visible MsgBox if runtime is damaged/blocked!
  - Verified stop script (退出_数学公式秒贴.vbs) that waits for actual window/mutex exit before confirming.
  - Visible 1-click diagnostic script (环境自检与排错.bat) + dependency dist-info & SHA-256 build manifest.
"""

from __future__ import annotations
import argparse
import datetime
import hashlib
import json
from pathlib import Path
import re
import shutil
import struct
import sys
import tempfile
import zipfile

SRC_DIR = Path(__file__).resolve().parent.parent          # ...\vX.Y.Z_xxx【当前最新】\03_核心程序源码
CUR_VER_DIR = SRC_DIR.parent                              # ...\vX.Y.Z_xxx【当前最新】
REPO_ROOT = CUR_VER_DIR.parent                            # D:\数学公式秒贴 (QuickMathPaste)
CHANGELOG_FILE = REPO_ROOT / "修改日志总览 (CHANGELOG).md"


def vbs_chrw_literal(s: str) -> str:
    """Encode arbitrary Unicode string (including supplementary-plane Emoji) into pure-ASCII VBScript."""
    parts: list[str] = []
    buf = ""
    for ch in s:
        cp = ord(ch)
        if 32 <= cp <= 126 and ch != '"':
            buf += ch
        else:
            if buf:
                parts.append(f'"{buf}"')
                buf = ""
            if ch == '"':
                parts.append('""""')
            else:
                u16 = ch.encode("utf-16-le")
                for off in range(0, len(u16), 2):
                    (s16,) = struct.unpack_from("<h", u16, off)
                    parts.append(f"ChrW({s16})")
    if buf:
        parts.append(f'"{buf}"')
    return " & ".join(parts) if parts else '""'


def bump_semver(ver: str, part: str) -> str:
    major, minor, patch = (int(x) for x in ver.split(".")[:3])
    if part == "major":
        return f"{major + 1}.0.0"
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def sync_version_in_src(src_dir: Path, ver: str, today: str) -> None:
    (src_dir / "VERSION").write_text(ver + "\n", encoding="utf-8")
    init_f = src_dir / "formula_paste" / "__init__.py"
    txt = init_f.read_text(encoding="utf-8")
    txt = re.sub(r'__version__\s*=\s*"[^"]+"', f'__version__ = "{ver}"', txt)
    txt = re.sub(r'__release_date__\s*=\s*"[^"]+"', f'__release_date__ = "{today}"', txt)
    init_f.write_text(txt, encoding="utf-8")

    pyp = src_dir / "pyproject.toml"
    if pyp.exists():
        pt = pyp.read_text(encoding="utf-8")
        pt = re.sub(r'(?m)^version\s*=\s*"[^"]+"', f'version = "{ver}"', pt, count=1)
        pyp.write_text(pt, encoding="utf-8")


def _make_start_vbs(is_portable: bool) -> str:
    title_msg = vbs_chrw_literal("数学公式秒贴 (QuickMathPaste)")
    err_missing_msg = vbs_chrw_literal("未找到内置 Python 运行环境（app\\runtime\\pythonw.exe），请确认解压完整且未被杀毒软件误隔离。")
    err_boot_msg = vbs_chrw_literal("启动自检未通过，请双击「环境自检与排错.bat」查看具体原因。")

    if is_portable:
        locate_block = """rootDir = fso.GetParentFolderName(WScript.ScriptFullName)
workDir = rootDir & "\\app"
pywExe  = workDir & "\\runtime\\pythonw.exe"
If Not fso.FileExists(pywExe) Then
    MsgBox """ + err_missing_msg + """, 16, """ + title_msg + """
    WScript.Quit 1
End If"""
    else:
        cn_src_expr = vbs_chrw_literal("\\03_核心程序源码")
        locate_block = f"""verDir  = fso.GetParentFolderName(WScript.ScriptFullName)
workDir = verDir & {cn_src_expr}
pywExe  = workDir & "\\runtime\\pythonw.exe"
If Not fso.FileExists(pywExe) Then
    userHome = sh.ExpandEnvironmentStrings("%USERPROFILE%")
    pywExe = userHome & "\\.cache\\codex-runtimes\\codex-primary-runtime\\dependencies\\python\\pythonw.exe"
End If
If Not fso.FileExists(pywExe) Then
    pywExe = "pythonw.exe"
End If"""

    # Idempotent launch by default (wakes existing daemon safely without killing active batch jobs!);
    # supports explicit --restart when upgrading versions.
    return f"""Set fso = CreateObject("Scripting.FileSystemObject")
Set sh  = CreateObject("WScript.Shell")
{locate_block}

extraArgs = ""
isSilent = False
If WScript.Arguments.Count > 0 Then
    For i = 0 To WScript.Arguments.Count - 1
        arg = WScript.Arguments(i)
        If arg = "--silent" Then
            extraArgs = extraArgs & " --silent"
            isSilent = True
        ElseIf arg = "--restart" Then
            extraArgs = extraArgs & " --restart"
        End If
    Next
End If

sh.CurrentDirectory = workDir
If Not isSilent Then
    rcCheck = sh.Run(\"\"\"\" & pywExe & \"\"\" -m formula_paste.tray_app --selfcheck", 0, True)
    If rcCheck <> 0 Then
        MsgBox {err_boot_msg}, 16, {title_msg}
        WScript.Quit rcCheck
    End If
End If
sh.Run \"\"\"\" & pywExe & \"\"\" -m formula_paste.tray_app" & extraArgs, 0, False
"""


def _make_stop_vbs(is_portable: bool) -> str:
    title_msg = vbs_chrw_literal("数学公式秒贴 (QuickMathPaste)")
    done_msg = vbs_chrw_literal("数学公式秒贴 (QuickMathPaste) 已安全退出后台运行。")
    not_running_msg = vbs_chrw_literal("数学公式秒贴 当前未在后台运行。")
    busy_msg = vbs_chrw_literal("后台正在执行文档转换，等待超时暂未退出，请稍后再试。")

    if is_portable:
        locate_block = """rootDir = fso.GetParentFolderName(WScript.ScriptFullName)
workDir = rootDir & "\\app"
pywExe  = workDir & "\\runtime\\pythonw.exe" """
    else:
        cn_src_expr = vbs_chrw_literal("\\03_核心程序源码")
        locate_block = f"""verDir  = fso.GetParentFolderName(WScript.ScriptFullName)
workDir = verDir & {cn_src_expr}
pywExe  = workDir & "\\runtime\\pythonw.exe"
If Not fso.FileExists(pywExe) Then
    userHome = sh.ExpandEnvironmentStrings("%USERPROFILE%")
    pywExe = userHome & "\\.cache\\codex-runtimes\\codex-primary-runtime\\dependencies\\python\\pythonw.exe"
End If
If Not fso.FileExists(pywExe) Then
    pywExe = "pythonw.exe"
End If"""

    return f"""Set fso = CreateObject("Scripting.FileSystemObject")
Set sh  = CreateObject("WScript.Shell")
{locate_block}
sh.CurrentDirectory = workDir
rc = sh.Run(\"\"\"\" & pywExe & \"\"\" -m formula_paste.tray_app --stop", 0, True)
If rc = 0 Then
    MsgBox {done_msg}, 64, {title_msg}
ElseIf rc = 1 Then
    MsgBox {not_running_msg}, 64, {title_msg}
Else
    MsgBox {busy_msg}, 48, {title_msg}
End If
"""


def write_version_launchers_and_note(ver_dir: Path, ver: str, title: str, today: str, summary_note: str) -> None:
    (ver_dir / "启动_数学公式秒贴.vbs").write_bytes(_make_start_vbs(is_portable=False).encode("ascii"))
    (ver_dir / "退出_数学公式秒贴.vbs").write_bytes(_make_stop_vbs(is_portable=False).encode("ascii"))

    for old_md in ver_dir.glob("本版说明*.md"):
        old_md.unlink()

    note_md = f"""# 数学公式秒贴 (QuickMathPaste) v{ver} · {title}

- **版本号**：`v{ver}`
- **发布日期**：`{today}`
- **核心摘要**：{summary_note}

---

## 本版本目录结构

- **`01_发给同事的便携包\\`**：已打包好的免安装绿色版 `.zip`（Windows x64），解压即可使用。
- **`02_配置与运行日志\\`**：快捷键配置文件 `config.json`、异常公式兜底日志 `fallback_cases.jsonl` 与运行诊断日志 `runtime.log`。
- **`03_核心程序源码\\`**：本版本完整展开的 Python 核心模块（`formula_paste\\`）、回归测试与构建脚本。
- **`启动_数学公式秒贴.vbs`**：幂等启动（或唤醒）后台托盘（默认快捷键 `Ctrl + Shift + M`，升级切换可传 `--restart`）。
- **`退出_数学公式秒贴.vbs`**：确认进程与互斥体安全释放后关闭后台运行。
"""
    (ver_dir / f"本版说明 (v{ver}).md").write_text(note_md, encoding="utf-8")


def locate_base_python_dir() -> Path:
    cand1 = Path(sys.executable).resolve().parent
    if (cand1 / "pythonw.exe").exists() and (cand1 / "DLLs").exists():
        return cand1
    cand2 = Path.home() / ".cache" / "codex-runtimes" / "codex-primary-runtime" / "dependencies" / "python"
    if (cand2 / "pythonw.exe").exists():
        return cand2
    raise FileNotFoundError("Could not locate base Windows Python directory")


def build_portable_zip_from_src(src_dir: Path, ver: str, out_zip: Path) -> None:
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp_str:
        staging = Path(tmp_str) / "pkg"
        app_dir = staging / "app"
        rt_dir = app_dir / "runtime"
        (rt_dir / "DLLs").mkdir(parents=True, exist_ok=True)
        (rt_dir / "site-packages").mkdir(parents=True, exist_ok=True)
        (app_dir / "logs").mkdir(parents=True, exist_ok=True)

        src_py = locate_base_python_dir()
        for fname in ("python.exe", "pythonw.exe", "python3.dll", "python312.dll", "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt"):
            if (src_py / fname).exists():
                shutil.copy2(src_py / fname, rt_dir / fname)

        needed_dlls = (
            "libffi-8.dll", "_ctypes.pyd", "pyexpat.pyd", "_elementtree.pyd",
            "_bz2.pyd", "_lzma.pyd", "unicodedata.pyd", "select.pyd", "_queue.pyd", "_uuid.pyd",
        )
        for dname in needed_dlls:
            p = src_py / "DLLs" / dname
            if p.exists():
                shutil.copy2(p, rt_dir / "DLLs" / dname)

        stdlib_src = src_py / "Lib"
        skip_top = {
            "site-packages", "test", "tests", "tkinter", "turtledemo", "idlelib",
            "pydoc_data", "ensurepip", "lib2to3", "venv", "distutils", "curses",
            "sqlite3", "multiprocessing", "asyncio", "unittest", "__pycache__",
        }
        with zipfile.ZipFile(rt_dir / "python312.zip", "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            for item in sorted(stdlib_src.iterdir()):
                if item.name in skip_top or item.name.startswith("."):
                    continue
                if item.is_file() and item.suffix == ".py":
                    zf.write(item, item.name)
                elif item.is_dir():
                    for sub in sorted(item.rglob("*.py")):
                        if "__pycache__" in sub.parts or "test" in sub.parts:
                            continue
                        zf.write(sub, sub.relative_to(stdlib_src).as_posix())

        sp_src = stdlib_src / "site-packages"
        for pkg_name in ("lxml", "docx"):
            shutil.copytree(
                sp_src / pkg_name,
                rt_dir / "site-packages" / pkg_name,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.chm", "*.txt", "isoschematron"),
            )
        # Preserve third-party package dist-info metadata & licenses (Page 26 audit recommendation!)
        for dist_info in sp_src.glob("*"):
            if dist_info.is_dir() and dist_info.name.lower().startswith(("lxml-", "python_docx-", "typing_extensions-")) and dist_info.name.endswith(".dist-info"):
                shutil.copytree(dist_info, rt_dir / "site-packages" / dist_info.name)
        for single_py in sp_src.glob("typing_extensions*.py"):
            shutil.copy2(single_py, rt_dir / "site-packages" / single_py.name)

        (rt_dir / "python312._pth").write_text("python312.zip\nDLLs\nsite-packages\n..\n", encoding="utf-8")

        shutil.copytree(
            src_dir / "formula_paste",
            app_dir / "formula_paste",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        for fn in ("VERSION", "LICENSE", "pyproject.toml"):
            if (src_dir / fn).exists():
                shutil.copy2(src_dir / fn, app_dir / fn)

        (app_dir / "config.json").write_text(
            '{\n  "schema_version": 1,\n  "hotkey": "Ctrl+Shift+M",\n  "default_font_size_pt": 10.5,\n  "follow_cursor_style": true,\n  "auto_bare_math": true\n}\n',
            encoding="utf-8",
        )

        # Write reproducible source manifest (SHA-256 of every own module)
        mod_hashes = {}
        for py_f in sorted((app_dir / "formula_paste").glob("*.py")):
            mod_hashes[py_f.name] = hashlib.sha256(py_f.read_bytes()).hexdigest()
        (app_dir / "build_manifest.json").write_text(
            json.dumps(
                {
                    "version": ver,
                    "architecture": "win_amd64",
                    "python": sys.version.split()[0],
                    "modulesSha256": mod_hashes,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        (staging / "启动_数学公式秒贴.vbs").write_bytes(_make_start_vbs(is_portable=True).encode("ascii"))
        (staging / "退出_数学公式秒贴.vbs").write_bytes(_make_stop_vbs(is_portable=True).encode("ascii"))

        diag_bat = (
            "@echo off\r\n"
            "chcp 65001 >nul\r\n"
            'cd /d "%~dp0app"\r\n'
            "echo ============================================================\r\n"
            f"echo   数学公式秒贴 (QuickMathPaste) v{ver} · 运行环境与 ABI 自检\r\n"
            "echo ============================================================\r\n"
            '"runtime\\python.exe" -m formula_paste doctor\r\n'
            "echo.\r\n"
            "pause\r\n"
        )
        (staging / "环境自检与排错.bat").write_text(diag_bat, encoding="utf-8")

        guide = f"""============================================================
       数学公式秒贴 (QuickMathPaste) v{ver} 绿色便携版 · 使用与环境说明
============================================================

【适用环境与依赖说明】
  • 系统要求：64 位 Windows 10 / Windows 11（内置 Python 3.12 x64 独立运行库）。
  • 支持编辑器：Microsoft Word（32/64 位桌面版）与 WPS 文字。
  • 显示与双击编辑说明：
    - 显示/打印/导出 PDF：所有几何与特殊符号均内置 2304 DPI 纯矢量轮廓渲染，
      即使电脑未安装 MathType 或缺少 MT Extra 字体，在 Word 中也可直接高清显示。
    - 双击二次编辑：生成的对象为原生 Equation.DSMT4 (MTEF v5)，若需在 Word 中双击
      弹出公式编辑器修改，目标电脑需安装有 MathType 6.x / 7.x 桌面端。

【三步上手】
第 1 步：启动后台
  双击「启动_数学公式秒贴.vbs」（请保持解压后目录完整，勿单独拖出文件）。
  电脑右下角托盘会出现绿底白字的【MT】图标，并弹出 v{ver} 就绪提示。
  （若电脑禁用 VBS 或启动异常，可双击「环境自检与排错.bat」一键查看诊断信息。）

第 2 步：在 Word / WPS 里一键粘贴真 MathType 公式
  1) 从豆包、DeepSeek、Kimi、网页或文档正常复制题目文字
     （带 $...$ 的 LaTeX 或 y = -1/2x² + 2x、3/2²、0.5/2 等纯文本算式均支持）；
  2) 切回 Word 或 WPS 文字，把光标点在要插入的位置；
  3) 按快捷键 【Ctrl + Shift + M】！
     - 自动匹配当前光标字号与文字颜色，精确识别当前前台文档窗口；
     - 遇到不支持或残缺的公式语法时，将原样标黄保留绝不静默篡改题目含义。

第 3 步：整份 Word 试卷一键无损转真 MathType（可选）
  选中含 Word 原生公式或 $...$ 的 .docx 试卷按 Ctrl+C 复制文件，再按 【Ctrl + Shift + M】
  （或双击托盘绿标选择文件），即可在同目录生成 *_公式版.docx（原件绝不覆盖）。
  • 参考耗时：常规 20~50 个公式的初中数学试卷在主流 i5/R5 电脑上热启动约 0.2~0.8 秒
    （实际耗时随公式数量、表格复杂度及磁盘速度变化）。
  • 保真承诺：保留原卷分页符、制表符、页眉页脚；遇到暂不支持的超纲特殊公式框将原样保留。
============================================================
"""
        (staging / "使用说明（必看30秒）.txt").write_text(guide, encoding="utf-8-sig")

        top_folder = f"数学公式秒贴(QuickMathPaste)-v{ver}-绿色便携版"
        with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            for f in sorted(staging.rglob("*")):
                if "__pycache__" in f.parts or f.suffix == ".pyc":
                    continue
                if f.is_file():
                    zf.write(f, f"{top_folder}/{f.relative_to(staging).as_posix()}")


def prepend_changelog(ver: str, title: str, today: str, note: str) -> None:
    if not CHANGELOG_FILE.exists():
        return
    txt = CHANGELOG_FILE.read_text(encoding="utf-8")
    if f"## [v{ver}]" in txt:
        return
    anchor = "---\n\n## ["
    entry = f"---\n\n## [v{ver}] {title} - {today}\n\n- {note}\n\n---\n\n## ["
    if anchor in txt:
        txt = txt.replace(anchor, entry, 1)
    CHANGELOG_FILE.write_text(txt, encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="Create or rebuild a version folder in D:\\数学公式秒贴 (QuickMathPaste)")
    ap.add_argument("--bump", choices=["major", "minor", "patch"], default="patch")
    ap.add_argument("--title", default="功能优化版", help="Short Chinese title for the version")
    ap.add_argument("--note", default="常规体验优化与问题修复", help="Summary note for CHANGELOG")
    ap.add_argument("--rebuild-current", action="store_true", help="Rebuild portable zip & launchers in current version without bumping")
    ap.add_argument("--also-copy-desktop", action="store_true")
    args = ap.parse_args()

    today = datetime.date.today().isoformat()
    cur_ver = (SRC_DIR / "VERSION").read_text(encoding="utf-8").strip()

    if args.rebuild_current:
        sync_version_in_src(SRC_DIR, cur_ver, today)
        write_version_launchers_and_note(CUR_VER_DIR, cur_ver, args.title, today, args.note)
        out_zip = CUR_VER_DIR / "01_发给同事的便携包" / f"数学公式秒贴(QuickMathPaste)-v{cur_ver}-绿色便携版.zip"
        build_portable_zip_from_src(SRC_DIR, cur_ver, out_zip)
        prepend_changelog(cur_ver, args.title, today, args.note)
        if args.also_copy_desktop:
            shutil.copy2(out_zip, Path.home() / "Desktop" / out_zip.name)
        print(f"已重新构建当前版本便携包与启动脚本: {out_zip}")
        return 0

    new_ver = bump_semver(cur_ver, args.bump)
    new_dir_name = f"v{new_ver}_{args.title}【当前最新】"
    new_ver_dir = REPO_ROOT / new_dir_name

    (new_ver_dir / "01_发给同事的便携包").mkdir(parents=True, exist_ok=True)
    (new_ver_dir / "02_配置与运行日志" / "logs").mkdir(parents=True, exist_ok=True)
    if (CUR_VER_DIR / "02_配置与运行日志" / "config.json").exists():
        shutil.copy2(CUR_VER_DIR / "02_配置与运行日志" / "config.json", new_ver_dir / "02_配置与运行日志" / "config.json")
    shutil.copytree(SRC_DIR, new_ver_dir / "03_核心程序源码", ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "outputs"))

    sync_version_in_src(new_ver_dir / "03_核心程序源码", new_ver, today)
    write_version_launchers_and_note(new_ver_dir, new_ver, args.title, today, args.note)

    out_zip = new_ver_dir / "01_发给同事的便携包" / f"数学公式秒贴(QuickMathPaste)-v{new_ver}-绿色便携版.zip"
    build_portable_zip_from_src(new_ver_dir / "03_核心程序源码", new_ver, out_zip)

    for sub in list(REPO_ROOT.iterdir()):
        if sub.is_dir() and sub != new_ver_dir and "【当前最新】" in sub.name:
            clean_name = sub.name.replace("【当前最新】", "")
            target = REPO_ROOT / clean_name
            if not target.exists():
                sub.rename(target)

    prepend_changelog(new_ver, args.title, today, args.note)

    if args.also_copy_desktop:
        shutil.copy2(out_zip, Path.home() / "Desktop" / out_zip.name)

    print(f"新版本创建完成: {new_ver_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
