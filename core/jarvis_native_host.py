"""Chrome Native Messaging host for zero-copy pairing between Jarvis and Jarvis DOM Bridge.

Speaks Chrome's 4-byte little-endian length-prefixed JSON protocol over stdio and returns the
per-user pairing token from %APPDATA%\\Jarvis-Beta\\ext_bridge_token.txt so friends never have
to copy/paste a token manually after registering their unpacked extension ID once.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import struct
import sys

import jarvis_ext_bridge as ext_bridge

HOST_NAME = "com.jarvis.dom_bridge"
REG_KEY_PATH = rf"Software\Google\Chrome\NativeMessagingHosts\{HOST_NAME}"
_EXT_ID_RE = re.compile(r"^[a-p]{32}$")


def normalize_extension_id(raw: str) -> str:
    """Extract a valid 32-char Chrome extension ID (accepts raw ID or chrome-extension://<id>/)."""
    s = str(raw or "").strip().lower()
    m = re.search(r"([a-p]{32})", s)
    return m.group(1) if m else ""


def native_host_dir() -> pathlib.Path:
    return ext_bridge.default_token_path().parent / "native_host"


def manifest_path() -> pathlib.Path:
    return native_host_dir() / f"{HOST_NAME}.json"


def _read_message(stream) -> dict | None:
    raw_len = stream.read(4)
    if not raw_len or len(raw_len) < 4:
        return None
    msg_len = struct.unpack("<I", raw_len)[0]
    if msg_len == 0 or msg_len > 65536:
        return None
    payload = stream.read(msg_len)
    if len(payload) < msg_len:
        return None
    return json.loads(payload.decode("utf-8"))


def _write_message(stream, obj: dict) -> None:
    data = json.dumps(obj).encode("utf-8")
    stream.write(struct.pack("<I", len(data)))
    stream.write(data)
    stream.flush()


def handle_request(msg: dict) -> dict:
    """Process one Native Messaging request dict and return a JSON-serializable response."""
    if not isinstance(msg, dict):
        return {"ok": False, "error": "Invalid request"}
    req_type = str(msg.get("type") or "").strip().lower()
    if req_type == "ping":
        return {"ok": True, "pong": True}
    if req_type == "get_token":
        tok, _ = ext_bridge.get_or_create_bridge_token()
        return {"ok": True, "token": tok, "port": ext_bridge.DEFAULT_PORT}
    return {"ok": False, "error": f"Unknown request type: {req_type!r}"}


def run_stdio_loop() -> int:
    """Serve Chrome Native Messaging requests on stdin/stdout until EOF."""
    in_buf = sys.stdin.buffer
    out_buf = sys.stdout.buffer
    while True:
        try:
            msg = _read_message(in_buf)
            if msg is None:
                return 0
            resp = handle_request(msg)
            _write_message(out_buf, resp)
        except Exception as exc:
            try:
                _write_message(out_buf, {"ok": False, "error": str(exc)})
            except Exception:
                return 1


def install_native_host(extension_id: str, manifest_file: pathlib.Path | None = None, register_registry: bool = True) -> dict:
    """Write launcher + Chrome Native Messaging manifest and register HKCU entry (no admin needed)."""
    ext_id = normalize_extension_id(extension_id)
    if not _EXT_ID_RE.match(ext_id):
        return {
            "ok": False,
            "error": "Enter a valid 32-character Chrome extension ID (visible on chrome://extensions under Jarvis DOM Bridge).",
        }
    m_path = manifest_file or manifest_path()
    host_dir = m_path.parent
    host_dir.mkdir(parents=True, exist_ok=True)

    launcher_path = host_dir / "jarvis_native_host.bat"
    if getattr(sys, "frozen", False):
        cmd_line = f'"{sys.executable}" --native-host'
    else:
        script_path = pathlib.Path(__file__).resolve().parent.parent / "Jarvis.pyw"
        cmd_line = f'"{sys.executable}" "{script_path}" --native-host'
    launcher_path.write_text(f"@echo off\r\n{cmd_line}\r\n", encoding="utf-8")

    manifest = {
        "name": HOST_NAME,
        "description": "Jarvis local DOM Bridge zero-copy pairing host",
        "path": str(launcher_path.resolve()),
        "type": "stdio",
        "allowed_origins": [f"chrome-extension://{ext_id}/"],
    }
    m_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    if register_registry and sys.platform == "win32":
        import winreg

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, REG_KEY_PATH) as key:
            winreg.SetValueEx(key, "", 0, winreg.REG_SZ, str(m_path.resolve()))

    return {
        "ok": True,
        "extension_id": ext_id,
        "manifest": str(m_path.resolve()),
        "launcher": str(launcher_path.resolve()),
        "host_name": HOST_NAME,
    }


def get_native_host_status() -> dict:
    """Inspect whether the Chrome Native Messaging host manifest & HKCU registration are installed."""
    m_path = manifest_path()
    reg_val = ""
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_KEY_PATH) as key:
                reg_val, _ = winreg.QueryValueEx(key, "")
        except OSError:
            reg_val = ""
    origins: list[str] = []
    if m_path.is_file():
        try:
            data = json.loads(m_path.read_text(encoding="utf-8"))
            origins = [str(o) for o in (data.get("allowed_origins") or [])]
        except Exception:
            pass
    installed = bool(m_path.is_file() and (sys.platform != "win32" or reg_val))
    ext_id = normalize_extension_id(origins[0]) if origins else ""
    return {
        "installed": installed,
        "manifest": str(m_path),
        "registry": reg_val,
        "allowed_origins": origins,
        "extension_id": ext_id,
    }


if __name__ == "__main__":
    if "--install" in sys.argv:
        idx = sys.argv.index("--install")
        eid = sys.argv[idx + 1] if idx + 1 < len(sys.argv) else os.getenv("JARVIS_EXT_ORIGIN", "")
        print(json.dumps(install_native_host(eid), indent=2))
    elif "--status" in sys.argv:
        print(json.dumps(get_native_host_status(), indent=2))
    else:
        raise SystemExit(run_stdio_loop())
