import base64
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
OMSHARE_BIN = REPO_ROOT / "bin" / "omshare"


def write_executable(path: pathlib.Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class OmshareUnifiedTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="omshare-test-")
        self.base = pathlib.Path(self.tmp.name)
        self.xdg_cfg = self.base / "config"
        self.xdg_state = self.base / "state"
        self.xdg_run = self.base / "run"
        self.mock_state = self.base / "mock"
        self.dl_dir = self.base / "Downloads"
        for d in (self.xdg_cfg, self.xdg_state, self.xdg_run, self.mock_state, self.dl_dir):
            d.mkdir(parents=True, exist_ok=True)

        self.fake_omdrop = self.base / "fake-omdrop"
        self.fake_qs = self.base / "fake-quickshare"
        self.fake_picker = self.base / "fake-picker"

        # Default fake omdrop: installed and toggleable via mock state file.
        write_executable(
            self.fake_omdrop,
            f"""#!/usr/bin/env python3
import json, pathlib, sys
state_dir = pathlib.Path({str(self.mock_state)!r})
ad_on = (state_dir / "ad_active").is_file()
ad_installed = not (state_dir / "ad_missing").is_file()
cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
if cmd == "status" and "--json" in sys.argv:
    print(json.dumps({{
        "receiving": ad_on,
        "visible": (True if ad_on else False) if ad_installed else None,
        "remaining": 600 if ad_on else None,
        "name": "TestMac",
        "dir": {str(self.dl_dir)!r},
        "mode": "timed" if ad_on else "off",
        "reason": None,
        "sound": True,
        "visibility": "everyone",
        "senders": 1,
    }}))
elif cmd == "on":
    (state_dir / "ad_active").write_text("1")
elif cmd == "off":
    (state_dir / "ad_active").unlink(missing_ok=True)
elif cmd == "peers" and "--stream" in sys.argv:
    print(json.dumps({{"mac": "aa:bb:cc:dd:ee:ff", "name": "Luke's iPhone <img src=x>"}}), flush=True)
elif cmd == "peers":
    print(json.dumps([{{"mac": "aa:bb:cc:dd:ee:ff", "rssi": -48, "name": "Luke's iPhone <img src=x>"}}]))
elif cmd == "received":
    print(json.dumps([{{"path": {str(self.dl_dir / "iphone.jpg")!r}, "time": 1700000001000}}]))
elif cmd == "send":
    (state_dir / "ad_sent").write_text(" ".join(sys.argv[2:]))
    print("Sent via AirDrop")
else:
    sys.exit(0)
""",
        )

        write_executable(
            self.fake_qs,
            f"""#!/usr/bin/env python3
import pathlib, sys
state_dir = pathlib.Path({str(self.mock_state)!r})
cmd = sys.argv[1] if len(sys.argv) > 1 else ""
if cmd == "discover":
    print("Scanning for Quick Share devices (3s)...")
    print("  Z Fold7 de Lucas         [BLE/L2CAP] type=Phone   id=ble://Z Fold7 de Lucas target=29:81:57:EB:3B:47 PSM #132")
    print("  Z Fold7 de Lucas         [Wi-Fi] type=Phone   id=10.0.0.90:53601 target=10.0.0.90:53601")
    print("  Pixel 10 [Work]          [Wi-Fi] type=Phone   id=Ab9Z target=192.168.1.25:45333")
    print("  <img src=evil>           [BLE/L2CAP] type=Tablet  id=Xy12 target=11:22:33:44:55:66 PSM #129")
elif cmd == "send":
    (state_dir / "qs_sent").write_text(" ".join(sys.argv[2:]))
    print("Scanning for devices (15s)...")
    print("  sample.txt             [███████████░░░░░░░░░░░]  50.0%  5 KB / 10 KB · 1 MB/s")
    print("Transfer complete.")
""",
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_cli(
        self,
        *args: str,
        qs_present: bool = True,
        awdl_hw: bool = True,
        nm_state: str = "100 (unmanaged)",
        nm_in_config: bool = True,
        addrgenmode: str = "eui64",
    ) -> subprocess.CompletedProcess:
        env = os.environ.copy()
        env["XDG_CONFIG_HOME"] = str(self.xdg_cfg)
        env["XDG_STATE_HOME"] = str(self.xdg_state)
        env["XDG_RUNTIME_DIR"] = str(self.xdg_run)
        env["OMSHARE_MOCK_STATE_DIR"] = str(self.mock_state)
        env["OMSHARE_OMDROP"] = str(self.fake_omdrop)
        env["OMSHARE_QUICKSHARE"] = str(self.fake_qs) if qs_present else ""
        env["OMSHARE_HAS_AWDL_HW"] = "1" if awdl_hw else "0"
        env["OMSHARE_AWDL_NM_STATE"] = nm_state
        env["OMSHARE_AWDL_NM_IN_CONFIG"] = "1" if nm_in_config else "0"
        env["OMSHARE_AWDL_ADDRGENMODE"] = addrgenmode
        env["OMDROP_UFW_ETC"] = str(self.base / "no-ufw")
        return subprocess.run(
            [str(OMSHARE_BIN), *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=10,
        )

    def test_dual_backend_lifecycle_and_status(self) -> None:
        st0 = json.loads(self.run_cli("status", "--json").stdout)
        self.assertFalse(st0["receiving"])
        self.assertEqual(st0["visible"], False)
        self.assertEqual(set(st0["installed_protocols"]), {"airdrop", "quickshare"})

        res_on = self.run_cli("on", "10m")
        self.assertEqual(res_on.returncode, 0, res_on.stderr)

        st1 = json.loads(self.run_cli("status", "--json").stdout)
        self.assertTrue(st1["receiving"])
        self.assertIs(st1["visible"], True)
        self.assertEqual(st1["mode"], "timed")
        self.assertGreater(st1["remaining"], 500)
        self.assertEqual(set(st1["active_protocols"]), {"airdrop", "quickshare"})

        self.assertEqual(self.run_cli("off").returncode, 0)
        st2 = json.loads(self.run_cli("status", "--json").stdout)
        self.assertFalse(st2["receiving"])

    def test_awdl_hardware_detection_reads_sysfs_only(self) -> None:
        loader = importlib.machinery.SourceFileLoader("omshare_cli", str(OMSHARE_BIN))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        cli = importlib.util.module_from_spec(spec)
        with mock.patch.object(sys, "dont_write_bytecode", True):
            loader.exec_module(cli)

        cases = [
            ([("0x14e4", "0x4433")], True),
            ([("0x14e4", "0x43a0"), ("0x106b", "0x2001")], True),
            ([("0x14e4", "0x43a0")], False),
            ([("0x14c3", "0x7925"), ("0x10de", "0x2860")], False),
            ([("0x10de", "0x4433")], False),
        ]
        env = {k: v for k, v in os.environ.items() if k != "OMSHARE_HAS_AWDL_HW"}
        for n, (devices, expected) in enumerate(cases):
            root = self.base / f"pci{n}"
            for i, (vendor, device) in enumerate(devices):
                d = root / f"0000:0{i}:00.0"
                d.mkdir(parents=True)
                (d / "vendor").write_text(vendor + "\n")
                (d / "device").write_text(device + "\n")
            ids = cli.pci_ids(root)
            with (
                self.subTest(devices=devices),
                mock.patch.dict(os.environ, env, clear=True),
                mock.patch.object(cli, "pci_ids", return_value=ids),
                mock.patch.object(cli.Path, "exists", return_value=False),
                mock.patch.object(cli.subprocess, "run", side_effect=AssertionError("spawned a process")),
            ):
                self.assertIs(cli.has_apple_awdl_hardware(), expected)

    def test_panel_does_not_poll_while_off_and_closed(self) -> None:
        panel = (REPO_ROOT / "Panel.qml").read_text(encoding="utf-8")
        timer = next(b for b in re.findall(r"Timer \{.*?\n  \}", panel, re.S) if "statusProc.running = true" in b)
        self.assertIn("running: root.opened || root.receiving\n", timer)
        self.assertRegex(panel, r"Component\.onCompleted: \{\n    refreshStatus\(\)")

    def test_quickshare_only_works_without_awdl(self) -> None:
        (self.mock_state / "ad_missing").write_text("1")
        st = json.loads(self.run_cli("status", "--json", awdl_hw=False).stdout)
        self.assertIsNotNone(st["visible"])  # usable is true on non-Apple PCs!
        self.assertEqual(st["installed_protocols"], ["quickshare"])

        self.assertEqual(self.run_cli("on", "once", awdl_hw=False).returncode, 0)
        st_on = json.loads(self.run_cli("status", "--json", awdl_hw=False).stdout)
        self.assertTrue(st_on["receiving"])
        self.assertIs(st_on["visible"], True)
        self.assertEqual(st_on["mode"], "once")
        self.assertEqual(st_on["active_protocols"], ["quickshare"])

    def test_doctor_reports_missing_when_neither_installed(self) -> None:
        (self.mock_state / "ad_missing").write_text("1")
        st = json.loads(self.run_cli("status", "--json", qs_present=False).stdout)
        self.assertIsNone(st["visible"])
        doc = json.loads(self.run_cli("doctor", "--json", qs_present=False).stdout)
        self.assertFalse(doc["ready"])
        self.assertEqual(doc["missing"][0]["id"], "driver")

    def test_doctor_reports_networkmanager_holding_awdl0(self) -> None:
        # Driver installed, interface present, firmware fine -- and AirDrop dead,
        # because a managed awdl0 gets no IPv6 link-local and that is the only
        # address a transfer can land on. Quick Share is unaffected, so this must
        # be named without making Omshare itself unready.
        doc = json.loads(
            self.run_cli("doctor", "--json", nm_state="20 (unavailable)", nm_in_config=False).stdout
        )
        self.assertTrue(doc["ready"])
        ids = [m["id"] for m in doc["missing"]]
        self.assertIn("awdl-nm", ids)
        say = next(m["say"] for m in doc["missing"] if m["id"] == "awdl-nm")
        self.assertIn("awdl0", say)

    def test_doctor_reports_a_runtime_only_release_as_unfixed(self) -> None:
        # `nmcli device set awdl0 managed no` reads as unmanaged and is undone by
        # the next boot. Calling that fixed hides a machine that loses AirDrop on
        # every restart, so the configuration is what counts, not the state.
        doc = json.loads(
            self.run_cli("doctor", "--json", nm_state="10 (unmanaged)", nm_in_config=False).stdout
        )
        self.assertIn("awdl-nm", [m["id"] for m in doc["missing"]])

    def test_doctor_reports_addrgenmode_none_after_release(self) -> None:
        # The second half of the same failure, and the one nothing else names:
        # awdl0 is unmanaged for good, the driver and firmware are fine, and the
        # kernel still generates no address for it because NetworkManager left
        # addrgenmode at `none` on its way out.
        doc = json.loads(
            self.run_cli("doctor", "--json", nm_state="100 (unmanaged)", addrgenmode="none").stdout
        )
        self.assertTrue(doc["ready"])
        ids = [m["id"] for m in doc["missing"]]
        self.assertIn("awdl-addrgen", ids)
        self.assertNotIn("awdl-nm", ids)

    def test_doctor_does_not_stack_both_awdl_items(self) -> None:
        # While NetworkManager still holds awdl0 the addrgenmode it imposed is a
        # symptom, not a second thing to fix: naming both reads as two problems.
        doc = json.loads(
            self.run_cli(
                "doctor", "--json", nm_state="20 (unavailable)", nm_in_config=False, addrgenmode="none"
            ).stdout
        )
        ids = [m["id"] for m in doc["missing"]]
        self.assertIn("awdl-nm", ids)
        self.assertNotIn("awdl-addrgen", ids)

    def test_doctor_silent_when_awdl0_is_released(self) -> None:
        doc = json.loads(
            self.run_cli("doctor", "--json", nm_state="100 (unmanaged)", nm_in_config=True).stdout
        )
        self.assertTrue(doc["ready"])
        self.assertNotIn("awdl-nm", [m["id"] for m in doc["missing"]])

    def test_doctor_ignores_networkmanager_without_airdrop_backend(self) -> None:
        # No AirDrop backend installed: awdl0's state is nobody's problem, and
        # reporting it would be noise on every non-Apple PC.
        (self.mock_state / "ad_missing").write_text("1")
        doc = json.loads(
            self.run_cli("doctor", "--json", nm_state="20 (unavailable)", nm_in_config=False).stdout
        )
        self.assertNotIn("awdl-nm", [m["id"] for m in doc["missing"]])

    def test_unified_peers_discovery_and_brackets_or_markup_names(self) -> None:
        self.run_cli("on", "5m")
        peers = json.loads(self.run_cli("peers", "--json").stdout)
        by_mac = {p["mac"]: p for p in peers}
        self.assertIn("aa:bb:cc:dd:ee:ff", by_mac)
        self.assertEqual(by_mac["aa:bb:cc:dd:ee:ff"]["protocol"], "airdrop")
        # BLE (with spaces in id=ble://...) + Wi-Fi for Z Fold7 must deduplicate into one Wi-Fi entry
        self.assertIn("qs:z fold7 de lucas", by_mac)
        self.assertEqual(by_mac["qs:z fold7 de lucas"]["name"], "Z Fold7 de Lucas")
        self.assertEqual(by_mac["qs:z fold7 de lucas"]["transport"], "Wi-Fi")
        self.assertEqual(len([p for p in peers if p["name"] == "Z Fold7 de Lucas"]), 1)
        self.assertIn("qs:pixel 10 [work]", by_mac)
        self.assertEqual(by_mac["qs:pixel 10 [work]"]["name"], "Pixel 10 [Work]")
        self.assertEqual(by_mac["qs:pixel 10 [work]"]["protocol"], "quickshare")
        self.assertIn("qs:<img src=evil>", by_mac)
        self.assertEqual(by_mac["qs:<img src=evil>"]["name"], "<img src=evil>")

    def test_unified_send_routes_by_protocol(self) -> None:
        sample = self.base / "report.pdf"
        sample.write_text("hello", encoding="utf-8")

        # Regression test: pick.py outputs NUL-delimited file paths ("/path/to/report.pdf\0")
        write_executable(
            self.fake_picker,
            f"#!/usr/bin/env python3\nimport sys\nsys.stdout.write({str(sample)!r} + '\\0')\n",
        )
        env = os.environ.copy()
        env["XDG_CONFIG_HOME"] = str(self.xdg_cfg)
        env["XDG_STATE_HOME"] = str(self.xdg_state)
        env["XDG_RUNTIME_DIR"] = str(self.xdg_run)
        env["OMSHARE_MOCK_STATE_DIR"] = str(self.mock_state)
        env["OMSHARE_OMDROP"] = str(self.fake_omdrop)
        env["OMSHARE_QUICKSHARE"] = str(self.fake_qs)
        env["OMSHARE_PICKER"] = str(self.fake_picker)

        res_qs = subprocess.run(
            [str(OMSHARE_BIN), "send", "--pick", "--to", "qs:z fold7 de lucas"],
            capture_output=True,
            text=True,
            env=env,
            timeout=10,
        )
        self.assertEqual(res_qs.returncode, 0, res_qs.stderr)
        self.assertIn("Preparing report.pdf...", res_qs.stdout)
        self.assertIn("Sending report.pdf (50%)...", res_qs.stdout)
        self.assertIn("Sent report.pdf", res_qs.stdout)
        self.assertIn("--to z fold7 de lucas", (self.mock_state / "qs_sent").read_text())

        res_ad = self.run_cli("send", "--to", "aa:bb:cc:dd:ee:ff", str(sample))
        self.assertEqual(res_ad.returncode, 0, res_ad.stderr)
        self.assertIn("--to aa:bb:cc:dd:ee:ff", (self.mock_state / "ad_sent").read_text())

    def test_arrivals_merge_and_url_safety(self) -> None:
        good_link = self.dl_dir / "good.url"
        good_link.write_text("[InternetShortcut]\nURL=https://omarchy.org/plugins\n", encoding="utf-8")
        evil_link = self.dl_dir / "evil.url"
        evil_link.write_text("[InternetShortcut]\nURL=javascript:alert(1)\n", encoding="utf-8")

        self.assertEqual(
            self.run_cli("handle", str(good_link), "--protocol", "quickshare", "--sender", "Pixel 10").returncode,
            0,
        )
        self.assertEqual(
            self.run_cli("handle", str(evil_link), "--protocol", "quickshare").returncode,
            0,
        )

        rec = json.loads(self.run_cli("received", "--json").stdout)
        paths = [r["path"] for r in rec]
        self.assertIn(str(good_link.resolve()), paths)
        self.assertIn(str(self.dl_dir / "iphone.jpg"), paths)

        # Verify URL extraction rejects javascript: and file: schemes.
        import importlib.machinery
        import importlib.util

        loader = importlib.machinery.SourceFileLoader("omshare_mod", str(OMSHARE_BIN))
        spec = importlib.util.spec_from_loader("omshare_mod", loader)
        assert spec is not None
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        self.assertEqual(mod.extract_safe_url(good_link), "https://omarchy.org/plugins")
        self.assertIsNone(mod.extract_safe_url(evil_link))

    def test_settings_sync_quickshare_config(self) -> None:
        self.assertEqual(self.run_cli("name", "Luke Omarchy").returncode, 0)
        self.assertEqual(self.run_cli("receive-mode", "ask").returncode, 0)
        self.assertEqual(self.run_cli("open-links", "contacts").returncode, 0)

        qs_cfg = json.loads((self.xdg_cfg / "quickshare" / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(qs_cfg["device_name"], "Luke Omarchy")
        self.assertFalse(qs_cfg["auto_accept"])
        self.assertTrue(qs_cfg["save_received_text"])

        st = json.loads(self.run_cli("status", "--json").stdout)
        self.assertEqual(st["name"], "Luke Omarchy")
        self.assertEqual(st["receive_mode"], "ask")
        self.assertEqual(st["open_links"], "contacts")

    def test_clipboard_send_url_text_image_and_files(self) -> None:
        clip_mock = self.base / "clipboard.json"
        env = os.environ.copy()
        env["XDG_CONFIG_HOME"] = str(self.xdg_cfg)
        env["XDG_STATE_HOME"] = str(self.xdg_state)
        env["XDG_RUNTIME_DIR"] = str(self.xdg_run)
        env["OMSHARE_MOCK_STATE_DIR"] = str(self.mock_state)
        env["OMSHARE_OMDROP"] = str(self.fake_omdrop)
        env["OMSHARE_QUICKSHARE"] = str(self.fake_qs)
        env["OMSHARE_CLIPBOARD_MOCK"] = str(clip_mock)

        # 1. URL clipboard -> Quick Share (--url) and AirDrop (direct URL arg)
        clip_mock.write_text(
            json.dumps({"types": ["text/plain;charset=utf-8"], "text": "https://omarchy.org/docs"}),
            encoding="utf-8",
        )
        info = json.loads(
            subprocess.run([str(OMSHARE_BIN), "clipboard-info", "--json"], capture_output=True, text=True, env=env).stdout
        )
        self.assertTrue(info["has_content"])
        self.assertEqual(info["kind"], "url")

        res_url_qs = subprocess.run(
            [str(OMSHARE_BIN), "send", "--clipboard", "--to", "qs:z fold7 de lucas"],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(res_url_qs.returncode, 0, res_url_qs.stderr)
        self.assertIn("--url https://omarchy.org/docs", (self.mock_state / "qs_sent").read_text())

        res_url_ad = subprocess.run(
            [str(OMSHARE_BIN), "send", "--clipboard", "--to", "aa:bb:cc:dd:ee:ff"],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(res_url_ad.returncode, 0, res_url_ad.stderr)
        self.assertIn("https://omarchy.org/docs", (self.mock_state / "ad_sent").read_text())

        # 2. Plain text clipboard -> Quick Share (--text) and AirDrop (temp .txt cleaned up after send)
        clip_mock.write_text(
            json.dumps({"types": ["text/plain"], "text": "Deploy code: 918273"}),
            encoding="utf-8",
        )
        res_txt_qs = subprocess.run(
            [str(OMSHARE_BIN), "send", "--clipboard", "--to", "qs:z fold7 de lucas"],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(res_txt_qs.returncode, 0, res_txt_qs.stderr)
        self.assertIn("--text Deploy code: 918273", (self.mock_state / "qs_sent").read_text())

        res_txt_ad = subprocess.run(
            [str(OMSHARE_BIN), "send", "--clipboard", "--to", "aa:bb:cc:dd:ee:ff"],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(res_txt_ad.returncode, 0, res_txt_ad.stderr)
        self.assertIn(".txt", (self.mock_state / "ad_sent").read_text())
        self.assertEqual(list((self.xdg_run / "omshare" / "clipboard").glob("*")), [])

        # 3. Image clipboard -> temp .png sent and cleaned up afterwards
        png_bytes = b"\x89PNG\r\n\x1a\nfake"
        clip_mock.write_text(
            json.dumps({"types": ["image/png"], "image_b64": base64.b64encode(png_bytes).decode("ascii")}),
            encoding="utf-8",
        )
        res_img_qs = subprocess.run(
            [str(OMSHARE_BIN), "send", "--clipboard", "--to", "qs:z fold7 de lucas"],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(res_img_qs.returncode, 0, res_img_qs.stderr)
        self.assertIn(".png", (self.mock_state / "qs_sent").read_text())
        self.assertEqual(list((self.xdg_run / "omshare" / "clipboard").glob("*")), [])

    def test_inbound_text_and_url_copy_straight_to_clipboard(self) -> None:
        wl_log = self.base / "wl-copy.json"
        txt_arrival = self.dl_dir / "Clipboard-12345.txt"
        txt_arrival.write_text("OTP 482910", encoding="utf-8")

        env = os.environ.copy()
        env["XDG_CONFIG_HOME"] = str(self.xdg_cfg)
        env["XDG_STATE_HOME"] = str(self.xdg_state)
        env["XDG_RUNTIME_DIR"] = str(self.xdg_run)
        env["OMSHARE_MOCK_STATE_DIR"] = str(self.mock_state)
        env["OMSHARE_OMDROP"] = str(self.fake_omdrop)
        env["OMSHARE_WL_COPY_LOG"] = str(wl_log)

        res = subprocess.run(
            [str(OMSHARE_BIN), "handle", str(txt_arrival), "--protocol", "quickshare", "--kind", "text"],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        copied = json.loads(wl_log.read_text(encoding="utf-8"))
        self.assertEqual(copied["text"], "OTP 482910")
        self.assertIn("text/plain", copied["mime"])

        rec = json.loads(
            subprocess.run([str(OMSHARE_BIN), "received", "--json"], capture_output=True, text=True, env=env).stdout
        )
        txt_rec = next(r for r in rec if r["path"] == str(txt_arrival.resolve()))
        self.assertEqual(txt_rec["kind"], "text")

    def test_airdrop_arrival_is_recorded_without_touching_the_clipboard(self) -> None:
        # An AirDrop arrival reaches the clipboard through `omdrop watch`, which
        # reads the receiver's own `stored NAME` lines. Copying it again here
        # would leave two wl-copy processes contending for one selection, so the
        # receiver asks for the record alone -- and the record must still appear,
        # because that is what the Received drawer reads.
        wl_log = self.base / "wl-copy-airdrop.json"
        arrival = self.dl_dir / "FromMac.txt"
        arrival.write_text("hello from the Mac", encoding="utf-8")

        env = os.environ.copy()
        env["XDG_CONFIG_HOME"] = str(self.xdg_cfg)
        env["XDG_STATE_HOME"] = str(self.xdg_state)
        env["XDG_RUNTIME_DIR"] = str(self.xdg_run)
        env["OMSHARE_MOCK_STATE_DIR"] = str(self.mock_state)
        env["OMSHARE_OMDROP"] = str(self.fake_omdrop)
        env["OMSHARE_WL_COPY_LOG"] = str(wl_log)

        res = subprocess.run(
            [str(OMSHARE_BIN), "handle", str(arrival), "--protocol", "airdrop",
             "--no-clipboard", "--sender", "MacBook Pro de Amanda"],
            capture_output=True, text=True, env=env,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse(wl_log.exists(), "AirDrop arrivals must not write the clipboard twice")

        rec = json.loads(
            subprocess.run([str(OMSHARE_BIN), "received", "--json"],
                           capture_output=True, text=True, env=env).stdout
        )
        got = next(r for r in rec if r["path"] == str(arrival.resolve()))
        self.assertEqual(got["protocol"], "airdrop")
        self.assertEqual(got["sender"], "MacBook Pro de Amanda")

    def test_handle_survives_an_unwritable_state_dir(self) -> None:
        # The receiver runs under ProtectHome=read-only. An arrival whose record
        # cannot be written must still reach the clipboard and still exit 0:
        # unhandled, this killed the handler after the file was already stored.
        wl_log = self.base / "wl-copy-ro.json"
        arrival = self.dl_dir / "Clipboard-ro.txt"
        arrival.write_text("still copied", encoding="utf-8")
        blocked = self.base / "blocked-state"
        blocked.write_text("not a directory", encoding="utf-8")

        env = os.environ.copy()
        env["XDG_CONFIG_HOME"] = str(self.xdg_cfg)
        env["XDG_STATE_HOME"] = str(blocked)
        env["XDG_RUNTIME_DIR"] = str(self.xdg_run)
        env["OMSHARE_MOCK_STATE_DIR"] = str(self.mock_state)
        env["OMSHARE_OMDROP"] = str(self.fake_omdrop)
        env["OMSHARE_WL_COPY_LOG"] = str(wl_log)

        res = subprocess.run(
            [str(OMSHARE_BIN), "handle", str(arrival), "--protocol", "quickshare", "--kind", "text"],
            capture_output=True, text=True, env=env,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("could not record the arrival", res.stderr)
        copied = json.loads(wl_log.read_text(encoding="utf-8"))
        self.assertEqual(copied["text"], "still copied")

    # ---------------------------------------------------------------- send retry
    #
    # Android rotates the BLE address it advertises from, so a Quick Share dial
    # can die before the phone ever hears about the transfer. Retrying that is
    # right; retrying anything the person already saw is not.

    def _qs_send_env(self, fake: pathlib.Path) -> dict:
        env = os.environ.copy()
        env["XDG_CONFIG_HOME"] = str(self.xdg_cfg)
        env["XDG_STATE_HOME"] = str(self.xdg_state)
        env["XDG_RUNTIME_DIR"] = str(self.xdg_run)
        env["OMSHARE_MOCK_STATE_DIR"] = str(self.mock_state)
        env["OMSHARE_OMDROP"] = str(self.fake_omdrop)
        env["OMSHARE_QUICKSHARE"] = str(fake)
        env["OMSHARE_QS_RETRY_PAUSE"] = "0"
        return env

    def _counting_qs(self, name: str, body: str) -> tuple[pathlib.Path, pathlib.Path]:
        """A fake quickshare that records how many times it was invoked."""
        counter = self.base / f"{name}.count"
        fake = self.base / name
        write_executable(
            fake,
            "#!/usr/bin/env python3\n"
            "import pathlib, sys\n"
            f"c = pathlib.Path({str(counter)!r})\n"
            "n = int(c.read_text()) + 1 if c.is_file() else 1\n"
            "c.write_text(str(n))\n"
            f"{body}\n",
        )
        return fake, counter

    def _send_file(self) -> pathlib.Path:
        f = self.base / "retry-me.txt"
        f.write_text("payload", encoding="utf-8")
        return f

    def test_quickshare_send_retries_a_dial_that_never_landed(self) -> None:
        fake, counter = self._counting_qs(
            "qs-flaky",
            "if n == 1:\n"
            "    print('Error: transfer failed or disconnected')\n"
            "    sys.exit(1)\n"
            "print('  retry-me.txt  [####]  100.0%  7 B / 7 B')\n"
            "print('Transfer complete.')\n",
        )
        res = subprocess.run(
            [str(OMSHARE_BIN), "send", "--to", "qs:ab9z", str(self._send_file())],
            capture_output=True, text=True, env=self._qs_send_env(fake), timeout=30,
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(counter.read_text(), "2", "the dial should have been retried once")
        self.assertIn("trying again", res.stdout)

    def test_quickshare_send_never_retries_a_decline(self) -> None:
        # Asking a second time for one send would badger someone into accepting
        # what they just refused.
        fake, counter = self._counting_qs(
            "qs-declined",
            "print('Error: recipient declined the transfer')\nsys.exit(1)\n",
        )
        res = subprocess.run(
            [str(OMSHARE_BIN), "send", "--to", "qs:ab9z", str(self._send_file())],
            capture_output=True, text=True, env=self._qs_send_env(fake), timeout=30,
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual(counter.read_text(), "1", "a decline must not be retried")
        self.assertIn("declined", res.stderr)

    def test_quickshare_send_never_retries_once_they_were_asked(self) -> None:
        # The prompt appearing proves the dial landed, so the failure is not the
        # one retrying fixes -- and a retry would prompt them twice.
        fake, counter = self._counting_qs(
            "qs-ignored",
            "print('Waiting for consent on the other device...')\n"
            "print('Error: timed out')\nsys.exit(1)\n",
        )
        res = subprocess.run(
            [str(OMSHARE_BIN), "send", "--to", "qs:ab9z", str(self._send_file())],
            capture_output=True, text=True, env=self._qs_send_env(fake), timeout=30,
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual(counter.read_text(), "1", "an answered prompt must not be retried")

    def test_quickshare_send_gives_up_after_the_attempt_limit(self) -> None:
        fake, counter = self._counting_qs(
            "qs-dead",
            "print(\"Error: couldn't establish a live L2CAP channel\")\nsys.exit(1)\n",
        )
        res = subprocess.run(
            [str(OMSHARE_BIN), "send", "--to", "qs:ab9z", str(self._send_file())],
            capture_output=True, text=True, env=self._qs_send_env(fake), timeout=30,
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual(counter.read_text(), "3", "bounded at three attempts")
        self.assertIn("L2CAP", res.stderr)

    def test_quickshare_send_does_not_retry_an_unrelated_error(self) -> None:
        fake, counter = self._counting_qs(
            "qs-broken",
            "print('Error: the file could not be read')\nsys.exit(1)\n",
        )
        res = subprocess.run(
            [str(OMSHARE_BIN), "send", "--to", "qs:ab9z", str(self._send_file())],
            capture_output=True, text=True, env=self._qs_send_env(fake), timeout=30,
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual(counter.read_text(), "1", "only the BLE dial failure is retried")

    def test_backend_build_pins_its_dependencies(self) -> None:
        # Pinning the source commit pins only the code we read. Without --locked,
        # an absent or stale workspace lockfile lets Cargo resolve a different
        # dependency set, and the installed binary carries transitive code that
        # was never pinned. The build is not exercised here -- it needs network
        # and minutes of compilation -- so the invariant is asserted where it
        # lives, in the command that setup runs.
        source = OMSHARE_BIN.read_text(encoding="utf-8")
        build_lines = [
            line for line in source.splitlines()
            if '"cargo"' in line and '"build"' in line
        ]
        self.assertEqual(len(build_lines), 1, "expected exactly one cargo build invocation")
        self.assertIn('"--locked"', build_lines[0])

    def test_qml_ui_safety_and_i18n_parity(self) -> None:
        en = json.loads((REPO_ROOT / "i18n" / "en.json").read_text(encoding="utf-8"))
        pt = json.loads((REPO_ROOT / "i18n" / "pt-BR.json").read_text(encoding="utf-8"))
        self.assertEqual(set(en.keys()), set(pt.keys()), "i18n catalogs must have identical keys")

        for qml_file in REPO_ROOT.glob("*.qml"):
            text = qml_file.read_text(encoding="utf-8")
            lines = text.splitlines()
            for idx, line in enumerate(lines, 1):
                if re.match(r"^\s*Text\s*\{", line):
                    block = "\n".join(lines[idx - 1 : idx + 18])
                    self.assertIn(
                        "textFormat: Text.PlainText",
                        block,
                        f"{qml_file.name}:{idx} Text element missing textFormat: Text.PlainText",
                    )

        panel_qml = (REPO_ROOT / "Panel.qml").read_text(encoding="utf-8")
        radar_qml = (REPO_ROOT / "Radar.qml").read_text(encoding="utf-8")
        # Every dynamic PanelToolTip / ConfirmDialog / PanelHero sink must pass through root.plain(...)
        self.assertIn("title: root.plain(", panel_qml)
        self.assertIn("meta: root.plain(", panel_qml)
        self.assertIn("message: root.plain(", panel_qml)
        self.assertIn("text: root.plain(root.sendTooltipTemplate", radar_qml)


if __name__ == "__main__":
    unittest.main()
