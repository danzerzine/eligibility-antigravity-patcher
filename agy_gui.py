#!/usr/bin/env python3
"""Desktop GUI and background watcher for the Antigravity patcher.

Wraps manager.py: patch and restore targets, install a verified desktop-app
update from the application's own electron-updater feed, re-patch after the
application updates itself, and optionally start with Windows.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import ctypes
import csv
import hashlib
import importlib.util
import json
import os
import platform
import plistlib
import queue
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

try:
    import tkinter as tk
    from tkinter import messagebox, scrolledtext, ttk
except Exception:
    tk = ttk = messagebox = scrolledtext = None

try:
    import winreg
except Exception:
    winreg = None

APP_NAME = "agy-manager"
APP_TITLE = "Antigravity Patcher"
FEED_FILE = "latest-x64-win.yml"
MANAGER_SOURCE = ("https://raw.githubusercontent.com/QNIX-Dev/"
                  "eligibility-antigravity-patcher/main/manager.py")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
CREATE_NO_WINDOW = 0x08000000
DEFAULT_SETTINGS = {"watch": False, "interval": 120, "auto_update": False, "library": False}
REQUIRED_MANAGER_ATTRS = ("MANAGER_VERSION", "TARGETS", "SPEC", "scan", "run", "resolve",
                          "is_locked", "CLI_GATE", "MANAGER_GATE", "EXTENSION_GATE")
STATUS_LABEL = {"patched": "пропатчено", "unpatched": "не пропатчено",
                "unknown": "сигнатура не найдена", "not found": "не установлено",
                "error": "ошибка"}
STATUS_TAG = {"patched": "ok", "unpatched": "warn", "unknown": "bad",
              "not found": "muted", "error": "bad"}

_MANAGER = None
_OUTPUT_LOCK = threading.Lock()


def base_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def data_dir():
    if os.name == "nt":
        root = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    else:
        root = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    path = Path(root) / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def log_path():
    return data_dir() / "agy-manager.log"


def settings_path():
    return data_dir() / "settings.json"


def state_path():
    return data_dir() / "watch-state.json"


def lock_path():
    return data_dir() / "watch.lock"


def update_lock_path():
    return data_dir() / "update.lock"


def console(message):
    message = str(message).rstrip()
    log(message)
    try:
        print(message, flush=True)
    except Exception:
        pass


def log(message):
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + str(message).rstrip()
    try:
        path = log_path()
        if path.exists() and path.stat().st_size > 1000000:
            path.replace(path.with_name("agy-manager.previous.log"))
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


@contextlib.contextmanager
def captured(sink):
    """Route manager.py's print output to a sink; serialize concurrent runs."""
    class Writer:
        def write(self, text):
            if text and sink:
                for line in text.rstrip("\n").splitlines():
                    sink(line)
            return len(text or "")

        def flush(self):
            pass

        def isatty(self):
            return False

    with _OUTPUT_LOCK:
        previous = sys.stdout, sys.stderr
        sys.stdout = sys.stderr = Writer()
        try:
            yield
        finally:
            sys.stdout, sys.stderr = previous


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            value = json.load(f)
        return value if isinstance(value, dict) else dict(default)
    except (OSError, ValueError):
        return dict(default)


def save_json(path, value):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + ".tmp")
        with open(temp, "w", encoding="utf-8") as f:
            json.dump(value, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    except OSError as e:
        console(f"Не удалось сохранить {path}: {e}")


def parse_version(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d+\.\d+\.\d+", value):
        raise ValueError("unsupported version format")
    return tuple(int(part) for part in value.split("."))


def version_or_none(value):
    match = re.match(r"\s*(\d+)\.(\d+)\.(\d+)", str(value or ""))
    return tuple(int(part) for part in match.groups()) if match else None


def is_newer(remote, current):
    current_version = version_or_none(current)
    return current_version is None or parse_version(remote) > current_version


def parse_manifest(text, package=r"windows-x64/Antigravity-x64\.exe"):
    def one(pattern):
        values = re.findall(pattern, text, re.M)
        if len(values) != 1:
            raise ValueError("unexpected manifest schema")
        return values[0].strip()

    version = one(r"^version:\s*(\S+)\s*$")
    parse_version(version)
    if re.fullmatch(r"\s*version:\s*" + re.escape(version) + r"\s*", text):
        return {"version": version}
    url = one(r"^\s+- url:\s*(\S+)\s*$")
    digest = one(r"^    sha512:\s*(\S+)\s*$")
    size = int(one(r"^    size:\s*(\d+)\s*$"))
    parsed = urllib.parse.urlparse(url)
    expected = (r"/antigravity-public/antigravity-hub/" + re.escape(version)
                + r"-\d+/" + package)
    if (parsed.scheme != "https" or parsed.netloc != "storage.googleapis.com"
            or parsed.query or parsed.fragment
            or not re.fullmatch(expected, parsed.path)
            or not 0 < size < 1024 ** 3
            or len(base64.b64decode(digest, validate=True)) != 64):
        raise ValueError("untrusted update manifest")
    return {"version": version, "url": url, "sha512": digest, "size": size}


def parse_app_update_yml(text):
    values = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition(":")
        if separator:
            values[key.strip()] = value.strip().strip("'\"")
    url = values.get("url", "")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or not parsed.netloc or parsed.query or parsed.fragment:
        raise ValueError("app-update.yml has no trustworthy HTTPS update URL")
    return {"url": url.rstrip("/") + "/",
            "cache": values.get("updaterCacheDirName") or "antigravity-updater"}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "unexpected redirect", headers, fp)


def http_get(url, timeout=30, limit=65536, headers=None):
    request = urllib.request.Request(
        url, headers={"User-Agent": APP_NAME + "/1", **(headers or {})})
    opener = urllib.request.build_opener(_NoRedirect)
    with opener.open(request, timeout=timeout) as response:
        if response.geturl() != url:
            raise ValueError("unexpected redirect")
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("response is too large")
    return data


def feed_url(config):
    return config["url"] + FEED_FILE


def fetch_manifest(config, installed=None, timeout=20):
    headers = {"x-app-version": installed} if installed else None
    return parse_manifest(http_get(feed_url(config), timeout, 65536, headers).decode("utf-8"))


def sha512_file(path):
    digest = hashlib.sha512()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return base64.b64encode(digest.digest()).decode()


def file_matches(path, info):
    try:
        return Path(path).stat().st_size == info["size"] and sha512_file(path) == info["sha512"]
    except OSError:
        return False


def app_dir_from_manager(manager):
    path = manager.resolve("manager", None)
    if not path:
        return None
    candidate = Path(path).resolve()
    if candidate.parent.name.lower() == "bin" and candidate.parent.parent.name.lower() == "resources":
        return candidate.parent.parent.parent
    return None


def read_app_update_config(app_dir):
    path = Path(app_dir) / "resources" / "app-update.yml"
    return parse_app_update_yml(path.read_text(encoding="utf-8"))


def _uninstall_entries():
    if winreg is None:
        return []
    entries = []
    locations = (
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE,
         r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    for hive, subkey in locations:
        try:
            root = winreg.OpenKey(hive, subkey)
        except OSError:
            continue
        with root:
            try:
                count = winreg.QueryInfoKey(root)[0]
            except OSError:
                continue
            for index in range(count):
                try:
                    key = winreg.OpenKey(root, winreg.EnumKey(root, index))
                except OSError:
                    continue
                with key:
                    try:
                        name = winreg.QueryValueEx(key, "DisplayName")[0]
                    except OSError:
                        continue
                    if not isinstance(name, str) or "antigravity" not in name.lower():
                        continue
                    words = re.findall(r"[a-z]+", name.lower())
                    if "ide" in words or "cli" in words:
                        continue
                    try:
                        version = winreg.QueryValueEx(key, "DisplayVersion")[0]
                    except OSError:
                        version = ""
                    entries.append({"name": name, "version": str(version or "")})
    return entries


def installed_version():
    found = [(version_or_none(entry["version"]), entry["version"])
             for entry in _uninstall_entries()]
    found = [item for item in found if item[0]]
    return max(found)[1] if found else None


def _run(args, timeout=30):
    return subprocess.run(
        args, capture_output=True, text=True, timeout=timeout,
        creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0)


def antigravity_processes():
    if os.name != "nt":
        return []
    try:
        output = _run(["tasklist", "/FO", "CSV", "/NH"], timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    processes = []
    for row in csv.reader(output.splitlines()):
        if len(row) < 2:
            continue
        name = row[0].strip().lower()
        if name == "antigravity.exe" or name.startswith("antigravity helper"):
            processes.append((row[0].strip(), row[1].strip()))
    return processes


def stop_antigravity(sink=console):
    processes = antigravity_processes()
    if not processes:
        return True
    sink("Закрываю: " + ", ".join(f"{name} ({pid})" for name, pid in processes))
    for _, pid in processes:
        _run(["taskkill", "/PID", pid, "/T"], timeout=20)
    for _ in range(10):
        time.sleep(0.5)
        if not antigravity_processes():
            return True
    for _, pid in antigravity_processes():
        _run(["taskkill", "/PID", pid, "/T", "/F"], timeout=20)
    time.sleep(0.5)
    return not antigravity_processes()


def cached_installer(cache_name, info):
    root = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    path = Path(root) / cache_name / "pending" / "Antigravity-x64.exe"
    return path if file_matches(path, info) else None


def ensure_installer(info, config, progress=None, sink=console):
    cached = cached_installer(config["cache"], info)
    if cached:
        sink(f"Использую уже скачанный установщик: {cached}")
        return cached
    destination = data_dir() / "updates" / f"Antigravity-{info['version']}-x64.exe"
    return download_package(info, destination, progress, sink)


def download_package(info, destination, progress=None, sink=console):
    if file_matches(destination, info):
        return destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    part = destination.with_name(destination.name + ".part")
    sink(f"Скачиваю {info['size'] / 1048576:.0f} МБ: {info['url']}")
    request = urllib.request.Request(
        info["url"], headers={"User-Agent": APP_NAME + "/1"})
    opener = urllib.request.build_opener(_NoRedirect)
    digest = hashlib.sha512()
    received = 0
    try:
        with opener.open(request, timeout=60) as response, open(part, "wb") as out:
            if response.geturl() != info["url"]:
                raise ValueError("unexpected download redirect")
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                received += len(chunk)
                if received > info["size"]:
                    raise ValueError("oversized download")
                digest.update(chunk)
                out.write(chunk)
                if progress:
                    progress(received, info["size"])
            out.flush()
            os.fsync(out.fileno())
        if received != info["size"]:
            raise ValueError("download size mismatch")
        if base64.b64encode(digest.digest()).decode() != info["sha512"]:
            raise ValueError("download checksum mismatch")
        os.replace(part, destination)
    finally:
        if part.exists():
            part.unlink()
    return destination


def run_installer(path, timeout=900, sink=console):
    sink("Запускаю установщик в тихом режиме…")
    result = subprocess.run(
        [str(path), "--updated", "/S"], timeout=timeout,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0)
    if result.returncode != 0:
        raise RuntimeError(f"установщик завершился с кодом {result.returncode}")


def wait_installed(version, timeout=180, sink=console):
    target = parse_version(version)
    deadline = time.time() + timeout
    while time.time() < deadline:
        current = installed_version()
        if current and version_or_none(current) >= target:
            return True
        time.sleep(2)
    return False


class FileLock:
    def __init__(self, path):
        self.path = Path(path)
        self._fd = None

    def acquire(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self._fd = fd
        return True

    def release(self):
        if self._fd is None:
            return
        try:
            if os.name == "nt":
                import msvcrt
                os.lseek(self._fd, 0, os.SEEK_SET)
                msvcrt.locking(self._fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._fd, fcntl.LOCK_UN)
        finally:
            os.close(self._fd)
            self._fd = None


def update_antigravity(manager, config, info, sink=console, progress=None):
    lock = FileLock(update_lock_path())
    if not lock.acquire():
        raise RuntimeError("обновление уже выполняется")
    try:
        current = installed_version()
        if current and not is_newer(info["version"], current):
            sink(f"Установлена актуальная версия {current}")
            return False
        installer = ensure_installer(info, config, progress, sink)
        if not stop_antigravity(sink):
            raise RuntimeError("не удалось закрыть Antigravity — закройте её вручную")
        run_installer(installer, sink=sink)
        if not wait_installed(info["version"], sink=sink):
            raise RuntimeError(f"версия {info['version']} не подтвердилась после установки")
        sink(f"Antigravity обновлена до {info['version']}")
        time.sleep(2)
        if antigravity_processes():
            stop_antigravity(sink)
        return True
    finally:
        lock.release()


MAC_APP_ID = "com.google.antigravity"
MAC_SIGNER = 'identifier "com.google.antigravity" and anchor apple generic and certificate leaf[subject.OU] = "EQHXZ8M8AV"'


def mac_app_version(app):
    with (app / "Contents" / "Info.plist").open("rb") as stream:
        props = plistlib.load(stream)
    if props.get("CFBundleIdentifier") != MAC_APP_ID:
        raise ValueError("Это не Antigravity Desktop")
    version = props["CFBundleShortVersionString"]
    parse_version(version)
    return version


def fetch_mac_update(manager, timeout=20):
    target = manager.resolve("manager", None)
    if not target:
        raise RuntimeError("Antigravity Desktop не найдена")
    resources = Path(target).parent.parent
    app = resources.parent.parent.resolve()
    current = mac_app_version(app)
    config = parse_app_update_yml((resources / "app-update.yml").read_text(encoding="utf-8"))
    machine = platform.machine()
    if machine not in ("arm64", "x86_64"):
        raise ValueError("Неизвестная архитектура Mac")
    arch = "arm64" if machine == "arm64" else "x64"
    package = r"darwin-" + ("arm" if arch == "arm64" else "x64") + r"/Antigravity\.zip"
    body = http_get(config["url"] + f"latest-{arch}-mac.yml", timeout,
                    headers={"x-app-version": current})
    return app, current, parse_manifest(body.decode("utf-8"), package)


def check_mac_archive(archive):
    with zipfile.ZipFile(archive) as source:
        entries = source.infolist()
        if sum(item.file_size for item in entries) > 2 * 1024 ** 3:
            raise ValueError("Слишком большой распакованный архив")
        for item in entries:
            path = PurePosixPath(item.filename)
            if path.parts[:1] != ("Antigravity.app",) or ".." in path.parts:
                raise ValueError("Недопустимый путь в архиве")
            if stat.S_ISLNK(item.external_attr >> 16):
                if item.file_size > 4096:
                    raise ValueError("Недопустимая ссылка в архиве")
                target = PurePosixPath(source.read(item).decode())
                if target.is_absolute() or ".." in target.parts:
                    raise ValueError("Недопустимая ссылка в архиве")


def mac_update_command(args, timeout=180):
    result = _run(args, timeout=timeout)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"Ошибка {args[0]} ({result.returncode})")
    return result.stdout


def exchange_mac_apps(app, candidate):
    exchange = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True).renamex_np
    exchange.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    exchange.restype = ctypes.c_int
    if exchange(os.fsencode(app), os.fsencode(candidate), 2):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(app))


def install_mac_update(app, info, sink=console, progress=None):
    lock = FileLock(update_lock_path())
    if not lock.acquire():
        raise RuntimeError("обновление уже выполняется")
    try:
        version = info["version"]
        if not is_newer(version, mac_app_version(app)):
            return
        if not all(key in info for key in ("url", "sha512", "size")):
            raise ValueError("Канал обновлений не предоставил данные пакета")
        with tempfile.TemporaryDirectory(prefix="agy-download-") as download:
            archive = download_package(info, Path(download) / "Antigravity.zip", progress, sink)
            check_mac_archive(archive)
            stage = Path(tempfile.mkdtemp(prefix=".agy-update-", dir=app.parent))
            swapped = False
            try:
                sink("Распаковываю пакет и проверяю подпись Google…")
                mac_update_command(["/usr/bin/ditto", "-x", "-k", archive, stage])
                candidate = stage / "Antigravity.app"
                if mac_app_version(candidate) != version:
                    raise ValueError("Версия пакета отличается от версии в канале")
                mac_update_command(["/usr/bin/codesign", "--verify", "--deep", "--strict",
                                    "-R=" + MAC_SIGNER, candidate])
                processes = mac_update_command(["/bin/ps", "-axo", "comm="], timeout=10)
                if any(line.strip().startswith(str(app) + "/") for line in processes.splitlines()):
                    raise RuntimeError("Закрой Antigravity (⌘Q) и повтори обновление")
                if not is_newer(version, mac_app_version(app)):
                    return
                exchange_mac_apps(app, candidate)
                swapped = True
                sink(f"Antigravity обновлена до {version}. Предыдущая копия: {candidate}")
            finally:
                if not swapped:
                    shutil.rmtree(stage)
    finally:
        lock.release()


def file_signature(path):
    stat = os.stat(path)
    return f"{stat.st_mtime_ns}:{stat.st_size}"


def due_targets(manager, paths, status, state, settle=45, now=None):
    now = time.time() if now is None else now
    due = []
    for target in manager.TARGETS:
        path = paths.get(target)
        if not path or status.get(target) != "unpatched":
            continue
        try:
            stat = os.stat(path)
        except OSError:
            continue
        signature = f"{stat.st_mtime_ns}:{stat.st_size}"
        if state.get(target) == signature:
            continue
        if now - stat.st_mtime < settle:
            continue
        due.append((target, path, signature))
    return due


def gates_fingerprint(manager):
    digest = hashlib.sha256()
    def walk(gate):
        for item in getattr(gate, "gates", [gate]):
            if getattr(item, "gates", None):
                walk(item)
                continue
            for attribute in ("sig", "patched"):
                pattern = getattr(getattr(item, attribute, None), "pattern", b"")
                digest.update(pattern if isinstance(pattern, bytes) else str(pattern).encode())
            digest.update(getattr(item, "func", b"") or b"")
            fix = getattr(item, "fix", b"")
            digest.update(fix if isinstance(fix, bytes) else b"")
    for name in ("CLI_GATE", "MANAGER_GATE", "EXTENSION_GATE"):
        gate = getattr(manager, name, None)
        if gate is not None:
            walk(gate)
    return digest.hexdigest()[:16]


def maybe_auto_update(manager, state, sink=console, now=None):
    now = time.time() if now is None else now
    if now - float(state.get("_last_update_check", 0)) < 3600:
        return False
    state["_last_update_check"] = now
    if antigravity_processes():
        return False
    app = app_dir_from_manager(manager)
    if not app:
        return False
    try:
        config = read_app_update_config(app)
        current = installed_version()
        info = fetch_manifest(config, current)
        if not is_newer(info["version"], current):
            return False
        sink(f"Автообновление: {current or '?'} → {info['version']}")
        update_antigravity(manager, config, info, sink)
        manager.run("patch", list(manager.TARGETS), {})
        return True
    except Exception as e:
        sink(f"Автообновление пропущено: {e}")
        return False


def watch_tick(manager, state, sink=console, auto_update=False, now=None):
    fingerprint = gates_fingerprint(manager)
    if state.get("_gates") != fingerprint:
        for target in manager.TARGETS:
            state.pop(target, None)
        state["_gates"] = fingerprint
    paths, status = manager.scan({})
    for target in manager.TARGETS:
        path = paths.get(target)
        if path and status.get(target) == "patched":
            try:
                state[target] = file_signature(path)
            except OSError:
                pass
    for target, path, signature in due_targets(manager, paths, status, state, now=now):
        sink(f"{target}: файл изменился — применяю патч")
        code = manager.run("patch", [target], {})
        if code == 0:
            state[target] = signature
        elif not manager.is_locked(path):
            state[target] = signature
            sink(f"{target}: сборка не поддерживается — жду обновления подписей")
    if auto_update and os.name == "nt":
        maybe_auto_update(manager, state, sink, now)
    return paths, status


def _exec_module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"не удалось загрузить {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return module


def validate_manager(path):
    compile(Path(path).read_bytes(), str(path), "exec")
    module = _exec_module(path, "manager_probe")
    missing = [name for name in REQUIRED_MANAGER_ATTRS if not hasattr(module, name)]
    if missing:
        raise ValueError("manager.py несовместим: нет " + ", ".join(missing))
    return module


def _load_manager_file(path):
    spec = importlib.util.spec_from_file_location("manager", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"не удалось загрузить {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["manager"] = module
    spec.loader.exec_module(module)
    return module


def load_manager(force=False):
    global _MANAGER
    if _MANAGER is not None and not force:
        return _MANAGER
    import manager as bundled
    local = (data_dir() if getattr(sys, "frozen", False) else base_dir()) / "manager.py"
    if local.is_file():
        try:
            _MANAGER = _load_manager_file(local)
            return _MANAGER
        except Exception as e:
            sys.modules["manager"] = bundled
            console(f"Не удалось загрузить {local}: {e}; использую встроенную версию")
    _MANAGER = bundled
    return _MANAGER


def update_signatures(sink=console):
    repository = data_dir() if getattr(sys, "frozen", False) else base_dir()
    if (repository / ".git").exists() and shutil.which("git"):
        sink("Обновляю подписи через git pull…")
        result = _run(["git", "-C", str(repository), "pull", "--ff-only"], timeout=120)
        output = (result.stdout + result.stderr).strip()
        if output:
            sink(output[-2000:])
        if result.returncode:
            raise RuntimeError("git pull завершился с ошибкой")
        return load_manager(force=True)
    target = repository / "manager.py"
    sink(f"Скачиваю manager.py: {MANAGER_SOURCE}")
    data = http_get(MANAGER_SOURCE, timeout=30, limit=2000000)
    temporary = target.with_name("manager_new.py")
    temporary.write_bytes(data)
    try:
        candidate = validate_manager(temporary)
        current = load_manager()
        if candidate.MANAGER_VERSION < current.MANAGER_VERSION:
            raise RuntimeError("загруженные правила старше установленных — текущие правила сохранены")
        os.replace(temporary, target)
    finally:
        if temporary.exists():
            temporary.unlink()
    return load_manager(force=True)


def autostart_command():
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --watch --quiet'
    return f'"{sys.executable}" "{Path(__file__).resolve()}" --watch --quiet'


def autostart_enabled():
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return bool(winreg.QueryValueEx(key, APP_NAME)[0])
    except OSError:
        return False


def set_autostart(enabled):
    if winreg is None:
        raise RuntimeError("автозапуск доступен только в Windows")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if enabled:
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, autostart_command())
        else:
            try:
                winreg.DeleteValue(key, APP_NAME)
            except FileNotFoundError:
                pass


def run_gui():
    if tk is None:
        console("tkinter недоступен в этой сборке")
        return 2
    root = tk.Tk()
    try:
        Application(root)
    except Exception as e:
        root.withdraw()
        messagebox.showerror(APP_TITLE, f"Не удалось запустить: {e}")
        return 1
    root.mainloop()
    return 0


class _ManagerProxy:
    def __init__(self, app):
        self.app = app

    def __getattr__(self, name):
        return getattr(self.app.manager, name)

    def scan(self, overrides):
        return self.app.manager.scan({**self.app.overrides, **overrides})

    def run(self, action, targets, overrides):
        overrides = {**self.app.overrides, **overrides}
        if sys.platform == "darwin" and self.app.settings.get("library"):
            return self.app.manager.run(action, targets, overrides,
                                        macos_disable_library_validation=True)
        return self.app.manager.run(action, targets, overrides)


class Application:
    def __init__(self, root, startup=True):
        self.root = root
        self.manager = load_manager()
        self.paths, self.status = {}, {}
        self.overrides = {}
        self.settings = {**DEFAULT_SETTINGS, **load_json(settings_path(), {})}
        self.queue = queue.Queue()
        self.busy = False
        self.watch_stop = None
        self.update_config = None
        self.root.title(APP_TITLE)
        self.root.geometry("880x620")
        self.root.minsize(780, 560)
        self._build()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(100, self._pump)
        if startup:
            self._refresh_async()
            self._check_latest_async()
            if self.settings.get("watch"):
                self.root.after(400, self._start_watch)

    def _build(self):
        outer = ttk.Frame(self.root, padding=12)
        outer.pack(fill="both", expand=True)
        self.buttons = []
        header = ttk.Frame(outer)
        header.pack(fill="x", pady=(0, 12))
        ttk.Label(header, text="agy-manager", font="TkHeadingFont").pack(side="left")
        self.version_var = tk.StringVar(value="Проверяю версию Antigravity…")
        ttk.Label(header, textvariable=self.version_var).pack(side="right")

        table = ttk.Frame(outer)
        table.pack(fill="x")
        self.tree = ttk.Treeview(table, columns=("name", "status", "path"),
                                show="headings", height=5, selectmode="extended")
        for column, title, width in (("name", "Компонент", 210),
                                     ("status", "Состояние", 175),
                                     ("path", "Путь", 400)):
            self.tree.heading(column, text=title)
            self.tree.column(column, width=width, minwidth=100, stretch=column == "path")
        for tag, color in (("ok", "#247344"), ("warn", "#875900"),
                           ("bad", "#B12D35"), ("muted", "#667080")):
            self.tree.tag_configure(tag, foreground=color)
        self.tree.pack(fill="x")
        scroll = ttk.Scrollbar(table, orient="horizontal", command=self.tree.xview)
        self.tree.configure(xscrollcommand=scroll.set)
        scroll.pack(fill="x")
        self.tree.bind("<Double-1>", lambda event: self._choose_path(self.tree.identify_row(event.y)))
        actions = ttk.Frame(outer)
        actions.pack(fill="x", pady=(10, 6))
        for label, command in (("Пропатчить", self._on_patch),
                               ("Восстановить", self._on_restore),
                               ("Обновить и пропатчить" if os.name == "nt" else "Обновить Antigravity…",
                                self._on_update if os.name == "nt" else self._mac_update),
                               ("Проверить", self._refresh_async),
                               ("Выбрать файл…", self._choose_path)):
            button = ttk.Button(actions, text=label, command=command)
            button.pack(side="left", padx=(0, 6))
            self.buttons.append(button)
        ttk.Label(outer, text="Без выбора — все найденные компоненты. Для нескольких строк: Ctrl / ⌘.",
                  foreground="#596779").pack(anchor="w", pady=(0, 10))

        options = ttk.LabelFrame(outer, text="Автопатч", padding=8)
        options.pack(fill="x", pady=(0, 10))
        first = ttk.Frame(options)
        first.pack(fill="x")
        self.watch_var = tk.BooleanVar(value=bool(self.settings.get("watch")))
        ttk.Checkbutton(first, text="Патчить после обновлений", variable=self.watch_var,
                        command=self._on_watch).pack(side="left")
        ttk.Label(first, text="каждые").pack(side="left", padx=(12, 4))
        self.interval_var = tk.StringVar(value=str(max(1, int(self.settings.get("interval", 120)) // 60)))
        spin = ttk.Spinbox(first, from_=1, to=60, width=4, textvariable=self.interval_var,
                           command=self._on_interval)
        spin.pack(side="left")
        spin.bind("<FocusOut>", lambda _: self._on_interval())
        spin.bind("<Return>", lambda _: self._on_interval())
        ttk.Label(first, text="мин").pack(side="left", padx=(4, 0))
        rules = ttk.Button(first, text="Обновить правила", command=self._on_signatures)
        rules.pack(side="right")
        self.buttons.append(rules)
        second = ttk.Frame(options)
        second.pack(fill="x", pady=(6, 0))
        self.auto_update_var = tk.BooleanVar(value=bool(self.settings.get("auto_update")))
        self.autostart_var = tk.BooleanVar(value=autostart_enabled())
        self.library_var = tk.BooleanVar(value=bool(self.settings.get("library")))
        if os.name == "nt":
            ttk.Checkbutton(second, text="Устанавливать обновления, когда Antigravity закрыта",
                            variable=self.auto_update_var,
                            command=self._on_auto_update).pack(side="left")
            ttk.Checkbutton(second, text="Запускать с Windows", variable=self.autostart_var,
                            command=self._on_autostart).pack(side="right")
        elif sys.platform == "darwin":
            ttk.Checkbutton(second, text="Исключение Library Validation для ручного патча",
                            variable=self.library_var,
                            command=self._on_library).pack(side="left")
            ttk.Button(second, text="Подробнее", command=self._mac_signing_help).pack(side="right")
        ttk.Label(options, text="Проверка работает, пока окно открыто.",
                  foreground="#596779").pack(anchor="w", pady=(6, 0))

        footer = ttk.Frame(outer)
        footer.pack(side="bottom", fill="x", pady=(8, 0))
        self.status_var = tk.StringVar(value="Сканирование…")
        ttk.Label(footer, textvariable=self.status_var, anchor="w").pack(fill="x")
        self.progress = ttk.Progressbar(footer, mode="determinate")
        journal = ttk.LabelFrame(outer, text="Журнал", padding=4)
        journal.pack(fill="both", expand=True)
        self.output = scrolledtext.ScrolledText(journal, height=8, state="disabled",
                    wrap="word", font="TkFixedFont", relief="flat",
                    background="#FFFFFF", foreground="#202734")
        self.output.pack(fill="both", expand=True)

    def _mac_update(self):
        if sys.platform != "darwin" or self.busy:
            return
        library = bool(self.library_var.get())

        def update():
            app, current, info = fetch_mac_update(self.manager)
            version = info["version"]
            if not is_newer(version, current):
                self._emit(f"Уже установлена актуальная версия {current}")
                return
            install_mac_update(app, info, self._emit,
                               lambda done, total: self.queue.put(("progress", done, total)))
            self.queue.put(("version", version, version, None))
            self._emit("— Применение патча")
            return self._run_patch(list(self.manager.TARGETS), {}, library)

        if messagebox.askyesno("Обновление Antigravity",
                               "Закрой Antigravity (⌘Q). Патчер скачает и установит "
                               "официальную версию поверх текущей.", parent=self.root):
            self._start("Обновление Antigravity", update)

    def _mac_signing_help(self):
        messagebox.showinfo("Подпись macOS",
            "Исключение Library Validation разрешает основному executable приложения "
            "загружать сторонние или неподписанные библиотеки.\n\n"
            "Включай только при сообщении о конфликте подписи. Разрешение действует "
            "на ручной патч выбранных компонентов. Восстановление возвращает исходную подпись.",
            parent=self.root)

    def _choose_path(self, target=None):
        if self.busy:
            return
        if not target:
            selected = self.tree.selection()
            target = selected[0] if selected else None
        if target not in self.manager.TARGETS:
            messagebox.showinfo(APP_TITLE, "Выбери компонент в таблице.", parent=self.root)
            return
        from tkinter import filedialog
        path = filedialog.askopenfilename(parent=self.root,
                title="Выбрать файл: " + self.manager.SPEC[target]["name"])
        if path:
            self.overrides[target] = path
            self.tree.selection_set(target)
            self._refresh_async()

    def _selected_targets(self):
        selected = self.tree.selection()
        return [target for target in (selected or self.manager.TARGETS)
                if target in self.manager.TARGETS and self.paths.get(target)]

    def _append(self, text):
        self.output.configure(state="normal")
        self.output.insert("end", text + "\n")
        if int(self.output.index("end-1c").split(".")[0]) > 2000:
            self.output.delete("1.0", "400.0")
        self.output.see("end")
        self.output.configure(state="disabled")

    def _emit(self, message):
        self.queue.put(("log", message))

    def _set_buttons(self, enabled):
        for button in self.buttons:
            button.state(["!disabled"] if enabled else ["disabled"])

    def _pump(self):
        try:
            while True:
                message = self.queue.get_nowait()
                kind = message[0]
                if kind == "log":
                    self._append(message[1])
                elif kind == "status":
                    self._render(message[1], message[2])
                elif kind == "version":
                    self._render_version(*message[1:])
                elif kind == "library":
                    self.library_var.set(True)
                    self._on_library()
                elif kind == "progress":
                    self._show_progress(message[1], message[2])
                elif kind == "done":
                    self.busy = False
                    self._set_buttons(True)
                    self.progress.pack_forget()
                    self.status_var.set(message[1] + (" — готово" if message[2] == 0 else " — есть ошибки"))
                elif kind == "ask_update":
                    self.busy = False
                    self._set_buttons(True)
                    self.status_var.set("Готово")
                    self._ask_update(message[1], message[2])
                elif kind == "fetch_failed":
                    self.busy = False
                    self._set_buttons(True)
                    self._append("Ошибка проверки обновления: " + message[1])
                    self.status_var.set("Не удалось проверить обновление")
        except queue.Empty:
            pass
        self.root.after(100, self._pump)

    def _render(self, paths, status):
        self.paths, self.status = paths, status
        selected = set(self.tree.selection())
        for target in self.manager.TARGETS:
            state = status.get(target, "not found")
            values = (self.manager.SPEC[target]["name"], STATUS_LABEL.get(state, state),
                      paths.get(target) or "—")
            if self.tree.exists(target):
                self.tree.item(target, values=values, tags=(STATUS_TAG.get(state, "muted"),))
            else:
                self.tree.insert("", "end", iid=target, values=values,
                                 tags=(STATUS_TAG.get(state, "muted"),))
        self.tree.selection_set([target for target in selected if self.tree.exists(target)])

    def _render_version(self, current, latest, error):
        text = f"Antigravity: {current or 'версия неизвестна'}"
        if error:
            text += " · обновления не проверены"
        else:
            text += f" · последняя: {latest}"
            if current and not is_newer(latest, current):
                text += " ✓"
        self.version_var.set(text)

    def _show_progress(self, done, total):
        if not self.progress.winfo_ismapped():
            self.progress.pack(side="bottom", fill="x")
            self.progress["maximum"] = total
        self.progress["value"] = done
        self.status_var.set(f"Скачано {done / 1048576:.0f} из {total / 1048576:.0f} МБ")

    def _start(self, title, worker):
        if self.busy:
            return
        self.busy = True
        self._set_buttons(False)
        self.status_var.set(title + "…")
        self._append(f"— {title}")

        def run():
            code = 1
            try:
                with captured(self._emit):
                    code = worker() or 0
                    paths, status = self.manager.scan(dict(self.overrides))
                self.queue.put(("status", paths, status))
            except Exception as e:
                self.queue.put(("log", f"Ошибка: {e}"))
            finally:
                self.queue.put(("done", title, code))

        threading.Thread(target=run, daemon=False).start()

    def _refresh_async(self):
        if self.busy:
            return
        self.busy = True
        self._set_buttons(False)
        self.status_var.set("Сканирование…")

        def run():
            code = 1
            try:
                with captured(self._emit):
                    paths, status = self.manager.scan(dict(self.overrides))
                self.queue.put(("status", paths, status))
                code = 0
            except Exception as e:
                self.queue.put(("log", f"Ошибка: {e}"))
            finally:
                self.queue.put(("done", "Сканирование", code))

        threading.Thread(target=run, daemon=False).start()

    def _check_latest_async(self):
        if os.name != "nt" and sys.platform != "darwin":
            self.version_var.set("")
            return
        def run():
            current = None
            try:
                if sys.platform == "darwin":
                    _, current, info = fetch_mac_update(self.manager, timeout=10)
                else:
                    current = installed_version()
                    app = app_dir_from_manager(self.manager)
                    if not app:
                        raise RuntimeError("Antigravity Manager не найден")
                    config = read_app_update_config(app)
                    info = fetch_manifest(config, current, timeout=10)
                self.queue.put(("version", current, info["version"], None))
            except Exception as e:
                self.queue.put(("version", current, None, str(e)))
        threading.Thread(target=run, daemon=True).start()

    def _on_patch(self):
        targets = self._selected_targets()
        if not targets:
            messagebox.showinfo(APP_TITLE, "Выбери хотя бы один найденный компонент.", parent=self.root)
            return
        overrides = dict(self.overrides)
        library = bool(self.library_var.get())

        def patch():
            return self._run_patch(targets, overrides, library)
        self._start("Применение патча", patch)

    def _run_patch(self, targets, overrides, library=False):
        if sys.platform != "darwin":
            return self.manager.run("patch", targets, overrides)
        if library:
            return self.manager.run("patch", targets, overrides,
                                    macos_disable_library_validation=True)
        code = self.manager.run("patch", targets, overrides)
        if code and self._library_conflict(targets, overrides):
            self._emit("Подпись Electron требует исключение Library Validation — "
                       "повторяю с разрешением для этого приложения")
            self.queue.put(("library", True))
            return self.manager.run("patch", targets, overrides,
                                    macos_disable_library_validation=True)
        return code

    def _library_conflict(self, targets, overrides):
        for target in targets:
            override = overrides.get(target)
            path = override or self.manager.resolve(target, override)
            app = self.manager._mac_app_bundle(path) if path else None
            if not app:
                continue
            try:
                self.manager._mac_library_validation_entitlements(app)
            except OSError:
                return True
        return False

    def _on_restore(self):
        targets = [target for target in self._selected_targets()
                   if self.status.get(target) == "patched"]
        if not targets:
            messagebox.showinfo("Восстановление", "Нет пропатченных приложений в выборе.")
            return
        if not messagebox.askyesno(
                "Восстановление",
                "Вернуть оригинальные файлы из резервных копий *.agybak?\n"
                "Патч будет снят, автопатч в этом окне будет выключен."):
            return
        if self.watch_var.get():
            self.watch_var.set(False)
            self._on_watch()
        self._start("Восстановление", lambda: self.manager.run("restore", targets, dict(self.overrides)))

    def _on_update(self):
        if self.busy:
            return
        self.busy = True
        self._set_buttons(False)
        self.status_var.set("Проверка обновления…")
        self._append("— Проверка обновления")

        def run():
            try:
                current = installed_version()
                app = app_dir_from_manager(self.manager)
                if not app:
                    raise RuntimeError("Antigravity Manager не найден — обновлять нечего")
                config = read_app_update_config(app)
                info = fetch_manifest(config, current)
                self.update_config = config
                self.queue.put(("ask_update", info, current))
            except Exception as e:
                self.queue.put(("fetch_failed", str(e)))

        threading.Thread(target=run, daemon=False).start()

    def _ask_update(self, info, current):
        if current and not is_newer(info["version"], current):
            if messagebox.askyesno(
                    "Обновление",
                    f"Установлена последняя версия {current}.\nПропатчить приложения?"):
                self._on_patch()
            return
        text = (f"Обновить Antigravity?\n\n"
                f"Установлено: {current or 'неизвестно'}\n"
                f"Доступно: {info['version']}\n\n"
                "Antigravity будет закрыта. Установщик скачивается по HTTPS и проверяется по sha512.\n"
                "После установки приложения будут пропатчены.\n\n"
                "Если эта версия ещё не поддержана патчером, статус покажет «сигнатура не найдена» — "
                "тогда нажмите «Обновить правила патчера» или возьмите свежий agy-manager.")
        if not messagebox.askyesno("Обновление Antigravity", text):
            return
        config = self.update_config
        library = bool(self.library_var.get())
        self._start("Обновление Antigravity",
                    lambda: self._install_update(config, info, library))

    def _install_update(self, config, info, library=False):
        update_antigravity(self.manager, config, info, self._emit,
                           lambda done, total: self.queue.put(("progress", done, total)))
        return self._run_patch(list(self.manager.TARGETS), {}, library)

    def _on_signatures(self):
        if not messagebox.askyesno(
                "Подписи",
                "Обновить правила патчера?\n\n"
                "Если рядом с программой есть git-репозиторий — выполнится git pull. "
                "Иначе manager.py скачивается с GitHub по HTTPS и проверяется перед запуском."):
            return
        self._start("Обновление подписей", self._update_signatures)

    def _update_signatures(self):
        self.manager = update_signatures(self._emit)
        self._emit("Подписи загружены")
        return 0

    def _save_settings(self):
        save_json(settings_path(), self.settings)

    def _on_watch(self):
        self.settings["watch"] = bool(self.watch_var.get())
        self._save_settings()
        if self.settings["watch"]:
            self._start_watch()
        else:
            self._stop_watch()

    def _on_interval(self):
        try:
            minutes = min(60, max(1, int(self.interval_var.get())))
        except ValueError:
            minutes = max(1, int(self.settings.get("interval", 120)) // 60)
        self.interval_var.set(str(minutes))
        self.settings["interval"] = minutes * 60
        self._save_settings()

    def _on_auto_update(self):
        self.settings["auto_update"] = bool(self.auto_update_var.get())
        self._save_settings()

    def _on_library(self):
        self.settings["library"] = bool(self.library_var.get())
        self._save_settings()

    def _on_autostart(self):
        try:
            set_autostart(bool(self.autostart_var.get()))
            self.status_var.set("Автозапуск " + ("включён" if self.autostart_var.get() else "выключен"))
        except Exception as e:
            self.autostart_var.set(not self.autostart_var.get())
            messagebox.showerror("Автозапуск", str(e))

    def _start_watch(self):
        if self.watch_stop:
            return
        stop = threading.Event()
        self.watch_stop = stop
        interval = max(30, int(self.settings.get("interval", 120)))
        manager = _ManagerProxy(self)

        def status(paths, status):
            self.queue.put(("status", paths, status))

        def run():
            try:
                watch_loop(manager, interval, self.settings, stop, self._emit, status)
            finally:
                if self.watch_stop is stop:
                    self.watch_stop = None

        threading.Thread(target=run, daemon=False).start()

    def _stop_watch(self):
        stop, self.watch_stop = self.watch_stop, None
        if stop:
            stop.set()

    def _on_close(self):
        if self.busy:
            messagebox.showinfo(APP_TITLE, "Дождись завершения операции. Подробности — в журнале.",
                                parent=self.root)
            return
        self._stop_watch()
        self.root.destroy()


def watch_loop(manager, interval, settings, stop=None, sink=console, status=None):
    lock = FileLock(lock_path())
    if not lock.acquire():
        sink("Автопатч уже запущен в другом процессе")
        return 0
    state = load_json(state_path(), {})
    sink(f"Автопатч запущен, интервал {max(1, interval // 60)} мин")
    try:
        while not (stop and stop.is_set()):
            try:
                interval = max(30, int(settings.get("interval", interval)))
            except (TypeError, ValueError):
                pass
            started = time.time()
            with captured(sink):
                try:
                    paths, current = watch_tick(manager, state,
                                                auto_update=bool(settings.get("auto_update")),
                                                sink=sink)
                    if status:
                        status(paths, current)
                except Exception as e:
                    sink(f"Автопатч: {e}")
            save_json(state_path(), state)
            delay = max(1, interval - (time.time() - started))
            if stop is None:
                time.sleep(delay)
            else:
                stop.wait(delay)
    finally:
        lock.release()
    return 0


def run_watch(args):
    settings = {**DEFAULT_SETTINGS, **load_json(settings_path(), {})}
    manager = load_manager()
    interval = max(30, int(args.interval or settings.get("interval", 120)))
    sink = (lambda message: log(message)) if args.quiet else console
    if not args.once:
        return watch_loop(manager, interval, settings, sink=sink)
    lock = FileLock(lock_path())
    if not lock.acquire():
        sink("Автопатч уже запущен")
        return 0
    try:
        state = load_json(state_path(), {})
        with captured(sink):
            watch_tick(manager, state, auto_update=bool(settings.get("auto_update")), sink=sink)
        save_json(state_path(), state)
    finally:
        lock.release()
    return 0


def selftest():
    code = 0
    sink = console
    try:
        manager = load_manager()
        sink(f"selftest: manager={getattr(manager, '__file__', '?')}")
        with captured(lambda line: sink("selftest: " + line)):
            paths, status = manager.scan({})
        for target in manager.TARGETS:
            sink(f"selftest: {target} path={paths.get(target)} status={status.get(target)}")
        sink(f"selftest: installed={installed_version()}")
    except Exception as e:
        sink(f"selftest: manager failed: {e}")
        code = 1
    if tk is None:
        sink("selftest: tkinter unavailable")
        code = 1
    else:
        try:
            root = tk.Tk()
            root.withdraw()
            Application(root, startup=False)
            root.update_idletasks()
            root.update()
            root.destroy()
            sink("selftest: gui ok")
        except Exception as e:
            sink(f"selftest: gui failed: {e}")
            code = 1
    sink(f"selftest: rc={code}")
    return code


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--watch", action="store_true", help="background re-patch service")
    parser.add_argument("--once", action="store_true", help="run one watcher tick and exit")
    parser.add_argument("--quiet", action="store_true", help="write only to the log file")
    parser.add_argument("--interval", type=int, help="watcher interval in seconds")
    parser.add_argument("--selftest", action="store_true", help="verify bundling and scan targets")
    args = parser.parse_args(argv)
    if args.selftest:
        return selftest()
    if args.watch or args.once:
        return run_watch(args)
    return run_gui()


if __name__ == "__main__":
    raise SystemExit(main())
