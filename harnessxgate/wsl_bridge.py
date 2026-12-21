#!/usr/bin/env python3
"""WSL <-> Windows bridge for HarnessXGate.

This module keeps every cross-boundary decision in one place so the router and
the CLI never re-implement path munging by hand:

  * ``windows_to_linux`` / ``linux_to_windows`` convert drive paths
    (``C:\\Users\\me`` <-> ``/mnt/c/Users/me``) and WSL UNC shares
    (``\\\\wsl.localhost\\Debian\\home\\me`` <-> ``/home/me``).
  * ``detect_path_side`` / ``convert_path`` auto-detect which form a user typed.
  * ``home_pairs`` maps the Linux home and the Windows home to each other.
  * ``detect_env`` reports whether we run on Windows, inside WSL, or plain Linux.

Everything here is pure and injectable: tests never need a real Windows or WSL
host.
"""

from __future__ import annotations

import os
import pathlib
import platform
import posixpath
import re
from dataclasses import dataclass

WINDOWS = "windows"
LINUX = "linux"
WSL = "wsl"

DEFAULT_UNC_HOST = "wsl.localhost"


class BridgeError(RuntimeError):
    """Base error for bridge operations."""


class BridgePathError(BridgeError, ValueError):
    """A path cannot be translated between the two worlds."""


# ---------------------------------------------------------------------------
# Low-level normalisation helpers
# ---------------------------------------------------------------------------

_DRIVE_RE = re.compile(r"^(?P<drive>[A-Za-z]):(?P<rest>(?:[\\/].*)?)$")
_DRIVE_RELATIVE_RE = re.compile(r"^[A-Za-z]:[^\\/]")
_WSL_UNC_RE = re.compile(r"^\\\\+(?P<host>wsl\.localhost|wsl\$)\\(?P<distro>[^\\]+)(?P<rest>\\.*)?$", re.IGNORECASE)
_MNT_RE = re.compile(r"^/mnt/(?P<drive>[A-Za-z])(?:/(?P<rest>.*))?$")
_EXTENDED_PREFIX = "\\\\?\\"


def _unquote(raw: object) -> str:
    s = str(raw).strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        s = s[1:-1].strip()
    return s


def _strip_extended(s: str) -> str:
    """Drop the Windows ``\\\\?\\`` prefix (including the ``UNC`` form)."""
    if s.startswith(_EXTENDED_PREFIX):
        s = s[len(_EXTENDED_PREFIX):]
        if s.upper().startswith("UNC\\"):
            s = "\\\\" + s[4:]
    return s


def _is_unc(s: str) -> bool:
    return len(s) > 1 and s[0] in "\\/" and s[1] in "\\/"


def _resolve_relative(raw: str) -> str:
    """Resolve a relative path against the cwd, accepting either separator."""
    return str((pathlib.Path.cwd() / raw.replace("\\", "/")).resolve())


def _clean_linux_path(s: str) -> str:
    p = s.replace("\\", "/")
    p = re.sub(r"/{2,}", "/", p)
    p = posixpath.normpath(p)
    if not p.startswith("/"):
        p = "/" + p
    return p


def _clean_drive_path(s: str) -> str:
    m = _DRIVE_RE.match(s)
    if not m:
        raise BridgePathError(f"not a Windows drive path: {s!r}")
    drive = m.group("drive").upper()
    segments = [seg for seg in re.split(r"[\\/]+", m.group("rest") or "") if seg and seg != "."]
    return f"{drive}:\\" + "\\".join(segments) if segments else f"{drive}:\\"


def _clean_unc(s: str) -> str:
    parts = [part for part in re.split(r"[\\/]+", s) if part]
    if len(parts) < 2:
        raise BridgePathError(f"incomplete UNC path: {s!r}")
    return "\\\\" + "\\".join(parts)


# ---------------------------------------------------------------------------
# Path translation
# ---------------------------------------------------------------------------

def windows_to_linux(path: object, *, distro: str | None = None) -> str:
    """Convert a Windows path to its Linux/WSL form.

    ``C:\\x`` -> ``/mnt/c/x`` and ``\\\\wsl.localhost\\<distro>\\x`` -> ``/x``.
    Already-Linux paths are normalised and returned. When ``distro`` is given a
    UNC path for a different distro is rejected instead of silently dropping
    the distro from the result.
    """
    raw = _strip_extended(_unquote(path))
    if not raw:
        raise BridgePathError("empty path")

    if _is_unc(raw):
        norm = raw.replace("/", "\\")
        m = _WSL_UNC_RE.match(norm)
        if not m:
            raise BridgePathError(f"UNC path is not a WSL share and cannot map to Linux: {raw!r}")
        unc_distro = m.group("distro")
        if distro and unc_distro.lower() != distro.lower():
            raise BridgePathError(f"path belongs to WSL distro {unc_distro!r}, not {distro!r}")
        rest = (m.group("rest") or "").replace("\\", "/").strip("/")
        return _clean_linux_path("/" + rest)

    m = _DRIVE_RE.match(raw)
    if m:
        drive = m.group("drive").lower()
        rest = (m.group("rest") or "").replace("\\", "/").strip("/")
        rest = posixpath.normpath("/" + rest).lstrip("/") if rest else ""
        return f"/mnt/{drive}" + (f"/{rest}" if rest else "")

    if _DRIVE_RELATIVE_RE.match(raw):
        raise BridgePathError(f"drive-relative path is ambiguous: {raw!r} (use an absolute path like C:\\dir)")

    if raw.startswith("/"):
        return _clean_linux_path(raw)

    return windows_to_linux(_resolve_relative(raw), distro=distro)


def linux_to_windows(
    path: object,
    *,
    distro: str | None = None,
    unc_host: str = DEFAULT_UNC_HOST,
) -> str:
    """Convert a Linux/WSL path to its Windows form.

    ``/mnt/c/x`` -> ``C:\\x`` and ``/home/me`` -> ``\\\\wsl.localhost\\<distro>\\home\\me``.
    Paths outside ``/mnt/<drive>`` need ``distro`` because Windows reaches them
    through the WSL UNC share. Already-Windows paths are normalised.
    """
    raw = _strip_extended(_unquote(path))
    if not raw:
        raise BridgePathError("empty path")

    if _DRIVE_RE.match(raw):
        return _clean_drive_path(raw)

    if _is_unc(raw):
        return _clean_unc(raw)

    if _DRIVE_RELATIVE_RE.match(raw):
        raise BridgePathError(f"drive-relative path is ambiguous: {raw!r} (use an absolute path like C:\\dir)")

    if not raw.startswith("/"):
        return linux_to_windows(_resolve_relative(raw), distro=distro, unc_host=unc_host)

    p = _clean_linux_path(raw)
    m = _MNT_RE.match(p)
    if m:
        drive = m.group("drive").upper()
        segments = [seg for seg in (m.group("rest") or "").split("/") if seg]
        return f"{drive}:\\" + "\\".join(segments) if segments else f"{drive}:\\"

    if not distro:
        raise BridgePathError(
            f"{p!r} is outside /mnt/<drive>; a WSL distro name is required to build the UNC path "
            "(pass --distro or set HARNESSXGATE_WSL_DISTRO)"
        )
    segments = [seg for seg in p.split("/") if seg]
    base = f"\\\\{unc_host}\\{distro}"
    return base + ("\\" + "\\".join(segments) if segments else "")


def detect_path_side(path: object) -> str | None:
    """Return ``"windows"`` or ``"linux"`` when the form is unambiguous, else None."""
    raw = _strip_extended(_unquote(path))
    if not raw:
        return None
    if _DRIVE_RE.match(raw) or _DRIVE_RELATIVE_RE.match(raw):
        return WINDOWS
    if _is_unc(raw):
        return WINDOWS
    if raw.startswith("/"):
        return LINUX
    return None


def convert_path(path: object, *, to: str | None = None, distro: str | None = None) -> str:
    """Convert ``path`` to ``to`` (``windows``/``linux``), auto-detecting when omitted."""
    if to is None:
        side = detect_path_side(path)
        if side is None:
            raise BridgePathError(f"cannot auto-detect the path style of {path!r}; pass --to windows|linux")
        to = LINUX if side == WINDOWS else WINDOWS
    if to == LINUX:
        return windows_to_linux(path, distro=distro)
    if to == WINDOWS:
        return linux_to_windows(path, distro=distro)
    raise BridgeError(f"unknown target side {to!r} (expected windows or linux)")


# ---------------------------------------------------------------------------
# Home mapping
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class HomePair:
    """One directory reachable from both sides under different names."""

    linux: str
    windows: str


def home_pairs(
    *,
    linux_home: str | None,
    windows_home: str | None,
    distro: str | None,
) -> list[HomePair]:
    """Map the Linux home and the Windows home to each other (deduplicated)."""
    pairs: list[HomePair] = []
    if linux_home and distro:
        pairs.append(HomePair(linux=linux_home, windows=linux_to_windows(linux_home, distro=distro)))
    if windows_home:
        pairs.append(HomePair(linux=windows_to_linux(windows_home, distro=distro), windows=windows_home))
    seen: set[tuple[str, str]] = set()
    unique: list[HomePair] = []
    for pair in pairs:
        key = (pair.linux, pair.windows)
        if key not in seen:
            seen.add(key)
            unique.append(pair)
    return unique


# ---------------------------------------------------------------------------
# Environment detection
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class BridgeEnv:
    """What kind of host the bridge is running on."""

    in_wsl: bool = False
    is_windows: bool = False
    distro: str | None = None
    wsl_version: str | None = None
    linux_home: str | None = None
    windows_home: str | None = None
    system: str = "Linux"

    @property
    def side(self) -> str:
        """``windows``, ``wsl`` or ``linux`` (plain Linux/macOS)."""
        if self.is_windows:
            return WINDOWS
        return WSL if self.in_wsl else LINUX


def _read_proc_version() -> str:
    try:
        return pathlib.Path("/proc/version").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _parse_wsl_version(proc_version: str | None) -> str | None:
    text = (proc_version or "").lower()
    if "wsl2" in text or "microsoft-standard" in text:
        return "2"
    if "microsoft" in text:
        return "1"
    return None


def detect_env(
    *,
    environ: dict[str, str] | None = None,
    system: str | None = None,
    proc_version: str | None = None,
    home: str | None = None,
    windows_home: str | None = None,
) -> BridgeEnv:
    """Detect the host without touching anything the caller did not inject."""
    environ = os.environ if environ is None else environ
    system = platform.system() if system is None else system
    is_windows = system == "Windows"
    if proc_version is None:
        proc_version = _read_proc_version()
    in_wsl = (not is_windows) and (
        bool(environ.get("WSL_DISTRO_NAME"))
        or bool(environ.get("WSL_INTEROP"))
        or "microsoft" in (proc_version or "").lower()
    )
    distro = (environ.get("WSL_DISTRO_NAME") or "").strip() or None
    linux_home = None if is_windows else (home or str(pathlib.Path.home()))
    return BridgeEnv(
        in_wsl=in_wsl,
        is_windows=is_windows,
        distro=distro,
        wsl_version=_parse_wsl_version(proc_version),
        linux_home=linux_home,
        windows_home=windows_home,
        system=system,
    )
