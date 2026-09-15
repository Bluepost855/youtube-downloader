from __future__ import annotations

import os
import json
import queue
import re
import shutil
import sys
import threading
import tkinter as tk
from io import BytesIO
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from urllib.parse import parse_qs, quote, urlparse, urlunparse
from urllib.error import URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

try:
    from PIL import Image, ImageTk
except ImportError:
    Image = None
    ImageTk = None

try:
    from yt_dlp import YoutubeDL
except ImportError:
    YoutubeDL = None

try:
    import imageio_ffmpeg
except ImportError:
    imageio_ffmpeg = None

APP_DIR = Path(__file__).resolve().parent
APP_VERSION = "1.0"
HISTORY_FILE = APP_DIR / "history.json"
HISTORY_TEMP_FILE = APP_DIR / ".history.json.tmp"
MAX_HISTORY_BYTES = 2_000_000
MAX_THUMBNAIL_BYTES = 6_000_000
MEDIA_EXTENSIONS = {".mp3", ".mp4"}
YOUTUBE_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{6,80}$")
DOWNLOADED_NAME_PATTERN = re.compile(r"\[[A-Za-z0-9_-]{6,80}\]\.(?:mp3|mp4)$", re.IGNORECASE)
BUNDLED_VLC_DIR = APP_DIR / "vendor" / "vlc-3.0.23"
SYSTEM_VLC_DIR = Path(os.environ.get("PROGRAMFILES", "C:/Program Files")) / "VideoLAN" / "VLC"
VLC_DIR = BUNDLED_VLC_DIR if (BUNDLED_VLC_DIR / "plugins").is_dir() else SYSTEM_VLC_DIR
VLC_DLL_HANDLE = None
if hasattr(os, "add_dll_directory") and VLC_DIR.is_dir():
    try:
        os.environ["PYTHON_VLC_LIB_PATH"] = str(VLC_DIR / "libvlc.dll")
        os.environ["PYTHON_VLC_MODULE_PATH"] = str(VLC_DIR)
        os.environ["VLC_PLUGIN_PATH"] = str(VLC_DIR / "plugins")
        VLC_DLL_HANDLE = os.add_dll_directory(str(VLC_DIR))
    except OSError:
        VLC_DLL_HANDLE = None

try:
    import vlc
except (ImportError, OSError):
    vlc = None


DARK_COLORS = {
    "window": "#101010",
    "sidebar": "#171717",
    "panel": "#1c1c1c",
    "panel_alt": "#2b2b2b",
    "input": "#242424",
    "border": "#3a3a3a",
    "text": "#f5f5f5",
    "muted": "#a0a0a0",
    "accent": "#60cdff",
    "accent_hover": "#76d6ff",
    "accent_text": "#003548",
    "logo": "#ff3b4e",
    "blue": "#60cdff",
    "green": "#6ccb8e",
    "warning": "#f9c97c",
}

LIGHT_COLORS = {
    "window": "#f3f3f3",
    "sidebar": "#f9f9f9",
    "panel": "#ffffff",
    "panel_alt": "#eeeeee",
    "input": "#f7f7f7",
    "border": "#d8d8d8",
    "text": "#1b1b1b",
    "muted": "#606060",
    "accent": "#0067c0",
    "accent_hover": "#1975c5",
    "accent_text": "#ffffff",
    "logo": "#e93445",
    "blue": "#0067c0",
    "green": "#0f7b3e",
    "warning": "#9d5d00",
}

COLORS = DARK_COLORS.copy()

QUALITY_LIMITS = {
    "Mejor disponible": None,
    "Full HD · 1080p": 1080,
    "HD · 720p": 720,
    "Ligero · 480p": 480,
    "Datos mínimos · 360p": 360,
}


class DownloadCancelled(Exception):
    pass


def is_youtube_url(value: str) -> bool:
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 2048:
        return False
    try:
        parsed = urlparse(value.strip())
        port = parsed.port
    except (TypeError, ValueError):
        return False
    host = (parsed.hostname or "").lower()
    valid_host = host in {"youtu.be", "youtube.com"} or host.endswith(".youtube.com")
    valid_port = port is None or (parsed.scheme == "https" and port == 443) or (
        parsed.scheme == "http" and port == 80
    )
    return (
        parsed.scheme in {"http", "https"}
        and valid_host
        and valid_port
        and parsed.username is None
        and parsed.password is None
    )


def normalize_youtube_url(value: str) -> str | None:
    if not is_youtube_url(value):
        return None
    parsed = urlparse(value.strip())
    host = (parsed.hostname or "").lower()
    return urlunparse(("https", host, parsed.path or "/", "", parsed.query, ""))


def normalize_playlist_entry_url(value: object) -> str | None:
    text = str(value or "").strip()
    if YOUTUBE_ID_PATTERN.fullmatch(text):
        return f"https://www.youtube.com/watch?v={text}"
    return normalize_youtube_url(text)


def is_trusted_thumbnail_url(value: object) -> bool:
    try:
        parsed = urlparse(str(value or ""))
        port = parsed.port
    except (TypeError, ValueError):
        return False
    host = (parsed.hostname or "").lower()
    trusted_host = host == "ytimg.com" or host.endswith(".ytimg.com") or host == "ggpht.com" or host.endswith(
        ".ggpht.com"
    )
    return (
        parsed.scheme == "https"
        and trusted_host
        and port in {None, 443}
        and parsed.username is None
        and parsed.password is None
    )


def is_trusted_media_url(value: object) -> bool:
    try:
        parsed = urlparse(str(value or ""))
        port = parsed.port
    except (TypeError, ValueError):
        return False
    host = (parsed.hostname or "").lower()
    return (
        parsed.scheme == "https"
        and (host == "googlevideo.com" or host.endswith(".googlevideo.com"))
        and port in {None, 443}
        and parsed.username is None
        and parsed.password is None
    )


def is_managed_download_path(value: object) -> bool:
    try:
        path = Path(str(value or ""))
    except (TypeError, ValueError, OSError):
        return False
    return (
        path.is_absolute()
        and path.suffix.lower() in MEDIA_EXTENSIONS
        and DOWNLOADED_NAME_PATTERN.search(path.name) is not None
    )


class TrustedThumbnailRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not is_trusted_thumbnail_url(newurl):
            raise URLError("Redirección de miniatura no permitida")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


THUMBNAIL_OPENER = build_opener(TrustedThumbnailRedirectHandler())


def canonical_playlist_url(value: str) -> str:
    """Route watch/share URLs with a list id through YouTube's playlist extractor."""
    try:
        list_id = parse_qs(urlparse(value).query).get("list", [""])[0].strip()
    except (AttributeError, ValueError):
        return value
    return f"https://www.youtube.com/playlist?list={quote(list_id)}" if list_id else value


def friendly_youtube_error(error: object, playlist: bool, use_edge_session: bool) -> str:
    message = str(error)
    lowered = message.lower()
    if playlist and not use_edge_session and "playlist does not exist" in lowered:
        return (
            "YouTube no permite ver esta lista sin iniciar sesión. "
            "Si es tuya o tienes acceso, marca «Acceso privado (Edge)» e inténtalo de nuevo."
        )
    if use_edge_session and ("cookie" in lowered or "database" in lowered or "dpapi" in lowered):
        return (
            "No se pudo leer la sesión de Edge. Cierra todas las ventanas de Edge, "
            "abre de nuevo StreamGrab y vuelve a intentarlo."
        )
    return message


def safe_windows_folder(value: object, fallback: str = "Lista de YouTube") -> str:
    text = str(value or fallback).strip()
    cleaned = "".join("_" if char in '<>:"/\\|?*' or ord(char) < 32 else char for char in text)
    return cleaned.rstrip(" .")[:100] or fallback


def load_history_records() -> list[dict[str, str]]:
    try:
        if HISTORY_FILE.stat().st_size > MAX_HISTORY_BYTES:
            return []
        raw = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return []
    if not isinstance(raw, list):
        return []
    return [
        {"title": str(item["title"]), "mode": str(item["mode"]), "path": str(item["path"])}
        for item in raw
        if isinstance(item, dict)
        and all(item.get(key) for key in ("title", "mode", "path"))
        and len(str(item["title"])) <= 500
        and len(str(item["mode"])) <= 40
        and len(str(item["path"])) <= 32767
        and is_managed_download_path(item["path"])
    ][:100]


def find_node_executable() -> str | None:
    discovered = shutil.which("node")
    if discovered:
        return discovered
    bundled = (
        Path.home()
        / ".cache"
        / "codex-runtimes"
        / "codex-primary-runtime"
        / "dependencies"
        / "node"
        / "bin"
        / "node.exe"
    )
    return str(bundled) if bundled.is_file() else None


def format_duration(seconds: object) -> str:
    try:
        total = int(float(seconds))
    except (TypeError, ValueError):
        return "Duración desconocida"
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


class DownloaderApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("StreamGrab · YouTube Downloader")
        self.geometry("1180x760")
        self.minsize(1040, 700)
        self.configure(bg=COLORS["window"])

        initial_url = sys.argv[1] if len(sys.argv) > 1 and is_youtube_url(sys.argv[1]) else ""
        self.events: queue.Queue[tuple[str, object]] = queue.Queue()
        self.cancel_event = threading.Event()
        self.operation: str | None = None
        self.thumbnail_photo = None
        self.history_count = 0
        self.history_records: list[dict[str, str]] = load_history_records()
        self.history_items: dict[str, dict[str, str]] = {}
        self.downloaded_entry_ids: set[str] = set()
        self.current_preview: dict[str, object] | None = None
        self.analysis_job: str | None = None
        self.analyzed_url = ""
        self.is_dark = True
        self.vlc_instance = None
        self.vlc_player = None
        self.loaded_preview_url = None
        self.player_lock = threading.Lock()
        self.player_ready = threading.Event()
        self.player_error: str | None = None
        self.status_color = "green"

        self.url_var = tk.StringVar(value=initial_url)
        self.folder_var = tk.StringVar(value=str(Path.home() / "Downloads"))
        self.mode_var = tk.StringVar(value="Video MP4")
        self.quality_var = tk.StringVar(value="Mejor disponible")
        self.playlist_var = tk.BooleanVar(value=False)
        self.edge_session_var = tk.BooleanVar(value=False)
        self.open_folder_var = tk.BooleanVar(value=True)
        self.volume_var = tk.IntVar(value=75)
        self.status_var = tk.StringVar(value="LISTO")
        self.status_detail_var = tk.StringVar(
            value="Pega un enlace para analizarlo automáticamente."
        )
        self.preview_title_var = tk.StringVar(value="Aún no hay un video analizado")
        self.preview_meta_var = tk.StringVar(value="La miniatura y los datos aparecerán aquí.")
        self.progress_label_var = tk.StringVar(value="0%")

        self._configure_styles()
        self._build_layout()
        self._refresh_actions()
        self.after(100, self._drain_events)
        self.after(50, self._apply_windows_effects)
        threading.Thread(target=self._prewarm_player, daemon=True).start()
        if initial_url:
            self._schedule_analysis(450)
        self.protocol("WM_DELETE_WINDOW", self._close_app)

    def _configure_styles(self) -> None:
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(
            "Modern.TCombobox",
            fieldbackground=COLORS["input"],
            background=COLORS["panel_alt"],
            foreground=COLORS["text"],
            arrowcolor=COLORS["text"],
            bordercolor=COLORS["border"],
            lightcolor=COLORS["border"],
            darkcolor=COLORS["border"],
            padding=9,
            font=("Segoe UI", 10),
        )
        style.map(
            "Modern.TCombobox",
            fieldbackground=[("readonly", COLORS["input"])],
            foreground=[("readonly", COLORS["text"])],
            selectbackground=[("readonly", COLORS["input"])],
            selectforeground=[("readonly", COLORS["text"])],
        )
        style.configure(
            "Modern.Horizontal.TProgressbar",
            troughcolor=COLORS["input"],
            background=COLORS["accent"],
            bordercolor=COLORS["input"],
            lightcolor=COLORS["accent"],
            darkcolor=COLORS["accent"],
            thickness=6,
        )
        style.configure(
            "Fluent.Horizontal.TScale",
            background=COLORS["panel"],
            troughcolor=COLORS["input"],
            bordercolor=COLORS["panel"],
            lightcolor=COLORS["accent"],
            darkcolor=COLORS["accent"],
            sliderthickness=14,
        )
        style.configure(
            "Modern.Treeview",
            background=COLORS["panel"],
            fieldbackground=COLORS["panel"],
            foreground=COLORS["text"],
            rowheight=31,
            borderwidth=0,
            font=("Segoe UI", 9),
        )
        style.map(
            "Modern.Treeview",
            background=[("selected", COLORS["panel_alt"])],
            foreground=[("selected", COLORS["text"])],
        )
        style.configure(
            "Modern.Treeview.Heading",
            background=COLORS["panel_alt"],
            foreground=COLORS["muted"],
            borderwidth=0,
            relief="flat",
            font=("Segoe UI Semibold", 9),
        )
        style.map("Modern.Treeview.Heading", background=[("active", COLORS["panel_alt"])])
        style.configure(
            "Dark.TCheckbutton",
            background=COLORS["panel"],
            foreground=COLORS["text"],
            font=("Segoe UI", 9),
        )
        style.map(
            "Dark.TCheckbutton",
            background=[("active", COLORS["panel"])],
            foreground=[("disabled", COLORS["muted"])],
        )

    def _apply_windows_effects(self) -> None:
        if sys.platform != "win32":
            return
        try:
            import ctypes

            self.update_idletasks()
            client_hwnd = self.winfo_id()
            hwnd = ctypes.windll.user32.GetParent(client_hwnd) or client_hwnd
            dwmapi = ctypes.windll.dwmapi
            attributes = (
                (20, 1 if self.is_dark else 0),  # Barra de título clara u oscura.
                (33, 2),  # Esquinas redondeadas de Windows 11.
                (38, 2),  # Fondo Mica cuando está disponible.
            )
            for attribute, value in attributes:
                setting = ctypes.c_int(value)
                dwmapi.DwmSetWindowAttribute(
                    hwnd,
                    attribute,
                    ctypes.byref(setting),
                    ctypes.sizeof(setting),
                )
        except Exception:
            pass

    def _build_layout(self) -> None:
        self.columnconfigure(1, weight=1)
        self.rowconfigure(0, weight=1)
        self._build_sidebar()
        self._build_main()

    def _build_sidebar(self) -> None:
        sidebar = tk.Frame(self, bg=COLORS["sidebar"], width=218)
        sidebar.grid(row=0, column=0, sticky="nsew")
        sidebar.grid_propagate(False)

        brand = tk.Frame(sidebar, bg=COLORS["sidebar"])
        brand.pack(fill="x", padx=24, pady=(28, 30))
        logo = tk.Canvas(brand, width=44, height=44, bg=COLORS["sidebar"], highlightthickness=0)
        logo.pack(side="left")
        logo.create_rectangle(2, 2, 42, 42, fill=COLORS["logo"], outline="", width=0)
        logo.create_polygon(17, 13, 17, 31, 32, 22, fill="white", outline="")
        brand_text = tk.Frame(brand, bg=COLORS["sidebar"])
        brand_text.pack(side="left", padx=(11, 0))
        tk.Label(
            brand_text,
            text="StreamGrab",
            bg=COLORS["sidebar"],
            fg=COLORS["text"],
            font=("Segoe UI Semibold", 15),
        ).pack(anchor="w")
        self.status_pill = tk.Label(
            sidebar,
            textvariable=self.status_var,
            bg=COLORS["panel_alt"],
            fg=COLORS["green"],
            padx=12,
            pady=6,
            font=("Segoe UI Semibold", 8),
        )
        self.status_pill.pack(anchor="w", padx=24)

        tk.Label(
            sidebar,
            text="Pega un enlace y StreamGrab\nlo analizará automáticamente.",
            bg=COLORS["sidebar"],
            fg=COLORS["muted"],
            justify="left",
            font=("Segoe UI", 9),
        ).pack(anchor="w", padx=24, pady=(14, 0))

        tk.Frame(sidebar, bg=COLORS["sidebar"]).pack(fill="both", expand=True)
        info_card = tk.Frame(
            sidebar,
            bg=COLORS["panel"],
            highlightbackground=COLORS["border"],
            highlightthickness=1,
        )
        info_card.pack(fill="x", padx=18, pady=(0, 20))
        tk.Label(
            info_card,
            text="✓  Formatos universales",
            bg=COLORS["panel"],
            fg=COLORS["green"],
            font=("Segoe UI Semibold", 9),
        ).pack(anchor="w", padx=14, pady=(13, 4))
        tk.Label(
            info_card,
            text="MP4 · H.264 + AAC\nAudio · MP3 192 kbps",
            bg=COLORS["panel"],
            fg=COLORS["muted"],
            justify="left",
            font=("Segoe UI", 8),
        ).pack(anchor="w", padx=14, pady=(0, 13))
        self.theme_button = self._button(
            sidebar,
            "☀  Modo claro" if self.is_dark else "☾  Modo oscuro",
            self._toggle_theme,
            secondary=True,
        )
        self.theme_button.pack(fill="x", padx=18, pady=(0, 14))
        tk.Label(
            sidebar,
            text="Creado por Elias",
            bg=COLORS["sidebar"],
            fg=COLORS["muted"],
            font=("Segoe UI", 8),
        ).pack(anchor="w", padx=27)
        tk.Label(
            sidebar,
            text=f"Versión {APP_VERSION}",
            bg=COLORS["sidebar"],
            fg=COLORS["muted"],
            font=("Segoe UI", 8),
        ).pack(anchor="w", padx=27, pady=(2, 22))

    def _build_main(self) -> None:
        main = tk.Frame(self, bg=COLORS["window"])
        main.grid(row=0, column=1, sticky="nsew", padx=24, pady=24)
        main.columnconfigure(0, weight=11)
        main.columnconfigure(1, weight=10)
        main.rowconfigure(0, weight=1)

        left = tk.Frame(main, bg=COLORS["window"])
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        left.columnconfigure(0, weight=1)
        left.rowconfigure(0, weight=0)
        left.rowconfigure(1, weight=1)
        right = tk.Frame(main, bg=COLORS["window"])
        right.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        right.columnconfigure(0, weight=1)
        right.rowconfigure(0, weight=0)
        right.rowconfigure(1, weight=1)
        self._build_download_card(left)
        self._build_progress_card(left)
        self._build_preview_card(right)
        self._build_history_card(right)

    def _card(self, parent: tk.Widget, **grid_options: object) -> tk.Frame:
        card = tk.Frame(
            parent,
            bg=COLORS["panel"],
            highlightbackground=COLORS["border"],
            highlightthickness=1,
        )
        card.grid(**grid_options)
        return card

    def _section_heading(self, parent: tk.Widget, title: str, subtitle: str) -> None:
        tk.Label(
            parent,
            text=title,
            bg=COLORS["panel"],
            fg=COLORS["text"],
            font=("Segoe UI Semibold", 14),
        ).pack(anchor="w")
        tk.Label(
            parent,
            text=subtitle,
            bg=COLORS["panel"],
            fg=COLORS["muted"],
            font=("Segoe UI", 9),
        ).pack(anchor="w", pady=(2, 15))

    def _build_download_card(self, parent: tk.Frame) -> None:
        card = self._card(parent, row=0, column=0, sticky="ew")
        content = tk.Frame(card, bg=COLORS["panel"])
        content.pack(fill="both", padx=20, pady=18)
        self._section_heading(
            content,
            "Nueva descarga",
            "Videos, canciones y listas de reproducción.",
        )

        tk.Label(
            content,
            text="ENLACE",
            bg=COLORS["panel"],
            fg=COLORS["muted"],
            font=("Segoe UI Semibold", 8),
        ).pack(anchor="w", pady=(0, 6))
        url_row = tk.Frame(content, bg=COLORS["panel"])
        url_row.pack(fill="x")
        url_row.columnconfigure(0, weight=1)
        self.url_entry = tk.Entry(
            url_row,
            textvariable=self.url_var,
            bg=COLORS["input"],
            fg=COLORS["text"],
            insertbackground=COLORS["text"],
            selectbackground=COLORS["blue"],
            highlightbackground=COLORS["border"],
            highlightcolor=COLORS["accent"],
            highlightthickness=1,
            relief="flat",
            font=("Segoe UI", 10),
        )
        self.url_entry.grid(row=0, column=0, sticky="ew", ipady=11)
        self.url_entry.bind("<KeyRelease>", self._url_edited)
        self.url_entry.bind("<Control-v>", self._keyboard_paste, add="+")
        self.paste_button = self._button(url_row, "Pegar", self._paste_url, secondary=True, width=8)
        self.paste_button.grid(row=0, column=1, padx=(8, 0), sticky="ns")
        self.clear_button = self._button(url_row, "×", self._clear_url, secondary=True, width=3)
        self.clear_button.grid(row=0, column=2, padx=(6, 0), sticky="ns")

        options = tk.Frame(content, bg=COLORS["panel"])
        options.pack(fill="x", pady=(16, 0))
        options.columnconfigure(0, weight=1)
        options.columnconfigure(1, weight=1)
        self._field_label(options, "FORMATO", 0, 0)
        self._field_label(options, "CALIDAD", 0, 1, padx=(10, 0))
        self.mode_combo = ttk.Combobox(
            options,
            textvariable=self.mode_var,
            values=("Video MP4", "Audio MP3"),
            state="readonly",
            style="Modern.TCombobox",
        )
        self.mode_combo.grid(row=1, column=0, sticky="ew")
        self.mode_combo.bind("<<ComboboxSelected>>", self._mode_changed)
        self.quality_combo = ttk.Combobox(
            options,
            textvariable=self.quality_var,
            values=tuple(QUALITY_LIMITS),
            state="readonly",
            style="Modern.TCombobox",
        )
        self.quality_combo.grid(row=1, column=1, sticky="ew", padx=(10, 0))

        self._field_label(content, "CARPETA DE DESTINO", None, None, pady=(15, 6))
        folder_row = tk.Frame(content, bg=COLORS["panel"])
        folder_row.pack(fill="x")
        folder_row.columnconfigure(0, weight=1)
        self.folder_entry = tk.Entry(
            folder_row,
            textvariable=self.folder_var,
            bg=COLORS["input"],
            fg=COLORS["text"],
            insertbackground=COLORS["text"],
            highlightbackground=COLORS["border"],
            highlightcolor=COLORS["accent"],
            highlightthickness=1,
            relief="flat",
            font=("Segoe UI", 9),
        )
        self.folder_entry.grid(row=0, column=0, sticky="ew", ipady=10)
        self._button(folder_row, "Elegir…", self._choose_folder, secondary=True, width=9).grid(
            row=0, column=1, padx=(8, 0), sticky="ns"
        )
        self._button(folder_row, "Abrir", self._open_destination, secondary=True, width=7).grid(
            row=0, column=2, padx=(6, 0), sticky="ns"
        )

        toggles = tk.Frame(content, bg=COLORS["panel"])
        toggles.pack(fill="x", pady=(13, 15))
        self.playlist_check = ttk.Checkbutton(
            toggles,
            text="Descargar lista completa",
            variable=self.playlist_var,
            style="Dark.TCheckbutton",
            command=self._playlist_mode_changed,
        )
        self.playlist_check.pack(side="left")
        self.edge_session_check = ttk.Checkbutton(
            toggles,
            text="Acceso privado (Edge)",
            variable=self.edge_session_var,
            style="Dark.TCheckbutton",
            command=self._edge_session_changed,
        )
        self.edge_session_check.pack(side="left", padx=(14, 0))
        ttk.Checkbutton(
            toggles,
            text="Abrir carpeta al terminar",
            variable=self.open_folder_var,
            style="Dark.TCheckbutton",
        ).pack(side="right")

        actions = tk.Frame(content, bg=COLORS["panel"])
        actions.pack(fill="x")
        actions.columnconfigure(0, weight=3)
        actions.columnconfigure(1, weight=1)
        self.download_button = self._button(actions, "Descargar ahora  ↓", self._start_download)
        self.download_button.grid(row=0, column=0, sticky="ew")
        self.cancel_button = self._button(actions, "Cancelar", self._cancel_download, secondary=True)
        self.cancel_button.grid(row=0, column=1, sticky="ew", padx=(8, 0))

    def _build_progress_card(self, parent: tk.Frame) -> None:
        card = self._card(parent, row=1, column=0, sticky="nsew", pady=(16, 0))
        body = tk.Frame(card, bg=COLORS["panel"])
        body.pack(fill="x", padx=20, pady=16)
        top = tk.Frame(body, bg=COLORS["panel"])
        top.pack(fill="x")
        tk.Label(
            top,
            text="Actividad",
            bg=COLORS["panel"],
            fg=COLORS["text"],
            font=("Segoe UI Semibold", 11),
        ).pack(side="left")
        tk.Label(
            top,
            textvariable=self.progress_label_var,
            bg=COLORS["panel"],
            fg=COLORS["accent"],
            font=("Segoe UI Semibold", 10),
        ).pack(side="right")
        tk.Label(
            body,
            textvariable=self.status_detail_var,
            bg=COLORS["panel"],
            fg=COLORS["muted"],
            anchor="w",
            justify="left",
            wraplength=510,
            font=("Segoe UI", 9),
        ).pack(fill="x", pady=(5, 10))
        self.progress = ttk.Progressbar(
            body,
            maximum=100,
            value=0,
            style="Modern.Horizontal.TProgressbar",
        )
        self.progress.pack(fill="x")

    def _build_preview_card(self, parent: tk.Frame) -> None:
        card = self._card(parent, row=0, column=0, sticky="ew")
        body = tk.Frame(card, bg=COLORS["panel"])
        body.pack(fill="both", expand=True, padx=18, pady=18)
        self._section_heading(body, "Vista previa", "Reproduce el video sin salir de StreamGrab.")

        self.media_surface = tk.Frame(body, bg="#000000", height=195)
        self.media_surface.pack(fill="x")
        self.media_surface.pack_propagate(False)
        self.thumbnail_label = tk.Label(
            self.media_surface,
            text="▶\n\nPEGA UN ENLACE",
            bg=COLORS["input"],
            fg=COLORS["muted"],
            font=("Segoe UI Semibold", 10),
        )
        self.thumbnail_label.pack(fill="both", expand=True)
        self.player_canvas = tk.Canvas(
            self.media_surface,
            bg="#000000",
            highlightthickness=0,
        )

        controls = tk.Frame(body, bg=COLORS["panel"])
        controls.pack(fill="x", pady=(10, 0))
        self.play_button = self._button(controls, "▶  Reproducir", self._toggle_preview, secondary=True)
        self.play_button.pack(side="left")
        self.stop_button = self._button(controls, "■", self._stop_preview, secondary=True, width=3)
        self.stop_button.pack(side="left", padx=(6, 0))
        tk.Label(
            controls,
            text="Vol.",
            bg=COLORS["panel"],
            fg=COLORS["muted"],
            font=("Segoe UI", 8),
        ).pack(side="left", padx=(14, 4))
        self.volume_scale = ttk.Scale(
            controls,
            from_=0,
            to=100,
            orient="horizontal",
            variable=self.volume_var,
            command=self._set_player_volume,
            length=105,
            style="Fluent.Horizontal.TScale",
        )
        self.volume_scale.pack(side="left")

        tk.Label(
            body,
            textvariable=self.preview_title_var,
            bg=COLORS["panel"],
            fg=COLORS["text"],
            wraplength=350,
            justify="left",
            font=("Segoe UI Semibold", 11),
        ).pack(anchor="w", pady=(13, 4))
        tk.Label(
            body,
            textvariable=self.preview_meta_var,
            bg=COLORS["panel"],
            fg=COLORS["muted"],
            wraplength=350,
            justify="left",
            font=("Segoe UI", 9),
        ).pack(anchor="w")

        player_ready = bool(self.current_preview and self.current_preview.get("preview_url"))
        self.play_button.configure(state="normal" if player_ready else "disabled")
        self.stop_button.configure(state="disabled")

    def _build_history_card(self, parent: tk.Frame) -> None:
        card = self._card(parent, row=1, column=0, sticky="nsew", pady=(16, 0))
        body = tk.Frame(card, bg=COLORS["panel"])
        body.pack(fill="both", expand=True, padx=18, pady=16)
        title_row = tk.Frame(body, bg=COLORS["panel"])
        title_row.pack(fill="x", pady=(0, 10))
        tk.Label(
            title_row,
            text="Descargas recientes",
            bg=COLORS["panel"],
            fg=COLORS["text"],
            font=("Segoe UI Semibold", 11),
        ).pack(side="left")
        self.history_badge = tk.Label(
            title_row,
            text="0",
            bg=COLORS["panel_alt"],
            fg=COLORS["muted"],
            padx=8,
            pady=2,
            font=("Segoe UI Semibold", 8),
        )
        self.history_badge.pack(side="right")
        history_list = tk.Frame(body, bg=COLORS["panel"])
        self.history = ttk.Treeview(
            history_list,
            columns=("type", "status", "delete"),
            show="tree headings",
            height=5,
            selectmode="extended",
            style="Modern.Treeview",
        )
        self.history.heading("#0", text="Archivo")
        self.history.heading("type", text="Formato")
        self.history.heading("status", text="Estado")
        self.history.heading("delete", text="")
        self.history.column("#0", width=160, minwidth=110)
        self.history.column("type", width=58, anchor="center", stretch=False)
        self.history.column("status", width=66, anchor="center", stretch=False)
        self.history.column("delete", width=38, anchor="center", stretch=False)
        history_scrollbar = ttk.Scrollbar(
            history_list,
            orient="vertical",
            command=self.history.yview,
        )
        self.history.configure(yscrollcommand=history_scrollbar.set)
        self.history.pack(side="left", fill="both", expand=True)
        history_scrollbar.pack(side="right", fill="y")
        self.history.bind("<ButtonRelease-1>", self._history_clicked)

        history_actions = tk.Frame(body, bg=COLORS["panel"])
        history_actions.pack(side="bottom", fill="x", pady=(10, 0))
        self._button(
            history_actions,
            "Seleccionar todo",
            self._select_all_history,
            secondary=True,
        ).pack(side="left")
        self._button(
            history_actions,
            "Eliminar todo",
            self._delete_all_history,
            secondary=True,
        ).pack(side="right")
        self._button(
            history_actions,
            "🗑  Selección",
            self._delete_selected_history,
            secondary=True,
        ).pack(side="right", padx=(0, 6))
        history_list.pack(side="top", fill="both", expand=True)

    def _field_label(
        self,
        parent: tk.Widget,
        text: str,
        row: int | None,
        column: int | None,
        **options: object,
    ) -> None:
        label = tk.Label(
            parent,
            text=text,
            bg=COLORS["panel"],
            fg=COLORS["muted"],
            font=("Segoe UI Semibold", 8),
        )
        if row is None:
            label.pack(anchor="w", **options)
        else:
            label.grid(row=row, column=column, sticky="w", **options)

    def _button(
        self,
        parent: tk.Widget,
        text: str,
        command: object,
        secondary: bool = False,
        width: int | None = None,
    ) -> tk.Button:
        background = COLORS["panel_alt"] if secondary else COLORS["accent"]
        active = COLORS["border"] if secondary else COLORS["accent_hover"]
        foreground = COLORS["text"] if secondary else COLORS["accent_text"]
        return tk.Button(
            parent,
            text=text,
            command=command,
            width=width,
            bg=background,
            fg=foreground,
            activebackground=active,
            activeforeground=foreground,
            disabledforeground="#607089",
            relief="flat",
            bd=0,
            cursor="hand2",
            padx=13,
            pady=9,
            font=("Segoe UI Semibold", 9),
        )

    def _paste_url(self) -> None:
        try:
            value = self.clipboard_get().strip()
        except tk.TclError:
            messagebox.showinfo("Portapapeles vacío", "No hay texto para pegar.")
            return
        self.url_var.set(value)
        self._refresh_actions()
        self._schedule_analysis(100)

    def _keyboard_paste(self, _event: object = None) -> None:
        self.after(100, lambda: self._schedule_analysis(50))

    def _url_edited(self, _event: object = None) -> None:
        self._refresh_actions()
        value = self.url_var.get().strip()
        if is_youtube_url(value) and value != self.analyzed_url:
            self._schedule_analysis(650)

    def _schedule_analysis(self, delay: int = 250) -> None:
        if self.analysis_job is not None:
            try:
                self.after_cancel(self.analysis_job)
            except (ValueError, tk.TclError):
                pass
        self.analysis_job = self.after(delay, self._start_analysis)

    def _clear_url(self) -> None:
        if self.analysis_job is not None:
            try:
                self.after_cancel(self.analysis_job)
            except (ValueError, tk.TclError):
                pass
            self.analysis_job = None
        self._stop_preview()
        self.url_var.set("")
        self.analyzed_url = ""
        self.current_preview = None
        self._update_download_button_text()
        self.preview_title_var.set("Aún no hay un video analizado")
        self.preview_meta_var.set("La miniatura y los datos aparecerán aquí.")
        self.thumbnail_photo = None
        self.thumbnail_label.configure(image="", text="▶\n\nPEGA UN ENLACE")
        self.play_button.configure(state="disabled")
        self.status_detail_var.set("Pega un enlace para ver sus detalles antes de descargar.")
        self._set_status("LISTO", "green")
        self._refresh_actions()
        self.url_entry.focus_set()

    def _choose_folder(self) -> None:
        selected = filedialog.askdirectory(
            title="Elige la carpeta de destino",
            initialdir=self.folder_var.get() or str(Path.home()),
        )
        if selected:
            self.folder_var.set(selected)

    def _open_destination(self) -> None:
        folder = Path(self.folder_var.get().strip() or Path.home() / "Downloads")
        try:
            folder.mkdir(parents=True, exist_ok=True)
            os.startfile(folder)
        except OSError as error:
            messagebox.showerror("No se pudo abrir la carpeta", str(error))

    def _mode_changed(self, _event: object = None) -> None:
        audio_mode = self.mode_var.get() == "Audio MP3"
        self.quality_combo.configure(state="disabled" if audio_mode else "readonly")

    def _playlist_mode_changed(self) -> None:
        if not self.playlist_var.get():
            self.edge_session_var.set(False)
        self._update_download_button_text()
        self._refresh_actions()
        if self.operation is not None:
            return
        url = self.url_var.get().strip()
        if is_youtube_url(url):
            self.analyzed_url = ""
            self._set_status("ANALIZANDO LISTA" if self.playlist_var.get() else "ANALIZANDO", "blue")
            self.status_detail_var.set(
                "Leyendo la lista y preparando todos sus elementos…"
                if self.playlist_var.get()
                else "Preparando únicamente el video seleccionado…"
            )
            self._schedule_analysis(80)

    def _edge_session_changed(self) -> None:
        if self.operation is not None or not self.playlist_var.get():
            return
        url = self.url_var.get().strip()
        if is_youtube_url(url):
            self.analyzed_url = ""
            self._set_status("ANALIZANDO LISTA", "blue")
            self.status_detail_var.set(
                "Consultando la lista privada con tu sesión local de Edge…"
                if self.edge_session_var.get()
                else "Consultando la lista sin usar la sesión del navegador…"
            )
            self._schedule_analysis(80)

    def _update_download_button_text(self) -> None:
        playlist_count = int(
            self.current_preview.get("playlist_count") or 0
            if self.current_preview
            else 0
        )
        if self.playlist_var.get():
            label = f"Descargar lista ({playlist_count})  ↓" if playlist_count else "Descargar lista completa  ↓"
        else:
            label = "Descargar video seleccionado  ↓" if playlist_count else "Descargar ahora  ↓"
        self.download_button.configure(text=label)

    def _refresh_actions(self) -> None:
        valid = is_youtube_url(self.url_var.get())
        idle = self.operation is None
        normal = "normal" if valid and idle else "disabled"
        self.download_button.configure(state=normal)
        self.cancel_button.configure(state="normal" if self.operation == "download" else "disabled")
        if hasattr(self, "edge_session_check"):
            self.edge_session_check.configure(
                state="normal" if idle and self.playlist_var.get() else "disabled"
            )

    def _set_status(self, text: str, color: str) -> None:
        self.status_var.set(text)
        self.status_color = color
        self.status_pill.configure(fg=COLORS[color])

    def _set_operation(self, value: str | None) -> None:
        self.operation = value
        self._refresh_actions()

    def _validate_request(self) -> tuple[str, str] | None:
        url = self.url_var.get().strip()
        folder = self.folder_var.get().strip()
        if not is_youtube_url(url):
            messagebox.showerror("Enlace no válido", "Pega un enlace válido de youtube.com o youtu.be.")
            return None
        if not folder:
            messagebox.showerror("Falta la carpeta", "Elige una carpeta de destino.")
            return None
        if YoutubeDL is None:
            messagebox.showerror("Falta yt-dlp", "Ejecuta requirements.txt para instalar las dependencias.")
            return None
        return url, folder

    def _base_options(self, use_edge_session: bool = False) -> dict[str, object]:
        options: dict[str, object] = {
            "windowsfilenames": True,
            "quiet": True,
            "no_warnings": True,
        }
        if use_edge_session:
            # yt-dlp reads the active Edge profile locally; it does not create a cookie file.
            options["cookiesfrombrowser"] = ("edge",)
        if imageio_ffmpeg is not None:
            options["ffmpeg_location"] = imageio_ffmpeg.get_ffmpeg_exe()
        node_executable = find_node_executable()
        if node_executable:
            options["js_runtimes"] = {"node": {"path": node_executable}}
        return options

    def _start_analysis(self) -> None:
        self.analysis_job = None
        url = self.url_var.get().strip()
        if not is_youtube_url(url) or self.operation is not None or url == self.analyzed_url:
            return
        if YoutubeDL is None:
            messagebox.showerror("Falta yt-dlp", "Ejecuta requirements.txt para instalar las dependencias.")
            return
        self._stop_preview()
        self.play_button.configure(state="disabled")
        self._set_operation("analysis")
        self._set_status("ANALIZANDO", "blue")
        self.status_detail_var.set("Consultando título, canal, duración y miniatura…")
        self.progress.configure(mode="indeterminate", value=0)
        self.progress_label_var.set("•••")
        self.progress.start(12)
        threading.Thread(
            target=self._analysis_worker,
            args=(
                url,
                self.playlist_var.get(),
                self.playlist_var.get() and self.edge_session_var.get(),
            ),
            daemon=True,
        ).start()

    def _analysis_worker(self, url: str, playlist: bool, use_edge_session: bool = False) -> None:
        try:
            canonical_url = canonical_playlist_url(url)
            is_playlist_request = (
                playlist
                or canonical_url != url
                or urlparse(url).path.rstrip("/").endswith("/playlist")
            )
            extraction_url = canonical_url if is_playlist_request else url
            options = self._base_options(use_edge_session)
            options["noplaylist"] = not is_playlist_request
            if is_playlist_request:
                options["extract_flat"] = "in_playlist"
            with YoutubeDL(options) as downloader:
                info = downloader.extract_info(extraction_url, download=False)
            playlist_title = ""
            playlist_count = 0
            if isinstance(info, dict) and info.get("entries"):
                entries = [entry for entry in info.get("entries", []) if entry]
                playlist_count = int(info.get("playlist_count") or len(entries))
                playlist_title = str(info.get("title") or info.get("playlist_title") or "Lista")
                selected = None
                detail_options = self._base_options(use_edge_session)
                detail_options["noplaylist"] = True
                for candidate in entries[:25]:
                    if not isinstance(candidate, dict):
                        continue
                    if candidate.get("availability") in {"private", "premium_only", "subscriber_only"}:
                        continue
                    selected_url = normalize_playlist_entry_url(
                        candidate.get("webpage_url") or candidate.get("url") or candidate.get("id")
                    )
                    if not selected_url:
                        continue
                    try:
                        with YoutubeDL(detail_options) as downloader:
                            candidate_info = downloader.extract_info(str(selected_url), download=False)
                        if isinstance(candidate_info, dict):
                            selected = candidate_info
                            break
                    except Exception:
                        continue
                if selected is None:
                    selected = entries[0] if entries else info
            else:
                selected = info
            if not isinstance(selected, dict):
                raise RuntimeError("YouTube no devolvió información del contenido.")

            progressive_formats = [
                item
                for item in selected.get("formats", [])
                if isinstance(item, dict)
                and is_trusted_media_url(item.get("url"))
                and item.get("ext") == "mp4"
                and str(item.get("vcodec") or "").startswith("avc1")
                and str(item.get("acodec") or "").startswith("mp4a")
            ]
            preferred_formats = [
                item for item in progressive_formats if int(item.get("height") or 0) <= 720
            ]
            preview_format = max(
                preferred_formats or progressive_formats,
                key=lambda item: int(item.get("height") or 0),
                default=None,
            )
            preview_audio = None
            if preview_format is None:
                video_formats = [
                    item
                    for item in selected.get("formats", [])
                    if isinstance(item, dict)
                    and is_trusted_media_url(item.get("url"))
                    and str(item.get("vcodec") or "").startswith("avc1")
                    and item.get("acodec") == "none"
                    and int(item.get("height") or 0) <= 720
                ]
                audio_formats = [
                    item
                    for item in selected.get("formats", [])
                    if isinstance(item, dict)
                    and is_trusted_media_url(item.get("url"))
                    and item.get("vcodec") == "none"
                    and str(item.get("acodec") or "").startswith("mp4a")
                ]
                preview_format = max(
                    video_formats,
                    key=lambda item: int(item.get("height") or 0),
                    default=None,
                )
                preview_audio = max(
                    audio_formats,
                    key=lambda item: float(item.get("abr") or item.get("tbr") or 0),
                    default=None,
                )

            thumbnail_data = None
            thumbnail_url = selected.get("thumbnail")
            if is_trusted_thumbnail_url(thumbnail_url):
                try:
                    request = Request(str(thumbnail_url), headers={"User-Agent": "Mozilla/5.0"})
                    with THUMBNAIL_OPENER.open(request, timeout=12) as response:
                        content_type = str(response.headers.get("Content-Type") or "").lower()
                        content_length = int(response.headers.get("Content-Length") or 0)
                        if not is_trusted_thumbnail_url(response.geturl()):
                            raise ValueError("Redirección de miniatura no permitida")
                        if not content_type.startswith("image/"):
                            raise ValueError("El recurso recibido no es una imagen")
                        if content_length > MAX_THUMBNAIL_BYTES:
                            raise ValueError("La miniatura supera el límite permitido")
                        received = response.read(MAX_THUMBNAIL_BYTES + 1)
                        if len(received) > MAX_THUMBNAIL_BYTES:
                            raise ValueError("La miniatura supera el límite permitido")
                        thumbnail_data = received
                except Exception:
                    thumbnail_data = None
            payload = {
                "title": selected.get("title") or "Video sin título",
                "channel": selected.get("channel") or selected.get("uploader") or "Canal desconocido",
                "duration": format_duration(selected.get("duration")),
                "thumbnail": thumbnail_data,
                "playlist_count": playlist_count,
                "playlist_title": playlist_title,
                "preview_url": preview_format.get("url") if preview_format else None,
                "preview_audio_url": preview_audio.get("url") if preview_audio else None,
                "preview_headers": preview_format.get("http_headers", {}) if preview_format else {},
                "source_url": url,
            }
            self.events.put(("metadata", payload))
        except Exception as error:
            message = friendly_youtube_error(error, playlist, use_edge_session)
            self.events.put(("error", {"operation": "analysis", "message": message}))

    def _show_thumbnail(self, data: bytes | None) -> None:
        if not data or Image is None or ImageTk is None:
            self.thumbnail_label.configure(image="", text="▶\n\nVISTA PREVIA DISPONIBLE")
            return
        try:
            image = Image.open(BytesIO(data)).convert("RGB")
            image.thumbnail((380, 205), Image.Resampling.LANCZOS)
            self.thumbnail_photo = ImageTk.PhotoImage(image)
            self.thumbnail_label.configure(image=self.thumbnail_photo, text="")
        except Exception:
            self.thumbnail_label.configure(image="", text="▶\n\nVISTA PREVIA DISPONIBLE")

    def _prewarm_player(self) -> None:
        if vlc is None:
            self.player_error = "No se pudo cargar el motor de reproducción."
            self.player_ready.set()
            return
        try:
            with self.player_lock:
                if self.vlc_instance is None:
                    self.vlc_instance = vlc.Instance("--quiet", "--no-video-title-show")
                if self.vlc_instance is None:
                    raise RuntimeError("VLC no pudo iniciar sus módulos de reproducción")
                if self.vlc_player is None:
                    self.vlc_player = self.vlc_instance.media_player_new()
        except Exception as error:
            self.player_error = str(error)
        finally:
            self.player_ready.set()

    def _play_when_ready(self) -> None:
        if not self.player_ready.is_set():
            self.after(60, self._play_when_ready)
            return
        self.play_button.configure(text="▶  Reproducir", state="normal")
        self._toggle_preview()

    def _toggle_preview(self) -> None:
        preview_url = self.current_preview.get("preview_url") if self.current_preview else None
        if not preview_url:
            messagebox.showinfo(
                "Vista previa no disponible",
                "Este video no ofrece una transmisión compatible con el reproductor integrado.",
            )
            return
        if vlc is None:
            messagebox.showerror(
                "Falta el reproductor integrado",
                "No se pudo cargar VLC. Verifica que VLC y python-vlc estén instalados.",
            )
            return

        if not self.player_ready.is_set():
            self.play_button.configure(text="Preparando…", state="disabled")
            self.after(60, self._play_when_ready)
            return
        if self.player_error:
            messagebox.showerror("No se pudo reproducir", self.player_error)
            return

        try:
            if self.vlc_instance is None:
                self.vlc_instance = vlc.Instance("--quiet", "--no-video-title-show")
                if self.vlc_instance is None:
                    raise RuntimeError("VLC no pudo iniciar sus módulos de reproducción")
            if self.vlc_player is None:
                self.vlc_player = self.vlc_instance.media_player_new()
            if self.loaded_preview_url != preview_url:
                media = self.vlc_instance.media_new(str(preview_url))
                headers = self.current_preview.get("preview_headers", {})
                if isinstance(headers, dict) and headers.get("User-Agent"):
                    media.add_option(f":http-user-agent={headers['User-Agent']}")
                preview_audio_url = self.current_preview.get("preview_audio_url")
                if preview_audio_url:
                    media.add_option(f":input-slave={preview_audio_url}")
                self.vlc_player.set_media(media)
                self.loaded_preview_url = preview_url

            self.player_canvas.pack(fill="both", expand=True)
            self.thumbnail_label.pack_forget()
            self.player_canvas.update_idletasks()
            self.vlc_player.set_hwnd(self.player_canvas.winfo_id())
            self.vlc_player.audio_set_volume(self.volume_var.get())

            if self.vlc_player.is_playing():
                self.vlc_player.pause()
                self.play_button.configure(text="▶  Reproducir")
            else:
                self.vlc_player.play()
                self.play_button.configure(text="Ⅱ  Pausar")
                self.stop_button.configure(state="normal")
        except Exception as error:
            messagebox.showerror("No se pudo reproducir", str(error))
            if self.vlc_player is not None:
                try:
                    self.vlc_player.release()
                except Exception:
                    pass
                self.vlc_player = None
            self.loaded_preview_url = None
            self._stop_preview()

    def _stop_preview(self) -> None:
        if self.vlc_player is not None:
            try:
                self.vlc_player.stop()
            except Exception:
                pass
        if hasattr(self, "player_canvas"):
            self.player_canvas.pack_forget()
        if hasattr(self, "thumbnail_label") and not self.thumbnail_label.winfo_manager():
            self.thumbnail_label.pack(fill="both", expand=True)
        if hasattr(self, "play_button"):
            self.play_button.configure(text="▶  Reproducir")
        if hasattr(self, "stop_button"):
            self.stop_button.configure(state="disabled")

    def _set_player_volume(self, value: object) -> None:
        if self.vlc_player is not None:
            try:
                self.vlc_player.audio_set_volume(int(float(value)))
            except (TypeError, ValueError):
                pass

    def _toggle_theme(self) -> None:
        progress_value = float(self.progress["value"]) if hasattr(self, "progress") else 0
        self._stop_preview()
        self.is_dark = not self.is_dark
        COLORS.clear()
        COLORS.update(DARK_COLORS if self.is_dark else LIGHT_COLORS)
        for child in self.winfo_children():
            child.destroy()
        self.configure(bg=COLORS["window"])
        self._configure_styles()
        self._build_layout()
        self.after(20, self._apply_windows_effects)
        self.progress.configure(value=progress_value)
        self.status_pill.configure(fg=COLORS[self.status_color])
        if self.current_preview:
            self._render_preview(self.current_preview)
        self._restore_history()
        self._refresh_actions()

    def _render_preview(self, payload: dict[str, object]) -> None:
        playlist_count = int(payload.get("playlist_count") or 0)
        self.preview_title_var.set(str(payload.get("title")))
        metadata = f"{payload.get('channel')}  •  {payload.get('duration')}"
        if playlist_count:
            playlist_title = str(payload.get("playlist_title") or "Lista")
            metadata += f"\n♫ {playlist_title}  •  {playlist_count} elementos"
        self.preview_meta_var.set(metadata)
        thumbnail = payload.get("thumbnail")
        self._show_thumbnail(thumbnail if isinstance(thumbnail, bytes) else None)
        self.play_button.configure(state="normal" if payload.get("preview_url") else "disabled")
        self._update_download_button_text()

    def _restore_history(self) -> None:
        self.history_count = len(self.history_records)
        self.history_items = {}
        self.history_badge.configure(
            text=str(self.history_count),
            fg=COLORS["green"] if self.history_count else COLORS["muted"],
        )
        for record in self.history_records:
            self._insert_history_record(record, "end")

    def _save_history_records(self) -> None:
        try:
            HISTORY_TEMP_FILE.write_text(
                json.dumps(self.history_records, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(HISTORY_TEMP_FILE, HISTORY_FILE)
        except OSError:
            try:
                HISTORY_TEMP_FILE.unlink(missing_ok=True)
            except OSError:
                pass

    def _insert_history_record(self, record: dict[str, str], position: object) -> None:
        title = record.get("title", "Descarga")
        short_title = title if len(title) <= 38 else f"{title[:35]}…"
        item_id = self.history.insert(
            "",
            position,
            text=short_title,
            values=("MP3" if "MP3" in record.get("mode", "") else "MP4", "✓ Listo", "🗑"),
        )
        self.history_items[item_id] = record

    def _history_clicked(self, event: tk.Event) -> None:
        item_id = self.history.identify_row(event.y)
        column = self.history.identify_column(event.x)
        if item_id and column == "#3":
            self.history.selection_set(item_id)
            self._delete_history_rows((item_id,))

    def _select_all_history(self) -> None:
        items = self.history.get_children()
        if items:
            self.history.selection_set(items)

    def _delete_selected_history(self) -> None:
        items = self.history.selection()
        if not items:
            messagebox.showinfo("Sin selección", "Selecciona una o varias descargas para eliminarlas.")
            return
        self._delete_history_rows(items)

    def _delete_all_history(self) -> None:
        items = self.history.get_children()
        if not items:
            return
        self._delete_history_rows(items)

    def _delete_history_rows(self, item_ids: tuple[str, ...]) -> None:
        records = [self.history_items[item_id] for item_id in item_ids if item_id in self.history_items]
        if not records:
            return
        count = len(records)
        if not messagebox.askyesno(
            "Eliminar archivos",
            f"¿Quieres eliminar {count} archivo{'s' if count != 1 else ''} del disco?",
            icon="warning",
        ):
            return

        failed: list[str] = []
        deleted_paths: set[str] = set()
        for record in records:
            path_text = record.get("path", "")
            try:
                if not is_managed_download_path(path_text):
                    raise OSError("La ruta no pertenece a una descarga administrada por StreamGrab")
                path = Path(path_text).resolve()
                if path.is_symlink():
                    raise OSError("No se eliminan enlaces simbólicos")
                if path.is_file():
                    path.unlink()
                deleted_paths.add(str(path))
            except OSError:
                failed.append(record.get("title", path_text))

        if deleted_paths:
            self.history_records = [
                record
                for record in self.history_records
                if str(Path(record.get("path", "")).resolve()) not in deleted_paths
            ]
        for item_id in item_ids:
            record = self.history_items.get(item_id)
            if record and record.get("title") not in failed:
                self.history.delete(item_id)
                self.history_items.pop(item_id, None)
        self.history_count = len(self.history_records)
        self.history_badge.configure(
            text=str(self.history_count),
            fg=COLORS["green"] if self.history_count else COLORS["muted"],
        )
        self._save_history_records()
        if failed:
            messagebox.showwarning(
                "Algunos archivos no se eliminaron",
                "Cierra cualquier reproductor que esté usando esos archivos e inténtalo de nuevo.",
            )

    def _close_app(self) -> None:
        self._stop_preview()
        if self.vlc_player is not None:
            try:
                self.vlc_player.release()
            except Exception:
                pass
        if self.vlc_instance is not None:
            try:
                self.vlc_instance.release()
            except Exception:
                pass
        self.destroy()

    def _start_download(self) -> None:
        request = self._validate_request()
        if request is None:
            return
        url, folder = request
        try:
            Path(folder).mkdir(parents=True, exist_ok=True)
        except OSError as error:
            messagebox.showerror("No se pudo usar la carpeta", str(error))
            return
        self.cancel_event.clear()
        self.downloaded_entry_ids.clear()
        self.progress.stop()
        self.progress.configure(mode="determinate", value=0)
        self.progress_label_var.set("0%")
        self._set_operation("download")
        self._set_status("DESCARGANDO", "accent")
        self.status_detail_var.set(
            "Preparando todos los elementos de la lista…"
            if self.playlist_var.get()
            else "Preparando los formatos y la conexión…"
        )
        threading.Thread(
            target=self._download_worker,
            args=(
                url,
                folder,
                self.mode_var.get(),
                self.quality_var.get(),
                self.playlist_var.get(),
                self.playlist_var.get() and self.edge_session_var.get(),
            ),
            daemon=True,
        ).start()

    def _download_options(
        self,
        output_template: str,
        mode: str,
        quality: str,
        progress_hook: object,
        use_edge_session: bool = False,
    ) -> dict[str, object]:
        options = self._base_options(use_edge_session)
        options.update(
            {
                "outtmpl": output_template,
                "noplaylist": True,
                "ignoreerrors": False,
                "concurrent_fragment_downloads": 4,
                "retries": 10,
                "fragment_retries": 10,
                "progress_hooks": [progress_hook],
            }
        )
        if mode == "Audio MP3":
            options.update(
                {
                    "format": "bestaudio/best",
                    "postprocessors": [
                        {
                            "key": "FFmpegExtractAudio",
                            "preferredcodec": "mp3",
                            "preferredquality": "192",
                        }
                    ],
                }
            )
        else:
            height = QUALITY_LIMITS.get(quality)
            limit = f"[height<={height}]" if height else ""
            options.update(
                {
                    "format": (
                        f"bv*[vcodec^=avc1][ext=mp4]{limit}+ba[acodec^=mp4a]/"
                        f"b[vcodec^=avc1][acodec^=mp4a][ext=mp4]{limit}/"
                        f"b[ext=mp4]{limit}/best{limit}"
                    ),
                    "merge_output_format": "mp4",
                }
            )
        return options

    def _playlist_progress_hook(self, data: dict[str, object], index: int, total: int) -> None:
        enriched = dict(data)
        info = dict(data.get("info_dict") or {}) if isinstance(data.get("info_dict"), dict) else {}
        info["playlist_index"] = index
        info["n_entries"] = total
        enriched["info_dict"] = info
        self._progress_hook(enriched)

    def _find_downloaded_file(
        self,
        search_folder: Path,
        info: object,
        mode: str,
    ) -> Path | None:
        if not isinstance(info, dict):
            return None
        video_id = str(info.get("id") or "")
        desired_suffix = ".mp3" if mode == "Audio MP3" else ".mp4"
        candidates = [
            path
            for path in search_folder.rglob("*")
            if path.is_file()
            and path.suffix.lower() == desired_suffix
            and (not video_id or f"[{video_id}]" in path.name)
        ]
        return max(candidates, key=lambda path: path.stat().st_mtime, default=None)

    def _queue_downloaded_item(self, info: object, path: Path | None, mode: str) -> bool:
        if path is None or not isinstance(info, dict):
            return False
        self.events.put(
            (
                "item_done",
                {
                    "title": str(info.get("title") or path.stem),
                    "mode": mode,
                    "path": str(path.resolve()),
                },
            )
        )
        return True

    def _download_worker(
        self,
        url: str,
        folder: str,
        mode: str,
        quality: str,
        playlist: bool,
        use_edge_session: bool = False,
    ) -> None:
        try:
            if playlist:
                list_options = self._base_options(use_edge_session)
                list_options.update(
                    {
                        "extract_flat": "in_playlist",
                        "noplaylist": False,
                        "ignoreerrors": "only_download",
                    }
                )
                with YoutubeDL(list_options) as downloader:
                    playlist_info = downloader.extract_info(
                        canonical_playlist_url(url),
                        download=False,
                    )
                entries = (
                    [entry for entry in playlist_info.get("entries", []) if isinstance(entry, dict)]
                    if isinstance(playlist_info, dict)
                    else []
                )
                if not entries:
                    raise RuntimeError(
                        "No se encontraron elementos accesibles en la lista. Comprueba el enlace y el acceso de tu cuenta."
                    )

                title = str(playlist_info.get("title") or "Lista de YouTube")
                playlist_folder = Path(folder) / safe_windows_folder(title)
                playlist_folder.mkdir(parents=True, exist_ok=True)
                total = len(entries)
                completed = 0
                skipped = 0
                last_error = ""
                self.events.put(("playlist_plan", {"title": title, "total": total}))

                for index, entry in enumerate(entries, 1):
                    if self.cancel_event.is_set():
                        raise DownloadCancelled
                    entry_url = normalize_playlist_entry_url(
                        entry.get("webpage_url") or entry.get("url") or entry.get("id")
                    )
                    if not entry_url:
                        skipped += 1
                        continue

                    item_template = str(
                        playlist_folder
                        / f"{index:03d} - %(title).150B [%(id)s].%(ext)s"
                    )
                    hook = lambda data, item_index=index: self._playlist_progress_hook(
                        data,
                        item_index,
                        total,
                    )
                    item_options = self._download_options(
                        item_template,
                        mode,
                        quality,
                        hook,
                        use_edge_session,
                    )
                    try:
                        with YoutubeDL(item_options) as downloader:
                            item_info = downloader.extract_info(str(entry_url), download=True)
                        output_path = self._find_downloaded_file(playlist_folder, item_info, mode)
                        if self._queue_downloaded_item(item_info, output_path, mode):
                            completed += 1
                        else:
                            skipped += 1
                    except DownloadCancelled:
                        raise
                    except Exception as error:
                        skipped += 1
                        last_error = str(error)
                        self.events.put(
                            (
                                "progress",
                                {
                                    "percent": index / total * 100,
                                    "detail": f"Se omitió el elemento {index}; continuando con la lista…",
                                },
                            )
                        )

                if completed == 0:
                    raise RuntimeError(
                        f"No se pudo descargar ningún elemento de la lista. {last_error}".strip()
                    )
                item_count = completed
            else:
                title = "Descarga"
                output_template = str(Path(folder) / "%(title).160B [%(id)s].%(ext)s")
                options = self._download_options(
                    output_template,
                    mode,
                    quality,
                    self._progress_hook,
                )
                with YoutubeDL(options) as downloader:
                    info = downloader.extract_info(url, download=True)
                if self.cancel_event.is_set():
                    raise DownloadCancelled
                title = str(info.get("title") or title) if isinstance(info, dict) else title
                output_path = self._find_downloaded_file(Path(folder), info, mode)
                item_count = 1 if self._queue_downloaded_item(info, output_path, mode) else 0
                skipped = 0

            self.events.put(
                (
                    "done",
                    {
                        "title": str(title),
                        "mode": mode,
                        "folder": folder,
                        "playlist": playlist,
                        "item_count": item_count,
                        "skipped_count": skipped,
                    },
                )
            )
        except DownloadCancelled:
            self.events.put(("cancelled", None))
        except Exception as error:
            if self.cancel_event.is_set():
                self.events.put(("cancelled", None))
            else:
                self.events.put(
                    (
                        "error",
                        {
                            "operation": "download",
                            "message": friendly_youtube_error(
                                error,
                                playlist,
                                use_edge_session,
                            ),
                        },
                    )
                )

    def _progress_hook(self, data: dict[str, object]) -> None:
        if self.cancel_event.is_set():
            raise DownloadCancelled
        status = data.get("status")
        if status == "downloading":
            downloaded = float(data.get("downloaded_bytes") or 0)
            total = float(data.get("total_bytes") or data.get("total_bytes_estimate") or 0)
            item_percent = downloaded / total * 100 if total else 0
            info = data.get("info_dict") if isinstance(data.get("info_dict"), dict) else {}
            playlist_index = int(info.get("playlist_index") or 0)
            playlist_total = int(info.get("n_entries") or info.get("playlist_count") or 0)
            percent = (
                ((playlist_index - 1) + item_percent / 100) / playlist_total * 100
                if playlist_index and playlist_total
                else item_percent
            )
            speed = str(data.get("_speed_str") or "").strip()
            eta = str(data.get("_eta_str") or "").strip()
            details = [
                f"Elemento {playlist_index} de {playlist_total}"
                if playlist_index and playlist_total
                else "Recibiendo datos"
            ]
            if speed:
                details.append(speed)
            if eta:
                details.append(f"faltan {eta}")
            self.events.put(("progress", {"percent": percent, "detail": "  •  ".join(details)}))
        elif status == "finished":
            info = data.get("info_dict") if isinstance(data.get("info_dict"), dict) else {}
            entry_id = str(info.get("id") or data.get("filename") or "")
            if entry_id:
                self.downloaded_entry_ids.add(entry_id)
            playlist_index = int(info.get("playlist_index") or 0)
            playlist_total = int(info.get("n_entries") or info.get("playlist_count") or 0)
            percent = (
                playlist_index / playlist_total * 100
                if playlist_index and playlist_total
                else 100.0
            )
            self.events.put(
                (
                    "progress",
                    {
                        "percent": percent,
                        "detail": (
                            f"Procesando el elemento {playlist_index} de {playlist_total}…"
                            if playlist_index and playlist_total
                            else "Combinando y preparando el archivo final…"
                        ),
                    },
                )
            )

    def _cancel_download(self) -> None:
        if self.operation == "download":
            self.cancel_event.set()
            self._set_status("CANCELANDO", "warning")
            self.status_detail_var.set("Deteniendo la descarga de forma segura…")
            self.cancel_button.configure(state="disabled")

    def _add_history(self, title: str, mode: str, path: str) -> None:
        normalized_path = str(Path(path).resolve())
        if not is_managed_download_path(normalized_path):
            return
        self.history_records = [
            record for record in self.history_records if record.get("path") != normalized_path
        ]
        record = {"title": title, "mode": mode, "path": normalized_path}
        self.history_records.insert(0, record)
        self.history_records = self.history_records[:100]
        self._save_history_records()
        self.history_count = len(self.history_records)
        self.history_badge.configure(text=str(self.history_count), fg=COLORS["green"])
        self._insert_history_record(record, 0)

    def _drain_events(self) -> None:
        try:
            while True:
                event, payload = self.events.get_nowait()
                if event == "metadata" and isinstance(payload, dict):
                    if str(payload.get("source_url") or "") != self.url_var.get().strip():
                        self._set_operation(None)
                        self._schedule_analysis(100)
                        continue
                    self._stop_preview()
                    self.progress.stop()
                    self.progress.configure(mode="determinate", value=0)
                    self.progress_label_var.set("0%")
                    self.current_preview = dict(payload)
                    self.analyzed_url = str(payload.get("source_url") or "")
                    self._render_preview(self.current_preview)
                    self._set_operation(None)
                    self._set_status("ENLACE LISTO", "green")
                    playlist_count = int(payload.get("playlist_count") or 0)
                    self.status_detail_var.set(
                        f"Lista detectada: {playlist_count} elementos. Se guardarán ordenados en su propia carpeta."
                        if playlist_count
                        else "Contenido analizado. Ajusta las opciones y comienza la descarga."
                    )
                elif event == "progress" and isinstance(payload, dict):
                    percent = float(payload.get("percent") or 0)
                    self.progress.configure(value=percent)
                    self.progress_label_var.set(f"{percent:.0f}%")
                    self.status_detail_var.set(str(payload.get("detail")))
                elif event == "playlist_plan" and isinstance(payload, dict):
                    total = int(payload.get("total") or 0)
                    self.status_detail_var.set(
                        f"Lista preparada: {total} elementos. Descargando uno por uno…"
                    )
                elif event == "item_done" and isinstance(payload, dict):
                    self._add_history(
                        str(payload.get("title") or "Descarga"),
                        str(payload.get("mode") or ""),
                        str(payload.get("path") or ""),
                    )
                elif event == "done" and isinstance(payload, dict):
                    self.progress.configure(value=100)
                    self.progress_label_var.set("100%")
                    self._set_operation(None)
                    self._set_status("COMPLETADO", "green")
                    item_count = int(payload.get("item_count") or 0)
                    skipped_count = int(payload.get("skipped_count") or 0)
                    is_playlist = bool(payload.get("playlist"))
                    title = str(payload.get("title"))
                    if is_playlist:
                        summary = f"{item_count} elementos guardados de «{title}»."
                        if skipped_count:
                            summary += f" {skipped_count} no estaban disponibles."
                        self.status_detail_var.set(summary)
                        messagebox.showinfo("Lista completada", summary)
                    else:
                        self.status_detail_var.set(f"Guardado correctamente: {title}")
                        messagebox.showinfo("Descarga completada", "El archivo se guardó correctamente.")
                    if self.open_folder_var.get():
                        try:
                            os.startfile(str(payload.get("folder")))
                        except OSError:
                            pass
                elif event == "cancelled":
                    self.progress.stop()
                    self.progress.configure(mode="determinate")
                    self.progress.configure(value=0)
                    self.progress_label_var.set("0%")
                    self._set_operation(None)
                    self._set_status("CANCELADO", "warning")
                    self.status_detail_var.set("La descarga fue cancelada.")
                elif event == "error" and isinstance(payload, dict):
                    self.progress.stop()
                    self.progress.configure(mode="determinate")
                    self.progress.configure(value=0)
                    self.progress_label_var.set("0%")
                    self._set_operation(None)
                    self._set_status("ERROR", "accent")
                    message = str(payload.get("message") or "Error desconocido")
                    self.status_detail_var.set(message)
                    messagebox.showerror("No se pudo completar la operación", message)
        except queue.Empty:
            pass
        self.after(100, self._drain_events)


if __name__ == "__main__":
    DownloaderApp().mainloop()
