# Math Formula Quick-Paste (数学公式秒贴)

**[简体中文](./README.md)** | **[English](./README_EN.md)**

> A **100% offline, zero-code** Windows desktop companion built for math educators: copy math expressions from AI assistants (DeepSeek, ChatGPT, Doubao, Kimi) or plain-text notes, press **`Ctrl + Shift + M`** inside Microsoft Word or WPS Writer (~`0.1s`), and paste standard inline equation objects (**double-clickable for editing in MathType**) with automatic cursor font-size & color matching—plus sub-second batch `.docx` exam paper conversion.

![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64-0078D6)
![Version](https://img.shields.io/badge/Version-v1.3.0-16a34a)
![Editors](https://img.shields.io/badge/Word%20%26%20WPS-Supported-2563eb)
![Offline](https://img.shields.io/badge/Privacy-100%25%20Offline-059669)
![License](https://img.shields.io/badge/License-MIT-slate)

---

## ✨ What Problem Does It Solve? (Before vs. After)

Math teachers spend hours cleaning up raw `$...$` LaTeX markup from AI responses or re-typing flattened plain-text fractions from legacy handouts into Word. With **Math Formula Quick-Paste**, there is no syntax to learn and no web converter to switch back and forth:

| Real-World Teacher Scenario | Copied Raw Text (Before) | Pasted in Word via `Ctrl+Shift+M` (After) |
| :--- | :--- | :--- |
| **1. AI Output with Markup**<br>(ChatGPT / DeepSeek / etc.) | `Given $y = -\frac{1}{2}x^2 + 2x + 3$, find $\triangle PAB$ and $\frac{3-\sqrt{5}}{2}$` | Given $y = -\frac{1}{2}x^2 + 2x + 3$, find $\triangle PAB$ and $\frac{3-\sqrt{5}}{2}$ (**double-clickable in Word to open & edit in MathType**) |
| **2. Zero-Code Plain Math**<br>(Chats / legacy handouts) | `(-1/2)⁻² + √12 - \|1 - √3\| + 2cos30°`<br>`Compare: 1/2x² vs 3/2²` | $\left(-\frac{1}{2}\right)^{-2} + \sqrt{12} - \|1 - \sqrt{3}\| + 2\cos 30^\circ$<br>Distinguishes coefficient $\frac{1}{2}x^2$ from denominator power $\frac{3}{2^2}$ |
| **3. Choices & Geometry**<br>(Preserves tabs & labels) | `(A) -1/3   (B) -√3/2   (C) 0   (D) 1/2`<br>`∵ DE // BC, ∴ S△ADE∶S△ABC = 4∶25` | (A) $-\frac{1}{3}$ 　(B) $-\frac{\sqrt{3}}{2}$ 　(C) $0$ 　(D) $\frac{1}{2}$<br>$\because DE \parallel BC$, $\therefore S_{\triangle ADE}:S_{\triangle ABC} = 4:25$ |
| **4. Messy Word Quirks**<br>(Fullwidth IME / Word `½`) | `ｙ＝－１／２ｘ²＋２ｘ，ｘ∈［－１，３）`<br>`y = -½x² – 2x + ¾` | $y = -\frac{1}{2}x^2 + 2x$, $x \in [-1, 3)$<br>$y = -\frac{1}{2}x^2 - 2x + \frac{3}{4}$ |

---

## 🚀 Key Features

1. **Instant Clipboard Paste (LaTeX & Plain Math)**
   - Accepts explicit `$...$` / `$$...$$` LaTeX, Markdown pipe tables, and natural zero-code plain-text math via a 4-layer morphological lexer + Pratt operator-precedence parser (`Rt△`, `▱`, `⊙`, `∵`, `∴`, intervals, ratios, fullwidth characters, and Unicode vulgar fractions).
   - **Editable Equation Objects (Not Static Images)**: Embeds standard inline equation objects that can be **double-clicked directly inside Word to open and edit in MathType** (when MathType is installed on the machine).
2. **Automatic Cursor Font-Size & Color Matching**
   - Probes the active Word / WPS selection so pasted equations match body font size and text color automatically (e.g., red teacher-key annotations yield red equations out of the box).
3. **Sub-Second Whole-Document `.docx` Conversion**
   - Copy one or multiple `.docx` exam papers containing Word native OMML equations or `$...$` text and press `Ctrl + Shift + M` to generate a new `*_公式版.docx` alongside the original—preserving page breaks, tabs, headers, footers, footnotes, and endnotes without ever overwriting source files.
4. **2304 DPI Pure-Vector Previews (Zero Font Dependency)**
   - Renders crisp vector WMF previews using built-in geometric outlines, ensuring sharp display, printing, and PDF export even on fresh Windows machines without extra math symbol fonts installed.

---

## 🎯 Target Users & Supported Inputs

- **Who It's For**: K–12 & middle/high-school math teachers, curriculum researchers, and teacher trainees who prepare worksheets, slides, and exam papers in Word or WPS.
- **Supported Text Inputs**: AI chat responses, web question-bank snippets, OCR/chat transcripts, and legacy plain-text math expressions.
- **Supported File Inputs**: `.docx` worksheets and exam papers (single or multi-file batch queue).
- **System Requirements**: 64-bit Windows 10 / Windows 11 with **Microsoft Word (32/64-bit desktop)** or **WPS Writer**.

---

## ⚡ Performance & Safety Guarantees

### Speed
- **Inline Paste**: **`0.05 – 0.15 s`** in memory—zero popup windows, zero screen flicker, zero cursor lag.
- **Whole `.docx` Exam Paper (~40 equations)**: **`0.3 – 0.8 s`** on mainstream office PCs.
- **Idle Footprint**: **`0%` CPU** while sitting quietly in the Windows system tray.

### Four-Layer Safety
- 🔒 **100% Offline Execution**: Zero network requests, zero cloud uploads, zero telemetry—safe for confidential, unpublished school exam papers.
- 🛡️ **Original File & Clipboard Protection**: Batch `.docx` conversion always writes a new `*_公式版.docx` copy; clipboard operations use Win32 sequence-number snapshot guards (`GetClipboardSequenceNumber`) and exact foreground window binding (`AccessibleObjectFromWindow`) so multi-window Word/WPS sessions never cross-paste.
- ⚠️ **Zero Silent Corruption**: Malformed or unclosed expressions are never guessed into misleading math—they are preserved verbatim with **bright yellow highlighting** for quick human review (and unsupported exotic OMML structures remain untouched during `.docx` conversion).
- 🌱 **Clean Portable Directory**: No drivers, no registry clutter, no ads; stop via `退出_数学公式秒贴.vbs` and delete the folder anytime.

---

## 📖 Quick Start

### Option 1: Portable Zero-Install Package (Recommended for Teachers)

1. Download the latest portable `.zip` package from **[Releases](https://github.com/dreamchaserszc/math-formula-paste/releases)** and extract the full folder.
2. Double-click **`启动_数学公式秒贴.vbs`**—a green **`【MT】`** icon appears in the system tray (right-click to toggle *Launch at Startup*).
3. **Paste Math Text**: Copy text (`Ctrl + C`) ➔ place cursor in Word / WPS ➔ press **`Ctrl + Shift + M`**.
4. **Convert Whole `.docx`**: Copy a `.docx` file in Explorer (`Ctrl + C`) or double-click the tray icon ➔ press **`Ctrl + Shift + M`**.
5. Run **`环境自检与排错.bat`** anytime for one-click environment and ABI diagnostics.

### Option 2: Run from Source (Developers)

Requires 64-bit Windows and Python 3.12+ with `python-docx` and `lxml`:

```powershell
pip install python-docx lxml

cd "v1.3.0_安全与保真稳定版【当前最新】/03_核心程序源码"

# Environment & Win32/x64 ABI self-check
python -m formula_paste doctor

# Launch system tray companion
pythonw -m formula_paste.tray_app

# Run full regression test suite
python -m unittest tests.test_audit_regressions -v
```

---

## ⚖️ Interoperability & Trademark Notice

1. This project is an **independent document-formatting and interoperability utility** implemented from scratch against publicly documented specifications (`RTF`, `ECMA-376 OpenXML`, `MS-CFB`, `MS-WMF`, and published equation stream specifications).
2. Neither this repository nor its portable release packages contain, redistribute, modify, or hook any proprietary third-party software binaries, DLLs, or font files.
3. Viewing, printing, and PDF export rely on built-in pure-vector previews; interactive double-click equation editing inside Word delegates to the user's own legitimately installed and licensed copy of **MathType**.
4. *MathType*, *Microsoft Word*, and *WPS Office* are trademarks or registered trademarks of their respective owners and are referenced solely for nominative compatibility description. This project is not affiliated with or endorsed by those vendors.

---

## 📄 License

Released under the [MIT License](./LICENSE). See [修改日志总览 (CHANGELOG).md](./修改日志总览%20(CHANGELOG).md) for release history.
