# Uninstaller

A small desktop uninstaller for Linux, macOS, and Windows. Select a file and the app checks whether it belongs to a Git repository or a tracked installation.

## Features

- Select a file through a native file picker.
- Detects the containing Git repository (including worktrees) and offers to remove the **whole repository**, not just the selected file.
- Supports an optional `.uninstaller-manifest.json` to describe files/directories owned by a non-Git installation.
- Shows the exact removal targets and requires a second confirmation before deleting anything.
- Refuses dangerous targets such as filesystem roots, home directories, and the current working directory.
- Uses a dry-run preview before removal.

## Run

Python 3.9+ is required. Tkinter is included with most Python installations.

```bash
python3 main.py
```

On Debian/Ubuntu, if Tkinter is missing:

```bash
sudo apt install python3-tk
```

## How detection works

1. If the selected file is inside a Git worktree/repository, the repository root is offered as the removal target. This removes the complete checkout, including its `.git` metadata.
2. Otherwise, the app looks upward for `.uninstaller-manifest.json`. Only paths explicitly listed in that manifest are eligible for removal.
3. If neither applies, it offers to remove only the selected file. It does **not** guess which packages or dependencies belong to an arbitrary file.

### Manifest format

Place a `.uninstaller-manifest.json` in the installation directory:

```json
{
  "name": "Example App",
  "owned_paths": [
    "example_app",
    "bin/example-app",
    "share/example-app"
  ]
}
```

Paths are relative to the manifest directory. Absolute paths, parent traversal, and paths that resolve outside the installation directory are rejected. Keep the manifest alongside the installed files and create it as part of your installer.

## Safety notes

- Deletion is permanent; back up important data first.
- The app never runs `sudo`, package-manager uninstall commands, shell scripts, or Git hooks.
- It does not delete Python/system packages automatically. Package managers need explicit, package-specific uninstall support; guessing dependencies would be unsafe.
- Review the preview carefully before confirming.

## License

MIT. See [LICENSE](LICENSE).
