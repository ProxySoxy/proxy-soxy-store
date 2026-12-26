"""One stable supervisor. Only authenticated version directories are executable.

The original tree stays in place. The install lock covers pollers and restarts.
The switch record contains no credentials, application state or event offsets.
"""
import errno
import json
import os
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import release
from .config import SetupError, locked, read_private, save

_START_LIMIT = 90
_FIXED = ("main.py", "src/launcher.py", "requirements.txt")
_GATE = threading.Lock()
_EMPTY = dict(base=release.VERSION, active="", prior="", pending="", trial=False, sequence=0, generation=0, result=None)


class UpdateError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _require(ok, code="invalid"):
    if not ok:
        raise UpdateError(code)


def _sync(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _versions(home):
    folder = home / "releases"
    for path in (home, folder):
        if path == folder:
            folder.mkdir(mode=0o700, exist_ok=True)
        info = path.lstat()
        _require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
                 and not info.st_mode & 0o077, "permissions")
    return folder


def _storage(exc):
    return UpdateError("storage" if exc.errno in (errno.ENOSPC, errno.EDQUOT) else "permissions")


def preflight(home, size):
    """Probe the private data volume, not the possibly read-only source tree."""
    _require(os.name == "posix" and bool(sys.executable), "permissions")
    _require(type(size) is int and 0 < size <= release.MAX_ARCHIVE)
    try:
        folder = _versions(home)
        _require(shutil.disk_usage(folder).free >= size * 2 + 1024 * 1024, "storage")
        with tempfile.TemporaryDirectory(dir=folder, prefix=".stage-") as work:
            probe = Path(work) / "probe"
            save(probe, {"ok": True})
        _sync(folder)
    except OSError as exc:
        raise _storage(exc) from None


def _read(home):
    path = home / "launch.json"
    if not path.exists() and not path.is_symlink():
        return _EMPTY.copy()
    record = json.loads(read_private(path))
    _require(type(record) is dict and record.keys() == _EMPTY.keys())
    release.semver(record["base"])
    for name in ("active", "prior", "pending"):
        if record[name] != "":
            release.semver(record[name])
    if record["active"] and record["prior"]:
        _require(release.semver(record["active"]) > release.semver(record["prior"]))
    _require(type(record["trial"]) is bool and (not record["trial"] or record["pending"]))
    _require(all(type(record[k]) is int and record[k] >= 0 for k in ("sequence", "generation")))
    return record


def _commit(home, record):
    try:
        save(home / "launch.json", record)
    except OSError as exc:
        # Even if the hosting quota filled after staging, preserve the rollback decision.
        if exc.errno not in (errno.ENOSPC, errno.EDQUOT):
            raise
        (_versions(home) / ".switch-space").unlink(missing_ok=True)
        save(home / "launch.json", record)


def result(home):
    return _read(home)["result"]


def _finish(home, record, status):
    version = record["pending"]
    record["result"] = dict(id=secrets.token_hex(16), version=version, status=status,
                            previous=record["active"] or record["base"])
    if status == "success":
        record.update(prior=record["active"], active=version)
    record.update(pending="", trial=False)
    _commit(home, record)


def healthy(home):
    """Called by the running client after registration and a successful poll."""
    if docker():
        return
    record = _read(home)
    if record["trial"]:
        _require(record["pending"] == release.VERSION)
        _finish(home, record, "success")


def _constants(root, files):
    for name in _FIXED:
        _require((root / name).read_bytes() == files[name], "incompatible")


def _inspect(home, folder, version, *, trial=False):
    """Revalidate every byte at boot, including after a long offline period."""
    _require(folder.resolve() == folder and folder.is_dir())
    files = {}
    remaining = release.MAX_ARCHIVE + release.MAX_ENVELOPE
    names = release.FILES | {"manifest.json"}
    dirs = {str(parent) for name in names for parent in Path(name).parents}
    for path in folder.rglob("*"):
        rel = path.relative_to(folder).as_posix()
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            _require(rel in dirs)
            continue
        _require(rel in names and stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
        remaining -= info.st_size
        _require(remaining >= 0)
        files[rel] = path.read_bytes()
    _require(files.keys() == names)
    manifest = release.verify(json.loads(files.pop("manifest.json")), installed=not trial)
    _require(manifest["version"] == version)
    release.validate_contents(manifest, files)
    _require(release.verify_source(folder), "invalid")
    _constants(home.parent, files)
    return manifest


def docker():
    return os.getenv("SOXY_UPDATE_MANAGED", "").strip().lower() == "docker"


def management(home, *, probe=False):
    """Report only the reason code, never local file names, hashes or environment."""
    if not release.ROOT_KEY:
        return "manual"
    if docker():
        return "docker"
    if os.name != "posix" or not sys.executable:
        return "restricted"
    try:
        # A local edit to the original installation matters even when running
        # from a previously selected signed version. Never replace either one.
        if not release.verify_source(home.parent):
            return "modified"
        active = _read(home)["active"]
        if active:
            _inspect(home, home / "releases" / active, active)
        if probe:
            preflight(home, 1)
    except UpdateError as exc:
        return "restricted" if exc.code in ("storage", "permissions") else "modified"
    except (OSError, SetupError):
        return "restricted"
    except (ValueError, RecursionError):
        return "modified"
    return "native"


def _require_native(home):
    managed = management(home)
    _require(managed == "native", managed if managed in ("docker", "modified") else "permissions")


def _smoke(folder):
    # No secrets, hosting configuration, inherited import path or network actions.
    try:
        subprocess.run([sys.executable, "-IB", str(folder / "main.py"), "--check-package"],
                       env={}, cwd=folder, timeout=15, check=True, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except subprocess.SubprocessError:
        raise UpdateError("broken") from None


def _prepare(home, envelope, archive, record, folder):
    _require(not record["pending"], "busy")
    manifest = release.verify(envelope)
    release.require_upgrade(manifest, record["active"] or release.VERSION,
                            floor=record["sequence"], generation=record["generation"])
    _require(manifest["sequence"] > record["sequence"], "stale")
    version = manifest["version"]
    files = release.unpack(manifest, archive)
    _constants(home.parent, files)
    target = folder / version
    with tempfile.TemporaryDirectory(prefix=".stage-", dir=folder) as temp:
        work = Path(temp)
        for name, body in (files | {"manifest.json": release.canonical(envelope)}).items():
            # Only literal names from release.FILES have passed unpack.
            path = work / name
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with path.open("xb") as handle:
                handle.write(body)
                handle.flush()
                os.fsync(handle.fileno())
        for directory in sorted(p for p in work.rglob("*") if p.is_dir()):
            _sync(directory)
        _sync(work)
        _inspect(home, work, version, trial=True)
        _smoke(work)
        _require_native(home)
        reserve = folder / ".switch-space"
        if not reserve.exists():
            with reserve.open("xb") as slot:
                slot.write(bytes(65536))
                slot.flush()
                os.fsync(slot.fileno())
        if target.exists():
            # A crash after rename may leave an inactive version directory.
            _require(version not in (record["active"], record["prior"]) and not target.is_symlink())
            _inspect(home, target, version)
            shutil.rmtree(target)
        os.replace(work, target)
        _sync(folder)
    if not record["active"]:
        record["base"] = release.VERSION
    record.update(pending=version, sequence=manifest["sequence"], generation=manifest["generation"])
    _commit(home, record)


def stage(home, envelope, archive):
    """Stage a verified package. The old client keeps serving until it stops cleanly."""
    _require(_GATE.acquire(blocking=False), "busy")
    try:
        _require_native(home)
        preflight(home, len(archive))
        import fcntl
        folder = _versions(home)
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise UpdateError("busy") from None
            _prepare(home, envelope, archive, _read(home), folder)
        finally:
            os.close(fd)
    except release.ReleaseError as exc:
        raise UpdateError(str(exc) if str(exc) in {"incompatible", "stale"} else "invalid") from None
    except (ValueError, SetupError, RecursionError):
        raise UpdateError("invalid") from None
    except OSError as exc:
        raise _storage(exc) from None
    finally:
        _GATE.release()


def _stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=45)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def _spawn(home, folder, fd, args, trial):
    # The child inherits the installation lock even if the panel kills only its parent.
    process = subprocess.Popen([sys.executable, "-IB", str(folder / "main.py"),
                                "--selected", str(fd), *args], pass_fds=(fd,))
    try:
        until = time.monotonic() + _START_LIMIT
        while trial:
            try:
                return process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                trial = _read(home)["trial"]
                if trial and time.monotonic() >= until:
                    return 1
        return process.wait()
    finally:
        _stop(process)


def _selected(folder):
    import fcntl
    from . import runtime

    home = folder.parents[1]
    fd = int(sys.argv[2])
    _require(sys.flags.isolated and home.name == ".reseller" and folder.parent.name == "releases")
    _require(os.path.samestat((home / "lock").lstat(), os.fstat(fd)))
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    record = _read(home)
    _require(folder.name == (record["pending"] if record["trial"] else record["active"]))
    del sys.argv[1:3]
    return runtime.main(home)


def _clean(home, record):
    # A host may kill us before TemporaryDirectory exits. Restrict cleanup to
    # our staging names and superseded version directories with known files.
    if not (home / "releases").exists() or not shutil.rmtree.avoids_symlink_attacks:
        return
    folder = _versions(home)
    names = release.FILES | {"manifest.json", "probe"}
    for child in folder.iterdir():
        if child.is_symlink() or not child.is_dir():
            continue
        if not child.name.startswith(".stage-"):
            try:
                release.semver(child.name)
            except release.ReleaseError:
                continue
            if child.name in (record["active"], record["prior"]):
                continue
            try:
                _inspect(home, child, child.name)
            except (OSError, ValueError, UpdateError, RecursionError):
                continue  # Never remove an unknown directory, even if named like a version.
        if all(not item.is_symlink() and (item.is_dir() or item.relative_to(child).as_posix() in names)
               for item in child.rglob("*")):
            shutil.rmtree(child)


def _recover(home):
    record = _read(home)
    if record["pending"]:
        # Interrupted drain or trial. Never try the same forced restart twice.
        _finish(home, record, "rollback")
    record["base"] = release.VERSION
    if record["active"] and release.semver(record["active"]) <= release.semver(release.VERSION):
        # A newer complete installation from the hosting panel supersedes local versions.
        record.update(active="", prior="")
        _commit(home, record)
    try:
        _clean(home, record)
    except (OSError, UpdateError):
        pass  # A housekeeping failure must not stop a store.
    return record


def _supervise(root, args):
    from . import runtime

    with locked(root, inherit=True) as (home, fd):
        record = _recover(home)
        while True:
            trial = record["trial"]
            selected = record["pending"] if trial else record["active"]
            if selected:
                try:
                    folder = _versions(home) / selected
                    manifest = _inspect(home, folder, selected, trial=trial)
                    if trial:
                        _require_native(home)
                        release.require_upgrade(manifest, record["active"] or release.VERSION,
                                                floor=record["sequence"], generation=record["generation"])
                    code = _spawn(home, folder, fd, args, trial)
                except (ValueError, OSError, UpdateError, RecursionError):
                    if not trial:
                        # Keep only verified code executable. Fall back once per saved version.
                        record.update(pending=selected, active=record["prior"], prior="")
                        _finish(home, record, "rollback")
                        continue
                    code = 1
            else:
                sys.argv[1:] = args
                code = runtime.main(home)
            args = []
            record = _read(home)
            if not record["pending"]:
                return code
            if record["trial"]:
                _finish(home, record, "rollback")
                continue
            # Poll, notification and acknowledgement workers must all have stopped.
            if code or any(t.is_alive() and t is not threading.current_thread()
                           for t in threading.enumerate()):
                _finish(home, record, "rollback")
                return code or 1
            record["trial"] = True
            _commit(home, record)


def start(root):
    """Only fixed local entry points, never a remote command or arbitrary interpreter."""
    try:
        args = sys.argv[1:]
        if sys.flags.isolated and args == ["--check-package"]:
            from . import runtime, updates
            # Verify that this isolated interpreter loads the signing dependency.
            manifest = release.verify(json.loads((root / "manifest.json").read_bytes()))
            _require(callable(runtime.main) and updates is not None and manifest["version"] == release.VERSION,
                     "broken")
            return 0
        if sys.flags.isolated and args[:1] == ["--selected"] and len(args) >= 2:
            return _selected(root)
        # Containers always execute the packaged image. A persistent volume
        # may contain local overlays from a previous non-container host.
        if not docker() and os.name == "posix" and args in ([], ["--rotate"], ["--fix-owner"], ["--manual-owner"]):
            return _supervise(root, args)
        from . import runtime
        return runtime.main()
    except KeyboardInterrupt:
        return 0
    except SetupError as exc:
        print(exc, file=sys.stderr)
        return 2
    except Exception:
        print("Проверьте файлы клиента и права на каталог .reseller.", file=sys.stderr)
        return 2
