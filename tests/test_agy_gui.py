import base64
import contextlib
import io
import os
from pathlib import Path
import queue
import stat
import tempfile
import time
import unittest
import zipfile
from unittest import mock

import agy_gui


def _digest(payload=b"\0" * 64):
    return base64.b64encode(payload).decode()


def _manifest(url=None, digest=None, size=171538032):
    url = url or ("https://storage.googleapis.com/antigravity-public/antigravity-hub/"
                  "2.36.0-5596661662220288/windows-x64/Antigravity-x64.exe")
    digest = digest or _digest()
    return (f"version: 2.36.0\n"
            f"files:\n"
            f"  - url: {url}\n"
            f"    sha512: {digest}\n"
            f"    size: {size}\n"
            f"path: Antigravity-x64.exe\n"
            f"sha512: {digest}\n")


class ManifestTests(unittest.TestCase):
    def test_parses_verified_windows_installer(self):
        info = agy_gui.parse_manifest(_manifest())
        self.assertEqual(info["version"], "2.36.0")
        self.assertEqual(info["size"], 171538032)
        self.assertEqual(len(base64.b64decode(info["sha512"])), 64)

    def test_accepts_version_only_feed_for_current_client(self):
        self.assertEqual(agy_gui.parse_manifest("version: 2.36.0\n"), {"version": "2.36.0"})

    def test_rejects_untrusted_manifests(self):
        cases = {
            "plain http": _manifest(url=_manifest().split("url: ")[1].split("\n")[0]
                                   .replace("https://", "http://")),
            "foreign host": _manifest(url="https://evil.example.com/antigravity-public/"
                                          "antigravity-hub/2.36.0-1/windows-x64/Antigravity-x64.exe"),
            "wrong platform": _manifest(url="https://storage.googleapis.com/antigravity-public/"
                                            "antigravity-hub/2.36.0-1/darwin-arm/Antigravity.zip"),
            "wrong version": _manifest(url="https://storage.googleapis.com/antigravity-public/"
                                           "antigravity-hub/2.35.0-1/windows-x64/Antigravity-x64.exe"),
            "short sha512": _manifest(digest=_digest(b"\0" * 63)),
            "empty file": _manifest(size=0),
            "duplicate url": _manifest() + "  - url: https://storage.googleapis.com/x\n",
            "missing sha512": _manifest().replace("    sha512:", "    sha1:"),
            "bad version": _manifest().replace("version: 2.36.0", "version: 2.36"),
        }
        for label, text in cases.items():
            with self.subTest(case=label), self.assertRaises(ValueError):
                agy_gui.parse_manifest(text)


class VersionTests(unittest.TestCase):
    def test_compares_numeric_versions(self):
        self.assertTrue(agy_gui.is_newer("2.36.0", "2.19.1"))
        self.assertFalse(agy_gui.is_newer("2.19.1", "2.36.0"))
        self.assertFalse(agy_gui.is_newer("2.19.1", "2.19.1"))
        self.assertTrue(agy_gui.is_newer("2.19.1", None))

    def test_rejects_unsupported_manifest_version(self):
        with self.assertRaises(ValueError):
            agy_gui.parse_version("2.36.0-beta")

    def test_accepts_installed_version_suffix(self):
        self.assertEqual(agy_gui.version_or_none("2.19.1 (build 5)"), (2, 19, 1))
        self.assertIsNone(agy_gui.version_or_none(""))


class AppUpdateConfigTests(unittest.TestCase):
    def test_reads_generic_provider(self):
        config = agy_gui.parse_app_update_yml(
            "provider: generic\n"
            "url: https://antigravity-hub-auto-updater-974169037036.us-central1.run.app/manifest/\n"
            "updaterCacheDirName: antigravity-updater\n")
        self.assertEqual(config["cache"], "antigravity-updater")
        self.assertEqual(agy_gui.feed_url(config),
                         "https://antigravity-hub-auto-updater-974169037036.us-central1.run.app/"
                         "manifest/latest-x64-win.yml")

    def test_rejects_plain_http(self):
        for text in ("provider: generic\nurl: http://example.com/m/\n",
                     "provider: generic\nurl: https://example.com/m/?token=1\n",
                     "provider: generic\n"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                agy_gui.parse_app_update_yml(text)


class WatchTests(unittest.TestCase):
    class FakeManager:
        TARGETS = ("cli", "manager")

        def __init__(self, path, code=0, locked=False, status="unpatched"):
            self.path = path
            self.code = code
            self.locked = locked
            self.state = status
            self.calls = []

        def scan(self, overrides):
            return {"cli": self.path, "manager": None}, {"cli": self.state,
                                                         "manager": "not found"}

        def run(self, action, targets, overrides):
            self.calls.append((action, list(targets)))
            if self.code == 0:
                self.state = "patched"
            return self.code

        def is_locked(self, path):
            return self.locked

    def _tick(self, manager, state, now):
        with contextlib.redirect_stdout(io.StringIO()):
            return agy_gui.watch_tick(manager, state, sink=lambda _: None, now=now)

    def test_patches_changed_file_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "agy")
            open(path, "wb").close()
            now = time.time()
            os.utime(path, (now - 3600, now - 3600))
            manager = self.FakeManager(path)
            state = {}
            self._tick(manager, state, now)
            self.assertEqual(manager.calls, [("patch", ["cli"])])
            self.assertEqual(state["cli"], agy_gui.file_signature(path))
            self._tick(manager, state, now + 60)
            self.assertEqual(len(manager.calls), 1)

    def test_skips_recently_written_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "agy")
            open(path, "wb").close()
            manager = self.FakeManager(path)
            self._tick(manager, {}, time.time())
            self.assertEqual(manager.calls, [])

    def test_remembers_unsupported_build_but_retries_locked_file(self):
        for locked, expected in ((False, 1), (True, 2)):
            with (self.subTest(locked=locked), tempfile.TemporaryDirectory() as tmp):
                path = os.path.join(tmp, "agy")
                open(path, "wb").close()
                now = time.time()
                os.utime(path, (now - 3600, now - 3600))
                manager = self.FakeManager(path, code=1, locked=locked)
                state = {}
                self._tick(manager, state, now)
                self._tick(manager, state, now + 60)
                self.assertEqual(len(manager.calls), expected)

    def test_signature_change_resets_remembered_failures(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "agy")
            open(path, "wb").close()
            now = time.time()
            os.utime(path, (now - 3600, now - 3600))
            manager = self.FakeManager(path, code=1)
            state = {"_gates": agy_gui.gates_fingerprint(manager)}
            self._tick(manager, state, now)
            self.assertEqual(len(manager.calls), 1)
            state["_gates"] = "old-signatures"
            self._tick(manager, state, now + 60)
            self.assertEqual(len(manager.calls), 2)


class ManagerModuleTests(unittest.TestCase):
    def test_accepts_repository_manager(self):
        module = agy_gui.validate_manager(os.path.join(os.path.dirname(__file__), "..", "manager.py"))
        self.assertIn("manager", module.SPEC)

    def test_rejects_incomplete_module(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "manager.py")
            with open(path, "w") as f:
                f.write("TARGETS = ()\n")
            with self.assertRaises(ValueError):
                agy_gui.validate_manager(path)

    def test_rule_updates_do_not_downgrade_installed_signatures(self):
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            writable = Path(tmp) / "data"
            writable.mkdir()
            payload = (Path(__file__).parent.parent / "manager.py").read_bytes()
            payload = agy_gui.re.sub(
                rb"MANAGER_VERSION = \d+", b"MANAGER_VERSION = 1", payload, count=1)
            with mock.patch.object(agy_gui.sys, "frozen", True, create=True), \
                    mock.patch.object(agy_gui, "data_dir", return_value=writable), \
                    mock.patch.object(agy_gui, "http_get", return_value=payload), \
                    mock.patch.object(agy_gui, "_MANAGER", None):
                with self.assertRaisesRegex(RuntimeError, "старше установленных"):
                    agy_gui.update_signatures(lambda _: None)
                self.assertFalse((writable / "manager.py").exists())
                self.assertFalse((writable / "manager_new.py").exists())

    def test_frozen_rule_updates_use_writable_data_outside_bundle(self):
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            writable = Path(tmp) / "data"
            writable.mkdir()
            bundle = Path(tmp) / "App.app" / "Contents" / "MacOS"
            bundle.mkdir(parents=True)
            payload = (Path(__file__).parent.parent / "manager.py").read_bytes()
            with mock.patch.object(agy_gui.sys, "frozen", True, create=True), \
                    mock.patch.object(agy_gui, "base_dir", return_value=bundle), \
                    mock.patch.object(agy_gui, "data_dir", return_value=writable), \
                    mock.patch.object(agy_gui, "http_get", return_value=payload), \
                    mock.patch.object(agy_gui, "load_manager", wraps=agy_gui.load_manager), \
                    mock.patch.object(agy_gui, "_MANAGER", None):
                module = agy_gui.update_signatures(lambda _: None)
                self.assertIn("cli", module.TARGETS)
                self.assertEqual(Path(module.__file__), writable / "manager.py")
                self.assertFalse((bundle / "manager.py").exists())


class GuiActionTests(unittest.TestCase):
    def test_patch_uses_only_explicit_found_selection_and_platform_consent(self):
        app = agy_gui.Application.__new__(agy_gui.Application)
        app.manager = mock.Mock()
        app.manager.TARGETS = ("cli", "manager", "extension")
        app.paths = {"cli": "/tmp/selected", "manager": "/tmp/not-selected"}
        app.overrides = {"cli": "/tmp/selected"}
        app.tree = mock.Mock()
        app.tree.selection.return_value = ("cli", "extension")
        app.library_var = mock.Mock()
        app.library_var.get.return_value = True
        app._start = lambda title, worker: worker()
        for platform in ("darwin", "win32"):
            with self.subTest(platform=platform), mock.patch.object(agy_gui.sys, "platform", platform):
                app._on_patch()
                expected = {"macos_disable_library_validation": True} if platform == "darwin" else {}
                app.manager.run.assert_called_with("patch", ["cli"], app.overrides, **expected)
        app.tree.selection.return_value = ()
        self.assertEqual(app._selected_targets(), ["cli", "manager"])
        app.paths = {}
        app.root = mock.Mock()
        app.manager.reset_mock()
        with mock.patch.object(agy_gui, "messagebox") as dialogs:
            app._on_patch()
            dialogs.showinfo.assert_called_once()
        app.manager.run.assert_not_called()

    def test_patch_retries_once_with_library_validation_exception(self):
        app = agy_gui.Application.__new__(agy_gui.Application)
        app.manager = mock.Mock()
        app.manager.run.side_effect = [1, 0]
        app.manager.resolve.return_value = ("/Applications/Antigravity IDE.app/Contents/"
                                            "Resources/app/out/main.js")
        app.manager._mac_app_bundle.return_value = "/Applications/Antigravity IDE.app"
        app.manager._mac_library_validation_entitlements.side_effect = OSError("conflict")
        app.queue = queue.Queue()
        app._emit = lambda message: None
        with mock.patch.object(agy_gui.sys, "platform", "darwin"):
            self.assertEqual(app._run_patch(["ide"], {}, False), 0)
        self.assertEqual(app.manager.run.call_count, 2)
        self.assertEqual(app.manager.run.call_args.kwargs,
                         {"macos_disable_library_validation": True})
        self.assertEqual(app.queue.get_nowait(), ("library", True))

    def test_patch_retry_requires_a_signing_conflict(self):
        app = agy_gui.Application.__new__(agy_gui.Application)
        app.manager = mock.Mock()
        app.manager.run.return_value = 1
        app.manager.resolve.return_value = "/tmp/agy"
        app.manager._mac_app_bundle.return_value = "/Applications/Antigravity.app"
        app.manager._mac_library_validation_entitlements.return_value = None
        app.queue = queue.Queue()
        app._emit = lambda message: None
        with mock.patch.object(agy_gui.sys, "platform", "darwin"):
            self.assertEqual(app._run_patch(["manager"], {}, False), 1)
        self.assertEqual(app.manager.run.call_count, 1)
        self.assertNotIn("macos_disable_library_validation",
                         app.manager.run.call_args.kwargs)
        self.assertTrue(app.queue.empty())

    def test_library_validation_consent_is_remembered(self):
        app = agy_gui.Application.__new__(agy_gui.Application)
        app.settings = {}
        app.library_var = mock.Mock()
        app.library_var.get.return_value = True
        app._save_settings = mock.Mock()
        app._on_library()
        self.assertTrue(app.settings["library"])
        app._save_settings.assert_called_once()

    def test_macos_checks_its_own_update_feed(self):
        app = agy_gui.Application.__new__(agy_gui.Application)
        app.queue = queue.Queue()
        app.manager = mock.Mock()

        def run_inline(*, target, daemon):
            return mock.Mock(start=target)

        with (mock.patch.object(agy_gui.os, "name", "posix"),
              mock.patch.object(agy_gui.sys, "platform", "darwin"),
              mock.patch.object(agy_gui, "fetch_manifest") as windows_fetch,
              mock.patch.object(agy_gui, "fetch_mac_update",
                                return_value=(None, "2.37.0", {"version": "2.38.0"})) as mac_fetch,
              mock.patch.object(agy_gui.threading, "Thread", side_effect=run_inline)):
            app._check_latest_async()

        windows_fetch.assert_not_called()
        mac_fetch.assert_called_once_with(app.manager, timeout=10)
        self.assertEqual(app.queue.get_nowait(), ("version", "2.37.0", "2.38.0", None))


class MacArchiveTests(unittest.TestCase):
    def test_archive_paths_and_symlinks_stay_inside_bundle(self):
        cases = (
            ("Antigravity.app/Contents/Frameworks/Current", "A", True),
            ("Antigravity.app/../../outside", None, False),
            ("/Antigravity.app/Contents/file", None, False),
            ("Antigravity.app/link", "../outside", False),
            ("Antigravity.app/link", "/outside", False),
        )
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "update.zip"
            for name, symlink, valid in cases:
                with self.subTest(name=name, symlink=symlink):
                    with zipfile.ZipFile(path, "w") as archive:
                        item = zipfile.ZipInfo(name)
                        if symlink is not None:
                            item.create_system = 3
                            item.external_attr = stat.S_IFLNK << 16
                        archive.writestr(item, symlink or "")
                    if valid:
                        agy_gui.check_mac_archive(path)
                    else:
                        with self.assertRaises(ValueError):
                            agy_gui.check_mac_archive(path)


class ManagerProxyTests(unittest.TestCase):
    def test_proxy_follows_hot_signature_updates(self):
        class App:
            pass

        app = App()
        app.settings = {}
        app.manager = type("First", (), {"TARGETS": ("cli",)})()
        proxy = agy_gui._ManagerProxy(app)
        self.assertEqual(proxy.TARGETS, ("cli",))
        app.manager = type("Second", (), {"TARGETS": ("manager",)})()
        self.assertEqual(proxy.TARGETS, ("manager",))
        app.overrides = {"cli": "/custom/agy"}
        app.manager = mock.Mock()
        proxy.scan({})
        app.manager.scan.assert_called_once_with(app.overrides)
        with mock.patch.object(agy_gui.sys, "platform", "win32"):
            proxy.run("patch", ["cli"], {})
        app.manager.run.assert_called_once_with("patch", ["cli"], app.overrides)
        app.manager.run.reset_mock()
        app.settings = {"library": True}
        with mock.patch.object(agy_gui.sys, "platform", "darwin"):
            proxy.run("patch", ["cli"], {})
        app.manager.run.assert_called_once_with(
            "patch", ["cli"], app.overrides, macos_disable_library_validation=True)


class AutostartTests(unittest.TestCase):
    def test_quotes_frozen_executable(self):
        with (mock.patch.object(agy_gui.sys, "frozen", True, create=True),
              mock.patch.object(agy_gui.sys, "executable", r"C:\Tools\agy-manager.exe")):
            self.assertEqual(agy_gui.autostart_command(),
                             r'"C:\Tools\agy-manager.exe" --watch --quiet')

    def test_quotes_script_for_source_runs(self):
        from pathlib import Path
        with tempfile.TemporaryDirectory(prefix="agy source ") as tmp:
            script = str(Path(tmp).resolve() / "agy_gui.py")
            executable = str(Path(tmp).resolve() / "Python Tools" / "python.exe")
            with (mock.patch.object(agy_gui.sys, "frozen", False, create=True),
                  mock.patch.object(agy_gui.sys, "executable", executable),
                  mock.patch.object(agy_gui, "__file__", script)):
                self.assertEqual(agy_gui.autostart_command(),
                                 f'"{executable}" "{script}" --watch --quiet')


if __name__ == "__main__":
    unittest.main()
