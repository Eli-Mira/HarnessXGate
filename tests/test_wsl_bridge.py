"""Unit tests for the WSL <-> Windows bridge (pure translation + doctor + exec planning).

No real Windows or WSL is required: every environment probe is injected or mocked.
Live-only checks are marked skipped when the host cannot satisfy them.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from harnessxgate import wsl_bridge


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
            self.assertEqual(wsl_bridge.windows_to_linux("sub\\file"), os.path.join(tmp, "sub", "file"))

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
            self.assertEqual(
                wsl_bridge.linux_to_windows("sub/file", distro="Debian"),
                "\\\\wsl.localhost\\Debian" + os.path.join(tmp, "sub", "file").replace("/", "\\"),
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


if __name__ == "__main__":
    unittest.main()
