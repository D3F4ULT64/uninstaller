# Uninstaller

A cross-platform desktop uninstaller built with **PySide6 and Qt 6**. It discovers software through the operating system's own installation records, inspects available dependency metadata, and invokes the relevant package manager or registered uninstaller after showing a removal preview.

## Supported platforms

| Platform | Installed-app discovery | Removal backend |
|---|---|---|
| Debian, Ubuntu, Raspberry Pi OS (64-bit) | APT/dpkg packages, including names from visible .desktop launchers; Python distributions in the running interpreter | apt-get remove --purge with an APT simulation first; python -m pip uninstall |
| Windows 10/11 | Add/Remove Programs registry entries and removable MSIX / Microsoft Store packages | The registered vendor uninstaller, MSI uninstall switch, or Remove-AppxPackage; Python pip |
| macOS | Top-level /Applications and ~/Applications bundles; Homebrew formulae and casks | Remove the selected .app bundle, Homebrew uninstall, or Python pip |

PySide6's current Qt for Python support includes Linux aarch64; **64-bit Raspberry Pi OS is the intended Raspberry Pi configuration**. The Qt for Python platform matrix does not list 32-bit Linux. Python 3.10 or newer is required. See the [Qt for Python supported-platform information](https://wiki.qt.io/Qt_for_Python) and [official installation guide](https://doc.qt.io/qtforpython-6/gettingstarted.html).

## Install and run

### Linux / Raspberry Pi OS

~~~bash
sudo apt update
sudo apt install -y python3-venv python3-pip policykit-1 libegl1 libgl1 libopengl0 libdbus-1-3 libxkbcommon0 libxcb-cursor0
cd uninstaller
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python main.py
~~~

For APT package removal, Uninstaller uses pkexec so PolicyKit can request administrator authorisation for that one operation. It does not run the entire graphical application as root. If pkexec is unavailable, APT removal is disabled and the app explains why.

### Windows

Install Python 3.10+, open PowerShell in the repository folder, then run:

~~~powershell
py -3 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python main.py
~~~

Some vendor uninstallers request administrator approval themselves. Store/MSIX removal applies to the current user's package registration.

### macOS

Install Python 3.10+, then run:

~~~bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python main.py
~~~

## Features

- Installed-applications table with search, source filtering, version, and publisher fields.
- Select an application and scan its declared dependencies and installed reverse-dependencies where the package manager provides that information.
- Python pip package uninstall for the **Python interpreter running Uninstaller**. Distributions not marked as installed by pip (for example, OS-managed packages) are listed read-only.
- APT package uninstall with a simulated transaction preview. Packages marked Essential: yes by dpkg are protected. APT's simulation is also checked for essential-package removal before execution.
- Windows uninstall registry and MSIX discovery. When a selected .exe matches an application's registered icon or uniquely recorded install directory, Uninstaller selects that app's real uninstall record instead of deleting the .exe directly.
- macOS application-bundle and Homebrew discovery.
- Select a loose executable or file. If it belongs to a Git worktree, the entire checkout is offered for removal. An explicit manifest can identify files owned by a portable installation. Otherwise, only the selected item is removed.
- A visible confirmation step before removal. No shell is used for package-manager commands.
- Automated unit tests and a GitHub Actions test matrix for Linux, Windows, and macOS.

## Dependency and uninstall boundaries

There is no universal operating-system database that records every file an arbitrary installer has created. Uninstaller uses the following evidence, in order:

1. **Native uninstall records:** APT/dpkg, Windows Add/Remove Programs, Windows MSIX, and Homebrew provide managed uninstall operations.
2. **Python package metadata:** Python distribution metadata exposes declared requirements and other installed distributions that declare the selected package as a requirement. Only distributions whose INSTALLER metadata says pip can be removed with pip; system-managed distributions are read-only.
3. **Git worktree:** selecting any file inside a Git worktree targets that repository's root, including its .git directory.
4. **Explicit manifest:** portable installers can include .uninstaller-manifest.json to list every path they own.
5. **Loose file:** if none of the above applies, only the selected file is removed.

A selected .exe, .AppImage, .sh, or other executable is not proof of what an arbitrary setup program installed. Selecting a setup installer does not reverse its previous installation. To uninstall a normally installed Windows program, select its entry from the installed-applications list, or choose one of its registered executable files so the app can match it to the vendor uninstall record.

### Optional portable-install manifest

Put .uninstaller-manifest.json in the installation directory:

~~~json
{
  "name": "Example Portable App",
  "owned_paths": [
    "ExampleApp.exe",
    "runtime",
    "resources"
  ]
}
~~~

Paths are relative to the manifest's directory. Absolute paths, path traversal, and paths resolving outside that directory are rejected. The manifest must be created by the app's installer and should list only files owned by that app.

## Safety behaviour and limitations

- The UI shows a preview and asks for confirmation before uninstalling.
- APT displays its simulated transaction, including additional packages APT proposes to remove. Essential packages are blocked.
- pip's reverse-dependency scan is informational: pip is asked to remove only the selected distribution. Shared dependencies are never automatically uninstalled.
- APT does not run autoremove; shared dependencies are left installed.
- Windows uses the registered vendor command or MSIX removal mechanism. Some vendor uninstallers have their own prompts, restart requirements, or limitations.
- macOS .app removal deletes the bundle only. It cannot reliably infer every support file, preference, login item, or helper installed elsewhere. Homebrew uses Homebrew's own uninstall command.
- For .exe and other loose files, an unrecorded installation cannot be reversed reliably. The app will not guess broad folders, registry keys, or dependencies.
- The dependency scanner reports declared / package-manager relationships; it is not a complete runtime dependency tracer.
- APT, Windows, macOS, and pip have different privilege requirements. Uninstaller delegates those operations to their native tools rather than silently elevating the whole application.

## Development and tests

~~~bash
python -m compileall -q main.py uninstaller_core.py tests
python -m unittest discover -s tests -v
~~~

The core tests cover Git checkout detection, manifest boundaries, package-name normalisation, invalid APT identifiers, and protection against essential-package removal. The CI workflow compiles the project and tests the Qt import on Linux, Windows, and macOS.

## License

MIT. See LICENSE.
