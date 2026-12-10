"""Small durable storage helpers shared by archive workers."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlsplit, urlunsplit


def redact(value) -> str:
    """Remove URL credentials/query/fragment and common secret assignments."""
    text = str(value)
    url_pattern = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)

    def clean_url(match):
        raw = match.group(0).rstrip(".,);]")
        suffix = match.group(0)[len(raw):]
        try:
            parts = urlsplit(raw)
            host = parts.hostname or "[host]"
            if parts.port:
                host += f":{parts.port}"
            clean = urlunsplit((parts.scheme, host, parts.path, "[redacted]" if parts.query else "", ""))
            return clean + suffix
        except Exception:
            return "[redacted-url]" + suffix

    text = url_pattern.sub(clean_url, text)
    text = re.sub(
        r"(?im)(\b(?:cookie|set-cookie|authorization|proxy-authorization)\b\s*:\s*)[^\r\n]+",
        r"\1[redacted]",
        text,
    )
    text = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+", "Bearer [redacted]", text)
    text = re.sub(r"(?i)(\b(?:token|password|secret|api[_-]?key)\b\s*[:=]\s*)[^\s,;]+", r"\1[redacted]", text)
    return text


def atomic_json(path, data) -> None:
    """Atomically replace a JSON file and restrict its permissions where possible."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        _restrict_file_access(temporary)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(data, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        temporary = None
        _restrict_file_access(target)
    finally:
        if temporary:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def _restrict_file_access(path) -> None:
    """Restrict state files to the current user where the platform permits."""
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return
    try:
        identity = subprocess.run(
            ["whoami", "/user", "/fo", "csv", "/nh"],
            capture_output=True, text=True, check=True, timeout=3,
        ).stdout.strip()
        # CSV quotes the account and SID. The SID is the final comma-separated field.
        sid = identity.rsplit(",", 1)[-1].strip().strip('"')
        if not re.fullmatch(r"S-1-[0-9-]+", sid):
            return
        subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", f"*{sid}:(F)"],
            capture_output=True, check=True, timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        # Windows profiles can have private inherited ACLs already; keep the
        # atomic write available if the ACL utility is absent or disallowed.
        pass


def publish_file(source, destination, *, copy=False) -> str:
    """Publish without replacing an existing path; suffix on collision."""
    source = Path(source)
    requested = Path(destination)
    requested.parent.mkdir(parents=True, exist_ok=True)
    stem, suffix = requested.stem, requested.suffix
    fd, temporary = tempfile.mkstemp(prefix=f".{stem}.", suffix=".tmp", dir=requested.parent)
    os.close(fd)
    try:
        with source.open("rb") as inp, open(temporary, "wb") as out:
            shutil.copyfileobj(inp, out, 1024 * 1024)
            out.flush()
            os.fsync(out.fileno())
        index = 0
        while True:
            target = requested if index == 0 else requested.with_name(f"{stem}-{index}{suffix}")
            try:
                # link creation is atomic and fails if the destination exists.
                os.link(temporary, target)
                break
            except FileExistsError:
                index += 1
        if not copy:
            source.unlink()
        return str(target)
    finally:
        try:
            os.unlink(temporary)
        except OSError:
            pass


_held_locks: set[str] = set()
_held_guard = threading.Lock()


@contextmanager
def state_lock(directory, timeout: float = 30):
    """Take a process-wide and cross-process exclusive lock for a data root."""
    root = Path(directory).resolve()
    root.mkdir(parents=True, exist_ok=True)
    key = os.path.normcase(str(root))
    with _held_guard:
        if key in _held_locks:
            raise RuntimeError(f"State directory is already locked: {root}")
        _held_locks.add(key)
    lock_path = root / ".state.lock"
    stream = None
    locked = False
    try:
        stream = open(lock_path, "a+b")
        if os.name == "nt":
            import msvcrt
            stream.seek(0, os.SEEK_END)
            if stream.tell() == 0:
                stream.write(b"\0")
                stream.flush()
            deadline = time.monotonic() + timeout
            while not locked:
                stream.seek(0)
                try:
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    locked = True
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Timed out waiting for state lock")
                    time.sleep(0.05)
        else:
            import fcntl
            deadline = time.monotonic() + timeout
            while not locked:
                try:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Timed out waiting for state lock")
                    time.sleep(0.05)
        yield
    finally:
        if stream is not None:
            if locked:
                try:
                    if os.name == "nt":
                        import msvcrt
                        stream.seek(0)
                        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            stream.close()
        with _held_guard:
            _held_locks.discard(key)
