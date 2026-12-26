from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import uninstaller_core as core


class CoreTests(unittest.TestCase):
    def test_package_name_normalization(self) -> None:
        self.assertEqual(core._normalize_name("My_Package.name"), "my-package-name")

    def test_git_checkout_selects_repository_root(self) -> None:
        if not core.shutil.which("git"):
            self.skipTest("git is not installed")
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp) / "project"
            repo.mkdir()
            executable = repo / "tool.exe"
            executable.write_text("not a real executable", encoding="utf-8")
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            plan = core.build_file_removal_plan(executable)
            self.assertEqual(plan.targets, [repo.resolve()])
            self.assertIn("Git", plan.explanation)

    def test_manifest_limits_removal_to_owned_paths(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            app = Path(temp) / "example"
            owned = app / "bin"
            owned.mkdir(parents=True)
            executable = owned / "example"
            executable.write_text("program", encoding="utf-8")
            (app / core.MANIFEST_NAME).write_text(
                '{"name":"Example","owned_paths":["bin"]}', encoding="utf-8"
            )
            plan = core.build_file_removal_plan(executable)
            self.assertEqual(plan.targets, [owned.resolve()])

    def test_manifest_rejects_parent_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            app = Path(temp) / "example"
            app.mkdir()
            executable = app / "program"
            executable.write_text("program", encoding="utf-8")
            (app / core.MANIFEST_NAME).write_text(
                '{"owned_paths":["../outside"]}', encoding="utf-8"
            )
            with self.assertRaises(ValueError):
                core.build_file_removal_plan(executable)


    def test_apt_discovery_skips_removed_config_only_packages(self) -> None:
        fake = subprocess.CompletedProcess(
            args=["dpkg-query"], returncode=0,
            stdout="installed-app\\t2.0\\tno\\tinstalled\\nremoved-app\\t1.0\\tno\\tconfig-files\\n",
            stderr="",
        )
        with patch.object(core.shutil, "which", return_value="/usr/bin/dpkg-query"), \
             patch.object(core, "run_command", return_value=fake), \
             patch.object(core, "_desktop_entries", return_value={}):
            apps = core._discover_apt()
        self.assertEqual([app.metadata["package"] for app in apps], ["installed-app"])

    def test_essential_apt_package_removal_is_blocked(self) -> None:
        fake = subprocess.CompletedProcess(
            args=["apt-get"], returncode=0,
            stdout="The following essential packages will be removed:\n  bash\n", stderr="",
        )
        with patch.object(core, "run_command", return_value=fake):
            with self.assertRaises(core.CommandError):
                core.apt_removal_preview("bash")

    def test_invalid_apt_identifier_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            core.apt_removal_preview("foo; rm -rf /")

    def test_non_pip_python_distribution_is_read_only(self) -> None:
        class FakeDistribution:
            metadata = {"Name": "os-python-lib", "Author": ""}
            version = "1.2"
            requires = []

            def read_text(self, name: str) -> str:
                return "deb\n" if name == "INSTALLER" else ""

            def locate_file(self, path: str) -> Path:
                return Path("/usr/lib/python3/dist-packages")

        with patch.object(core.metadata, "distributions", return_value=[FakeDistribution()]):
            apps = core._discover_pip()
        self.assertEqual(len(apps), 1)
        self.assertFalse(apps[0].uninstallable)
        self.assertEqual(apps[0].metadata["installer"], "deb")
        with self.assertRaises(core.CommandError):
            core.uninstall_app(apps[0])


if __name__ == "__main__":
    unittest.main()
