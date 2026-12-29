"""Unit tests for the WSL <-> Windows bridge (pure translation + doctor + exec planning).

No real Windows or WSL is required: every environment probe is injected or mocked.
Live-only checks are marked skipped when the host cannot satisfy them.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from harnessxgate import cli, router, wsl_bridge


@contextlib.contextmanager
def chdir(path: str):
    old = os.getcwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(old)


class TestWindowsToLinux(unittest.TestCase):
    def test_drive_path(self) -> None:
        self.assertEqual(wsl_bridge.windows_to_linux(r"C:\Users\Eli\file.txt"), "/mnt/c/Users/Eli/file.txt")

    def test_mixed_separators(self) -> None:
        self.assertEqual(wsl_bridge.windows_to_linux(r"C:\Users/Eli\Documents"), "/mnt/c/Users/Eli/Documents")
        self.assertEqual(wsl_bridge.windows_to_linux("C:/Users/Eli/Documents"), "/mnt/c/Users/Eli/Documents")

    def test_lowercase_drive_letter(self) -> None:
        self.assertEqual(wsl_bridge.windows_to_linux(r"c:\Temp\x"), "/mnt/c/Temp/x")

    def test_drive_root(self) -> None:
        self.assertEqual(wsl_bridge.windows_to_linux("D:\\"), "/mnt/d")
        self.assertEqual(wsl_bridge.windows_to_linux("D:"), "/mnt/d")

    def test_trailing_separator_is_normalised(self) -> None:
        self.assertEqual(wsl_bridge.windows_to_linux("C:\\Work\\"), "/mnt/c/Work")

    def test_spaces_are_preserved(self) -> None:
        self.assertEqual(
            wsl_bridge.windows_to_linux(r"C:\Program Files\My App\app.exe"),
            "/mnt/c/Program Files/My App/app.exe",
        )

    def test_surrounding_quotes_are_stripped(self) -> None:
        self.assertEqual(wsl_bridge.windows_to_linux('"C:\\Program Files\\x"'), "/mnt/c/Program Files/x")

    def test_wsl_unc_modern_host(self) -> None:
        self.assertEqual(
            wsl_bridge.windows_to_linux(r"\\wsl.localhost\Debian\home\eli\proj"),
            "/home/eli/proj",
        )

    def test_wsl_unc_legacy_host(self) -> None:
        self.assertEqual(wsl_bridge.windows_to_linux(r"\\wsl$\Ubuntu\home\u\x"), "/home/u/x")

    def test_wsl_unc_host_is_case_insensitive(self) -> None:
        self.assertEqual(wsl_bridge.windows_to_linux(r"\\WSL.LOCALHOST\Debian\home\x"), "/home/x")

    def test_wsl_unc_forward_slashes(self) -> None:
        self.assertEqual(wsl_bridge.windows_to_linux("//wsl.localhost/Debian/home/x"), "/home/x")

    def test_wsl_unc_root(self) -> None:
        self.assertEqual(wsl_bridge.windows_to_linux(r"\\wsl.localhost\Debian"), "/")

    def test_wsl_unc_trailing_separator(self) -> None:
        self.assertEqual(wsl_bridge.windows_to_linux(r"\\wsl.localhost\Debian\home\eli\\"), "/home/eli")

    def test_wsl_unc_with_spaces(self) -> None:
        self.assertEqual(
            wsl_bridge.windows_to_linux(r"\\wsl.localhost\Debian\home\my user\a b"),
            "/home/my user/a b",
        )

    def test_wsl_unc_distro_mismatch_raises(self) -> None:
        with self.assertRaises(wsl_bridge.BridgePathError):
            wsl_bridge.windows_to_linux(r"\\wsl.localhost\Ubuntu\home\u", distro="Debian")

    def test_wsl_unc_distro_match_is_case_insensitive(self) -> None:
        self.assertEqual(
            wsl_bridge.windows_to_linux(r"\\wsl.localhost\debian\home\x", distro="Debian"),
            "/home/x",
        )

    def test_non_wsl_unc_raises(self) -> None:
        with self.assertRaises(wsl_bridge.BridgePathError):
            wsl_bridge.windows_to_linux(r"\\server\share\file")

    def test_extended_length_prefix(self) -> None:
        self.assertEqual(wsl_bridge.windows_to_linux(r"\\?\C:\Temp\x"), "/mnt/c/Temp/x")

    def test_already_linux_is_normalised(self) -> None:
        self.assertEqual(wsl_bridge.windows_to_linux("/home/x"), "/home/x")
        self.assertEqual(wsl_bridge.windows_to_linux("/mnt/c/Users\\Eli"), "/mnt/c/Users/Eli")

    def test_relative_path_resolves_against_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            expected_abs = os.path.realpath(os.path.join(tmp, "sub", "file"))
            expected = (
                wsl_bridge.windows_to_linux(expected_abs)
                if os.name == "nt"
                else expected_abs
            )
            self.assertEqual(wsl_bridge.windows_to_linux("sub\\file"), expected)

    def test_empty_path_raises(self) -> None:
        with self.assertRaises(wsl_bridge.BridgePathError):
            wsl_bridge.windows_to_linux("   ")


class TestLinuxToWindows(unittest.TestCase):
    def test_drive_path(self) -> None:
        self.assertEqual(wsl_bridge.linux_to_windows("/mnt/c/Users/Eli"), r"C:\Users\Eli")

    def test_drive_root(self) -> None:
        self.assertEqual(wsl_bridge.linux_to_windows("/mnt/d"), "D:\\")

    def test_trailing_separator(self) -> None:
        self.assertEqual(wsl_bridge.linux_to_windows("/mnt/c/"), "C:\\")

    def test_spaces_are_preserved(self) -> None:
        self.assertEqual(
            wsl_bridge.linux_to_windows("/mnt/c/Program Files/App x"),
            r"C:\Program Files\App x",
        )

    def test_non_drive_mount_goes_to_unc(self) -> None:
        self.assertEqual(
            wsl_bridge.linux_to_windows("/mnt/wsl/docker-desktop", distro="Debian"),
            r"\\wsl.localhost\Debian\mnt\wsl\docker-desktop",
        )

    def test_linux_home_goes_to_unc(self) -> None:
        self.assertEqual(
            wsl_bridge.linux_to_windows("/home/eli/proj", distro="Debian"),
            r"\\wsl.localhost\Debian\home\eli\proj",
        )

    def test_root_goes_to_unc_root(self) -> None:
        self.assertEqual(wsl_bridge.linux_to_windows("/", distro="Debian"), r"\\wsl.localhost\Debian")

    def test_unc_requires_distro(self) -> None:
        with self.assertRaises(wsl_bridge.BridgePathError):
            wsl_bridge.linux_to_windows("/home/eli")

    def test_mixed_separators(self) -> None:
        self.assertEqual(wsl_bridge.linux_to_windows("/mnt/c/Users\\Eli"), r"C:\Users\Eli")

    def test_already_windows_drive_is_normalised(self) -> None:
        self.assertEqual(wsl_bridge.linux_to_windows("c:/Temp/x"), r"C:\Temp\x")

    def test_relative_path_resolves_against_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            expected_abs = os.path.realpath(os.path.join(tmp, "sub", "file"))
            expected = (
                expected_abs
                if os.name == "nt"
                else "\\\\wsl.localhost\\Debian" + expected_abs.replace("/", "\\")
            )
            self.assertEqual(
                wsl_bridge.linux_to_windows("sub/file", distro="Debian"),
                expected,
            )

    def test_empty_path_raises(self) -> None:
        with self.assertRaises(wsl_bridge.BridgePathError):
            wsl_bridge.linux_to_windows("")


class TestRoundTrip(unittest.TestCase):
    def test_windows_to_linux_and_back(self) -> None:
        for original in (r"C:\Users\Eli\a b", "D:\\Work", r"C:\Program Files\App"):
            with self.subTest(original=original):
                linux = wsl_bridge.windows_to_linux(original)
                self.assertEqual(wsl_bridge.linux_to_windows(linux, distro="Debian"), original.replace("/", "\\"))

    def test_linux_to_windows_and_back(self) -> None:
        for original in ("/home/eli/proj", "/mnt/c/Users/Eli", "/"):
            with self.subTest(original=original):
                windows = wsl_bridge.linux_to_windows(original, distro="Debian")
                self.assertEqual(wsl_bridge.windows_to_linux(windows), original)


class TestDetectPathSide(unittest.TestCase):
    def test_windows_forms(self) -> None:
        for raw in (r"C:\x", "C:/x", "C:", r"\\server\share", "//wsl.localhost/D/x", r'\\?\C:\x'):
            with self.subTest(raw=raw):
                self.assertEqual(wsl_bridge.detect_path_side(raw), "windows")

    def test_linux_forms(self) -> None:
        for raw in ("/mnt/c/x", "/home/x", "/"):
            with self.subTest(raw=raw):
                self.assertEqual(wsl_bridge.detect_path_side(raw), "linux")

    def test_ambiguous_forms(self) -> None:
        for raw in ("foo/bar", r"foo\bar", "", "~"):
            with self.subTest(raw=raw):
                self.assertIsNone(wsl_bridge.detect_path_side(raw))


class TestConvertPath(unittest.TestCase):
    def test_auto_detects_windows_input(self) -> None:
        self.assertEqual(wsl_bridge.convert_path(r"C:\Users\Eli"), "/mnt/c/Users/Eli")

    def test_auto_detects_linux_input(self) -> None:
        self.assertEqual(wsl_bridge.convert_path("/mnt/c/Users/Eli"), r"C:\Users\Eli")

    def test_explicit_target_wins(self) -> None:
        self.assertEqual(wsl_bridge.convert_path("/mnt/c/x", to="linux"), "/mnt/c/x")
        self.assertEqual(wsl_bridge.convert_path(r"C:\x", to="windows"), r"C:\x")

    def test_ambiguous_input_raises(self) -> None:
        with self.assertRaises(wsl_bridge.BridgePathError):
            wsl_bridge.convert_path("foo/bar")

    def test_invalid_target_raises(self) -> None:
        with self.assertRaises(wsl_bridge.BridgeError):
            wsl_bridge.convert_path("/mnt/c/x", to="mac")


class TestHomePairs(unittest.TestCase):
    def test_both_homes(self) -> None:
        pairs = wsl_bridge.home_pairs(linux_home="/home/eli", windows_home=r"C:\Users\Eli", distro="Debian")
        self.assertEqual(
            pairs,
            [
                wsl_bridge.HomePair(linux="/home/eli", windows=r"\\wsl.localhost\Debian\home\eli"),
                wsl_bridge.HomePair(linux="/mnt/c/Users/Eli", windows=r"C:\Users\Eli"),
            ],
        )

    def test_without_distro_only_windows_pair(self) -> None:
        pairs = wsl_bridge.home_pairs(linux_home="/home/eli", windows_home=r"C:\Users\Eli", distro=None)
        self.assertEqual(pairs, [wsl_bridge.HomePair(linux="/mnt/c/Users/Eli", windows=r"C:\Users\Eli")])

    def test_no_homes(self) -> None:
        self.assertEqual(wsl_bridge.home_pairs(linux_home=None, windows_home=None, distro="Debian"), [])


class TestDetectEnv(unittest.TestCase):
    def test_wsl2_guest(self) -> None:
        env = wsl_bridge.detect_env(
            environ={"WSL_DISTRO_NAME": "Debian"},
            system="Linux",
            proc_version="Linux version 5.15.153.1-microsoft-standard-WSL2 (root@) #1 SMP",
            home="/home/eli",
        )
        self.assertTrue(env.in_wsl)
        self.assertFalse(env.is_windows)
        self.assertEqual(env.distro, "Debian")
        self.assertEqual(env.wsl_version, "2")
        self.assertEqual(env.linux_home, "/home/eli")
        self.assertEqual(env.side, "wsl")

    def test_wsl1_guest(self) -> None:
        env = wsl_bridge.detect_env(
            environ={},
            system="Linux",
            proc_version="Linux version 4.4.0-19041-Microsoft (Microsoft@Microsoft.com)",
            home="/home/u",
        )
        self.assertTrue(env.in_wsl)
        self.assertEqual(env.wsl_version, "1")

    def test_wsl_detected_from_interop_env_only(self) -> None:
        env = wsl_bridge.detect_env(
            environ={"WSL_INTEROP": "/run/WSL/1_interop"},
            system="Linux",
            proc_version="Linux version 6.8.0-generic",
            home="/home/u",
        )
        self.assertTrue(env.in_wsl)
        self.assertIsNone(env.distro)

    def test_windows_host(self) -> None:
        env = wsl_bridge.detect_env(environ={}, system="Windows", proc_version="", home=None)
        self.assertFalse(env.in_wsl)
        self.assertTrue(env.is_windows)
        self.assertEqual(env.side, "windows")
        self.assertIsNone(env.linux_home)

    def test_plain_linux(self) -> None:
        env = wsl_bridge.detect_env(
            environ={},
            system="Linux",
            proc_version="Linux version 6.8.0-generic",
            home="/home/u",
        )
        self.assertFalse(env.in_wsl)
        self.assertFalse(env.is_windows)
        self.assertEqual(env.side, "linux")
        self.assertIsNone(env.wsl_version)


def wsl_env(**overrides) -> wsl_bridge.BridgeEnv:
    values = {
        "in_wsl": True,
        "distro": "Debian",
        "wsl_version": "2",
        "linux_home": "/home/eli",
        "windows_home": r"C:\Users\Eli",
        "system": "Linux",
    }
    values.update(overrides)
    return wsl_bridge.BridgeEnv(**values)


def full_probes(**overrides) -> wsl_bridge.DoctorProbes:
    values = {
        "windows_interop": lambda: True,
        "wsl_interop": lambda: True,
        "which_linux": lambda name: f"/usr/bin/{name}",
        "which_windows": lambda name: f"C:\\Windows\\{name}.exe",
        "path_exists": lambda path: True,
        "port_open": lambda host, port, timeout: True,
        "router_pick": lambda name: f"router:{name}",
    }
    values.update(overrides)
    return wsl_bridge.DoctorProbes(**values)


class TestDoctor(unittest.TestCase):
    def rows_by_check(self, rows):
        return {row.check: row for row in rows}

    def test_wsl_happy_path(self) -> None:
        rows = wsl_bridge.run_doctor(
            wsl_env(),
            full_probes(),
            binaries=("opencode",),
            ports=(("ollama", "127.0.0.1", 11434),),
            command_samples=(("ask", ["opencode", "run", "hello"]),),
        )
        by_check = self.rows_by_check(rows)
        self.assertEqual(by_check["platform"].status, wsl_bridge.PASS)
        self.assertIn("Debian", by_check["wsl distro"].detail)
        self.assertEqual(by_check["wsl version"].status, wsl_bridge.PASS)
        self.assertEqual(by_check["interop"].status, wsl_bridge.PASS)
        self.assertEqual(by_check["path windows->linux"].status, wsl_bridge.PASS)
        self.assertEqual(by_check["path linux->windows"].status, wsl_bridge.PASS)
        self.assertEqual(by_check["path round-trip"].status, wsl_bridge.PASS)
        self.assertEqual(by_check["mounts"].status, wsl_bridge.PASS)
        self.assertEqual(by_check["home mapping"].status, wsl_bridge.PASS)
        self.assertEqual(by_check["binary opencode"].status, wsl_bridge.PASS)
        self.assertIn("router:opencode", by_check["binary opencode"].detail)
        self.assertEqual(by_check["port ollama"].status, wsl_bridge.PASS)
        self.assertEqual(by_check["quoting ask"].status, wsl_bridge.PASS)

    def test_interop_failure_is_fail(self) -> None:
        rows = wsl_bridge.run_doctor(wsl_env(), full_probes(windows_interop=lambda: False))
        row = self.rows_by_check(rows)["interop"]
        self.assertEqual(row.status, wsl_bridge.FAIL)
        self.assertIn("cmd.exe", row.detail)

    def test_missing_mount_warns(self) -> None:
        rows = wsl_bridge.run_doctor(wsl_env(), full_probes(path_exists=lambda path: False))
        self.assertEqual(self.rows_by_check(rows)["mounts"].status, wsl_bridge.WARN)

    def test_binary_missing_on_both_sides_fails(self) -> None:
        rows = wsl_bridge.run_doctor(
            wsl_env(),
            full_probes(which_linux=lambda name: None, which_windows=lambda name: None),
            binaries=("python",),
        )
        self.assertEqual(self.rows_by_check(rows)["binary python"].status, wsl_bridge.FAIL)

    def test_binary_on_one_side_warns(self) -> None:
        rows = wsl_bridge.run_doctor(
            wsl_env(),
            full_probes(which_windows=lambda name: None),
            binaries=("python",),
        )
        self.assertEqual(self.rows_by_check(rows)["binary python"].status, wsl_bridge.WARN)

    def test_closed_port_warns_with_nat_caveat(self) -> None:
        rows = wsl_bridge.run_doctor(
            wsl_env(),
            full_probes(port_open=lambda host, port, timeout: False),
            ports=(("ollama", "127.0.0.1", 11434),),
        )
        row = self.rows_by_check(rows)["port ollama"]
        self.assertEqual(row.status, wsl_bridge.WARN)
        self.assertIn("NAT", row.detail)

    def test_plain_linux_platform_warns_and_interop_skips(self) -> None:
        env = wsl_bridge.BridgeEnv(system="Linux")
        rows = wsl_bridge.run_doctor(env)
        by_check = self.rows_by_check(rows)
        self.assertEqual(by_check["platform"].status, wsl_bridge.WARN)
        self.assertEqual(by_check["interop"].status, wsl_bridge.SKIP)
        self.assertEqual(by_check["mounts"].status, wsl_bridge.SKIP)
        self.assertEqual(by_check["binary python"].status, wsl_bridge.SKIP)

    def test_windows_host_uses_wsl_interop_probe(self) -> None:
        env = wsl_bridge.BridgeEnv(is_windows=True, system="Windows")
        rows = wsl_bridge.run_doctor(env, full_probes(wsl_interop=lambda: True))
        self.assertEqual(self.rows_by_check(rows)["interop"].status, wsl_bridge.PASS)

    def test_partial_home_mapping_warns(self) -> None:
        rows = wsl_bridge.run_doctor(wsl_env(windows_home=None))
        self.assertEqual(self.rows_by_check(rows)["home mapping"].status, wsl_bridge.WARN)

    def test_quoting_samples_report_fail_and_warn(self) -> None:
        rows = wsl_bridge.run_doctor(
            wsl_env(),
            full_probes(),
            command_samples=(
                ("bad", ["cmd", "line\r\nbreak"]),
                ("warn", ["cmd", "$HOME"]),
                ("clean", ["echo", "hi"]),
            ),
        )
        by_check = self.rows_by_check(rows)
        self.assertEqual(by_check["quoting bad"].status, wsl_bridge.FAIL)
        self.assertEqual(by_check["quoting warn"].status, wsl_bridge.WARN)
        self.assertEqual(by_check["quoting clean"].status, wsl_bridge.PASS)

    def test_no_command_samples_skips_quoting(self) -> None:
        rows = wsl_bridge.run_doctor(wsl_env(), full_probes())
        self.assertEqual(self.rows_by_check(rows)["quoting"].status, wsl_bridge.SKIP)

    def test_render_table_aligns_columns_and_summarises(self) -> None:
        rows = [
            wsl_bridge.DoctorRow("a", wsl_bridge.PASS, "ok"),
            wsl_bridge.DoctorRow("bb", wsl_bridge.FAIL, "bad"),
        ]
        lines = wsl_bridge.render_doctor_table(rows).splitlines()
        header = lines[0]
        self.assertTrue(header.startswith("CHECK"))
        self.assertIn("STATUS", header)
        self.assertIn("DETAIL", header)
        row_line = next(line for line in lines if line.startswith("bb"))
        self.assertEqual(header.index("STATUS"), row_line.index(wsl_bridge.FAIL))
        self.assertIn("1 PASS, 0 WARN, 1 FAIL, 0 SKIP", "\n".join(lines))

    def test_exit_code_only_fails_on_fail(self) -> None:
        self.assertEqual(wsl_bridge.doctor_exit_code([wsl_bridge.DoctorRow("a", wsl_bridge.WARN, "")]), 0)
        self.assertEqual(wsl_bridge.doctor_exit_code([wsl_bridge.DoctorRow("a", wsl_bridge.FAIL, "")]), 1)


class TestQuotingHazards(unittest.TestCase):
    def codes(self, cmd, side="linux"):
        return [hazard.code for hazard in wsl_bridge.detect_quoting_hazards(cmd, side=side)]

    def test_clean_command(self) -> None:
        self.assertEqual(self.codes(["python", "-c", "print(1)"]), [])

    def test_crlf_is_fatal(self) -> None:
        hazards = wsl_bridge.detect_quoting_hazards(["cmd", "line\r\nbreak"], side="linux")
        self.assertTrue(any(h.code == "crlf" and h.level == wsl_bridge.FAIL for h in hazards))

    def test_embedded_quote_warns(self) -> None:
        self.assertIn("quote", self.codes(["echo", 'say "hi"']))

    def test_empty_argument_warns(self) -> None:
        self.assertIn("empty-arg", self.codes(["echo", ""]))

    def test_trailing_backslash_before_space_warns(self) -> None:
        self.assertIn("trailing-backslash", self.codes(["cmd", "C:\\Program Files\\"]))

    def test_windows_side_flags_cmd_metacharacters(self) -> None:
        self.assertIn("shell-metachar", self.codes(["cmd", "/c", "%PATH%"], side="windows"))
        # `$` is not special to cmd.exe
        self.assertNotIn("shell-metachar", self.codes(["cmd", "$HOME"], side="windows"))

    def test_linux_side_flags_posix_metacharacters(self) -> None:
        self.assertIn("shell-metachar", self.codes(["echo", "$HOME"], side="linux"))
        self.assertIn("shell-metachar", self.codes(["echo", "a && b"], side="linux"))


class TestLineEndingHazards(unittest.TestCase):
    def codes(self, data):
        return [hazard.code for hazard in wsl_bridge.detect_line_ending_hazards(data)]

    def test_crlf_flagged(self) -> None:
        self.assertIn("crlf", self.codes(b"#!/bin/sh\r\necho hi\r\n"))

    def test_lf_clean(self) -> None:
        self.assertEqual(self.codes(b"#!/bin/sh\necho hi\n"), [])

    def test_bom_flagged(self) -> None:
        self.assertIn("bom", self.codes(b"\xef\xbb\xbf#!/bin/sh\n"))

    def test_lone_cr_flagged(self) -> None:
        self.assertIn("cr", self.codes("a\rb"))


class TestLiveProbes(unittest.TestCase):
    def test_plain_linux_has_no_windows_probes(self) -> None:
        env = wsl_bridge.BridgeEnv(system="Linux")
        with mock.patch.object(wsl_bridge.shutil, "which", return_value=None):
            probes = wsl_bridge.live_probes(env)
        self.assertIsNone(probes.windows_interop())
        self.assertIsNone(probes.which_windows("python"))

    def test_wsl_interop_uses_cmd_exe_without_shell(self) -> None:
        env = wsl_env()
        completed = subprocess.CompletedProcess(args=[], returncode=0, stdout=b"", stderr=b"")
        with (
            mock.patch.object(wsl_bridge.shutil, "which", return_value="/mnt/c/Windows/system32/cmd.exe"),
            mock.patch.object(wsl_bridge.subprocess, "run", return_value=completed) as run,
        ):
            probes = wsl_bridge.live_probes(env)
            self.assertTrue(probes.windows_interop())
        argv = run.call_args.args[0]
        self.assertEqual(argv[0], "/mnt/c/Windows/system32/cmd.exe")
        self.assertFalse(run.call_args.kwargs.get("shell", False))

    def test_windows_which_queries_where(self) -> None:
        env = wsl_env()
        completed = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="C:\\Python313\\python.exe\n", stderr=""
        )
        with (
            mock.patch.object(wsl_bridge.shutil, "which", return_value="/mnt/c/Windows/system32/cmd.exe"),
            mock.patch.object(wsl_bridge.subprocess, "run", return_value=completed) as run,
        ):
            probes = wsl_bridge.live_probes(env)
            self.assertEqual(probes.which_windows("python"), "C:\\Python313\\python.exe")
        argv = run.call_args.args[0]
        self.assertIn("where", argv)
        self.assertIn("python", argv)

    def test_linux_which_from_windows_goes_through_wsl(self) -> None:
        env = wsl_bridge.BridgeEnv(is_windows=True, system="Windows")
        completed = subprocess.CompletedProcess(args=[], returncode=0, stdout="/usr/bin/python3\n", stderr="")
        with (
            mock.patch.object(wsl_bridge.shutil, "which", return_value="C:\\Windows\\system32\\wsl.exe"),
            mock.patch.object(wsl_bridge.subprocess, "run", return_value=completed) as run,
        ):
            probes = wsl_bridge.live_probes(env, distro="Debian")
            self.assertEqual(probes.which_linux("python"), "/usr/bin/python3")
        argv = run.call_args.args[0]
        self.assertIn("-d", argv)
        self.assertIn("Debian", argv)

    def test_port_probe_reports_open_and_closed(self) -> None:
        env = wsl_env()

        class _Conn:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with mock.patch.object(wsl_bridge.socket, "create_connection", return_value=_Conn()):
            probes = wsl_bridge.live_probes(env)
            self.assertTrue(probes.port_open("127.0.0.1", 1234, 0.1))
        with mock.patch.object(wsl_bridge.socket, "create_connection", side_effect=OSError("refused")):
            probes = wsl_bridge.live_probes(env)
            self.assertFalse(probes.port_open("127.0.0.1", 1234, 0.1))

    def test_router_pick_is_passed_through(self) -> None:
        probes = wsl_bridge.live_probes(wsl_env(), router_pick=lambda name: f"pick:{name}")
        self.assertEqual(probes.router_pick("opencode"), "pick:opencode")

    def test_probe_homes_reads_windows_home_in_wsl(self) -> None:
        completed = subprocess.CompletedProcess(args=[], returncode=0, stdout="C:\\Users\\Eli\n", stderr="")
        with mock.patch.object(wsl_bridge.shutil, "which", return_value="/mnt/c/Windows/system32/cmd.exe"):
            linux, windows = wsl_bridge.probe_homes(wsl_env(windows_home=None), runner=lambda *a, **k: completed)
        self.assertEqual(linux, "/home/eli")
        self.assertEqual(windows, r"C:\Users\Eli")

    def test_probe_homes_reads_linux_home_on_windows(self) -> None:
        completed = subprocess.CompletedProcess(args=[], returncode=0, stdout="/home/eli\n", stderr="")
        env = wsl_bridge.BridgeEnv(is_windows=True, system="Windows", windows_home=r"C:\Users\Eli")
        with mock.patch.object(wsl_bridge.shutil, "which", return_value="C:\\Windows\\system32\\wsl.exe"):
            linux, windows = wsl_bridge.probe_homes(env, distro="Debian", runner=lambda *a, **k: completed)
        self.assertEqual(linux, "/home/eli")
        self.assertEqual(windows, r"C:\Users\Eli")

    def test_probe_homes_plain_linux_is_noop(self) -> None:
        calls = []
        env = wsl_bridge.BridgeEnv(system="Linux", linux_home="/home/u")
        self.assertEqual(
            wsl_bridge.probe_homes(env, runner=lambda *a, **k: calls.append(a)), ("/home/u", None)
        )
        self.assertEqual(calls, [])

    def test_probe_homes_rejects_non_path_output(self) -> None:
        completed = subprocess.CompletedProcess(args=[], returncode=0, stdout="not a path\n", stderr="")
        with mock.patch.object(wsl_bridge.shutil, "which", return_value="/mnt/c/Windows/system32/cmd.exe"):
            _, windows = wsl_bridge.probe_homes(wsl_env(windows_home=None), runner=lambda *a, **k: completed)
        self.assertIsNone(windows)


class TestExecPlan(unittest.TestCase):
    def test_same_side_linux_runs_argv_directly(self) -> None:
        env = wsl_bridge.BridgeEnv(system="Linux")
        plan = wsl_bridge.build_exec_plan(["echo", "hi"], side="linux", env=env, cwd="/tmp")
        self.assertEqual(plan.argv, ["echo", "hi"])
        self.assertEqual(plan.cwd, "/tmp")

    def test_wsl_to_windows_keeps_argv_and_cwd(self) -> None:
        plan = wsl_bridge.build_exec_plan(
            ["cmd.exe", "/c", "echo", "hi"], side="windows", env=wsl_env(), cwd="/mnt/c/Users/Eli"
        )
        self.assertEqual(plan.argv, ["cmd.exe", "/c", "echo", "hi"])
        self.assertEqual(plan.cwd, "/mnt/c/Users/Eli")
        self.assertTrue(any("interop" in note for note in plan.notes))

    def test_wsl_to_windows_notes_unc_cwd_for_cmd(self) -> None:
        plan = wsl_bridge.build_exec_plan(["cmd.exe"], side="windows", env=wsl_env(), cwd="/home/eli")
        self.assertTrue(any("UNC" in note for note in plan.notes))

    def test_windows_to_linux_wraps_in_wsl_with_translated_cwd(self) -> None:
        env = wsl_bridge.BridgeEnv(is_windows=True, system="Windows")
        plan = wsl_bridge.build_exec_plan(
            ["python", "-V"], side="linux", env=env, cwd=r"C:\Users\Eli\proj", distro="Debian"
        )
        self.assertEqual(
            plan.argv,
            ["wsl", "-d", "Debian", "--cd", "/mnt/c/Users/Eli/proj", "-e", "python", "-V"],
        )
        self.assertIsNone(plan.cwd)

    def test_windows_to_linux_without_cwd(self) -> None:
        env = wsl_bridge.BridgeEnv(is_windows=True, system="Windows")
        plan = wsl_bridge.build_exec_plan(["python", "-V"], side="linux", env=env, distro="Debian")
        self.assertEqual(plan.argv, ["wsl", "-d", "Debian", "-e", "python", "-V"])

    def test_crossing_without_distro_raises(self) -> None:
        env = wsl_bridge.BridgeEnv(is_windows=True, system="Windows")
        with self.assertRaises(wsl_bridge.BridgeError):
            wsl_bridge.build_exec_plan(["python"], side="linux", env=env)

    def test_empty_command_raises(self) -> None:
        with self.assertRaises(wsl_bridge.BridgeError):
            wsl_bridge.build_exec_plan([], side="linux", env=wsl_bridge.BridgeEnv())

    def test_non_string_argument_raises(self) -> None:
        with self.assertRaises(wsl_bridge.BridgeError):
            wsl_bridge.build_exec_plan(["echo", 1], side="linux", env=wsl_bridge.BridgeEnv())

    def test_unknown_side_raises(self) -> None:
        with self.assertRaises(wsl_bridge.BridgeError):
            wsl_bridge.build_exec_plan(["echo"], side="mac", env=wsl_bridge.BridgeEnv())

    def test_windows_to_windows_translates_linux_cwd(self) -> None:
        env = wsl_bridge.BridgeEnv(is_windows=True, system="Windows")
        plan = wsl_bridge.build_exec_plan(["cmd"], side="windows", env=env, cwd="/mnt/c/Work")
        self.assertEqual(plan.cwd, "C:\\Work")

    def test_windows_side_unreachable_from_plain_linux(self) -> None:
        env = wsl_bridge.BridgeEnv(system="Linux")
        with self.assertRaises(wsl_bridge.BridgeError):
            wsl_bridge.build_exec_plan(["cmd.exe"], side="windows", env=env)

    def test_run_exec_plan_uses_argv_list_and_propagates(self) -> None:
        seen = {}

        def fake_runner(argv, **kwargs):
            seen["argv"] = argv
            seen["kwargs"] = kwargs
            return subprocess.CompletedProcess(args=argv, returncode=3)

        plan = wsl_bridge.ExecPlan(side="linux", argv=["echo", "hi"], cwd="/tmp")
        proc = wsl_bridge.run_exec_plan(plan, timeout=5, runner=fake_runner)
        self.assertEqual(proc.returncode, 3)
        self.assertEqual(seen["argv"], ["echo", "hi"])
        self.assertEqual(seen["kwargs"]["cwd"], "/tmp")
        self.assertEqual(seen["kwargs"]["timeout"], 5)
        self.assertFalse(seen["kwargs"].get("shell", False))

    def test_exit_code_maps_signals(self) -> None:
        self.assertEqual(wsl_bridge.exit_code(subprocess.CompletedProcess(args=[], returncode=0)), 0)
        self.assertEqual(wsl_bridge.exit_code(subprocess.CompletedProcess(args=[], returncode=7)), 7)
        self.assertEqual(wsl_bridge.exit_code(subprocess.CompletedProcess(args=[], returncode=-15)), 143)


class TestParseHostPort(unittest.TestCase):
    def test_http_url_with_port(self) -> None:
        self.assertEqual(wsl_bridge.parse_host_port("http://127.0.0.1:7878"), ("127.0.0.1", 7878))

    def test_bare_host_port(self) -> None:
        self.assertEqual(wsl_bridge.parse_host_port("127.0.0.1:11434"), ("127.0.0.1", 11434))

    def test_scheme_default_ports(self) -> None:
        self.assertEqual(wsl_bridge.parse_host_port("http://localhost"), ("localhost", 80))
        self.assertEqual(wsl_bridge.parse_host_port("https://example.com"), ("example.com", 443))

    def test_ipv6(self) -> None:
        self.assertEqual(wsl_bridge.parse_host_port("http://[::1]:8080"), ("::1", 8080))

    def test_invalid_returns_none(self) -> None:
        for value in ("", "   ", "not a url", "http://"):
            with self.subTest(value=value):
                self.assertIsNone(wsl_bridge.parse_host_port(value))


class TestCliBridge(unittest.TestCase):
    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_path_windows_to_linux(self) -> None:
        with mock.patch.object(wsl_bridge, "detect_env", return_value=wsl_bridge.BridgeEnv()):
            rc, out, _ = self.run_cli(["bridge", "path", r"C:\Users\Eli"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), "/mnt/c/Users/Eli")

    def test_path_linux_to_windows(self) -> None:
        with mock.patch.object(wsl_bridge, "detect_env", return_value=wsl_bridge.BridgeEnv()):
            rc, out, _ = self.run_cli(["bridge", "path", "/mnt/c/Users/Eli"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), r"C:\Users\Eli")

    def test_path_to_windows_with_distro(self) -> None:
        with mock.patch.object(wsl_bridge, "detect_env", return_value=wsl_bridge.BridgeEnv()):
            rc, out, _ = self.run_cli(["bridge", "path", "/home/eli", "--to", "windows", "--distro", "Debian"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), r"\\wsl.localhost\Debian\home\eli")

    def test_path_to_windows_without_distro_errors(self) -> None:
        with mock.patch.object(wsl_bridge, "detect_env", return_value=wsl_bridge.BridgeEnv()):
            rc, _, err = self.run_cli(["bridge", "path", "/home/eli", "--to", "windows"])
        self.assertEqual(rc, 2)
        self.assertIn("distro", err)

    def test_path_ambiguous_errors(self) -> None:
        with mock.patch.object(wsl_bridge, "detect_env", return_value=wsl_bridge.BridgeEnv()):
            rc, _, err = self.run_cli(["bridge", "path", "foo/bar"])
        self.assertEqual(rc, 2)
        self.assertIn("auto-detect", err)

    def test_exec_same_side_invokes_plan(self) -> None:
        with (
            mock.patch.object(wsl_bridge, "detect_env", return_value=wsl_bridge.BridgeEnv()),
            mock.patch.object(
                wsl_bridge,
                "run_exec_plan",
                return_value=subprocess.CompletedProcess(args=[], returncode=0),
            ) as run,
        ):
            rc, _, _ = self.run_cli(
                ["bridge", "exec", "--side", "linux", "--", sys.executable, "-c", "print('OK')"]
            )
        self.assertEqual(rc, 0)
        plan = run.call_args.args[0]
        self.assertEqual(plan.argv, [sys.executable, "-c", "print('OK')"])

    def test_exec_propagates_exit_code(self) -> None:
        with mock.patch.object(wsl_bridge, "detect_env", return_value=wsl_bridge.BridgeEnv()):
            rc, _, _ = self.run_cli(
                ["bridge", "exec", "--side", "linux", "--", sys.executable, "-c", "raise SystemExit(7)"]
            )
        self.assertEqual(rc, 7)

    def test_exec_windows_side_unreachable_errors(self) -> None:
        with mock.patch.object(wsl_bridge, "detect_env", return_value=wsl_bridge.BridgeEnv()):
            rc, _, err = self.run_cli(["bridge", "exec", "--side", "windows", "--", "cmd.exe"])
        self.assertEqual(rc, 2)
        self.assertIn("not reachable", err)

    def test_exec_without_command_errors(self) -> None:
        with mock.patch.object(wsl_bridge, "detect_env", return_value=wsl_bridge.BridgeEnv()):
            rc, _, err = self.run_cli(["bridge", "exec", "--side", "linux"])
        self.assertEqual(rc, 2)
        self.assertIn("missing command", err)

    def test_doctor_json_with_injected_probes(self) -> None:
        env = wsl_env()
        with (
            mock.patch.object(wsl_bridge, "detect_env", return_value=env),
            mock.patch.object(wsl_bridge, "live_probes", return_value=wsl_bridge.DoctorProbes()),
            mock.patch.object(wsl_bridge, "probe_homes", return_value=(None, None)),
            mock.patch.object(cli, "_bridge_ports", return_value=[]),
            mock.patch.object(cli, "_router_binary_pick", return_value="test-pick"),
        ):
            rc, out, _ = self.run_cli(["bridge", "doctor", "--json"])
        self.assertEqual(rc, 0)
        rows = json.loads(out)
        self.assertIsInstance(rows, list)
        checks = {row["check"] for row in rows}
        self.assertIn("platform", checks)
        self.assertIn("path windows->linux", checks)

    def test_doctor_table_output(self) -> None:
        env = wsl_env()
        with (
            mock.patch.object(wsl_bridge, "detect_env", return_value=env),
            mock.patch.object(wsl_bridge, "live_probes", return_value=wsl_bridge.DoctorProbes()),
            mock.patch.object(wsl_bridge, "probe_homes", return_value=(None, None)),
            mock.patch.object(cli, "_bridge_ports", return_value=[]),
            mock.patch.object(cli, "_router_binary_pick", return_value="test-pick"),
        ):
            rc, out, _ = self.run_cli(["bridge", "doctor"])
        self.assertEqual(rc, 0)
        self.assertIn("CHECK", out)
        self.assertIn("STATUS", out)
        self.assertIn("PASS", out)

    def test_doctor_invalid_port_errors(self) -> None:
        with (
            mock.patch.object(wsl_bridge, "detect_env", return_value=wsl_env()),
            mock.patch.object(wsl_bridge, "live_probes", return_value=wsl_bridge.DoctorProbes()),
            mock.patch.object(wsl_bridge, "probe_homes", return_value=(None, None)),
            mock.patch.object(cli, "_router_binary_pick", return_value="test-pick"),
        ):
            rc, _, err = self.run_cli(["bridge", "doctor", "--port", "nonsense"])
        self.assertEqual(rc, 2)
        self.assertIn("invalid --port", err)

    def test_doctor_bad_cmd_quoting_errors(self) -> None:
        with (
            mock.patch.object(wsl_bridge, "detect_env", return_value=wsl_env()),
            mock.patch.object(wsl_bridge, "live_probes", return_value=wsl_bridge.DoctorProbes()),
            mock.patch.object(wsl_bridge, "probe_homes", return_value=(None, None)),
            mock.patch.object(cli, "_bridge_ports", return_value=[]),
            mock.patch.object(cli, "_router_binary_pick", return_value="test-pick"),
        ):
            rc, _, err = self.run_cli(["bridge", "doctor", "--cmd", "echo 'unbalanced"])
        self.assertEqual(rc, 2)
        self.assertIn("cannot split --cmd", err)

    def test_bridge_without_action_errors(self) -> None:
        rc, _, err = self.run_cli(["bridge"])
        self.assertEqual(rc, 2)
        self.assertIn("usage", err)


class TestRouterWiring(unittest.TestCase):
    def test_win_to_wsl_delegates_to_bridge(self) -> None:
        with mock.patch.object(wsl_bridge, "windows_to_linux", return_value="/mnt/x") as convert:
            self.assertEqual(router._win_to_wsl_path(r"C:\x"), "/mnt/x")
        convert.assert_called_once_with(r"C:\x")

    def test_wsl_unc_delegates_to_bridge(self) -> None:
        expected = "\\\\wsl.localhost\\Debian\\home\\eli\\x"
        with (
            mock.patch.object(router, "_wsl_distro", return_value="Debian"),
            mock.patch.object(router, "_wsl_home", return_value="/home/eli"),
            mock.patch.object(wsl_bridge, "linux_to_windows", return_value=expected) as convert,
        ):
            self.assertEqual(str(router._wsl_unc("x")), expected)
        convert.assert_called_once_with("/home/eli/x", distro="Debian")

    def test_wsl_unc_handles_windows_style_home(self) -> None:
        with (
            mock.patch.object(router, "_wsl_distro", return_value="Debian"),
            mock.patch.object(router, "_wsl_home", return_value=r"C:\Users\Eli"),
        ):
            # A Windows-style WSL home lives on drvfs, so its Windows form is the drive path itself.
            self.assertEqual(
                str(router._wsl_unc(".config\\opencode\\service.json")),
                "C:\\Users\\Eli\\.config\\opencode\\service.json",
            )

    def test_win_to_wsl_normalises_drive_paths(self) -> None:
        self.assertEqual(router._win_to_wsl_path("c:/Work//my app/"), "/mnt/c/Work/my app")


if __name__ == "__main__":
    unittest.main()
