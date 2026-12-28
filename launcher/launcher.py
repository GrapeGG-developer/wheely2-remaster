#!/usr/bin/env python3
"""Wheely Remastered Launcher v1.2.1 — Minimalist GUI, LFG.bin v2, auto-update & auto-launch."""
import hashlib
import hmac
import json
import platform
import shutil
import struct
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import scrolledtext
import urllib.request
import zipfile
from pathlib import Path

LAUNCHER_VERSION = "1.3.0"
LFG_MAGIC = b"GEMLFG\x01"
LFG_KEY = hashlib.sha256(b"GrapeScript-GEM-Engine-LFG-v2-Key").digest()
EXPECTED_LICENSE = b"Wheely Remasterd by GrapeScript Corporation, Powered By GEM Engine"

if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
else:
    APP_DIR = Path(__file__).resolve().parent

DATA_DIR = APP_DIR / "runtime"
STATE_FILE = DATA_DIR / "state.json"
MANIFEST_URL = (
    "https://raw.githubusercontent.com/GrapeGG-developer/wheely2-remaster/main/updater/manifest.json"
)


def _xor_stream(data: bytes, key: bytes) -> bytes:
    return bytes(b ^ key[i % len(key)] for i, b in enumerate(data))


def verify_lfg_blob(blob: bytes) -> bool:
    if len(blob) < len(LFG_MAGIC) + 2 + 32 or blob[: len(LFG_MAGIC)] != LFG_MAGIC:
        return False
    enc_len = struct.unpack("<H", blob[len(LFG_MAGIC) : len(LFG_MAGIC) + 2])[0]
    if len(blob) != len(LFG_MAGIC) + 2 + enc_len + 32:
        return False
    body = blob[: len(LFG_MAGIC) + 2 + enc_len]
    enc = blob[len(LFG_MAGIC) + 2 : len(LFG_MAGIC) + 2 + enc_len]
    mac = blob[len(LFG_MAGIC) + 2 + enc_len :]
    expected_mac = hmac.new(LFG_KEY, body, hashlib.sha256).digest()
    if not hmac.compare_digest(mac, expected_mac):
        return False
    return _xor_stream(enc, LFG_KEY) == EXPECTED_LICENSE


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
        if candidate.exists() and verify_lfg_blob(candidate.read_bytes()):
            return candidate
    return None


def ensure_game_swf(log) -> Path | None:
    swf = DATA_DIR / "game" / "game" / "game.swf"
    if not swf.exists():
        local_w2r = sorted(APP_DIR.glob("*.w2r"))
        if local_w2r:
            log(f"[game] Unpacking local package: {local_w2r[-1].name}")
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
        self.root.title(f"Wheely Remastered · v{LAUNCHER_VERSION}")
        self.root.geometry("660x440")
        self.root.resizable(False, False)
        self.root.configure(bg="#0a0f1c")

        # Top header
        header = tk.Frame(root, bg="#111827", padx=20, pady=14)
        header.pack(fill="x")
        title_row = tk.Frame(header, bg="#111827")
        title_row.pack(fill="x")
        tk.Label(
            title_row,
            text="WHEELY REMASTERED",
            font=("Segoe UI", 14, "bold"),
            fg="#f8fafc",
            bg="#111827",
        ).pack(side="left")
        tk.Label(
            title_row,
            text=f"Launcher v{LAUNCHER_VERSION}",
            font=("Consolas", 9),
            fg="#64748b",
            bg="#111827",
        ).pack(side="right")

        # Version badges row
        badges = tk.Frame(header, bg="#111827", pady=6)
        badges.pack(fill="x")
        self.gem_badge = tk.StringVar(value="GEM: —")
        self.game_badge = tk.StringVar(value="GAME: —")
        self.lic_badge = tk.StringVar(value="LFG v2: —")
        for var, color in (
            (self.gem_badge, "#38bdf8"),
            (self.game_badge, "#a78bfa"),
            (self.lic_badge, "#4ade80"),
        ):
            tk.Label(
                badges,
                textvariable=var,
                font=("Consolas", 9, "bold"),
                fg=color,
                bg="#1e293b",
                padx=8,
                pady=3,
            ).pack(side="left", padx=(0, 8))

        # Mode switcher: Legacy SWF vs Flash Ultra
        self.engine_mode = tk.StringVar(value="legacy_swf")
        mode_frame = tk.Frame(badges, bg="#111827")
        mode_frame.pack(side="right")
        for val, text in (("legacy_swf", "Legacy SWF"), ("flash_ultra", "Flash Ultra")):
            tk.Radiobutton(
                mode_frame,
                text=text,
                value=val,
                variable=self.engine_mode,
                indicatoron=False,
                font=("Segoe UI", 8, "bold"),
                bg="#1e293b",
                fg="#94a3b8",
                selectcolor="#0284c7",
                activebackground="#334155",
                activeforeground="#f8fafc",
                relief="flat",
                padx=10,
                pady=3,
            ).pack(side="left", padx=(4, 0))

        # Status line
        self.status_var = tk.StringVar(value="Инициализация...")
        self.status_label = tk.Label(
            root,
            textvariable=self.status_var,
            font=("Segoe UI", 10, "bold"),
            fg="#38bdf8",
            bg="#0a0f1c",
            anchor="w",
        )
        self.status_label.pack(fill="x", padx=20, pady=(12, 4))

        # Debug log
        self.log_box = scrolledtext.ScrolledText(
            root,
            height=14,
            bg="#060911",
            fg="#cbd5e1",
            font=("Consolas", 9),
            relief="flat",
            state="disabled",
            insertbackground="#38bdf8",
        )
        self.log_box.pack(fill="both", expand=True, padx=20, pady=4)

        # Footer controls
        footer = tk.Frame(root, bg="#0a0f1c", padx=20, pady=12)
        footer.pack(fill="x")
        self.auto_launch = tk.BooleanVar(value=True)
        tk.Checkbutton(
            footer,
            text="Автозапуск после проверки",
            variable=self.auto_launch,
            bg="#0a0f1c",
            fg="#94a3b8",
            selectcolor="#1e293b",
            activebackground="#0a0f1c",
            activeforeground="#f8fafc",
            font=("Segoe UI", 9),
        ).pack(side="left")

        tk.Button(
            footer,
            text="Закрыть",
            font=("Segoe UI", 9),
            bg="#1e293b",
            fg="#f8fafc",
            relief="flat",
            padx=16,
            pady=6,
            command=self.root.destroy,
        ).pack(side="right", padx=(8, 0))

        self.play_btn = tk.Button(
            footer,
            text="ИГРАТЬ",
            font=("Segoe UI", 9, "bold"),
            bg="#22c55e",
            fg="#052e16",
            activebackground="#16a34a",
            relief="flat",
            padx=24,
            pady=6,
            state="disabled",
            command=self.launch_game,
        )
        self.play_btn.pack(side="right")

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
        self.log(f"[updater] GET {url}")
        req = urllib.request.Request(url, method="HEAD")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                if resp.status != 200:
                    raise FileNotFoundError(f"Asset not ready yet (HTTP {resp.status})")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise FileNotFoundError(f"Asset not published yet (404), keeping current version") from exc
            raise
        dest.parent.mkdir(parents=True, exist_ok=True)
        urllib.request.urlretrieve(url, dest)
        digest = sha256_file(dest)
        self.log(f"[updater] Downloaded {dest.name} ({dest.stat().st_size / 1024 / 1024:.2f} MB) sha256={digest[:12]}…")
        if expected_sha256 and digest.lower() != expected_sha256.lower():
            dest.unlink(missing_ok=True)
            raise ValueError(f"SHA-256 mismatch: {digest[:12]} != {expected_sha256[:12]}")

    def bootstrap(self) -> None:
        self.log(f"[debug] OS: {platform.system()} {platform.release()} ({platform.machine()})")
        self.log(f"[debug] APP_DIR: {APP_DIR}")
        state = load_state()
        eng_cur = state.get("engine_version", "0.0.0")
        game_cur = state.get("game_version", "0.0.0")
        self.root.after(0, lambda: (self.gem_badge.set(f"GEM: {eng_cur}"), self.game_badge.set(f"GAME: {game_cur}")))

        try:
            self.set_status("Проверка обновлений...")
            with urllib.request.urlopen(MANIFEST_URL, timeout=10) as resp:
                manifest = json.loads(resp.read().decode("utf-8"))

            re_eng = manifest["engine"]
            if re_eng["version"] != eng_cur and re_eng.get("url"):
                self.set_status(f"Обновление GEM {eng_cur} → {re_eng['version']}...")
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
                self.log(f"[updater] GEM updated: {eng_cur} -> {re_eng['version']}")
                eng_cur = re_eng["version"]
                state["engine_version"] = eng_cur
                save_state(state)
                self.root.after(0, lambda v=eng_cur: self.gem_badge.set(f"GEM: {v}"))

            re_game = manifest["game"]
            if re_game["version"] != game_cur and re_game.get("url"):
                self.set_status(f"Обновление игры {game_cur} → {re_game['version']}...")
                pkg = DATA_DIR / "downloads" / "game.w2r"
                self.download_file(re_game["url"], pkg, re_game.get("sha256", ""))
                game_dir = DATA_DIR / "game"
                if game_dir.exists():
                    shutil.rmtree(game_dir)
                with zipfile.ZipFile(pkg, "r") as zf:
                    zf.extractall(game_dir)
                self.log(f"[updater] Game updated: {game_cur} -> {re_game['version']}")
                game_cur = re_game["version"]
                state["game_version"] = game_cur
                save_state(state)
                self.root.after(0, lambda v=game_cur: self.game_badge.set(f"GAME: {v}"))
        except Exception as exc:
            self.log(f"[updater] Skipped / offline: {exc}")

        lfg = find_lfg()
        if lfg is None:
            self.root.after(0, lambda: self.lic_badge.set("LFG v2: FAIL"))
            self.log(f"[license] ERROR: valid encrypted LFG.bin v2 missing in {APP_DIR}")
            self.set_status("Ошибка: не найден или повреждён LFG.bin v2", "#f87171")
            return
        self.root.after(0, lambda: self.lic_badge.set("LFG v2: OK"))
        self.log(f"[license] HMAC-SHA256 OK ({lfg})")

        self.engine_path = find_engine()
        self.swf_path = ensure_game_swf(self.log)
        if self.engine_path is None or self.swf_path is None:
            self.log(f"[error] GEM={self.engine_path or 'missing'} | SWF={self.swf_path or 'missing'}")
            self.set_status("Ошибка: отсутствуют файлы GEM.exe или game.swf", "#f87171")
            return

        self.set_status(f"Готово к запуску (GEM {eng_cur} · Game {game_cur})", "#4ade80")
        self.log(f"[ready] {self.engine_path} -> {self.swf_path}")
        self.root.after(0, lambda: self.play_btn.configure(state="normal"))
        if self.auto_launch.get():
            self.root.after(500, self.launch_game)

    def launch_game(self) -> None:
        if not self.engine_path or not self.swf_path:
            return
        mode = self.engine_mode.get()
        self.log(f"[launch] mode={mode} | exec: {self.engine_path.name} {self.swf_path.name}")
        try:
            subprocess.Popen([str(self.engine_path), str(self.swf_path)], cwd=str(APP_DIR))
        except Exception as exc:
            self.log(f"[error] Launch failed: {exc}")
            self.set_status("Ошибка запуска!", "#f87171")


def main() -> None:
    root = tk.Tk()
    LauncherApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
