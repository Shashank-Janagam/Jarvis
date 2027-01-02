# -*- mode: python ; coding: utf-8 -*-
import os
from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

block_cipher = None

datas = [
    ("assets/cloud.png", "assets"),
    ("assets/cloud-listening.png", "assets"),
    ("assets/cloud.ico", "assets"),
    ("chrome_extension", "chrome_extension"),
]
datas += collect_data_files("certifi")
binaries = []

hiddenimports = [
    "audio_mixer",
    "desktop_jarvis",
    "disk_assistant",
    "doc_maker",
    "file_transform",
    "folder_qa",
    "holo_layered_window",
    "hologram_host",
    "hologram_view",
    "jarvis_action_ring",
    "jarvis_annotate",
    "jarvis_canvas",
    "jarvis_caption",
    "jarvis_cdp",
    "jarvis_clipboard_history",
    "jarvis_config",
    "jarvis_decisions",
    "jarvis_downloads",
    "jarvis_embeddings",
    "jarvis_explore",
    "jarvis_ext_bridge",
    "jarvis_file_dialog",
    "jarvis_file_index",
    "jarvis_file_matches_ui",
    "jarvis_forms",
    "jarvis_goal_pause",
    "jarvis_groq",
    "jarvis_hotkeys",
    "jarvis_image_text",
    "jarvis_input",
    "jarvis_menu",
    "jarvis_modes",
    "jarvis_monitor",
    "jarvis_native_host",
    "jarvis_navigation",
    "jarvis_notifications",
    "jarvis_onboarding",
    "jarvis_planner",
    "jarvis_playbooks",
    "jarvis_routines",
    "jarvis_settings_ui",
    "jarvis_shortcuts",
    "jarvis_speech",
    "jarvis_state",
    "jarvis_system",
    "jarvis_theme",
    "jarvis_tools",
    "jarvis_whatsapp",
    "jarvis_windows",
    "layered_window",
    "llm_router",
    "memory_graph",
    "offline_commands",
    "overlay",
    "reminders",
    "screen_recall",
    "screen_xray",
    "smart_snip",
    "smart_writer",
    "certifi",
    "sqlite3",
    "PIL._tkinter_finder",
    "PIL.ImageTk",
    "pillow_heif",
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
    "pycaw",
    "psutil",
    "requests",
    "bs4",
    "pypdf",
    "fitz",
    "docx",
    "pptx",
    "openpyxl",
    "reportlab",
    "cv2",
    "win32clipboard",
    "win32com",
    "win32com.client",
]

# Collect uiautomation (includes uiautomation/bin/UIAutomationClient_VC140_X64.dll)
uia_datas, uia_bins, uia_hidden = collect_all("uiautomation")
datas += uia_datas
binaries += uia_bins
hiddenimports += uia_hidden

# Collect comtypes & generated Windows COM bindings (excluding test suite)
hiddenimports += [m for m in collect_submodules("comtypes") if not m.startswith("comtypes.test")]

# Collect templates/assets for python-docx and python-pptx
for pkg_d in ("docx", "pptx"):
    try:
        datas += collect_data_files(pkg_d)
    except Exception:
        pass

a = Analysis(
    ["Jarvis.pyw"],
    pathex=[
        os.path.abspath("."),
        os.path.abspath("core"),
        os.path.abspath("features"),
        os.path.abspath("ui"),
    ],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["matplotlib", "scipy", "pandas", "pytest", "IPython", "jupyter", "comtypes.test", "vosk", "mediapipe"],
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
    icon="assets/cloud.ico",
)
