"""Unit tests for the WSL <-> Windows bridge (pure translation + doctor + exec planning).

No real Windows or WSL is required: every environment probe is injected or mocked.
Live-only checks are marked skipped when the host cannot satisfy them.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
import unittest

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


if __name__ == "__main__":
    unittest.main()
