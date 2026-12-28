#!/usr/bin/env python3
"""Wheely Remastered Launcher — Custom GUI with GitHub Releases auto-updater."""
import hashlib
import json
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import scrolledtext
import urllib.request
import zipfile
from pathlib import Path

if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
else:
    APP_DIR = Path(__file__).resolve().parent

DATA_DIR = APP_DIR / "runtime"
STATE_FILE = DATA_DIR / "state.json"
MANIFEST_URL = (
    "https://raw.githubusercontent.com/GrapeGG-developer/wheely2-remaster/main/updater/manifest.json"
)
EXPECTED_LICENSE = b"Wheely Remasterd by GrapeScript Corporation, Powered By GEM Engine"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {"engine_version": "0.0.0", "game_version": "0.0.0"}


def save_state(state: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def find_engine() -> Path | None:
    for candidate in (
        DATA_DIR / "engine" / "GEM.exe",
        APP_DIR / "GEM.exe",
        DATA_DIR / "engine" / "ruffle.exe",
        APP_DIR / "ruffle.exe",
    ):
        if candidate.exists():
            return candidate
    return None


def find_lfg() -> Path | None:
    for candidate in (APP_DIR / "LFG.bin", DATA_DIR / "LFG.bin"):
        if candidate.exists() and candidate.read_bytes() == EXPECTED_LICENSE:
            return candidate
    return None


def ensure_game_swf(log) -> Path | None:
    swf = DATA_DIR / "game" / "game" / "game.swf"
    if not swf.exists():
        local_w2r = sorted(APP_DIR.glob("*.w2r"))
        if local_w2r:
            log(f"[game] Unpacking local package {local_w2r[-1].name}...")
            game_dir = DATA_DIR / "game"
            game_dir.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(local_w2r[-1], "r") as zf:
                zf.extractall(game_dir)
    if not swf.exists():
        for candidate in (APP_DIR / "game.swf", APP_DIR / "wheely-21.swf"):
            if candidate.exists():
                return candidate
    return swf if swf.exists() else None


class LauncherApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Wheely Remastered")
        self.root.geometry("600x400")
        self.root.resizable(False, False)
        self.root.configure(bg="#111827")

        # Header
        header = tk.Frame(root, bg="#1f2937", padx=18, pady=14)
        header.pack(fill="x")
        tk.Label(
            header,
            text="Wheely Remastered",
            font=("Segoe UI", 16, "bold"),
            fg="#f9fafb",
            bg="#1f2937",
        ).pack(anchor="w")
        tk.Label(
            header,
            text="Powered by GEM Engine • GrapeScript Corporation",
            font=("Segoe UI", 9),
            fg="#9ca3af",
            bg="#1f2937",
        ).pack(anchor="w")

        # Status
        self.status_var = tk.StringVar(value="Проверка обновлений...")
        self.status_label = tk.Label(
            root,
            textvariable=self.status_var,
            font=("Segoe UI", 10, "bold"),
            fg="#38bdf8",
            bg="#111827",
            anchor="w",
        )
        self.status_label.pack(fill="x", padx=18, pady=(12, 4))

        # Log console
        self.log_box = scrolledtext.ScrolledText(
            root,
            height=12,
            bg="#0b1120",
            fg="#d1d5db",
            font=("Consolas", 9),
            relief="flat",
            state="disabled",
        )
        self.log_box.pack(fill="both", expand=True, padx=18, pady=6)

        # Bottom buttons
        btn_row = tk.Frame(root, bg="#111827", padx=18, pady=12)
        btn_row.pack(fill="x")
        self.play_btn = tk.Button(
            btn_row,
            text="ИГРАТЬ",
            font=("Segoe UI", 10, "bold"),
            bg="#22c55e",
            fg="#052e16",
            activebackground="#16a34a",
            relief="flat",
            padx=24,
            pady=6,
            state="disabled",
            command=self.launch_game,
        )
        self.play_btn.pack(side="left")

        tk.Button(
            btn_row,
            text="Закрыть",
            font=("Segoe UI", 9),
            bg="#374151",
            fg="#f9fafb",
            relief="flat",
            padx=16,
            pady=6,
            command=self.root.destroy,
        ).pack(side="right")

        self.engine_path: Path | None = None
        self.swf_path: Path | None = None

        threading.Thread(target=self.bootstrap, daemon=True).start()

    def log(self, text: str) -> None:
        def _append() -> None:
            self.log_box.configure(state="normal")
            self.log_box.insert("end", text + "\n")
            self.log_box.see("end")
            self.log_box.configure(state="disabled")

        self.root.after(0, _append)

    def set_status(self, text: str, color: str = "#38bdf8") -> None:
        self.root.after(0, lambda: (self.status_var.set(text), self.status_label.configure(fg=color)))

    def download_file(self, url: str, dest: Path, expected_sha256: str = "") -> None:
        self.log(f"[updater] Downloading {url}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        urllib.request.urlretrieve(url, dest)
        if expected_sha256:
            actual = sha256_file(dest)
            if actual.lower() != expected_sha256.lower():
                dest.unlink(missing_ok=True)
                raise ValueError(f"SHA-256 mismatch: {actual[:12]} != {expected_sha256[:12]}")

    def bootstrap(self) -> None:
        try:
            state = load_state()
            self.log(f"[updater] Local versions: GEM={state.get('engine_version')} | Game={state.get('game_version')}")
            with urllib.request.urlopen(MANIFEST_URL, timeout=10) as resp:
                manifest = json.loads(resp.read().decode("utf-8"))

            re_eng = manifest["engine"]
            if re_eng["version"] != state.get("engine_version") and re_eng.get("url"):
                self.set_status(f"Обновление GEM Engine → {re_eng['version']}...")
                eng_dir = DATA_DIR / "engine"
                eng_dir.mkdir(parents=True, exist_ok=True)
                if re_eng["url"].lower().endswith(".exe"):
                    self.download_file(re_eng["url"], eng_dir / "GEM.exe", re_eng.get("sha256", ""))
                else:
                    eng_zip = DATA_DIR / "downloads" / "engine.zip"
                    self.download_file(re_eng["url"], eng_zip, re_eng.get("sha256", ""))
                    if eng_dir.exists():
                        shutil.rmtree(eng_dir)
                    with zipfile.ZipFile(eng_zip, "r") as zf:
                        zf.extractall(eng_dir)
                state["engine_version"] = re_eng["version"]
                save_state(state)
                self.log(f"[updater] GEM Engine updated to {re_eng['version']}")

            re_game = manifest["game"]
            if re_game["version"] != state.get("game_version") and re_game.get("url"):
                self.set_status(f"Обновление игры → {re_game['version']}...")
                pkg = DATA_DIR / "downloads" / "game.w2r"
                self.download_file(re_game["url"], pkg, re_game.get("sha256", ""))
                game_dir = DATA_DIR / "game"
                if game_dir.exists():
                    shutil.rmtree(game_dir)
                with zipfile.ZipFile(pkg, "r") as zf:
                    zf.extractall(game_dir)
                state["game_version"] = re_game["version"]
                save_state(state)
                self.log(f"[updater] Game updated to {re_game['version']}")
        except Exception as exc:
            self.log(f"[updater] Offline / skipped: {exc}")

        lfg = find_lfg()
        if lfg is None:
            self.log("[license] ERROR: Valid LFG.bin not found in " + str(APP_DIR))
            self.set_status("Ошибка: не найден или повреждён LFG.bin", "#f87171")
            return
        self.log(f"[license] OK ({lfg})")

        self.engine_path = find_engine()
        self.swf_path = ensure_game_swf(self.log)
        if self.engine_path is None or self.swf_path is None:
            self.log(f"[error] GEM.exe={self.engine_path or 'missing'} | game.swf={self.swf_path or 'missing'}")
            self.set_status("Ошибка: отсутствуют файлы игры или GEM.exe", "#f87171")
            return

        self.set_status("Готово к запуску!", "#4ade80")
        self.log(f"[ready] {self.engine_path.name} -> {self.swf_path.name}")
        self.root.after(0, lambda: self.play_btn.configure(state="normal"))

    def launch_game(self) -> None:
        if not self.engine_path or not self.swf_path:
            return
        self.log(f"[launch] Starting {self.engine_path} ...")
        try:
            subprocess.Popen([str(self.engine_path), str(self.swf_path)], cwd=str(APP_DIR))
        except Exception as exc:
            self.log(f"[error] Failed to launch: {exc}")
            self.set_status("Ошибка запуска!", "#f87171")


def main() -> None:
    root = tk.Tk()
    LauncherApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
