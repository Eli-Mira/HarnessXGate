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
import shutil
import socket
import subprocess
import urllib.parse
from collections.abc import Callable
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
    if windows_home is None and is_windows:
        candidate = str(pathlib.Path.home())
        if _DRIVE_RE.match(candidate) or _is_unc(candidate):
            windows_home = candidate
    return BridgeEnv(
        in_wsl=in_wsl,
        is_windows=is_windows,
        distro=distro,
        wsl_version=_parse_wsl_version(proc_version),
        linux_home=linux_home,
        windows_home=windows_home,
        system=system,
    )


# ---------------------------------------------------------------------------
# Doctor: PASS / WARN / FAIL diagnostics
# ---------------------------------------------------------------------------

PASS = "PASS"
WARN = "WARN"
FAIL = "FAIL"
SKIP = "SKIP"

DEFAULT_BINARIES = ("opencode", "python", "node", "adb")


@dataclass(frozen=True)
class DoctorRow:
    check: str
    status: str
    detail: str


@dataclass
class DoctorProbes:
    """Injectable environment probes.

    Every field defaults to ``None`` so ``run_doctor`` is deterministic and
    offline unless the caller supplies live probes (``live_probes``).
    """

    windows_interop: Callable[[], bool | None] | None = None
    wsl_interop: Callable[[], bool | None] | None = None
    which_linux: Callable[[str], str | None] | None = None
    which_windows: Callable[[str], str | None] | None = None
    path_exists: Callable[[str], bool] | None = None
    port_open: Callable[[str, int, float], bool] | None = None
    router_pick: Callable[[str], str | None] | None = None


@dataclass(frozen=True)
class Hazard:
    code: str
    level: str
    message: str


def detect_quoting_hazards(cmd: list[str], *, side: str) -> list[Hazard]:
    """Flag argv elements that commonly break when crossing the WSL boundary.

    This never blocks execution: argv lists are passed without a shell, so the
    warnings describe what happens if the same command is later routed through
    ``cmd.exe``, PowerShell or ``sh -lc``.
    """
    hazards: list[Hazard] = []
    for index, raw in enumerate(cmd):
        arg = str(raw)
        n = index + 1
        if "\r" in arg or "\n" in arg:
            hazards.append(
                Hazard("crlf", FAIL, f"argument {n} contains a newline/CR; Windows and Linux tools will disagree")
            )
        if arg == "":
            hazards.append(
                Hazard("empty-arg", WARN, f"argument {n} is empty; some Windows quoting paths drop empty arguments")
            )
        if '"' in arg:
            hazards.append(
                Hazard("quote", WARN, f"argument {n} contains a double quote; cmd.exe, PowerShell and bash re-quote it differently")
            )
        if arg.endswith("\\") and " " in arg:
            hazards.append(
                Hazard(
                    "trailing-backslash",
                    WARN,
                    f"argument {n} ends with a backslash after a space; Windows argv re-quoting can escape the following quote",
                )
            )
        if side == WINDOWS:
            if any(ch in arg for ch in "&|<>^%!"):
                hazards.append(
                    Hazard(
                        "shell-metachar",
                        WARN,
                        f"argument {n} contains cmd.exe/PowerShell metacharacters; safe as argv, interpreted if you invoke a shell",
                    )
                )
        elif any(ch in arg for ch in "&|<>;$`"):
            hazards.append(
                Hazard(
                    "shell-metachar",
                    WARN,
                    f"argument {n} contains POSIX shell metacharacters; safe with -e exec, interpreted if you wrap it in sh -lc",
                )
            )
    return hazards


def detect_line_ending_hazards(data: bytes | bytearray | str) -> list[Hazard]:
    """Flag CRLF / lone CR / UTF-8 BOM in scripts or command text."""
    if isinstance(data, (bytes, bytearray)):
        raw = bytes(data)
        text = raw.decode("utf-8", "replace")
        has_bom = raw.startswith(b"\xef\xbb\xbf")
    else:
        text = str(data)
        has_bom = text.startswith("\ufeff")
    hazards: list[Hazard] = []
    if has_bom:
        hazards.append(Hazard("bom", WARN, "UTF-8 BOM: bash/shebang scripts and many Linux tools choke on it"))
    if "\r\n" in text:
        hazards.append(
            Hazard("crlf", WARN, "CRLF line endings: bash/sh scripts and shebangs break; pin LF via .gitattributes")
        )
    elif re.search(r"\r(?!\n)", text):
        hazards.append(Hazard("cr", WARN, "lone CR: classic Mac line endings; most tools misread them"))
    return hazards


def _platform_row(env: BridgeEnv) -> DoctorRow:
    if env.is_windows:
        return DoctorRow("platform", PASS, "Windows host")
    if env.in_wsl:
        return DoctorRow("platform", PASS, f"WSL guest ({env.system})")
    return DoctorRow("platform", WARN, f"{env.system} host: not WSL or Windows; bridge checks are limited")


def _distro_row(env: BridgeEnv) -> DoctorRow:
    if env.distro:
        return DoctorRow("wsl distro", PASS, f"distro: {env.distro}")
    if env.is_windows:
        return DoctorRow("wsl distro", WARN, "no WSL distro selected (pass --distro or set HARNESSXGATE_WSL_DISTRO)")
    return DoctorRow("wsl distro", WARN, "not inside WSL; distro unknown (pass --distro for UNC translation)")


def _version_row(env: BridgeEnv) -> DoctorRow:
    if env.wsl_version:
        return DoctorRow("wsl version", PASS, f"WSL{env.wsl_version}")
    if env.in_wsl:
        return DoctorRow("wsl version", WARN, "WSL version not detected from /proc/version")
    return DoctorRow("wsl version", SKIP, "only reported inside WSL")


def _interop_row(env: BridgeEnv, probes: DoctorProbes) -> DoctorRow:
    if env.in_wsl:
        ok = probes.windows_interop() if probes.windows_interop else None
        if ok is True:
            return DoctorRow("interop", PASS, "cmd.exe / powershell.exe can be invoked from WSL")
        if ok is False:
            return DoctorRow(
                "interop",
                FAIL,
                "cannot invoke cmd.exe / powershell.exe from WSL (check /etc/wsl.conf [interop] enabled=true and the WSLInterop binfmt entry)",
            )
        return DoctorRow("interop", SKIP, "live interop probe unavailable")
    if env.is_windows:
        ok = probes.wsl_interop() if probes.wsl_interop else None
        if ok is True:
            return DoctorRow("interop", PASS, "wsl.exe can be invoked from Windows")
        if ok is False:
            return DoctorRow("interop", FAIL, "wsl.exe missing or not runnable (install WSL: wsl --install)")
        return DoctorRow("interop", SKIP, "live interop probe unavailable")
    return DoctorRow("interop", SKIP, "not a WSL/Windows host")


def _path_rows(env: BridgeEnv) -> list[DoctorRow]:
    rows: list[DoctorRow] = []

    win_samples = [r"C:\Users\Public\file.txt", r"D:\Work\my project"]
    if env.distro:
        win_samples.append(f"\\\\wsl.localhost\\{env.distro}\\home\\sample user\\proj")
    converted = 0
    errors: list[str] = []
    example = ""
    for sample in win_samples:
        try:
            result = windows_to_linux(sample, distro=env.distro)
            converted += 1
            example = example or f"{sample} -> {result}"
        except BridgePathError as exc:
            errors.append(str(exc))
    detail = f"{converted}/{len(win_samples)} converted"
    if example:
        detail += f" (e.g. {example})"
    if errors:
        detail += f"; first error: {errors[0]}"
    rows.append(DoctorRow("path windows->linux", FAIL if errors else PASS, detail))

    linux_samples = ["/mnt/c/Users/Public", "/mnt/d/Work/my project"]
    if env.distro:
        linux_samples.append(env.linux_home or "/home/sample")
    converted = 0
    errors = []
    example = ""
    for sample in linux_samples:
        try:
            result = linux_to_windows(sample, distro=env.distro)
            converted += 1
            example = example or f"{sample} -> {result}"
        except BridgePathError as exc:
            errors.append(str(exc))
    detail = f"{converted}/{len(linux_samples)} converted"
    if example:
        detail += f" (e.g. {example})"
    if not env.distro:
        detail += "; drive samples only, pass --distro to test UNC translation"
    if errors:
        detail += f"; first error: {errors[0]}"
    rows.append(DoctorRow("path linux->windows", FAIL if errors else PASS, detail))

    original = "/mnt/c/Users/Public"
    try:
        windows_form = linux_to_windows(original, distro=env.distro)
        back = windows_to_linux(windows_form, distro=env.distro)
        rows.append(
            DoctorRow(
                "path round-trip",
                PASS if back == original else FAIL,
                f"{original} -> {windows_form} -> {back}",
            )
        )
    except BridgePathError as exc:
        rows.append(DoctorRow("path round-trip", FAIL, str(exc)))
    return rows


def _mount_rows(env: BridgeEnv, probes: DoctorProbes) -> list[DoctorRow]:
    if not env.in_wsl:
        return [DoctorRow("mounts", SKIP, "drvfs mount layout is only checked inside WSL")]
    if probes.path_exists is None:
        return [DoctorRow("mounts", SKIP, "mount probe unavailable")]
    if probes.path_exists("/mnt/c"):
        return [DoctorRow("mounts", PASS, "/mnt/c present")]
    return [
        DoctorRow(
            "mounts",
            WARN,
            "C: is not mounted at /mnt/c; path translation assumes the default /mnt/<drive> layout (custom automount root?)",
        )
    ]


def _home_row(env: BridgeEnv) -> DoctorRow:
    pairs = home_pairs(linux_home=env.linux_home, windows_home=env.windows_home, distro=env.distro)
    if not pairs:
        return DoctorRow("home mapping", WARN, "no home directories detected")
    detail = "; ".join(f"{pair.linux} <-> {pair.windows}" for pair in pairs)
    complete = bool(env.linux_home and env.windows_home and env.distro)
    if complete:
        return DoctorRow("home mapping", PASS, detail)
    return DoctorRow("home mapping", WARN, f"partial mapping: {detail}")


def _binary_rows(env: BridgeEnv, probes: DoctorProbes, binaries: tuple[str, ...]) -> list[DoctorRow]:
    rows: list[DoctorRow] = []
    for name in binaries:
        lin = probes.which_linux(name) if probes.which_linux else None
        win = probes.which_windows(name) if probes.which_windows else None
        has_linux = probes.which_linux is not None
        has_windows = probes.which_windows is not None
        pick = probes.router_pick(name) if probes.router_pick else None
        parts: list[str] = []
        if has_linux:
            parts.append(f"linux={lin or 'missing'}")
        if has_windows:
            parts.append(f"windows={win or 'missing'}")
        if pick:
            parts.append(f"router={pick}")
        detail = "; ".join(parts) or "no probe available"
        if not has_linux and not has_windows:
            status = SKIP
        elif lin and win:
            status = PASS
        elif lin or win:
            status = WARN
        else:
            status = FAIL
        rows.append(DoctorRow(f"binary {name}", status, detail))
    return rows


def _port_rows(env: BridgeEnv, probes: DoctorProbes, ports: tuple[tuple[str, str, int], ...]) -> list[DoctorRow]:
    if not ports:
        return [DoctorRow("ports", SKIP, "no ports configured")]
    rows: list[DoctorRow] = []
    nat_caveat = (
        " WSL2 NAT caveat: Windows->WSL localhost needs localhostForwarding=true, and WSL->Windows should use the host IP"
        " (or enable mirrored networking)."
        if env.in_wsl
        else ""
    )
    for label, host, port in ports:
        if probes.port_open is None:
            rows.append(DoctorRow(f"port {label}", SKIP, f"{host}:{port} (live probe unavailable)"))
            continue
        if probes.port_open(host, port, 0.3):
            rows.append(DoctorRow(f"port {label}", PASS, f"{host}:{port} reachable"))
        else:
            rows.append(DoctorRow(f"port {label}", WARN, f"{host}:{port} not reachable.{nat_caveat}"))
    return rows


def _quoting_rows(env: BridgeEnv, command_samples: tuple[tuple[str, list[str]], ...]) -> list[DoctorRow]:
    if not command_samples:
        return [DoctorRow("quoting", SKIP, "no command samples (pass --cmd ...)")]
    side = WINDOWS if env.is_windows else LINUX
    rows: list[DoctorRow] = []
    for label, argv in command_samples:
        hazards = detect_quoting_hazards(argv, side=side)
        if any(h.level == FAIL for h in hazards):
            status = FAIL
        elif hazards:
            status = WARN
        else:
            status = PASS
        detail = "; ".join(f"{h.code}: {h.message}" for h in hazards) or "no quoting/line-ending hazards"
        rows.append(DoctorRow(f"quoting {label}", status, detail))
    return rows


def run_doctor(
    env: BridgeEnv,
    probes: DoctorProbes | None = None,
    *,
    binaries: tuple[str, ...] = DEFAULT_BINARIES,
    ports: tuple[tuple[str, str, int], ...] = (),
    command_samples: tuple[tuple[str, list[str]], ...] = (),
) -> list[DoctorRow]:
    """Run every bridge diagnostic and return the PASS/WARN/FAIL rows."""
    probes = probes or DoctorProbes()
    rows = [_platform_row(env), _distro_row(env), _version_row(env), _interop_row(env, probes)]
    rows.extend(_path_rows(env))
    rows.extend(_mount_rows(env, probes))
    rows.append(_home_row(env))
    rows.extend(_binary_rows(env, probes, binaries))
    rows.extend(_port_rows(env, probes, ports))
    rows.extend(_quoting_rows(env, command_samples))
    return rows


def render_doctor_table(rows: list[DoctorRow]) -> str:
    """Render rows as a fixed-width ASCII table plus a status summary."""
    headers = ("CHECK", "STATUS", "DETAIL")
    table = [(row.check, row.status, row.detail) for row in rows]
    widths = [len(header) for header in headers]
    for row in table:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))

    def fmt(row: tuple[str, str, str]) -> str:
        return "  ".join(cell.ljust(widths[index]) for index, cell in enumerate(row)).rstrip()

    lines = [fmt(headers), "  ".join("-" * width for width in widths)]
    lines.extend(fmt(row) for row in table)
    counts = {status: sum(1 for row in rows if row.status == status) for status in (PASS, WARN, FAIL, SKIP)}
    lines.append("")
    lines.append(f"{counts[PASS]} PASS, {counts[WARN]} WARN, {counts[FAIL]} FAIL, {counts[SKIP]} SKIP")
    return "\n".join(lines)


def doctor_exit_code(rows: list[DoctorRow]) -> int:
    """FAIL rows make the command exit non-zero; WARN is informational."""
    return 1 if any(row.status == FAIL for row in rows) else 0


# ---------------------------------------------------------------------------
# Live probes (only used by the CLI; tests inject fakes instead)
# ---------------------------------------------------------------------------

def live_probes(
    env: BridgeEnv,
    *,
    distro: str | None = None,
    router_pick: Callable[[str], str | None] | None = None,
) -> DoctorProbes:
    """Build real probes for ``run_doctor`` on the current host."""

    def _first_line(stdout: str | bytes | None, returncode: int) -> str | None:
        text = stdout.decode("utf-8", "replace") if isinstance(stdout, bytes) else (stdout or "")
        lines = text.strip().splitlines()
        return lines[0].strip() if returncode == 0 and lines else None

    def windows_interop() -> bool | None:
        if not env.in_wsl:
            return None
        exe = shutil.which("cmd.exe")
        if not exe:
            return False
        try:
            proc = subprocess.run(
                [exe, "/d", "/c", "exit", "0"], check=False, stdin=subprocess.DEVNULL, capture_output=True, timeout=5.0
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return proc.returncode == 0

    def wsl_interop() -> bool | None:
        if not env.is_windows:
            return None
        exe = shutil.which("wsl.exe") or shutil.which("wsl")
        if not exe:
            return False
        try:
            proc = subprocess.run(
                [exe, "--status"], check=False, stdin=subprocess.DEVNULL, capture_output=True, timeout=5.0
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return proc.returncode == 0

    def which_linux(name: str) -> str | None:
        if not env.is_windows:
            return shutil.which(name)
        if not distro:
            return None
        exe = shutil.which("wsl.exe") or shutil.which("wsl")
        if not exe:
            return None
        try:
            proc = subprocess.run(
                [exe, "-d", distro, "-e", "sh", "-c", 'command -v "$1"', "sh", name],
                check=False,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10.0,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return _first_line(proc.stdout, proc.returncode)

    def which_windows(name: str) -> str | None:
        if env.is_windows:
            return shutil.which(name) or shutil.which(name + ".exe")
        if not env.in_wsl:
            return None
        exe = shutil.which("cmd.exe")
        if not exe:
            return None
        try:
            proc = subprocess.run(
                [exe, "/d", "/c", "where", name],
                check=False,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10.0,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return _first_line(proc.stdout, proc.returncode)

    def path_exists(path: str) -> bool:
        return pathlib.Path(path).exists()

    def port_open(host: str, port: int, timeout: float = 0.5) -> bool:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            return False

    return DoctorProbes(
        windows_interop=windows_interop,
        wsl_interop=wsl_interop,
        which_linux=which_linux,
        which_windows=which_windows,
        path_exists=path_exists,
        port_open=port_open,
        router_pick=router_pick,
    )


# ---------------------------------------------------------------------------
# Exec planning: one argv, no shell, explicit side
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ExecPlan:
    """A ready-to-run argv plus the working directory for the chosen side."""

    side: str
    argv: list[str]
    cwd: str | None = None
    notes: tuple[str, ...] = ()


def build_exec_plan(
    cmd: list[str],
    *,
    side: str,
    env: BridgeEnv,
    cwd: str | None = None,
    distro: str | None = None,
    wsl_exe: str = "wsl",
) -> ExecPlan:
    """Plan one command for ``side`` without ever invoking a shell.

    Crossing into Linux from Windows wraps the argv in ``wsl.exe ... -e``;
    crossing into Windows from WSL relies on WSL interop and passes the argv
    unchanged. Arguments are never re-quoted or path-mangled: only the working
    directory is translated. Use ``convert_path`` explicitly for path arguments.

    Trust boundary: the caller supplies the executable and every argument, and
    this function does not allowlist them. It only guarantees that no shell is
    inserted and that argv elements stay separate arguments. Running an
    untrusted command is exactly as powerful as running it without the bridge.
    """
    if side not in (WINDOWS, LINUX):
        raise BridgeError(f"unknown side {side!r} (expected windows or linux)")
    if not cmd:
        raise BridgeError("empty command")
    if any(not isinstance(part, str) for part in cmd):
        raise BridgeError("command arguments must be strings")
    argv_in = list(cmd)
    target_distro = distro or env.distro

    if side == LINUX:
        if env.is_windows:
            if not target_distro:
                raise BridgeError("a WSL distro is required to run a Linux command from Windows (pass --distro)")
            argv = [wsl_exe, "-d", target_distro]
            if cwd:
                argv += ["--cd", windows_to_linux(cwd, distro=target_distro)]
            argv += ["-e", *argv_in]
            return ExecPlan(
                side=LINUX,
                argv=argv,
                cwd=None,
                notes=("runs through wsl.exe with -e: no shell interpretation of the command",),
            )
        linux_cwd = cwd
        if cwd and _DRIVE_RE.match(_unquote(cwd)):
            linux_cwd = windows_to_linux(cwd, distro=target_distro)
        return ExecPlan(side=LINUX, argv=argv_in, cwd=linux_cwd)

    if env.is_windows:
        win_cwd = cwd
        if cwd and _unquote(cwd).startswith("/"):
            win_cwd = linux_to_windows(cwd, distro=target_distro)
        return ExecPlan(side=WINDOWS, argv=argv_in, cwd=win_cwd)

    if not env.in_wsl:
        raise BridgeError(
            "the Windows side is not reachable from this host (no WSL interop; run on Windows or inside WSL)"
        )
    notes = ["runs through WSL interop as argv (no shell): Windows builtins and pipelines need an explicit shell"]
    if cwd and not _unquote(cwd).startswith("/mnt/"):
        notes.append(
            "cwd is a Linux-only path: cmd.exe cannot use a UNC working directory, prefer a /mnt/<drive> path"
        )
    return ExecPlan(side=WINDOWS, argv=argv_in, cwd=cwd, notes=tuple(notes))


def run_exec_plan(
    plan: ExecPlan,
    *,
    timeout: float | None = None,
    runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> subprocess.CompletedProcess:
    """Run a plan with stdio inherited; returns the completed process."""
    run = runner or subprocess.run
    return run(plan.argv, cwd=plan.cwd, timeout=timeout, check=False)


def exit_code(proc: subprocess.CompletedProcess) -> int:
    """Shell-style exit code: signals on POSIX become 128 + signal number."""
    rc = int(proc.returncode)
    return rc if rc >= 0 else 128 - rc


def parse_host_port(value: object, *, default_port: int | None = None) -> tuple[str, int] | None:
    """Parse ``http://host:port``, ``host:port`` or ``[::1]:port``; None when invalid."""
    raw = str(value).strip()
    if not raw:
        return None
    if "://" not in raw:
        raw = "//" + raw
    try:
        parsed = urllib.parse.urlsplit(raw)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    if not host:
        return None
    if port is None:
        if default_port is not None:
            port = default_port
        elif parsed.scheme == "https":
            port = 443
        elif parsed.scheme == "http":
            port = 80
        else:
            return None
    return host, int(port)


def _first_stdout_line(proc: subprocess.CompletedProcess | None) -> str | None:
    if proc is None or proc.returncode != 0:
        return None
    text = proc.stdout or ""
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    lines = text.strip().splitlines()
    return lines[0].strip() if lines else None


def probe_homes(
    env: BridgeEnv,
    *,
    distro: str | None = None,
    runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> tuple[str | None, str | None]:
    """Best-effort ``(linux_home, windows_home)`` using interop from either side.

    Pure inputs, injected runner: tests never need a real Windows or WSL host.
    """
    run = runner or subprocess.run
    linux_home, windows_home = env.linux_home, env.windows_home

    if env.in_wsl and not windows_home:
        exe = shutil.which("cmd.exe")
        if exe:
            proc: subprocess.CompletedProcess | None = None
            try:
                proc = run(
                    [exe, "/d", "/c", "echo", "%USERPROFILE%"],
                    check=False,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=5.0,
                )
            except (OSError, subprocess.SubprocessError):
                proc = None
            value = _first_stdout_line(proc)
            if value and _DRIVE_RE.match(value):
                windows_home = _clean_drive_path(value)
            elif value and _is_unc(value):
                windows_home = _clean_unc(value)

    elif env.is_windows and distro and not linux_home:
        exe = shutil.which("wsl.exe") or shutil.which("wsl")
        if exe:
            proc = None
            try:
                proc = run(
                    [exe, "-d", distro, "-e", "sh", "-c", 'printf %s "$HOME"'],
                    check=False,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=10.0,
                )
            except (OSError, subprocess.SubprocessError):
                proc = None
            value = _first_stdout_line(proc)
            if value and value.startswith("/"):
                linux_home = _clean_linux_path(value)

    return linux_home, windows_home
