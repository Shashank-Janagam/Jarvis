# -*- mode: python ; coding: utf-8 -*-
import os
import pathlib
from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

block_cipher = None

datas = [
    ("cloud.png", "."),
    ("cloud-listening.png", "."),
    ("cloud.ico", "."),
    ("chrome_extension", "chrome_extension"),
]
datas += collect_data_files("certifi")
deps = pathlib.Path(".jarvis_deps").resolve()
speech_model = deps / "vosk-model-small-en-in-0.4"
if not speech_model.is_dir():
    speech_model = deps / "vosk-model-small-en-us-0.15"
datas.append((str(speech_model), ".jarvis_deps/" + speech_model.name))
binaries = [(str(dll), "vosk") for dll in (deps / "vosk").glob("*.dll")]
hiddenimports = [
    "jarvis_config",
    "jarvis_state",
    "jarvis_settings_ui",
    "jarvis_file_dialog",
    "jarvis_file_index",
    "jarvis_navigation",
    "jarvis_caption",
    "jarvis_image_text",
    "jarvis_explore",
    "jarvis_speech",
    "jarvis_cdp",
    "jarvis_monitor",
    "jarvis_ext_bridge",
    "jarvis_decisions",
    "jarvis_tools",
    "jarvis_whatsapp",
    "jarvis_planner",
    "jarvis_windows",
    "jarvis_native_host",
    "jarvis_hotkeys",
    "jarvis_onboarding",
    "jarvis_embeddings",
    "jarvis_playbooks",
    "jarvis_file_matches_ui",
    "layered_window",
    "overlay",
    "desktop_jarvis",
    "certifi",
    "sqlite3",
    "PIL._tkinter_finder",
    "PIL.ImageTk",
    "tkinter",
    "tkinter.messagebox",
    "ctypes.wintypes",
    "pyautogui",
    "pygetwindow",
    "pyscreeze",
    "pytweening",
    "pyperclip",
    "pymsgbox",
    "mouseinfo",
    "pyrect",
    "cffi",
    "_cffi_backend",
    "sounddevice",
    "websockets",
    "numpy",
]

# Collect uiautomation (includes uiautomation/bin/UIAutomationClient_VC140_X64.dll)
uia_datas, uia_bins, uia_hidden = collect_all("uiautomation")
datas += uia_datas
binaries += uia_bins
hiddenimports += uia_hidden

# Collect comtypes & generated Windows COM bindings (excluding test suite)
hiddenimports += [m for m in collect_submodules("comtypes") if not m.startswith("comtypes.test")]

# Keep only 64-bit Windows PortAudio binaries if sounddevice hook pulled extra platforms
a = Analysis(
    ["Jarvis.pyw"],
    pathex=[os.path.abspath("."), str(deps)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["matplotlib", "scipy", "pandas", "pytest", "IPython", "jupyter", "comtypes.test"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

# Filter out non-Windows / non-x64 binaries to keep the exe lean
a.binaries = [
    entry
    for entry in a.binaries
    if not (
        (
            "portaudio-binaries" in entry[0].replace("/", "\\").lower()
            and ("32bit" in entry[0].lower() or "arm64" in entry[0].lower() or "dylib" in entry[0].lower())
        )
        or "uiautomationclient_vc140_x86.dll" in entry[0].lower()
    )
]

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="Jarvis-Beta",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon="cloud.ico",
)
