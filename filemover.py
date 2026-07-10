# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""File Mover - move or copy specific file types between folders.

Filters by user-defined extensions, excludes files containing
user-defined keywords (case-insensitive), and follows the Windows
dark/light theme (same styling stack as CPL: sv_ttk + pywinstyles).
"""

import json
import os
import shutil
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog

try:
    import winreg
except ImportError:
    winreg = None

try:
    import sv_ttk
except ImportError:
    sv_ttk = None

try:
    import pywinstyles
except ImportError:
    pywinstyles = None

try:
    from send2trash import send2trash
except ImportError:
    send2trash = None

APP_NAME = "File Mover"

# Settings live in %APPDATA%\File Mover\config.json - the conventional spot for
# Windows app config. Falls back to the home directory on non-Windows systems.
CONFIG_DIR = os.path.join(
    os.environ.get("APPDATA") or os.path.expanduser("~"), APP_NAME
)
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")
CHUNK_SIZE = 4 * 1024 * 1024  # 4 MB reads keep the bar smooth without thrashing the disk


def resource_path(relative):
    """Resolve a bundled data file, whether running from source or a PyInstaller exe."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, relative)


def get_version():
    try:
        with open(resource_path("version.txt"), "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


class _Cancelled(Exception):
    """Raised inside the worker when the user hits Cancel mid-file."""


def _human(num_bytes):
    """Format a byte count as a short human-readable string."""
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0


def _same_volume(path_a, path_b):
    """True if both paths live on the same drive/volume (so a move is a rename)."""
    try:
        return os.stat(path_a).st_dev == os.stat(path_b).st_dev
    except OSError:
        return False


# ---------- Theme helpers (same approach as CPL) ----------

def detect_windows_theme():
    """Read the Windows dark/light app theme from the registry."""
    if winreg is None:
        return "light"
    try:
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        )
        value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
        winreg.CloseKey(key)
        return "light" if value == 1 else "dark"
    except (FileNotFoundError, OSError):
        return "light"


def style_titlebar(window, theme):
    """Make the native window title bar follow the given theme ('dark' or 'light')."""
    if pywinstyles is None:
        return
    try:
        version = sys.getwindowsversion()
        if version.major == 10 and version.build >= 22000:
            # Windows 11: color the header to match the app background
            pywinstyles.change_header_color(window, "#1c1c1c" if theme == "dark" else "#fafafa")
        elif version.major == 10:
            # Windows 10: only dark/normal title bar styles are supported
            pywinstyles.apply_style(window, "dark" if theme == "dark" else "normal")
            window.wm_attributes("-alpha", 0.99)
            window.wm_attributes("-alpha", 1)
    except Exception:
        pass  # Not on Windows, or styling unsupported - just skip it


# ---------- App ----------

class FileMoverApp:
    def __init__(self, root):
        self.root = root
        version = get_version()
        self.root.title(f"{APP_NAME} v{version}" if version else APP_NAME)
        try:
            self.root.iconbitmap(resource_path("app_icon.ico"))
        except Exception:
            pass  # No icon bundled, or not on Windows
        self.root.geometry("680x880")
        self.root.minsize(620, 740)

        self.source_var = tk.StringVar()
        self.dest_var = tk.StringVar()
        self.types_var = tk.StringVar()      # e.g. "mp4, mkv, .avi"
        self.keywords_var = tk.StringVar()   # e.g. "sample, trailer"
        self.mode_var = tk.StringVar(value="move")  # "move" or "copy"
        self.structure_var = tk.StringVar(value="keep")  # "keep" or "flatten"
        self.cleanup_var = tk.StringVar(value="keep")  # "keep" or "delete"
        # Opt-in fallback: hard-delete only when the Recycle Bin is unavailable.
        self.force_delete_var = tk.BooleanVar(value=False)

        self.profiles = {}  # name -> settings dict
        self.current_profile_name = "Default"
        self._loading = False  # guards the combobox callback during programmatic changes
        self._worker = None
        self._cancel = threading.Event()
        self._paused = threading.Event()  # set == paused

        self._build_ui()
        self._load_config()

    # ---------- UI ----------
    def _build_ui(self):
        pad = {"padx": 12, "pady": 6}

        # Profile bar
        prof_frame = ttk.Frame(self.root)
        prof_frame.pack(fill="x", padx=12, pady=(12, 0))
        ttk.Label(prof_frame, text="Profile:", font=("Segoe UI", 10, "bold")).pack(side="left")
        self.profile_var = tk.StringVar()
        self.profile_combo = ttk.Combobox(prof_frame, textvariable=self.profile_var,
                                          state="readonly", width=22)
        self.profile_combo.pack(side="left", padx=(6, 10))
        self.profile_combo.bind("<<ComboboxSelected>>", self._on_profile_selected)
        ttk.Button(prof_frame, text="New", width=8,
                   command=self.new_profile).pack(side="left", padx=2)
        ttk.Button(prof_frame, text="Save As...", width=10,
                   command=self.save_profile_as).pack(side="left", padx=2)
        ttk.Button(prof_frame, text="Rename", width=9,
                   command=self.rename_profile).pack(side="left", padx=2)
        ttk.Button(prof_frame, text="Delete", width=8,
                   command=self.delete_profile).pack(side="left", padx=2)

        # Source folder
        src_frame = ttk.LabelFrame(self.root, text="Source folder")
        src_frame.pack(fill="x", **pad)
        ttk.Entry(src_frame, textvariable=self.source_var).pack(
            side="left", fill="x", expand=True, padx=(10, 6), pady=10)
        ttk.Button(src_frame, text="Browse...",
                   command=lambda: self._pick_folder(self.source_var)).pack(
            side="left", padx=(0, 10), pady=10)

        # Destination folder
        dst_frame = ttk.LabelFrame(self.root, text="Destination folder")
        dst_frame.pack(fill="x", **pad)
        ttk.Entry(dst_frame, textvariable=self.dest_var).pack(
            side="left", fill="x", expand=True, padx=(10, 6), pady=10)
        ttk.Button(dst_frame, text="Browse...",
                   command=lambda: self._pick_folder(self.dest_var)).pack(
            side="left", padx=(0, 10), pady=10)

        # Filters
        filt_frame = ttk.LabelFrame(self.root, text="Filters")
        filt_frame.pack(fill="x", **pad)
        filt_frame.columnconfigure(1, weight=1)

        ttk.Label(filt_frame, text="File types:").grid(
            row=0, column=0, sticky="w", padx=(10, 6), pady=(10, 4))
        ttk.Entry(filt_frame, textvariable=self.types_var).grid(
            row=0, column=1, sticky="ew", padx=(0, 10), pady=(10, 4))
        ttk.Label(filt_frame, text="Comma-separated, with or without dots (e.g. mp4, .mkv, avi)",
                  font=("Segoe UI", 8)).grid(
            row=1, column=1, sticky="w", padx=(0, 10))

        ttk.Label(filt_frame, text="Exclude keywords:").grid(
            row=2, column=0, sticky="w", padx=(10, 6), pady=(8, 4))
        ttk.Entry(filt_frame, textvariable=self.keywords_var).grid(
            row=2, column=1, sticky="ew", padx=(0, 10), pady=(8, 4))
        ttk.Label(filt_frame, text="Comma-separated; files whose names contain any of these are skipped (case-insensitive)",
                  font=("Segoe UI", 8)).grid(
            row=3, column=1, sticky="w", padx=(0, 10), pady=(0, 10))

        # Mode toggle
        mode_frame = ttk.LabelFrame(self.root, text="Mode")
        mode_frame.pack(fill="x", **pad)
        row1 = ttk.Frame(mode_frame)
        row1.pack(fill="x")
        ttk.Radiobutton(row1, text="Move files", value="move",
                        variable=self.mode_var).pack(side="left", padx=10, pady=(10, 4))
        ttk.Radiobutton(row1, text="Copy files", value="copy",
                        variable=self.mode_var).pack(side="left", padx=10, pady=(10, 4))
        ttk.Separator(mode_frame, orient="horizontal").pack(fill="x", padx=10, pady=2)
        row2 = ttk.Frame(mode_frame)
        row2.pack(fill="x")
        ttk.Radiobutton(row2, text="Keep folder structure", value="keep",
                        variable=self.structure_var).pack(side="left", padx=10, pady=(4, 10))
        ttk.Radiobutton(row2, text="Flatten (dump all files into destination)", value="flatten",
                        variable=self.structure_var).pack(side="left", padx=10, pady=(4, 10))
        ttk.Separator(mode_frame, orient="horizontal").pack(fill="x", padx=10, pady=2)
        row3 = ttk.Frame(mode_frame)
        row3.pack(fill="x")
        ttk.Radiobutton(row3, text="Keep leftover files", value="keep",
                        variable=self.cleanup_var,
                        command=self._on_cleanup_toggle).pack(side="left", padx=10, pady=(4, 10))
        ttk.Radiobutton(row3, text="Delete leftover files (to Recycle Bin)", value="delete",
                        variable=self.cleanup_var,
                        command=self._on_cleanup_toggle).pack(side="left", padx=10, pady=(4, 10))
        row4 = ttk.Frame(mode_frame)
        row4.pack(fill="x")
        self.force_delete_chk = ttk.Checkbutton(
            row4,
            text="If a folder has no Recycle Bin, delete permanently instead",
            variable=self.force_delete_var,
            command=self._on_force_delete_toggle,
        )
        self.force_delete_chk.pack(side="left", padx=(34, 10), pady=(0, 10))

        # Action buttons
        btn_frame = ttk.Frame(self.root)
        btn_frame.pack(fill="x", **pad)
        self.preview_btn = ttk.Button(btn_frame, text="Preview", command=self.preview)
        self.preview_btn.pack(side="left", padx=(0, 6))
        self.run_btn = ttk.Button(btn_frame, text="Run", style="Accent.TButton",
                                  command=self.run)
        self.run_btn.pack(side="left")
        self.pause_btn = ttk.Button(btn_frame, text="Pause", state="disabled",
                                    command=self.toggle_pause)
        self.pause_btn.pack(side="left", padx=(6, 0))
        self.cancel_btn = ttk.Button(btn_frame, text="Cancel", state="disabled",
                                     command=self.cancel)
        self.cancel_btn.pack(side="left", padx=(6, 0))

        # Progress
        prog_frame = ttk.Frame(self.root)
        prog_frame.pack(fill="x", padx=12, pady=(0, 4))
        self.progress = ttk.Progressbar(prog_frame, mode="determinate", maximum=100.0)
        self.progress.pack(fill="x")
        self.status_var = tk.StringVar(value="Idle")
        ttk.Label(prog_frame, textvariable=self.status_var,
                  font=("Segoe UI", 8)).pack(anchor="w", pady=(3, 0))

        # Log output
        log_frame = ttk.LabelFrame(self.root, text="Log")
        log_frame.pack(fill="both", expand=True, padx=12, pady=(6, 12))
        self.log = tk.Text(log_frame, height=8, wrap="word", state="disabled",
                           font=("Consolas", 9), relief="flat", borderwidth=0)
        scroll = ttk.Scrollbar(log_frame, command=self.log.yview)
        self.log.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y", padx=(0, 4), pady=6)
        self.log.pack(side="left", fill="both", expand=True, padx=(10, 0), pady=6)

    def apply_log_theme(self, theme):
        """Manually color the Text widget since it has no native ttk style."""
        if theme == "dark":
            self.log.configure(bg="#2b2b2b", fg="#e0e0e0", insertbackground="#e0e0e0")
        else:
            self.log.configure(bg="#ffffff", fg="#1c1c1c", insertbackground="#1c1c1c")

    # ---------- Helpers ----------
    def _pick_folder(self, var):
        folder = filedialog.askdirectory()
        if folder:
            var.set(folder)

    def _log(self, msg):
        self.log.configure(state="normal")
        self.log.insert("end", msg + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _clear_log(self):
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    # ---------- Thread-safe UI updates ----------
    def _ui(self, fn, *args):
        """Marshal a UI call onto the Tk main thread."""
        self.root.after(0, lambda: fn(*args))

    def _tlog(self, msg):
        self._ui(self._log, msg)

    def _set_progress(self, pct, status):
        self.progress["value"] = pct
        self.status_var.set(status)

    def _tprogress(self, pct, status):
        self._ui(self._set_progress, pct, status)

    def _parse_types(self):
        raw = [t.strip().lower().lstrip(".") for t in self.types_var.get().split(",")]
        return {t for t in raw if t}

    def _parse_keywords(self):
        raw = [k.strip().lower() for k in self.keywords_var.get().split(",")]
        return [k for k in raw if k]

    def _gather_matches(self):
        """Return (matches, skipped_by_keyword) or None on validation error."""
        source = self.source_var.get().strip()
        dest = self.dest_var.get().strip()
        types = self._parse_types()
        keywords = self._parse_keywords()

        if not source or not os.path.isdir(source):
            messagebox.showerror(APP_NAME, "Please choose a valid source folder.")
            return None
        if not dest or not os.path.isdir(dest):
            messagebox.showerror(APP_NAME, "Please choose a valid destination folder.")
            return None
        if os.path.abspath(source) == os.path.abspath(dest):
            messagebox.showerror(APP_NAME, "Source and destination are the same folder.")
            return None
        if not types:
            messagebox.showerror(APP_NAME, "Please enter at least one file type.")
            return None

        matches, skipped = [], []
        abs_source = os.path.abspath(source)
        abs_dest = os.path.abspath(dest)
        for dirpath, dirnames, filenames in os.walk(abs_source):
            # Never walk into the destination if it lives inside the source
            dirnames[:] = [d for d in dirnames
                           if os.path.abspath(os.path.join(dirpath, d)) != abs_dest]
            for name in filenames:
                ext = os.path.splitext(name)[1].lower().lstrip(".")
                if ext not in types:
                    continue
                rel_path = os.path.relpath(os.path.join(dirpath, name), abs_source)
                lower_name = name.lower()
                if any(k in lower_name for k in keywords):
                    skipped.append(rel_path)
                    continue
                matches.append(rel_path)
        return matches, skipped

    def _unique_dest_path(self, dest_dir, name):
        """Avoid overwriting: file.txt -> file (1).txt, file (2).txt, ..."""
        candidate = os.path.join(dest_dir, name)
        if not os.path.exists(candidate):
            return candidate
        base, ext = os.path.splitext(name)
        i = 1
        while True:
            candidate = os.path.join(dest_dir, f"{base} ({i}){ext}")
            if not os.path.exists(candidate):
                return candidate
            i += 1

    def _gather_leftovers(self, source, dest, protected):
        """Return relative paths of files cleanup would recycle. Mirrors the walk
        in _delete_leftovers so Preview and Run never disagree."""
        leftovers = []
        abs_source = os.path.abspath(source)
        abs_dest = os.path.abspath(dest)
        for dirpath, dirnames, filenames in os.walk(abs_source, topdown=True):
            dirnames[:] = [d for d in dirnames
                           if os.path.abspath(os.path.join(dirpath, d)) != abs_dest]
            for name in filenames:
                rel = os.path.relpath(os.path.join(dirpath, name), abs_source)
                if rel not in protected:
                    leftovers.append(rel)
        return leftovers

    # ---------- Cleanup ----------
    def _on_cleanup_toggle(self):
        """Warn the first time the destructive option is picked; revert on Cancel."""
        if self._loading:
            return
        if self.cleanup_var.get() != "delete":
            self._sync_force_delete_state()
            return
        if send2trash is None:
            messagebox.showerror(
                APP_NAME,
                "The 'send2trash' package isn't installed, so files can't be sent to "
                "the Recycle Bin.\n\nInstall it with:\n    pip install send2trash",
            )
            self.cleanup_var.set("keep")
            self._sync_force_delete_state()
            return
        confirmed = messagebox.askokcancel(
            f"{APP_NAME} - Warning",
            "Delete leftover files in source\n\n"
            "After the transfer runs, every remaining file in the source folder "
            "(anything that didn't match your file types, plus anything skipped by "
            "an exclude keyword) will be sent to the Recycle Bin, along with any "
            "folders left empty.\n\n"
            "Once this processes, File Mover cannot undo it. Recovery is only "
            "possible by restoring from the Recycle Bin.\n\n"
            "Click OK to enable this option.",
            icon="warning", default="cancel",
        )
        if not confirmed:
            self.cleanup_var.set("keep")
        self._sync_force_delete_state()

    def _sync_force_delete_state(self):
        """The fallback only makes sense when cleanup is armed. Grey it out otherwise,
        and clear it so a disabled checkbox can never be silently 'on'."""
        if self.cleanup_var.get() == "delete":
            self.force_delete_chk.configure(state="normal")
        else:
            self.force_delete_var.set(False)
            self.force_delete_chk.configure(state="disabled")

    def _on_force_delete_toggle(self):
        """Warn when enabling the permanent-delete fallback; revert on Cancel."""
        if self._loading or not self.force_delete_var.get():
            return
        confirmed = messagebox.askokcancel(
            f"{APP_NAME} - Permanent deletion",
            "Delete permanently when no Recycle Bin is available\n\n"
            "Some locations have no Recycle Bin - network shares and many removable "
            "drives, for example. Normally File Mover leaves those leftover files "
            "alone and logs an error.\n\n"
            "With this enabled, those files are deleted PERMANENTLY instead. They do "
            "not go anywhere. They cannot be recovered.\n\n"
            "This only applies where the Recycle Bin is genuinely unavailable. "
            "Everywhere else, leftovers still go to the Recycle Bin as normal.\n\n"
            "Click OK to enable this option.",
            icon="warning", default="cancel",
        )
        if not confirmed:
            self.force_delete_var.set(False)

    def _recycle_or_delete(self, path, label):
        """Send `path` to the Recycle Bin. If that fails and the user opted in,
        delete it permanently. Returns True on success. Raises nothing."""
        try:
            send2trash(os.path.abspath(path))
            self._tlog(f"Recycled: {label}")
            return True
        except Exception as e:
            if not self.force_delete_var.get():
                self._tlog(f"ERROR recycling {label}: {e}")
                return False
            # Opt-in fallback, only reached when the Recycle Bin is unavailable.
            try:
                if os.path.isdir(path):
                    os.rmdir(path)
                else:
                    os.remove(path)
                self._tlog(f"PERMANENTLY DELETED (no Recycle Bin): {label}")
                return True
            except Exception as e2:
                self._tlog(f"ERROR deleting {label}: {e2}")
                return False

    def _delete_leftovers(self, source, dest, protected):
        """Send every file under source to the Recycle Bin except those in `protected`
        (relative paths), then recycle any empty directories.
        Returns (files_deleted, dirs_deleted, errors)."""
        files_deleted = dirs_deleted = errors = 0
        abs_dest = os.path.abspath(dest)

        for dirpath, dirnames, filenames in os.walk(source, topdown=True):
            dirnames[:] = [d for d in dirnames
                           if os.path.abspath(os.path.join(dirpath, d)) != abs_dest]
            for name in filenames:
                try:
                    self._gate()
                except _Cancelled:
                    self._tlog("Cleanup cancelled - remaining leftovers untouched.")
                    return files_deleted, dirs_deleted, errors
                full = os.path.join(dirpath, name)
                rel = os.path.relpath(full, source)
                if rel in protected:
                    continue
                if self._recycle_or_delete(full, rel):
                    files_deleted += 1
                else:
                    errors += 1

        # Recycle empty folders bottom-up (never the source root itself)
        for dirpath, dirnames, filenames in os.walk(source, topdown=False):
            if os.path.abspath(dirpath) in (os.path.abspath(source), abs_dest):
                continue
            try:
                if not os.listdir(dirpath):
                    label = os.path.relpath(dirpath, source)
                    if self._recycle_or_delete(dirpath, f"{label} (empty folder)"):
                        dirs_deleted += 1
                    else:
                        errors += 1
            except OSError as e:
                errors += 1
                self._tlog(f"ERROR reading {dirpath}: {e}")

        return files_deleted, dirs_deleted, errors

    # ---------- Actions ----------
    def preview(self):
        result = self._gather_matches()
        if result is None:
            return
        matches, skipped = result
        self._clear_log()
        mode = self.mode_var.get()
        past = "moved" if mode == "move" else "copied"
        structure = "keeping folder structure" if self.structure_var.get() == "keep" \
            else "flattened into destination"
        self._log(f"Preview - {len(matches)} file(s) would be {past} ({structure}):")
        for name in matches:
            self._log(f"  {name}")
        if skipped:
            self._log(f"\n{len(skipped)} file(s) skipped (keyword match):")
            for name in skipped:
                self._log(f"  {name}")
        if not matches and not skipped:
            self._log("No matching files found.")

        if self.cleanup_var.get() == "delete":
            source = os.path.abspath(self.source_var.get().strip())
            dest = os.path.abspath(self.dest_var.get().strip())
            # Matched files are either moved away, or (in copy mode) protected from
            # deletion, so by the time cleanup runs they're never candidates.
            leftovers = self._gather_leftovers(source, dest, set(matches))
            self._log(f"\n--- CLEANUP: {len(leftovers)} file(s) would be sent to the "
                      f"Recycle Bin ---")
            for name in leftovers:
                self._log(f"  {name}")
            if leftovers:
                self._log("Any folders left empty afterwards would also be recycled.")
                if self.force_delete_var.get():
                    self._log("Where no Recycle Bin exists, these would be "
                              "PERMANENTLY DELETED instead.")
            else:
                self._log("  (nothing left over to delete)")

    def run(self):
        if self._worker and self._worker.is_alive():
            return
        result = self._gather_matches()
        if result is None:
            return
        matches, skipped = result
        if not matches:
            messagebox.showinfo(APP_NAME, "No matching files to process.")
            return

        mode = self.mode_var.get()
        verb = "Move" if mode == "move" else "Copy"
        past = "Moved" if mode == "move" else "Copied"
        cleanup = self.cleanup_var.get() == "delete"
        if cleanup and send2trash is None:
            messagebox.showerror(
                APP_NAME,
                "The 'send2trash' package isn't installed, so leftover cleanup can't run.\n\n"
                "Install it with:\n    pip install send2trash",
            )
            return
        confirm_msg = f"{verb} {len(matches)} file(s) to:\n{self.dest_var.get()}?"
        if cleanup:
            confirm_msg += ("\n\nAll remaining files in the source folder will then be "
                            "sent to the Recycle Bin. File Mover cannot undo this.")
            if self.force_delete_var.get():
                confirm_msg += ("\n\nWhere no Recycle Bin is available, those files will "
                                "be PERMANENTLY DELETED and cannot be recovered.")
        if not messagebox.askyesno(APP_NAME, confirm_msg):
            return

        source = os.path.abspath(self.source_var.get().strip())
        dest = os.path.abspath(self.dest_var.get().strip())
        keep_structure = self.structure_var.get() == "keep"

        self._clear_log()
        self._cancel.clear()
        self._paused.clear()
        self._set_busy(True)
        self._set_progress(0.0, "Starting...")

        self._worker = threading.Thread(
            target=self._transfer_worker,
            args=(matches, skipped, source, dest, mode, past, keep_structure, cleanup),
            daemon=True,
        )
        self._worker.start()

    def toggle_pause(self):
        if not (self._worker and self._worker.is_alive()):
            return
        if self._paused.is_set():
            self._paused.clear()
            self.pause_btn.configure(text="Pause")
        else:
            self._paused.set()
            self.pause_btn.configure(text="Resume")
            self.status_var.set("Paused")

    def cancel(self):
        if self._worker and self._worker.is_alive():
            self._cancel.set()
            self._paused.clear()  # release the worker if it's parked in the pause gate
            self.cancel_btn.configure(state="disabled")
            self.pause_btn.configure(state="disabled", text="Pause")
            self.status_var.set("Cancelling - finishing current chunk...")

    def _set_busy(self, busy):
        state = "disabled" if busy else "normal"
        self.run_btn.configure(state=state)
        self.preview_btn.configure(state=state)
        self.cancel_btn.configure(state="normal" if busy else "disabled")
        self.pause_btn.configure(state="normal" if busy else "disabled", text="Pause")

    # ---------- Worker (runs off the main thread) ----------
    def _gate(self):
        """Block while paused; raise if cancelled. Called between chunks and files."""
        while self._paused.is_set() and not self._cancel.is_set():
            time.sleep(0.1)
        if self._cancel.is_set():
            raise _Cancelled()
    def _copy_bytes(self, src, dst, bytes_done, total_bytes, index, count, name):
        """Chunked copy so the bar advances within a single large file.
        Returns bytes copied, or raises. Raises _Cancelled if the user cancels."""
        size = os.path.getsize(src)
        copied = 0
        with open(src, "rb") as fsrc, open(dst, "wb") as fdst:
            while True:
                self._gate()
                chunk = fsrc.read(CHUNK_SIZE)
                if not chunk:
                    break
                fdst.write(chunk)
                copied += len(chunk)
                overall = ((bytes_done + copied) / total_bytes * 100.0) if total_bytes else 100.0
                file_pct = (copied / size * 100.0) if size else 100.0
                self._tprogress(
                    overall,
                    f"File {index} of {count} - {file_pct:.0f}% - {name} "
                    f"({_human(copied)} / {_human(size)})",
                )
        shutil.copystat(src, dst)
        return copied

    def _transfer_worker(self, matches, skipped, source, dest, mode, past,
                         keep_structure, cleanup):
        done = errors = 0
        cancelled = False
        try:
            sizes = {}
            for rel in matches:
                try:
                    sizes[rel] = os.path.getsize(os.path.join(source, rel))
                except OSError:
                    sizes[rel] = 0
            total_bytes = sum(sizes.values())
            bytes_done = 0
            count = len(matches)

            for i, rel_path in enumerate(matches, start=1):
                try:
                    self._gate()
                except _Cancelled:
                    cancelled = True
                    break
                src_path = os.path.join(source, rel_path)
                dst_dir = os.path.join(dest, os.path.dirname(rel_path)) if keep_structure else dest
                name = os.path.basename(rel_path)
                dst_path = None
                try:
                    os.makedirs(dst_dir, exist_ok=True)
                    dst_path = self._unique_dest_path(dst_dir, name)
                    self._tprogress(
                        (bytes_done / total_bytes * 100.0) if total_bytes else 0.0,
                        f"File {i} of {count} - 0% - {name}",
                    )

                    if mode == "move" and _same_volume(src_path, dst_dir):
                        # Same drive: an instant rename, no byte copying needed.
                        os.replace(src_path, dst_path)
                    else:
                        self._copy_bytes(src_path, dst_path, bytes_done,
                                         total_bytes, i, count, name)
                        if mode == "move":
                            os.remove(src_path)

                    bytes_done += sizes[rel_path]
                    done += 1
                    self._tlog(f"{past}: {rel_path}")
                except _Cancelled:
                    # Remove the half-written destination file so nothing is left corrupt.
                    if dst_path and os.path.exists(dst_path):
                        try:
                            os.remove(dst_path)
                            self._tlog(f"Cancelled mid-file, removed partial: {name}")
                        except OSError:
                            pass
                    cancelled = True
                    break
                except Exception as e:
                    errors += 1
                    self._tlog(f"ERROR on {rel_path}: {e}")

            if cancelled:
                self._tlog(f"\nCancelled. {done} of {count} file(s) "
                           f"{past.lower()} before stopping.")
                if errors:
                    self._tlog(f"{errors} error(s) occurred.")
                if cleanup:
                    self._tlog("Leftover cleanup was skipped.")
                return

            summary = f"\nDone. {done} file(s) {past.lower()}"
            if skipped:
                summary += f", {len(skipped)} skipped by keyword"
            if errors:
                summary += f", {errors} error(s)"
            self._tlog(summary + ".")

            if cleanup:
                # In copy mode the matched originals stay put, so protect them from deletion.
                protected = set(matches) if mode == "copy" else set()
                self._tprogress(100.0, "Sending leftovers to the Recycle Bin...")
                self._tlog("\nSending leftover files in source to the Recycle Bin...")
                f_del, d_del, c_err = self._delete_leftovers(source, dest, protected)
                cleanup_summary = (f"Cleanup: {f_del} file(s) recycled, "
                                   f"{d_del} empty folder(s) recycled")
                if c_err:
                    cleanup_summary += f", {c_err} error(s)"
                self._tlog(cleanup_summary + ".")
        finally:
            self._ui(self._on_worker_done, cancelled, done, errors)

    def _on_worker_done(self, cancelled, done, errors):
        self._paused.clear()
        self._set_busy(False)
        if cancelled:
            self.progress["value"] = 0.0
            self.status_var.set(f"Cancelled - {done} file(s) processed")
        else:
            self.progress["value"] = 100.0
            suffix = f" ({errors} error(s))" if errors else ""
            self.status_var.set(f"Finished - {done} file(s) processed{suffix}")
        self._save_config()

    # ---------- Profiles ----------
    def _current_settings(self):
        return {
            "source": self.source_var.get(),
            "dest": self.dest_var.get(),
            "types": self.types_var.get(),
            "keywords": self.keywords_var.get(),
            "mode": self.mode_var.get(),
            "structure": self.structure_var.get(),
            "cleanup": self.cleanup_var.get(),
            "force_delete": bool(self.force_delete_var.get()),
        }

    def _apply_settings(self, settings):
        self._loading = True
        self.source_var.set(settings.get("source", ""))
        self.dest_var.set(settings.get("dest", ""))
        self.types_var.set(settings.get("types", ""))
        self.keywords_var.set(settings.get("keywords", ""))
        self.mode_var.set(settings.get("mode", "move"))
        self.structure_var.set(settings.get("structure", "keep"))
        self.cleanup_var.set(settings.get("cleanup", "keep"))
        self.force_delete_var.set(bool(settings.get("force_delete", False)))
        self._loading = False
        self._sync_force_delete_state()

    def _refresh_profile_combo(self):
        names = sorted(self.profiles.keys())
        self.profile_combo["values"] = names
        self.profile_var.set(self.current_profile_name)

    def _stash_current(self):
        """Write the on-screen fields back into the active profile."""
        self.profiles[self.current_profile_name] = self._current_settings()

    def _on_profile_selected(self, _event=None):
        if self._loading:
            return
        chosen = self.profile_var.get()
        if chosen == self.current_profile_name:
            return
        self._stash_current()
        self.current_profile_name = chosen
        self._apply_settings(self.profiles[chosen])
        self._save_config()

    def _ask_name(self, title, initial=""):
        name = simpledialog.askstring(title, "Profile name:", initialvalue=initial,
                                      parent=self.root)
        if name is None:
            return None
        name = name.strip()
        if not name:
            messagebox.showerror(APP_NAME, "Profile name can't be empty.")
            return None
        if name in self.profiles and name != self.current_profile_name:
            messagebox.showerror(APP_NAME, f"A profile named '{name}' already exists.")
            return None
        return name

    def new_profile(self):
        name = self._ask_name("New Profile")
        if name is None:
            return
        self._stash_current()
        self.profiles[name] = {"source": "", "dest": "", "types": "",
                               "keywords": "", "mode": "move", "structure": "keep",
                               "cleanup": "keep", "force_delete": False}
        self.current_profile_name = name
        self._apply_settings(self.profiles[name])
        self._refresh_profile_combo()
        self._save_config()

    def save_profile_as(self):
        name = self._ask_name("Save Profile As", self.current_profile_name)
        if name is None:
            return
        self._stash_current()
        self.profiles[name] = self._current_settings()
        self.current_profile_name = name
        self._refresh_profile_combo()
        self._save_config()

    def rename_profile(self):
        new_name = self._ask_name("Rename Profile", self.current_profile_name)
        if new_name is None or new_name == self.current_profile_name:
            return
        self._stash_current()
        self.profiles[new_name] = self.profiles.pop(self.current_profile_name)
        self.current_profile_name = new_name
        self._refresh_profile_combo()
        self._save_config()

    def delete_profile(self):
        if len(self.profiles) <= 1:
            messagebox.showinfo(APP_NAME, "You need at least one profile.")
            return
        if not messagebox.askyesno(
                APP_NAME,
                f"Delete the profile '{self.current_profile_name}'? This can't be undone."):
            return
        del self.profiles[self.current_profile_name]
        self.current_profile_name = sorted(self.profiles.keys())[0]
        self._apply_settings(self.profiles[self.current_profile_name])
        self._refresh_profile_combo()
        self._save_config()

    # ---------- Config persistence ----------
    def _load_config(self):
        cfg = None
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                cfg = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            pass

        if isinstance(cfg, dict) and "profiles" in cfg:
            self.profiles = cfg["profiles"] or {}
            self.current_profile_name = cfg.get("current", "")
        elif isinstance(cfg, dict):
            # Migrate a pre-profiles config into a "Default" profile
            self.profiles = {"Default": cfg}
            self.current_profile_name = "Default"

        if not self.profiles:
            self.profiles = {"Default": self._current_settings()}
        if self.current_profile_name not in self.profiles:
            self.current_profile_name = sorted(self.profiles.keys())[0]

        self._apply_settings(self.profiles[self.current_profile_name])
        self._refresh_profile_combo()

    def _save_config(self):
        self._stash_current()
        cfg = {"profiles": self.profiles, "current": self.current_profile_name}
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(cfg, f, indent=2)
        except OSError:
            pass


def main():
    root = tk.Tk()
    app = FileMoverApp(root)

    theme = detect_windows_theme()
    if sv_ttk is not None:
        sv_ttk.set_theme(theme)
    style_titlebar(root, theme)
    app.apply_log_theme(theme)

    def on_close():
        if app._worker and app._worker.is_alive():
            state = "paused" if app._paused.is_set() else "still running"
            if not messagebox.askyesno(
                    APP_NAME,
                    f"A transfer is {state}. Cancel it and quit?"):
                return
            app._cancel.set()
            app._paused.clear()
            app._worker.join(timeout=5)
        app._save_config()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.mainloop()


if __name__ == "__main__":
    main()
