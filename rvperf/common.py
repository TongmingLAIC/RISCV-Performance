"""Small shared primitives. Private transcripts and publishable data never share a directory."""

from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


class Problem(Exception):
    """An expected operational or configuration problem."""


def utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as src:
        for block in iter(lambda: src.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def write(path: Path, data: str | bytes) -> None:
    """Leave an old published file intact if the new one cannot be written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        data = data.encode("utf-8")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n"


def read_json(path: Path):
    def unique(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise Problem(f"{path.name} 有重复字段 {key}")
            obj[key] = value
        return obj

    try:
        return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)
    except (OSError, ValueError) as exc:
        raise Problem(f"无法读取 {path}，{exc}") from exc


def checked_name(value, field="id"):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}", value):
        raise Problem(f"{field} 须为 1–63 位字母、数字或 . _ -，首位为字母或数字")
    if value.endswith(".") or re.fullmatch(r"(?i)(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", value):
        raise Problem(f"{field} 使用了保留文件名")
    return value


@dataclass(frozen=True)
class Process:
    code: int
    out: str
    err: str

    @property
    def timed_out(self):
        return self.code == 124


def execute(args, *, cwd=None, data: str = "", timeout=30, env=None) -> Process:
    """No local shell interpolation. Bound execution and isolate POSIX process groups."""
    try:
        p = subprocess.Popen(
            list(map(str, args)), cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, env=env, start_new_session=(os.name == "posix"),
        )
    except OSError as exc:
        return Process(127, "", str(exc))
    try:
        stdout, stderr = p.communicate(data.encode("utf-8"), timeout=timeout)
        code = p.returncode
    except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
        if os.name == "posix":
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        else:
            p.kill()
        stdout, stderr = p.communicate()
        if isinstance(exc, KeyboardInterrupt):
            raise
        code = 124
    return Process(code, stdout.decode("utf-8", "replace"), stderr.decode("utf-8", "replace"))


def record(directory: Path, stage: str, result: Process) -> None:
    write(directory / f"{stage}.out", result.out)
    write(directory / f"{stage}.err", result.err)
    write(directory / f"{stage}.rc", str(result.code) + "\n")


def git_id(path: Path) -> str:
    if not (path / ".git").exists():
        return "unknown"
    result = execute(["git", "-C", path, "rev-parse", "HEAD"], timeout=10)
    revision = result.out.strip()
    return revision if re.fullmatch("[0-9a-f]{40,64}", revision) else "unknown"
