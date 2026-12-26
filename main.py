#!/usr/bin/env python3
"""A cautious, GUI-based uninstaller with Git repository detection."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk


MANIFEST_NAME = ".uninstaller-manifest.json"


class UninstallPlan:
    def __init__(self, selected: Path, targets: list[Path], reason: str, app_name: str):
        self.selected = selected
        self.targets = targets
        self.reason = reason
        self.app_name = app_name


def _git_root(selected: Path) -> Path | None:
    """Return the worktree root for a selected file, if it is in a Git worktree."""
    start = selected if selected.is_dir() else selected.parent
    try:
        result = subprocess.run(
            ["git", "-C", str(start), "rev-parse", "--show-toplevel"],
            check=True, capture_output=True, text=True, timeout=5,
        )
        root = Path(result.stdout.strip()).resolve()
        selected_real = selected.resolve()
        if selected_real == root or root in selected_real.parents:
            return root
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _is_dangerous(target: Path) -> bool:
    """Block broad or especially sensitive deletion targets."""
    resolved = target.resolve()
    home = Path.home().resolve()
    cwd = Path.cwd().resolve()
    forbidden = {Path("/").resolve(), home, cwd}
    if resolved in forbidden:
        return True
    if resolved == Path(resolved.anchor):
        return True
    if resolved in home.parents:
        return True
    return False


def _manifest_plan(selected: Path) -> UninstallPlan | None:
    for folder in (selected.parent, *selected.parent.parents):
        manifest = folder / MANIFEST_NAME
        if not manifest.is_file():
            continue
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            entries = data.get("owned_paths")
            if not isinstance(entries, list) or not entries:
                raise ValueError("'owned_paths' must be a non-empty list")
            targets: list[Path] = []
            base = folder.resolve()
            for entry in entries:
                if not isinstance(entry, str) or not entry.strip():
                    raise ValueError("Every owned_paths entry must be a non-empty string")
                raw = Path(entry)
                if raw.is_absolute():
                    raise ValueError(f"Absolute manifest path is not allowed: {entry}")
                target = (base / raw).resolve()
                if target == base or base not in target.parents:
                    raise ValueError(f"Path escapes installation directory: {entry}")
                if target.exists() or target.is_symlink():
                    targets.append(target)
            if not targets:
                raise ValueError("None of the manifest paths currently exist")
            return UninstallPlan(
                selected, targets, f"Tracked installation manifest: {manifest}",
                str(data.get("name") or folder.name),
            )
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            raise ValueError(f"Could not use {manifest}: {exc}") from exc
    return None


def build_plan(selected: Path) -> UninstallPlan:
    if not selected.exists() and not selected.is_symlink():
        raise ValueError("The selected path no longer exists.")
    if selected.is_symlink():
        raise ValueError("For safety, select the real file/folder rather than a symbolic link.")

    repo = _git_root(selected)
    if repo:
        return UninstallPlan(selected, [repo], "Selected item belongs to a Git repository.", repo.name)

    tracked = _manifest_plan(selected)
    if tracked:
        return tracked

    return UninstallPlan(
        selected, [selected], "No repository or install manifest found; only the selected item will be removed.",
        selected.name,
    )


def remove_target(target: Path) -> None:
    if target.is_symlink():
        target.unlink()
    elif target.is_dir():
        shutil.rmtree(target)
    elif target.exists():
        target.unlink()


class UninstallerApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Uninstaller")
        self.geometry("720x500")
        self.minsize(560, 400)
        self.selected: Path | None = None
        self.plan: UninstallPlan | None = None
        self._build_ui()

    def _build_ui(self):
        outer = ttk.Frame(self, padding=18)
        outer.pack(fill="both", expand=True)

        ttk.Label(outer, text="Uninstaller", font=("TkDefaultFont", 20, "bold")).pack(anchor="w")
        ttk.Label(
            outer,
            text="Choose an installed file. If it belongs to a Git repository, the entire checkout is selected.",
            wraplength=660,
        ).pack(anchor="w", pady=(5, 14))

        pick_row = ttk.Frame(outer)
        pick_row.pack(fill="x")
        self.path_var = tk.StringVar(value="No file selected")
        ttk.Entry(pick_row, textvariable=self.path_var, state="readonly").pack(
            side="left", fill="x", expand=True
        )
        ttk.Button(pick_row, text="Choose file…", command=self.choose_file).pack(side="left", padx=(8, 0))

        ttk.Label(outer, text="Removal preview", font=("TkDefaultFont", 12, "bold")).pack(
            anchor="w", pady=(18, 6)
        )
        self.preview = tk.Text(outer, height=12, wrap="word", state="disabled")
        self.preview.pack(fill="both", expand=True)

        bottom = ttk.Frame(outer)
        bottom.pack(fill="x", pady=(14, 0))
        self.status_var = tk.StringVar(value="Nothing will be deleted until you review and confirm.")
        ttk.Label(bottom, textvariable=self.status_var, wraplength=420).pack(side="left", fill="x", expand=True)
        self.uninstall_button = ttk.Button(
            bottom, text="Uninstall…", command=self.confirm_uninstall, state="disabled"
        )
        self.uninstall_button.pack(side="right")

    def _show_preview(self, text: str):
        self.preview.configure(state="normal")
        self.preview.delete("1.0", "end")
        self.preview.insert("1.0", text)
        self.preview.configure(state="disabled")

    def choose_file(self):
        chosen = filedialog.askopenfilename(title="Select a file to uninstall")
        if not chosen:
            return
        self.selected = Path(chosen).absolute()
        self.path_var.set(str(self.selected))
        try:
            self.plan = build_plan(self.selected)
            lines = [
                f"Application / target: {self.plan.app_name}",
                f"Detection: {self.plan.reason}",
                "",
                "The following path(s) will be permanently deleted:",
                *[f"  • {p}" for p in self.plan.targets],
                "",
                "Check these paths carefully before continuing.",
            ]
            blocked = [p for p in self.plan.targets if _is_dangerous(p)]
            if blocked:
                lines.extend(["", "BLOCKED: a target is a protected location."])
                self.uninstall_button.configure(state="disabled")
            else:
                self.uninstall_button.configure(state="normal")
            self._show_preview("\n".join(lines))
            self.status_var.set("Preview ready. No files have been changed.")
        except (ValueError, OSError) as exc:
            self.plan = None
            self.uninstall_button.configure(state="disabled")
            self._show_preview(f"Unable to prepare a safe uninstall plan:\n\n{exc}")
            self.status_var.set("Choose a different file or fix the installation manifest.")

    def confirm_uninstall(self):
        plan = self.plan
        if not plan:
            return
        if any(_is_dangerous(p) for p in plan.targets):
            messagebox.showerror("Blocked", "A target points to a protected location.")
            return
        listing = "\n".join(str(p) for p in plan.targets)
        if not messagebox.askyesno(
            "Confirm permanent deletion",
            f"This cannot be undone. Delete the following?\n\n{listing}\n\nContinue?",
            icon="warning",
        ):
            return
        try:
            # Re-check targets immediately before deleting.
            for target in plan.targets:
                if _is_dangerous(target):
                    raise ValueError(f"Protected target: {target}")
            for target in sorted(plan.targets, key=lambda p: len(p.parts), reverse=True):
                remove_target(target)
            self.plan = None
            self.uninstall_button.configure(state="disabled")
            self._show_preview("Uninstall completed. The selected target(s) were removed.")
            self.path_var.set("No file selected")
            self.status_var.set("Uninstall completed.")
            messagebox.showinfo("Finished", "The selected installation target(s) were removed.")
        except (OSError, ValueError) as exc:
            messagebox.showerror("Uninstall failed", str(exc))
            self.status_var.set("Uninstall failed. Check permissions and try again.")


if __name__ == "__main__":
    UninstallerApp().mainloop()
