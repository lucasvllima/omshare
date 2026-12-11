#!/usr/bin/env python3
"""
quickshare-serve.py -- Supervised Quick Share receiver for Omshare.

Wraps `quickshare receive` so incoming Android/Windows transfers share the same
device name, download folder, Ask-to-Receive confirmation prompt, link-opening
policy, arrival history, sound effects, and bounded receive window as AirDrop.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

SELF = Path(__file__).resolve()
PROJ = SELF.parent.parent
OMSHARE_BIN = PROJ / "bin" / "omshare"

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]|\r")
INCOMING_RE = re.compile(r"^Incoming share from (.+?) \(PIN: ([^)]+)\)\s*$")
FROM_SUBTITLE_RE = re.compile(r"^From (.+?) \(([^)]+)\) .*PIN:\s*(\S+)")
SAVED_TEXT_RE = re.compile(r"^\s*Saved text:\s+(.+?)\s*$")
SAVED_FILE_RE = re.compile(r"^\s*Saved:\s+(.+?)\s*$")
RECEIVED_URL_RE = re.compile(r"^\s*Received URL:\s+(\S+)\s*$")


def config_dir() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(xdg) / "omshare"


def runtime_dir() -> Path:
    xdg = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return Path(xdg) / "omshare"


def load_settings() -> dict:
    cfg_path = config_dir() / "settings.json"
    data = {}
    if cfg_path.is_file():
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    default_dir = str(Path.home() / "Downloads")
    default_name = socket.gethostname() or "Omarchy"
    return {
        "name": str(data.get("name") or default_name)[:63],
        "download_dir": str(data.get("download_dir") or default_dir),
        "receive_mode": data.get("receive_mode") if data.get("receive_mode") in ("auto", "ask") else "auto",
        "open_links": data.get("open_links") if data.get("open_links") in ("always", "never", "contacts") else "never",
        "visibility": data.get("visibility") if data.get("visibility") in ("everyone", "contacts") else "everyone",
        "sound": data.get("sound", True) is not False,
    }


def load_window_mode() -> str:
    win_file = runtime_dir() / "window.json"
    if win_file.is_file():
        try:
            return str(json.loads(win_file.read_text(encoding="utf-8")).get("mode") or "forever")
        except Exception:
            pass
    return "forever"


def find_quickshare() -> str | None:
    override = os.environ.get("OMSHARE_QUICKSHARE")
    if override and os.access(override, os.X_OK):
        return override
    candidates = [
        Path.home() / ".local" / "bin" / "quickshare",
        Path("/usr/local/bin/quickshare"),
        Path("/usr/bin/quickshare"),
    ]
    for c in candidates:
        if c.is_file() and os.access(c, os.X_OK):
            return str(c)
    return shutil.which("quickshare")


def sanitize_text(value: str, limit: int = 160) -> str:
    cleaned = "".join(ch for ch in value if ch.isprintable())
    cleaned = cleaned.replace("<", "‹").replace(">", "›")
    return cleaned[:limit]


def prompt_user_consent(sender: str, pin: str, details: list[str]) -> bool:
    safe_sender = sanitize_text(sender, 80)
    safe_pin = sanitize_text(pin, 16)
    summary_body = "\n".join(sanitize_text(d, 140) for d in details[:4] if d.strip())
    body = f"PIN: {safe_pin}"
    if summary_body:
        body = f"{body}\n{summary_body}"

    if shutil.which("notify-send"):
        try:
            proc = subprocess.run(
                [
                    "notify-send",
                    "--app-name=Omshare",
                    "--urgency=critical",
                    "--wait",
                    "--expire-time=45000",
                    "--action=accept=Accept",
                    "--action=decline=Decline",
                    f"Quick Share from {safe_sender}",
                    body,
                ],
                capture_output=True,
                text=True,
                timeout=48,
            )
            ans = (proc.stdout or "").strip()
            if ans == "accept":
                return True
            if ans == "decline":
                return False
        except subprocess.TimeoutExpired:
            return False
        except Exception:
            pass

    if shutil.which("zenity"):
        try:
            proc = subprocess.run(
                [
                    "zenity",
                    "--question",
                    "--title=Omshare — Quick Share",
                    f"--text=Accept incoming Quick Share transfer from {safe_sender}?\n\n{body}",
                    "--ok-label=Accept",
                    "--cancel-label=Decline",
                    "--timeout=45",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=48,
            )
            return proc.returncode == 0
        except Exception:
            return False

    return False


def save_url_file(out_dir: Path, url: str) -> Path | None:
    if len(url) > 4096:
        return None
    ts = int(time.time() * 1000)
    dest = out_dir / f"QuickShare-Link-{ts}.url"
    content = f"[InternetShortcut]\nURL={url}\n"
    try:
        dest.write_text(content, encoding="utf-8")
        return dest
    except OSError:
        return None


def notify_handle(path: Path, started_ms: int | None, sender: str, kind: str = "") -> None:
    cmd = [str(OMSHARE_BIN), "handle", str(path), "--protocol", "quickshare"]
    if started_ms:
        cmd.extend(["--started", str(started_ms)])
    if sender:
        cmd.extend(["--sender", sender[:120]])
    if kind:
        cmd.extend(["--kind", kind])
    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main() -> int:
    qs_bin = find_quickshare()
    if not qs_bin:
        sys.stderr.write("omshare: quickshare binary not found.\n")
        return 2

    settings = load_settings()
    mode = load_window_mode()
    out_dir = Path(settings["download_dir"]).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)

    # In Contacts Only mode, Quick Share cannot verify Apple ID certificates,
    # so require explicit user consent for every incoming Quick Share request.
    auto_accept = settings["receive_mode"] == "auto" and settings["visibility"] == "everyone"

    cmd = [
        qs_bin,
        "receive",
        "--name",
        settings["name"],
        "--dir",
        str(out_dir),
        "--port",
        "45333",
    ]
    if auto_accept:
        cmd.append("-y")
    if mode == "once":
        cmd.append("--once")

    env = os.environ.copy()
    env["PACKET_BLE_LISTENER"] = "off"

    child = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        env=env,
    )

    stopping = False

    def forward_stop(signum: int, _frame: object) -> None:
        nonlocal stopping
        stopping = True
        if child.poll() is None:
            try:
                child.send_signal(signal.SIGINT)
            except ProcessLookupError:
                pass

    signal.signal(signal.SIGINT, forward_stop)
    signal.signal(signal.SIGTERM, forward_stop)

    current_sender = ""
    current_pin = "----"
    offer_details: list[str] = []
    collecting_offer = False
    transfer_started_ms: int | None = None
    completed_any = False
    skip_duplicate_url_text = False

    assert child.stdout is not None
    while True:
        # Read character-by-character when a prompt without newline might appear.
        line_chars: list[str] = []
        while True:
            ch = child.stdout.read(1)
            if not ch:
                break
            line_chars.append(ch)
            if ch == "\n":
                break
            if len(line_chars) >= 24 and "".join(line_chars).endswith("Accept transfer? [y/N]: "):
                break

        if not line_chars:
            break

        raw = "".join(line_chars)
        clean = ANSI_RE.sub("", raw).strip("\r\n")
        if not clean.strip():
            continue

        m_inc = INCOMING_RE.match(clean.strip())
        if m_inc:
            current_sender = m_inc.group(1).strip()
            current_pin = m_inc.group(2).strip()
            offer_details = []
            collecting_offer = True
            transfer_started_ms = int(time.time() * 1000)
            continue

        m_sub = FROM_SUBTITLE_RE.match(clean.strip())
        if m_sub:
            current_sender = m_sub.group(1).strip()
            current_pin = m_sub.group(3).strip()
            collecting_offer = True
            if transfer_started_ms is None:
                transfer_started_ms = int(time.time() * 1000)
            continue

        if clean.strip().endswith("Accept transfer? [y/N]:"):
            collecting_offer = False
            accepted = prompt_user_consent(current_sender or "Nearby device", current_pin, offer_details)
            if child.stdin:
                try:
                    child.stdin.write("y\n" if accepted else "n\n")
                    child.stdin.flush()
                except BrokenPipeError:
                    break
            if not accepted:
                transfer_started_ms = None
            continue

        if collecting_offer and clean.startswith("  ") and not clean.strip().startswith("Auto-accepting"):
            offer_details.append(clean.strip())
            continue

        if clean.strip().startswith("Auto-accepting"):
            collecting_offer = False
            if transfer_started_ms is None:
                transfer_started_ms = int(time.time() * 1000)
            continue

        m_saved_text = SAVED_TEXT_RE.match(clean)
        if m_saved_text:
            saved_path = Path(m_saved_text.group(1).strip())
            if skip_duplicate_url_text:
                skip_duplicate_url_text = False
                try:
                    saved_path.unlink(missing_ok=True)
                except OSError:
                    pass
                continue
            if saved_path.exists():
                friendly = saved_path.with_name(saved_path.name.replace("received-text-", "Clipboard-"))
                try:
                    saved_path.rename(friendly)
                    saved_path = friendly
                except OSError:
                    pass
                notify_handle(saved_path, transfer_started_ms, current_sender, kind="text")
                completed_any = True
            continue

        m_saved = SAVED_FILE_RE.match(clean)
        if m_saved:
            skip_duplicate_url_text = False
            saved_path = Path(m_saved.group(1).strip())
            if saved_path.exists():
                notify_handle(saved_path, transfer_started_ms, current_sender)
                completed_any = True
            continue

        m_url = RECEIVED_URL_RE.match(clean)
        if m_url:
            url = m_url.group(1).strip()
            saved_link = save_url_file(out_dir, url)
            skip_duplicate_url_text = True
            if saved_link:
                notify_handle(saved_link, transfer_started_ms, current_sender, kind="url")
                completed_any = True
            continue

        if clean.strip().startswith("Transfer complete"):
            if mode == "once":
                completed_any = True

    rc = child.wait()
    if mode == "once" and completed_any and not stopping:
        subprocess.run([str(OMSHARE_BIN), "off"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return 0 if stopping else rc


if __name__ == "__main__":
    sys.exit(main())
