"""Platform discovery, dependency inspection and uninstall operations.

Only package-manager / operating-system uninstall records are executed. A loose
executable is treated as a file unless Git or an explicit manifest proves a
larger installation boundary.
"""
from __future__ import annotations

import configparser
import importlib.metadata as metadata
import json
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

MANIFEST_NAME = ".uninstaller-manifest.json"


@dataclass
class InstalledApp:
    key: str
    name: str
    version: str = ""
    publisher: str = ""
    source: str = ""
    location: str = ""
    uninstallable: bool = True
    command: str | tuple[str, ...] = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def details(self) -> str:
        lines = [self.name]
        if self.version:
            lines.append(f"Version: {self.version}")
        if self.publisher:
            lines.append(f"Publisher: {self.publisher}")
        lines.append(f"Source: {self.source}")
        if self.location:
            lines.append(f"Location: {self.location}")
        if not self.uninstallable and self.metadata.get("essential"):
            lines.append("Removal: blocked because dpkg marks this as an essential system package")
        elif not self.uninstallable:
            lines.append("Removal: no supported uninstall record was found")
        return "\n".join(lines)


@dataclass
class DependencyReport:
    dependencies: list[str] = field(default_factory=list)
    dependents: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass
class FileRemovalPlan:
    selected: Path
    targets: list[Path]
    explanation: str


class CommandError(RuntimeError):
    pass


def run_command(args: Iterable[str], timeout: int = 20) -> subprocess.CompletedProcess[str]:
    """Run a fixed argument vector (never through a shell)."""
    argv = list(args)
    try:
        return subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout,
            check=False, encoding="utf-8", errors="replace",
        )
    except FileNotFoundError as exc:
        raise CommandError(f"Required command not found: {argv[0] if argv else 'unknown'}") from exc
    except subprocess.TimeoutExpired as exc:
        raise CommandError(f"Command timed out: {argv[0] if argv else 'unknown'}") from exc


def _desktop_entries() -> dict[str, list[tuple[str, str]]]:
    """Map Debian package names to visible desktop application names/paths."""
    roots = [Path("/usr/share/applications"), Path.home() / ".local/share/applications"]
    roots += [Path("/var/lib/flatpak/exports/share/applications"),
              Path.home() / ".local/share/flatpak/exports/share/applications"]
    by_package: dict[str, list[tuple[str, str]]] = {}
    if not shutil.which("dpkg-query"):
        return by_package
    seen: set[Path] = set()
    for root in roots:
        if not root.is_dir():
            continue
        for desktop in root.glob("*.desktop"):
            if desktop in seen:
                continue
            seen.add(desktop)
            parser = configparser.ConfigParser(interpolation=None, strict=False)
            try:
                parser.read(desktop, encoding="utf-8")
                entry = parser["Desktop Entry"]
                if entry.get("Hidden", "false").lower() == "true" or entry.get("NoDisplay", "false").lower() == "true":
                    continue
                app_name = entry.get("Name", desktop.stem).strip()
                if not app_name:
                    continue
                owner = run_command(["dpkg-query", "-S", str(desktop)], timeout=5)
                if owner.returncode != 0 or ":" not in owner.stdout:
                    continue
                package = owner.stdout.splitlines()[0].split(":", 1)[0].strip()
                by_package.setdefault(package, []).append((app_name, str(desktop)))
            except (OSError, KeyError, configparser.Error, CommandError):
                continue
    return by_package


def _discover_apt() -> list[InstalledApp]:
    if not shutil.which("dpkg-query"):
        return []
    format_string = "-f=" + "$" + "{binary:Package}" + "\t" + "$" + "{Version}" + "\t" + "$" + "{Essential}" + "\t" + "$" + "{db:Status-Status}" + "\n"
    result = run_command(["dpkg-query", "-W", format_string], timeout=35)
    if result.returncode != 0:
        return []
    desktop_map = _desktop_entries()
    apps: list[InstalledApp] = []
    for line in result.stdout.splitlines():
        bits = line.split("\t")
        if not bits or not bits[0].strip():
            continue
        package = bits[0].strip()
        version = bits[1].strip() if len(bits) > 1 else ""
        essential = len(bits) > 2 and bits[2].strip().lower() == "yes"
        package_status = bits[3].strip().lower() if len(bits) > 3 else "installed"
        if package_status != "installed":
            continue
        choices = desktop_map.get(package, [])
        display_name = choices[0][0] if choices else package
        apps.append(InstalledApp(
            key=f"apt:{package}", name=display_name, version=version,
            source="APT / dpkg", location=choices[0][1] if choices else "",
            uninstallable=not essential,
            command=("apt-get", "remove", "--purge", "--", package),
            metadata={"package": package, "essential": essential, "desktop_entries": [p for _, p in choices]},
        ))
    return apps


def _discover_pip() -> list[InstalledApp]:
    found: list[InstalledApp] = []
    for dist in metadata.distributions():
        name = dist.metadata.get("Name")
        if not name:
            continue
        installer = (dist.read_text("INSTALLER") or "").strip().lower()
        pip_owned = installer == "pip"
        found.append(InstalledApp(
            key=f"python:{_normalize_name(name)}", name=name,
            version=dist.version or "", publisher=dist.metadata.get("Author", "") or "",
            source=(f"Python pip ({Path(sys.executable).name})" if pip_owned else "Python distribution (system-managed / unknown)"),
            location=str(dist.locate_file("")), uninstallable=pip_owned,
            command=(sys.executable, "-m", "pip", "uninstall", "--yes", name) if pip_owned else "",
            metadata={"package": name, "installer": installer, "requires": dist.requires or []},
        ))
    return found


def _normalize_name(value: str) -> str:
    return re.sub(r"[-_.]+", "-", value).lower()


def _windows_registry_apps() -> list[InstalledApp]:
    if os.name != "nt":
        return []
    import winreg  # type: ignore[import-not-found]

    roots = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    apps: list[InstalledApp] = []
    views = [getattr(winreg, "KEY_WOW64_64KEY", 0), getattr(winreg, "KEY_WOW64_32KEY", 0)]
    for hive, base in roots:
        for view in views:
            try:
                parent = winreg.OpenKey(hive, base, 0, winreg.KEY_READ | view)
            except OSError:
                continue
            with parent:
                for index in range(winreg.QueryInfoKey(parent)[0]):
                    try:
                        subkey = winreg.EnumKey(parent, index)
                        key_path = base + "\\" + subkey
                        with winreg.OpenKey(hive, key_path, 0, winreg.KEY_READ | view) as child:
                            values: dict[str, Any] = {}
                            for field_name in ("DisplayName", "DisplayVersion", "Publisher", "InstallLocation",
                                               "UninstallString", "QuietUninstallString", "WindowsInstaller",
                                               "DisplayIcon", "SystemComponent", "NoRemove", "ReleaseType"):
                                try:
                                    values[field_name] = winreg.QueryValueEx(child, field_name)[0]
                                except OSError:
                                    pass
                        name = str(values.get("DisplayName", "")).strip()
                        if not name or values.get("SystemComponent") == 1 or values.get("ReleaseType") == "Update":
                            continue
                        command = str(values.get("UninstallString") or values.get("QuietUninstallString") or "").strip()
                        if not command and values.get("WindowsInstaller") and re.fullmatch(r"\{[0-9A-Fa-f-]{36}\}", subkey):
                            command = f"msiexec.exe /X {subkey}"
                        if command and re.search(r"(?i)msiexec(?:\.exe)?\s+/i", command):
                            command = re.sub(r"(?i)(msiexec(?:\.exe)?\s+)/i", r"\1/X", command, count=1)
                        key_id = f"win:{hive}:{view}:{subkey}"
                        apps.append(InstalledApp(
                            key=key_id, name=name, version=str(values.get("DisplayVersion", "")),
                            publisher=str(values.get("Publisher", "")), source="Windows registry",
                            location=str(values.get("InstallLocation", "")),
                            uninstallable=bool(command) and not bool(values.get("NoRemove")),
                            command=command, metadata={"registry_key": key_path, "display_icon": str(values.get("DisplayIcon", ""))},
                        ))
                    except OSError:
                        continue
    unique: dict[tuple[str, str], InstalledApp] = {}
    for app in apps:
        unique[(app.name.casefold(), app.version)] = app
    return sorted(unique.values(), key=lambda x: x.name.casefold())


def _windows_store_apps() -> list[InstalledApp]:
    if os.name != "nt" or not shutil.which("powershell.exe"):
        return []
    script = (
        "Get-AppxPackage | Where-Object { -not $_.IsFramework -and -not $_.NonRemovable } | "
        "Select-Object Name,PackageFullName,Version,Publisher | ConvertTo-Json -Compress"
    )
    result = run_command(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script], timeout=35)
    if result.returncode != 0 or not result.stdout.strip():
        return []
    try:
        rows = json.loads(result.stdout)
        if isinstance(rows, dict):
            rows = [rows]
        return [InstalledApp(
            key=f"appx:{row['PackageFullName']}", name=str(row.get("Name") or row["PackageFullName"]),
            version=str(row.get("Version", "")), publisher=str(row.get("Publisher", "")),
            source="Windows Store / MSIX", command=("appx-remove", str(row["PackageFullName"])),
            metadata={"package_full_name": str(row["PackageFullName"])},
        ) for row in rows if row.get("PackageFullName")]
    except (ValueError, TypeError, KeyError):
        return []


def _discover_macos() -> list[InstalledApp]:
    if sys.platform != "darwin":
        return []
    apps: list[InstalledApp] = []
    roots = [Path("/Applications"), Path.home() / "Applications"]
    for root in roots:
        if not root.is_dir():
            continue
        for bundle in root.glob("*.app"):
            info = bundle / "Contents" / "Info.plist"
            try:
                data = plistlib.loads(info.read_bytes())
                name = str(data.get("CFBundleDisplayName") or data.get("CFBundleName") or bundle.stem)
                version = str(data.get("CFBundleShortVersionString") or data.get("CFBundleVersion") or "")
            except (OSError, plistlib.InvalidFileException):
                name, version = bundle.stem, ""
            apps.append(InstalledApp(
                key=f"macapp:{bundle}", name=name, version=version,
                source="macOS application bundle", location=str(bundle),
                command=("remove-bundle", str(bundle)), metadata={"bundle": str(bundle)},
            ))
    return apps


def _discover_homebrew() -> list[InstalledApp]:
    if sys.platform != "darwin" or not shutil.which("brew"):
        return []
    apps: list[InstalledApp] = []
    for kind, args in (("formula", ["brew", "list", "--formula", "--versions"]),
                       ("cask", ["brew", "list", "--cask", "--versions"])):
        result = run_command(args, timeout=30)
        if result.returncode != 0:
            continue
        for line in result.stdout.splitlines():
            bits = line.split()
            if not bits:
                continue
            name = bits[0]
            apps.append(InstalledApp(
                key=f"brew:{kind}:{name}", name=name, version=" ".join(bits[1:]),
                source=f"Homebrew {kind}", command=("brew", "uninstall", f"--{kind}", name),
                metadata={"package": name, "brew_kind": kind},
            ))
    return apps


def discover_installed_apps() -> list[InstalledApp]:
    """Return registered apps and packages for the current operating system."""
    system = platform.system()
    apps: list[InstalledApp] = []
    if system == "Linux":
        apps.extend(_discover_apt())
    elif system == "Windows":
        apps.extend(_windows_registry_apps())
        apps.extend(_windows_store_apps())
    elif system == "Darwin":
        apps.extend(_discover_macos())
        apps.extend(_discover_homebrew())
    apps.extend(_discover_pip())
    return sorted(apps, key=lambda app: (app.source.casefold(), app.name.casefold()))


def find_managed_app_for_file(path: Path, apps: list[InstalledApp]) -> InstalledApp | None:
    """Resolve a selected program binary to its OS uninstall record when possible."""
    selected = path.resolve()
    if platform.system() == "Linux" and shutil.which("dpkg-query"):
        try:
            result = run_command(["dpkg-query", "-S", str(selected)], timeout=8)
            if result.returncode == 0 and result.stdout.strip():
                package = result.stdout.splitlines()[0].split(":", 1)[0].strip()
                exact = next((a for a in apps if a.source.startswith("APT") and a.metadata.get("package") == package), None)
                if exact:
                    return exact
        except CommandError:
            pass
    if os.name == "nt":
        for app in apps:
            if app.source != "Windows registry":
                continue
            icon = str(app.metadata.get("display_icon", "")).strip()
            if not icon:
                continue
            match = re.match(r'^\s*"?(.+?\.exe)"?(?:,\s*-?\d+)?\s*$', icon, re.IGNORECASE)
            if match:
                try:
                    if Path(match.group(1)).resolve() == selected:
                        return app
                except OSError:
                    continue
        containing: list[InstalledApp] = []
        for app in apps:
            if app.source != "Windows registry" or not app.location:
                continue
            try:
                root = Path(app.location).resolve()
                if selected == root or root in selected.parents:
                    containing.append(app)
            except OSError:
                continue
        if len(containing) == 1:
            return containing[0]
    return None


def _pip_dependency_report(package: str) -> DependencyReport:
    report = DependencyReport()
    target = _normalize_name(package)
    installed: dict[str, tuple[str, list[str]]] = {}
    for dist in metadata.distributions():
        name = dist.metadata.get("Name")
        if name:
            installed[_normalize_name(name)] = (name, dist.requires or [])
    if target not in installed:
        report.notes.append("This distribution is no longer present in the current Python environment.")
        return report
    for requirement in installed[target][1]:
        match = re.match(r"\s*([A-Za-z0-9_.-]+)", requirement)
        if match:
            dep = _normalize_name(match.group(1))
            if dep in installed:
                report.dependencies.append(installed[dep][0])
    for other, (display, requirements) in installed.items():
        if other == target:
            continue
        for requirement in requirements:
            match = re.match(r"\s*([A-Za-z0-9_.-]+)", requirement)
            if match and _normalize_name(match.group(1)) == target:
                report.dependents.append(display)
                break
    report.notes.append("pip removes only the selected distribution. Dependencies shared by other packages are not removed.")
    return report


def _apt_dependency_report(package: str) -> DependencyReport:
    report = DependencyReport()
    if not shutil.which("apt-cache"):
        report.notes.append("apt-cache is unavailable on this system.")
        return report
    dep_result = run_command(["apt-cache", "depends", package], timeout=20)
    if dep_result.returncode == 0:
        for line in dep_result.stdout.splitlines():
            match = re.search(r"(?:Pre)?Depends:\s*<?([^ >]+)", line)
            if match:
                report.dependencies.append(match.group(1))
    reverse_result = run_command(["apt-cache", "rdepends", "--installed", package], timeout=20)
    if reverse_result.returncode == 0:
        for line in reverse_result.stdout.splitlines():
            value = line.strip().lstrip("|").strip()
            if value and value != package and not value.lower().startswith("reverse depends") and not value.endswith(":"):
                report.dependents.append(value)
    report.notes.append("Reverse dependencies are reported for review. APT's simulation is the authoritative removal plan.")
    return report


def scan_dependencies(app: InstalledApp) -> DependencyReport:
    """Inspect recorded package metadata; never execute the selected program."""
    if app.source.startswith("Python"):
        return _pip_dependency_report(str(app.metadata.get("package", app.name)))
    if app.source.startswith("APT"):
        return _apt_dependency_report(str(app.metadata["package"]))
    if app.source.startswith("Homebrew"):
        package = str(app.metadata["package"])
        report = DependencyReport()
        deps = run_command(["brew", "deps", package], timeout=30)
        uses = run_command(["brew", "uses", "--installed", package], timeout=30)
        if deps.returncode == 0:
            report.dependencies = [x.strip() for x in deps.stdout.splitlines() if x.strip()]
        if uses.returncode == 0:
            report.dependents = [x.strip() for x in uses.stdout.splitlines() if x.strip()]
        report.notes.append("Homebrew removes only the selected formula/cask unless its own transaction states otherwise.")
        return report
    if app.source == "Windows registry":
        return DependencyReport(notes=[
            "Windows uninstall registry entries do not provide a reliable dependency graph.",
            f"Install location: {app.location or 'not recorded'}",
            "The vendor's registered uninstaller is used; dependencies are left to that installer.",
        ])
    if app.source == "Windows Store / MSIX":
        return DependencyReport(notes=[
            "Windows manages MSIX package dependencies. Framework packages are excluded from the removable-app list.",
        ])
    if app.source == "macOS application bundle":
        return DependencyReport(notes=[
            "A .app bundle does not provide a reliable record of all files installed elsewhere.",
            "Only the selected application bundle will be removed.",
        ])
    return DependencyReport(notes=["No dependency metadata is available for this item."])


def apt_removal_preview(package: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9+:.~_-]*", package):
        raise ValueError("Invalid APT package identifier.")
    result = run_command(["apt-get", "-s", "remove", "--purge", "--", package], timeout=40)
    if result.returncode != 0:
        raise CommandError(result.stderr.strip() or result.stdout.strip() or "APT simulation failed")
    output = result.stdout.strip()
    if re.search(r"(?i)following essential packages will be removed", output):
        raise CommandError("APT reports that this operation would remove an essential system package. It is blocked for safety.\n\n" + output)
    return output or "APT reported no changes."


def _remove_file(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)
    else:
        raise FileNotFoundError(path)


def _git_root(selected: Path) -> Path | None:
    if not shutil.which("git"):
        return None
    start = selected if selected.is_dir() else selected.parent
    try:
        result = run_command(["git", "-C", str(start), "rev-parse", "--show-toplevel"], timeout=5)
        if result.returncode != 0:
            return None
        root = Path(result.stdout.strip()).resolve()
        real = selected.resolve()
        return root if real == root or root in real.parents else None
    except (OSError, CommandError):
        return None


def build_file_removal_plan(selected: Path) -> FileRemovalPlan:
    selected = selected.absolute()
    if not selected.exists() and not selected.is_symlink():
        raise ValueError("The selected path no longer exists.")
    if selected.is_symlink():
        raise ValueError("Select the actual file or application, not a symbolic link.")
    repo = _git_root(selected)
    if repo:
        targets = [repo]
        reason = "The selected file is inside this Git working tree; the whole checkout will be removed."
    else:
        manifest_found = False
        targets = []
        reason = "No install record was found; only the selected item will be removed."
        start = selected if selected.is_dir() else selected.parent
        for folder in (start, *start.parents):
            manifest = folder / MANIFEST_NAME
            if not manifest.is_file():
                continue
            manifest_found = True
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
                entries = data.get("owned_paths")
                if not isinstance(entries, list) or not entries:
                    raise ValueError("'owned_paths' must be a non-empty list")
                base = folder.resolve()
                for entry in entries:
                    if not isinstance(entry, str) or not entry.strip() or Path(entry).is_absolute():
                        raise ValueError(f"Invalid manifest path: {entry!r}")
                    lexical = base / entry
                    resolved = lexical.resolve()
                    if resolved == base or base not in resolved.parents:
                        raise ValueError(f"Manifest path escapes its installation folder: {entry}")
                    if lexical.exists() or lexical.is_symlink():
                        targets.append(lexical)
                if not targets:
                    raise ValueError("No manifest-owned paths currently exist.")
                reason = f"An installation manifest was found at {manifest}; only its listed paths will be removed."
                break
            except (OSError, TypeError, json.JSONDecodeError) as exc:
                raise ValueError(f"Could not read {manifest}: {exc}") from exc
        if manifest_found and not targets:
            raise ValueError("The installation manifest could not be used safely.")
        if not manifest_found:
            targets = [selected]
    for target in targets:
        if _is_protected_path(target):
            raise ValueError(f"Refusing to remove a protected location: {target}")
    return FileRemovalPlan(selected, targets, reason)


def _is_protected_path(target: Path) -> bool:
    resolved = target.resolve()
    home = Path.home().resolve()
    cwd = Path.cwd().resolve()
    root = Path(resolved.anchor)
    return (resolved == root or resolved in {home, cwd} or resolved in home.parents
            or cwd in resolved.parents)


def uninstall_app(app: InstalledApp) -> str:
    """Perform the selected uninstall using its native manager/registered command."""
    if not app.uninstallable:
        raise CommandError("This application has no supported uninstall command.")
    if app.source.startswith("Python"):
        if app.metadata.get("installer") != "pip":
            raise CommandError("This Python distribution is not marked as pip-installed; it is protected from pip removal.")
        cmd = [sys.executable, "-m", "pip", "uninstall", "--yes", str(app.metadata["package"])]
        result = run_command(cmd, timeout=300)
        if result.returncode != 0:
            raise CommandError(result.stderr.strip() or result.stdout.strip() or "pip uninstall failed")
        return result.stdout.strip() or "pip uninstall completed."
    if app.source.startswith("APT"):
        package = str(app.metadata["package"])
        # Re-run the simulation immediately before the destructive transaction:
        # package state may have changed since the UI confirmation preview.
        apt_removal_preview(package)
        if os.geteuid() == 0:
            cmd = ["apt-get", "remove", "--purge", "--yes", "--", package]
        elif shutil.which("pkexec"):
            cmd = ["pkexec", "apt-get", "remove", "--purge", "--yes", "--", package]
        else:
            raise CommandError("Administrator authorisation is required. Install PolicyKit (pkexec), or run Uninstaller as root.")
        result = run_command(cmd, timeout=600)
        if result.returncode != 0:
            raise CommandError(result.stderr.strip() or result.stdout.strip() or "APT uninstall failed")
        return result.stdout.strip() or "APT uninstall completed."
    if app.source.startswith("Homebrew"):
        result = run_command(list(app.command), timeout=600)
        if result.returncode != 0:
            raise CommandError(result.stderr.strip() or result.stdout.strip() or "Homebrew uninstall failed")
        return result.stdout.strip() or "Homebrew uninstall completed."
    if app.source == "Windows registry":
        if os.name != "nt" or not isinstance(app.command, str):
            raise CommandError("This Windows uninstall record can only be used on Windows.")
        subprocess.Popen(app.command, shell=False)
        return "The registered Windows uninstaller has been launched. Follow its prompts to finish."
    if app.source == "Windows Store / MSIX":
        package = str(app.metadata["package_full_name"])
        escaped = package.replace("'", "''")
        cmd = ["powershell.exe", "-NoProfile", "-Command", f"Remove-AppxPackage -Package '{escaped}'"]
        result = run_command(cmd, timeout=300)
        if result.returncode != 0:
            raise CommandError(result.stderr.strip() or result.stdout.strip() or "MSIX uninstall failed")
        return result.stdout.strip() or "Windows app package removed."
    if app.source == "macOS application bundle":
        bundle = Path(str(app.metadata["bundle"]))
        if not bundle.name.endswith(".app") or bundle.parent not in {Path("/Applications"), Path.home() / "Applications"}:
            raise CommandError("Refusing to remove an unexpected macOS path.")
        _remove_file(bundle)
        return f"Removed {bundle}"
    raise CommandError(f"Unsupported uninstall source: {app.source}")


def uninstall_file_plan(plan: FileRemovalPlan) -> str:
    for target in plan.targets:
        if _is_protected_path(target):
            raise CommandError(f"Refusing to remove a protected location: {target}")
    removed: list[str] = []
    for target in sorted(plan.targets, key=lambda path: len(path.parts), reverse=True):
        if target.exists() or target.is_symlink():
            _remove_file(target)
            removed.append(str(target))
    return "Removed:\n" + "\n".join(removed)
