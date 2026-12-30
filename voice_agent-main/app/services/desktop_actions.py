"""Safe Jarvis-style desktop action executor for Windows.

Recognizes voice commands to perform allowlisted desktop tasks (no arbitrary shell execution):
  - Open YouTube and directly play a requested song/video (or a trending song for "play any song")
  - Open popular websites or search Google / YouTube
  - Launch common Windows apps (Notepad, Calculator, File Explorer, VS Code, Chrome, Edge, etc.)
  - Adjust system audio (mute, unmute, volume up/down)

When an action matches and runs, it returns a concise result string that is injected into
the LLM system prompt so the assistant confirms what it did in the user's language.
"""

from __future__ import annotations

import difflib
import json
import logging
import os
import re
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING
import urllib.parse
import webbrowser

import httpx

if TYPE_CHECKING:
    from app.config import Settings

log = logging.getLogger("voice_agent.desktop")

_YOUTUBE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

_DEFAULT_SONGS = "trending hit songs"

_WEBSITES: dict[str, tuple[str, str]] = {
    "youtube music": ("YouTube Music", "https://music.youtube.com"),
    "youtube": ("YouTube", "https://www.youtube.com"),
    "google maps": ("Google Maps", "https://maps.google.com"),
    "maps": ("Google Maps", "https://maps.google.com"),
    "google": ("Google", "https://www.google.com"),
    "gmail": ("Gmail", "https://mail.google.com"),
    "github": ("GitHub", "https://github.com"),
    "whatsapp": ("WhatsApp Web", "https://web.whatsapp.com"),
    "netflix": ("Netflix", "https://www.netflix.com"),
    "instagram": ("Instagram", "https://www.instagram.com"),
    "linkedin": ("LinkedIn", "https://www.linkedin.com"),
    "chatgpt": ("ChatGPT", "https://chatgpt.com"),
    "amazon": ("Amazon", "https://www.amazon.in"),
    "flipkart": ("Flipkart", "https://www.flipkart.com"),
    "twitter": ("X (Twitter)", "https://x.com"),
    "reddit": ("Reddit", "https://www.reddit.com"),
}

# Safe allowlisted Windows apps: phrase -> (display name, launch command)
_WINDOWS_APPS: dict[str, tuple[str, list[str]]] = {
    "vs code": ("VS Code", ["cmd", "/c", "start", "", "code"]),
    "vscode": ("VS Code", ["cmd", "/c", "start", "", "code"]),
    "visual studio code": ("VS Code", ["cmd", "/c", "start", "", "code"]),
    "notepad": ("Notepad", ["notepad.exe"]),
    "calculator": ("Calculator", ["calc.exe"]),
    "calc": ("Calculator", ["calc.exe"]),
    "paint": ("Paint", ["mspaint.exe"]),
    "file explorer": ("File Explorer", ["explorer.exe"]),
    "explorer": ("File Explorer", ["explorer.exe"]),
    "task manager": ("Task Manager", ["taskmgr.exe"]),
    "settings": ("Windows Settings", ["cmd", "/c", "start", "", "ms-settings:"]),
    "windows settings": ("Windows Settings", ["cmd", "/c", "start", "", "ms-settings:"]),
    "terminal": ("Windows Terminal", ["cmd", "/c", "start", "", "wt"]),
    "command prompt": ("Command Prompt", ["cmd", "/c", "start", "", "cmd"]),
    "chrome": ("Google Chrome", ["cmd", "/c", "start", "", "chrome"]),
    "edge": ("Microsoft Edge", ["cmd", "/c", "start", "", "msedge"]),
    "word": ("Microsoft Word", ["cmd", "/c", "start", "", "winword"]),
    "excel": ("Microsoft Excel", ["cmd", "/c", "start", "", "excel"]),
    "powerpoint": ("Microsoft PowerPoint", ["cmd", "/c", "start", "", "powerpnt"]),
    "snipping tool": ("Snipping Tool", ["cmd", "/c", "start", "", "ms-screenclip:"]),
    "clock": ("Clock", ["cmd", "/c", "start", "", "ms-clock:"]),
}

_OPEN_PREFIX = re.compile(r"\b(?:open|launch|start|run)\s+", re.IGNORECASE)
_PLAY_ON_SPOTIFY = re.compile(
    r"(?:open\s+spotify\s+(?:and\s+)?play\s+(.+?)\s*[.!?]*$|play(?:\s+me)?\s+(.+?)\s+(?:on|in|from)\s+spotify\b)",
    re.IGNORECASE,
)
_PLAY_ON_YT = re.compile(
    r"(?:open\s+youtube\s+(?:and\s+)?play|play(?:\s+me)?)\s+(.+?)(?:\s+(?:on|in|from)\s+youtube)?\s*[.!?]*$",
    re.IGNORECASE,
)
_SEARCH_YT = re.compile(
    r"(?:search\s+(?:on\s+)?youtube\s+for|youtube\s+search(?:\s+for)?)\s+(.+?)\s*[.!?]*$",
    re.IGNORECASE,
)
_SEARCH_GOOGLE = re.compile(
    r"(?:search(?:\s+on)?\s+google\s+for|google\s+search(?:\s+for)?|search\s+(?:the\s+web\s+)?for)\s+(.+?)\s*[.!?]*$",
    re.IGNORECASE,
)
_DOMAIN_PATTERN = re.compile(
    r"\b(?:open|go to|visit)\s+([a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|org|net|in|io|ai|dev|edu|gov))\b",
    re.IGNORECASE,
)

# Virtual key codes for Windows media volume/playback & navigation keys
_VK_VOLUME_MUTE = 0xAD
_VK_VOLUME_DOWN = 0xAE
_VK_VOLUME_UP = 0xAF
_VK_MEDIA_NEXT = 0xB0
_VK_MEDIA_PREV = 0xB1
_VK_MEDIA_PLAY_PAUSE = 0xB3
_VK_RETURN = 0x0D
_VK_SHIFT = 0x10
_VK_ESCAPE = 0x1B
_VK_END = 0x23
_VK_LEFT = 0x25
_VK_RIGHT = 0x27
_VK_F5 = 0x74

# Safe allowlisted process names for closing apps via voice ("close calculator", "close chrome", etc.)
_CLOSABLE_APPS: dict[str, tuple[str, str]] = {
    "calculator": ("Calculator", "CalculatorApp.exe"),
    "calulator": ("Calculator", "CalculatorApp.exe"),
    "calculater": ("Calculator", "CalculatorApp.exe"),
    "calc": ("Calculator", "CalculatorApp.exe"),
    "notepad": ("Notepad", "Notepad.exe"),
    "note pad": ("Notepad", "Notepad.exe"),
    "paint": ("Paint", "mspaint.exe"),
    "chrome": ("Google Chrome", "chrome.exe"),
    "google chrome": ("Google Chrome", "chrome.exe"),
    "edge": ("Microsoft Edge", "msedge.exe"),
    "microsoft edge": ("Microsoft Edge", "msedge.exe"),
    "opera": ("Opera", "opera.exe"),
    "spotify": ("Spotify", "Spotify.exe"),
    "vs code": ("VS Code", "Code.exe"),
    "vscode": ("VS Code", "Code.exe"),
    "visual studio code": ("VS Code", "Code.exe"),
    "kiro": ("Kiro", "Kiro.exe"),
    "kiwi": ("Kiro", "Kiro.exe"),
    "cursor": ("Cursor", "Cursor.exe"),
    "canva": ("Canva", "Canva.exe"),
    "powerpoint": ("PowerPoint", "POWERPNT.EXE"),
    "ppt": ("PowerPoint", "POWERPNT.EXE"),
    "word": ("Microsoft Word", "WINWORD.EXE"),
    "excel": ("Microsoft Excel", "EXCEL.EXE"),
    "task manager": ("Task Manager", "Taskmgr.exe"),
    "docker": ("Docker Desktop", "Docker Desktop.exe"),
}

_FOLDER_TARGETS = {
    "downloads": Path.home() / "Downloads",
    "documents": Path.home() / "Documents",
    "desktop": Path.home() / "OneDrive" / "Desktop",
    "pictures": Path.home() / "Pictures",
    "videos": Path.home() / "Videos",
    "music": Path.home() / "Music",
}

_INTENT_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "action": {
            "type": "STRING",
            "enum": [
                "none",
                "open_app",
                "close_app",
                "open_url",
                "youtube_play",
                "spotify_play",
                "google_search",
                "youtube_search",
                "open_folder",
                "open_ppt",
                "slide_control",
                "media_key",
            ],
        },
        "target": {"type": "STRING"},
    },
    "required": ["action", "target"],
}


def _clean_song_query(raw: str) -> str:
    query = re.sub(r"\s+", " ", raw).strip(" .!?,;:\"'")
    query = re.sub(r"\s+(?:on|in|from)\s+(?:youtube|spotify)$", "", query, flags=re.IGNORECASE).strip()
    query = re.sub(r"^(?:a|an|the|some|any)\s+(?:good\s+|nice\s+)?(?:song|music|video|track)s?$", _DEFAULT_SONGS, query, flags=re.IGNORECASE)
    if not query or query.lower() in {"something", "anything", "music", "song", "songs", "video"}:
        return _DEFAULT_SONGS
    return query


async def resolve_youtube_video(query: str) -> tuple[str, str]:
    """Return (url, label) for the top YouTube search result, or the search page as fallback."""
    encoded = urllib.parse.quote_plus(query)
    search_url = f"https://www.youtube.com/results?search_query={encoded}"
    try:
        async with httpx.AsyncClient(timeout=4.0, headers=_YOUTUBE_HEADERS, follow_redirects=True) as client:
            resp = await client.get(search_url)
            resp.raise_for_status()
            match = re.search(r'"videoId":"([A-Za-z0-9_-]{11})"', resp.text)
            if match:
                vid = match.group(1)
                return f"https://www.youtube.com/watch?v={vid}&autoplay=1", f"YouTube video for '{query}'"
    except httpx.HTTPError as exc:
        log.warning("youtube video lookup failed for %r: %s", query, exc)
    return search_url, f"YouTube search results for '{query}'"


def _press_media_key(vk_code: int, times: int = 1) -> bool:
    """Send a Windows media key event (safe, no external packages required)."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        user32 = ctypes.windll.user32
        for _ in range(times):
            user32.keybd_event(vk_code, 0, 0, 0)
            user32.keybd_event(vk_code, 0, 2, 0)  # KEYEVENTF_KEYUP
        return True
    except Exception as exc:  # pragma: no cover - OS specific
        log.warning("media key event failed: %s", exc)
        return False


def _press_key_combo(*vk_codes: int) -> bool:
    """Press and release one or more keys together (e.g. Shift+F5)."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        user32 = ctypes.windll.user32
        for code in vk_codes:
            user32.keybd_event(code, 0, 0, 0)
        for code in reversed(vk_codes):
            user32.keybd_event(code, 0, 2, 0)
        return True
    except Exception as exc:  # pragma: no cover - OS specific
        log.warning("key combo failed: %s", exc)
        return False


def _find_ppt_file(query: str = "") -> Path | None:
    """Find a .pptx / .ppt file on Desktop, OneDrive Desktop, Documents, or Downloads."""
    home = Path.home()
    roots = [
        home / "OneDrive" / "Desktop",
        home / "Desktop",
        home / "OneDrive" / "Documents",
        home / "Documents",
        home / "Downloads",
    ]
    files: list[Path] = []
    for root in roots:
        if not root.is_dir():
            continue
        for ext in ("*.pptx", "*.ppt"):
            files.extend(root.glob(ext))
    if not files:
        return None
    clean = re.sub(r"\b(?:open|my|the|a|ppt|pptx|presentation|powerpoint|slides?|file)\b", "", query.lower()).strip()
    if clean:
        for f in files:
            if clean in f.stem.lower():
                return f
        matches = difflib.get_close_matches(clean, [f.stem.lower() for f in files], n=1, cutoff=0.55)
        if matches:
            for f in files:
                if f.stem.lower() == matches[0]:
                    return f
    # Default: most recently modified presentation
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0]


def _close_app_process(app_name: str, dry_run: bool = False) -> str | None:
    low = app_name.strip().lower()
    low = re.sub(r"^(?:the|my)\s+", "", low)
    low = re.sub(r"\s+(?:app|application|window|program|please|now)$", "", low).strip(" .!?")
    target = None
    for key in sorted(_CLOSABLE_APPS, key=len, reverse=True):
        if key == low or key in low or (len(low) >= 4 and low in key):
            target = _CLOSABLE_APPS[key]
            break
    if not target:
        return _format_failure(f"Closing '{app_name}' is not in the safe app allowlist.")
    display, exe_name = target
    if not dry_run:
        res = subprocess.run(
            ["taskkill", "/IM", exe_name, "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if res.returncode != 0 and display == "Calculator":
            subprocess.run(
                ["taskkill", "/IM", "calc.exe", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
    return _format_result(f"Closed {display}")


def _slide_control(command: str, dry_run: bool = False) -> str | None:
    cmd = command.strip().lower()
    if cmd in {"next", "next_slide", "forward"}:
        if not dry_run and not _press_media_key(_VK_RIGHT):
            return _format_failure("Slide navigation is only supported on Windows.")
        return _format_result("Moved to the next slide")
    if cmd in {"prev", "previous", "previous_slide", "back"}:
        if not dry_run and not _press_media_key(_VK_LEFT):
            return _format_failure("Slide navigation is only supported on Windows.")
        return _format_result("Moved to the previous slide")
    if cmd in {"start", "start_slideshow", "present", "beginning"}:
        if not dry_run and not _press_media_key(_VK_F5):
            return _format_failure("Slide controls are only supported on Windows.")
        return _format_result("Started the PowerPoint slideshow from the beginning")
    if cmd in {"current", "current_slide"}:
        if not dry_run and not _press_key_combo(_VK_SHIFT, _VK_F5):
            return _format_failure("Slide controls are only supported on Windows.")
        return _format_result("Started the slideshow from the current slide")
    if cmd in {"exit", "end", "stop", "exit_slideshow"}:
        if not dry_run and not _press_media_key(_VK_ESCAPE):
            return _format_failure("Slide controls are only supported on Windows.")
        return _format_result("Exited the slideshow")
    if cmd in {"first", "first_slide"}:
        if not dry_run:
            _press_media_key(ord("1"))
            _press_media_key(_VK_RETURN)
        return _format_result("Jumped to slide 1")
    if cmd in {"last", "last_slide"}:
        if not dry_run and not _press_media_key(_VK_END):
            return _format_failure("Slide controls are only supported on Windows.")
        return _format_result("Jumped to the last slide")
    num_match = re.search(r"(\d{1,3})", cmd)
    if num_match:
        number = num_match.group(1)
        if not dry_run:
            for ch in number:
                _press_media_key(ord(ch))
            _press_media_key(_VK_RETURN)
        return _format_result(f"Navigated to slide {number}")
    return None


def _launch_app(command: list[str]) -> None:
    kwargs: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(command, **kwargs)


_SKIP_EXE_NAMES = ("unins", "uninstall", "setup", "installer", "update", "crashpad", "helper", "new_")
_APP_ALIASES: dict[str, list[str]] = {
    "vs code": ["visual studio code", "code"],
    "vscode": ["visual studio code", "code"],
    "visual studio code": ["visual studio code", "code"],
    "code": ["visual studio code", "code"],
    "kiro": ["kiro"],
    "kiwi": ["kiro"],
    "kiero": ["kiro"],
    "kero": ["kiro"],
    "keero": ["kiro"],
    "calculator": ["calculator"],
    "calulator": ["calculator"],
    "calculater": ["calculator"],
    "calci": ["calculator"],
    "calc": ["calculator"],
    "notepad": ["notepad"],
    "note pad": ["notepad"],
    "chrome": ["google chrome", "chrome"],
    "edge": ["microsoft edge", "edge"],
    "opera": ["opera browser", "opera"],
    "word": ["microsoft word", "word"],
    "excel": ["microsoft excel", "excel"],
    "powerpoint": ["microsoft powerpoint", "powerpoint"],
    "docker": ["docker desktop", "docker"],
    "virtualbox": ["oracle virtualbox", "virtualbox"],
    "eclipse": ["eclipse ide", "eclipse"],
    "mongodb": ["mongodbcompass", "mongodb compass", "mongodb"],
}

# Reliable Windows 11 native URIs / executables launched via os.startfile()
_BUILTIN_STARTFILE: dict[str, tuple[str, str]] = {
    "calculator": ("Calculator", "calc.exe"),
    "calulator": ("Calculator", "calc.exe"),
    "calculater": ("Calculator", "calc.exe"),
    "calci": ("Calculator", "calc.exe"),
    "calc": ("Calculator", "calc.exe"),
    "notepad": ("Notepad", "notepad.exe"),
    "note pad": ("Notepad", "notepad.exe"),
    "paint": ("Paint", "mspaint.exe"),
    "file explorer": ("File Explorer", "explorer.exe"),
    "explorer": ("File Explorer", "explorer.exe"),
    "task manager": ("Task Manager", "taskmgr.exe"),
    "settings": ("Windows Settings", "ms-settings:"),
    "windows settings": ("Windows Settings", "ms-settings:"),
    "clock": ("Clock", "ms-clock:"),
    "snipping tool": ("Snipping Tool", "ms-screenclip:"),
    "terminal": ("Windows Terminal", "wt.exe"),
    "spotify": ("Spotify", "spotify:"),
}


_APP_CACHE: tuple[float, dict[str, tuple[str, Path]]] = (0.0, {})
_APP_CACHE_TTL_S = 60.0


def _discover_installed_apps() -> dict[str, tuple[str, Path]]:
    """Index Desktop, OneDrive Desktop, Start Menu shortcuts (.lnk), and Local\\Programs executables."""
    if os.name != "nt":
        return {}
    import time
    global _APP_CACHE
    now = time.monotonic()
    if _APP_CACHE[1] and (now - _APP_CACHE[0]) < _APP_CACHE_TTL_S:
        return _APP_CACHE[1]
    found: dict[str, tuple[str, Path]] = {}

    home = Path.home()
    public = Path(os.environ.get("PUBLIC", r"C:\Users\Public"))
    appdata = Path(os.environ.get("APPDATA", ""))
    programdata = Path(os.environ.get("ProgramData", r"C:\ProgramData"))
    localappdata = Path(os.environ.get("LOCALAPPDATA", ""))

    # 1. Shortcuts (.lnk) on Desktops and Start Menu
    shortcut_roots = [
        home / "Desktop",
        home / "OneDrive" / "Desktop",
        public / "Desktop",
        appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        programdata / "Microsoft" / "Windows" / "Start Menu" / "Programs",
    ]
    for root in shortcut_roots:
        if not root.is_dir():
            continue
        pattern = "*.lnk" if "Desktop" in str(root) else "**/*.lnk"
        for lnk in root.glob(pattern):
            stem = lnk.stem.strip()
            key = stem.lower()
            if not key or any(s in key for s in ("uninstall", "readme", "website", "manual", "documentation")):
                continue
            found.setdefault(key, (stem, lnk))

    # 2. Executables directly inside %LOCALAPPDATA%\Programs\<AppName>\
    programs_dir = localappdata / "Programs"
    if programs_dir.is_dir():
        for folder in programs_dir.iterdir():
            if not folder.is_dir():
                continue
            for exe in folder.glob("*.exe"):
                low_stem = exe.stem.lower()
                if any(low_stem.startswith(p) or p in low_stem for p in _SKIP_EXE_NAMES):
                    continue
                found.setdefault(low_stem, (exe.stem, exe))
                folder_key = folder.name.lower()
                found.setdefault(folder_key, (folder.name, exe))

    _APP_CACHE = (now, found)
    return found


def _find_installed_app(target_phrase: str) -> tuple[str, Path] | None:
    """Fuzzy-match a requested app name against discovered Desktop / Start Menu / Local\\Programs apps."""
    apps = _discover_installed_apps()
    if not apps:
        return None

    clean = re.sub(r"^(?:the|my|app|application|program)\s+", "", target_phrase.strip().lower())
    clean = re.sub(r"\s+(?:app|application|program|please|now|for me)$", "", clean).strip(" .!?")
    if not clean:
        return None

    candidates = [clean, *_APP_ALIASES.get(clean, [])]
    # Exact match first
    for cand in candidates:
        if cand in apps:
            return apps[cand]
    # Substring match (prefer shortest matching app name so "kiro" matches "Kiro" cleanly)
    matches = []
    for key, val in apps.items():
        if any(len(cand) >= 3 and (cand in key or (len(key) >= 4 and key in cand)) for cand in candidates):
            matches.append((len(key), val))
    if matches:
        matches.sort(key=lambda item: item[0])
        return matches[0][1]

    # Fuzzy match fallback for slight STT misspellings (e.g. "kiwi" -> "kiro", "crome" -> "chrome")
    keys = list(apps.keys())
    for cand in candidates:
        if len(cand) >= 4:
            close = difflib.get_close_matches(cand, keys, n=1, cutoff=0.75)
            if close:
                return apps[close[0]]
    return None


def _format_result(message: str) -> str:
    log.info("desktop action completed: %s", message)
    return (
        f"SYSTEM ACTION ALREADY COMPLETED ON THE USER'S LAPTOP: {message}. "
        "Do NOT say you cannot open apps, play music, or control the device. "
        "Confirm briefly to the user that you just completed this action, in the language they spoke."
    )


def _format_failure(message: str) -> str:
    log.warning("desktop action failed: %s", message)
    return (
        f"SYSTEM ACTION FAILED ON THE USER'S LAPTOP: {message}. "
        "Let the user know briefly what went wrong in the language they spoke."
    )


async def _classify_intent_with_gemini(user_text: str, settings: "Settings | None") -> tuple[str, str] | None:
    """Use Gemini to map natural phrasing (in EN/TE/TA/HI) to a safe allowlisted desktop action."""
    if not settings or not settings.gemini_api_key:
        return None
    key = settings.gemini_api_key.get_secret_value()
    if not key:
        return None

    apps = _discover_installed_apps()
    app_names = sorted({name for name, _ in apps.values()})[:60]
    url = f"{settings.gemini_base_url.rstrip('/')}/models/{settings.gemini_model}:generateContent"
    prompt = (
        "Classify if the user is asking to perform a desktop action on their Windows laptop "
        "(any language: English, Telugu, Tamil, or Hindi). "
        "If it is just a general question, weather, time, or sales/order query, return action='none'.\n"
        f"Installed apps on this laptop: {', '.join(app_names)}.\n"
        "Common targets:\n"
        "- action='open_app': target=exact app name (e.g. 'Kiro', 'Visual Studio Code', 'Calculator', 'Notepad', 'Google Chrome', 'Canva', 'Docker Desktop').\n"
        "- action='close_app': target=app name to close (e.g. 'Calculator', 'Chrome', 'Notepad', 'Spotify', 'VS Code', 'Kiro', 'PowerPoint').\n"
        "- action='open_ppt': target=presentation filename/topic or 'latest' if user asks to open a PPT/PowerPoint presentation.\n"
        "- action='slide_control': target=one of next, prev, start, current, exit, first, last, or 'slide:<number>' (e.g. 'slide:5').\n"
        "- action='open_url': target=https URL (e.g. 'https://www.youtube.com', 'https://open.spotify.com').\n"
        "- action='youtube_play': target=song or video search query ('trending hit songs' if user says any song).\n"
        "- action='spotify_play': target=song or artist search query ('trending hit songs' if user says any song).\n"
        "- action='google_search': target=search query.\n"
        "- action='youtube_search': target=search query.\n"
        "- action='open_folder': target=one of downloads, documents, desktop, pictures, videos, music.\n"
        "- action='media_key': target=one of mute, volume_up, volume_down, play_pause, next, prev.\n"
        f"User said: {user_text}"
    )
    config: dict = {
        "responseMimeType": "application/json",
        "responseSchema": _INTENT_SCHEMA,
        "temperature": 0,
    }
    if settings.gemini_thinking_level:
        config["thinkingConfig"] = {"thinkingLevel": settings.gemini_thinking_level}

    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            resp = await client.post(
                url,
                headers={"x-goog-api-key": key},
                json={"contents": [{"role": "user", "parts": [{"text": prompt}]}], "generationConfig": config},
            )
            if resp.status_code != 200:
                return None
            parts = resp.json()["candidates"][0]["content"].get("parts", [])
            data = json.loads("".join(p.get("text", "") for p in parts) or "{}")
            action = str(data.get("action") or "none").strip()
            target = str(data.get("target") or "").strip()
            if action == "none" or not target:
                return None
            return action, target
    except Exception as exc:
        log.debug("desktop intent router skipped: %s", exc)
        return None


async def _execute_structured_action(action: str, target: str, dry_run: bool) -> str | None:
    if action == "media_key":
        key_map = {
            "mute": (_VK_VOLUME_MUTE, 1, "Toggled audio mute"),
            "volume_up": (_VK_VOLUME_UP, 5, "Turned the volume up"),
            "volume_down": (_VK_VOLUME_DOWN, 5, "Turned the volume down"),
            "play_pause": (_VK_MEDIA_PLAY_PAUSE, 1, "Toggled media play/pause"),
            "next": (_VK_MEDIA_NEXT, 1, "Skipped to the next track"),
            "prev": (_VK_MEDIA_PREV, 1, "Went back to the previous track"),
        }
        entry = key_map.get(target.lower())
        if not entry:
            return None
        vk, times, label = entry
        if not dry_run and not _press_media_key(vk, times=times):
            return _format_failure("Media controls are only supported on Windows.")
        return _format_result(label)

    if action == "close_app":
        return _close_app_process(target, dry_run=dry_run)

    if action == "open_ppt":
        ppt = _find_ppt_file(target)
        if not ppt:
            return _format_failure("Could not find any .ppt or .pptx file on Desktop, Documents, or Downloads.")
        if not dry_run:
            os.startfile(str(ppt))  # type: ignore[attr-defined]
        return _format_result(f"Opened presentation '{ppt.name}'")

    if action == "slide_control":
        return _slide_control(target, dry_run=dry_run)

    if action == "open_folder":
        folder = _FOLDER_TARGETS.get(target.lower())
        if not folder or not folder.is_dir():
            if target.lower() == "desktop":
                folder = Path.home() / "Desktop"
            else:
                return _format_failure(f"Folder '{target}' was not found.")
        if not dry_run:
            os.startfile(str(folder))  # type: ignore[attr-defined]
        return _format_result(f"Opened {target.title()} folder")

    if action == "youtube_play":
        query = _clean_song_query(target)
        url, label = await resolve_youtube_video(query)
        if not dry_run:
            webbrowser.open(url, new=2)
        return _format_result(f"Opened {label} ({url})")

    if action == "spotify_play":
        query = _clean_song_query(target)
        uri = f"spotify:search:{urllib.parse.quote(query)}"
        web_url = f"https://open.spotify.com/search/{urllib.parse.quote(query)}"
        if not dry_run:
            try:
                os.startfile(uri)  # type: ignore[attr-defined]
            except OSError:
                webbrowser.open(web_url, new=2)
        return _format_result(f"Opened Spotify app search for '{query}'")

    if action == "youtube_search":
        url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(target)}"
        if not dry_run:
            webbrowser.open(url, new=2)
        return _format_result(f"Opened YouTube search for '{target}'")

    if action == "google_search":
        url = f"https://www.google.com/search?q={urllib.parse.quote_plus(target)}"
        if not dry_run:
            webbrowser.open(url, new=2)
        return _format_result(f"Opened Google search for '{target}'")

    if action == "open_url":
        if not target.startswith(("http://", "https://")):
            return None
        if not dry_run:
            webbrowser.open(target, new=2)
        return _format_result(f"Opened {target} in your browser")

    if action == "open_app":
        low_target = target.lower()
        for key in sorted(_BUILTIN_STARTFILE, key=len, reverse=True):
            if key in low_target or low_target in key:
                name, uri = _BUILTIN_STARTFILE[key]
                if not dry_run:
                    try:
                        os.startfile(uri)  # type: ignore[attr-defined]
                    except OSError as exc:
                        return _format_failure(f"Could not launch {name} ({exc}).")
                return _format_result(f"Launched {name}")
        discovered = _find_installed_app(target)
        if discovered:
            name, path = discovered
            if not dry_run:
                os.startfile(str(path))  # type: ignore[attr-defined]
            return _format_result(f"Launched {name}")
        for key in sorted(_WINDOWS_APPS, key=len, reverse=True):
            if key in low_target or low_target in key:
                name, cmd = _WINDOWS_APPS[key]
                if not dry_run:
                    _launch_app(cmd)
                return _format_result(f"Launched {name}")
        return _format_failure(f"Could not find an installed app matching '{target}'.")

    return None


async def _maybe_single_desktop_action(
    user_text: str,
    dry_run: bool = False,
    settings: "Settings | None" = None,
) -> str | None:
    """Detect and run a single safe Jarvis-style desktop command from `user_text`."""
    text = user_text.strip()
    if not text:
        return None
    low = text.lower()

    # 0. PowerPoint / slide navigation controls (fast path)
    if re.search(r"\b(?:next\s+slide|move\s+(?:to\s+)?(?:the\s+)?next\s+slide|slide\s+forward)\b", low):
        return _slide_control("next", dry_run=dry_run)
    if re.search(r"\b(?:previous\s+slide|prev\s+slide|last\s+slide\s+back|go\s+back\s+(?:a\s+)?slide)\b", low):
        return _slide_control("prev", dry_run=dry_run)
    if re.search(r"\b(?:first\s+slide|go\s+to\s+(?:the\s+)?first\s+slide)\b", low):
        return _slide_control("first", dry_run=dry_run)
    if re.search(r"\b(?:last\s+slide|go\s+to\s+(?:the\s+)?last\s+slide)\b", low):
        return _slide_control("last", dry_run=dry_run)
    slide_num = re.search(r"\b(?:go\s+to\s+)?slide\s+(?:number\s+)?(\d{1,3})\b", low)
    if slide_num:
        return _slide_control(f"slide:{slide_num.group(1)}", dry_run=dry_run)
    if re.search(r"\b(?:start\s+(?:the\s+)?(?:slideshow|presentation)|present\s+from\s+(?:the\s+)?beginning|full\s+screen\s+ppt)\b", low):
        return _slide_control("start", dry_run=dry_run)
    if re.search(r"\b(?:present\s+(?:from\s+)?(?:this|current)\s+slide)\b", low):
        return _slide_control("current", dry_run=dry_run)
    if re.search(r"\b(?:exit\s+(?:the\s+)?(?:slideshow|presentation)|end\s+(?:the\s+)?(?:slideshow|presentation)|stop\s+(?:the\s+)?(?:slideshow|presentation))\b", low):
        return _slide_control("exit", dry_run=dry_run)

    # 0b. Open PowerPoint presentation file from Desktop/Documents/Downloads
    if re.search(r"\b(?:open|launch|start|show)\s+(?:my\s+|the\s+|a\s+)?(?:.*?\s)?(?:ppt|pptx|presentation|powerpoint\s+file|slides?)\b", low):
        ppt = _find_ppt_file(text)
        if ppt:
            if not dry_run:
                os.startfile(str(ppt))  # type: ignore[attr-defined]
            return _format_result(f"Opened presentation '{ppt.name}'")
        # If no .pptx exists yet, open PowerPoint app itself
        if not dry_run:
            try:
                _launch_app(["cmd", "/c", "start", "", "powerpnt"])
            except OSError as exc:
                return _format_failure(f"No .pptx file found and could not launch PowerPoint ({exc}).")
        return _format_result("No .pptx file was found on Desktop/Documents/Downloads, so launched PowerPoint")

    # 0c. Close running apps safely
    close_match = re.search(r"\b(?:close|exit|quit|kill|shut\s+down)\s+(?:the\s+|my\s+)?(.+?)\s*[.!?]*$", low)
    if close_match and not re.search(r"\b(?:slideshow|presentation|tab|window)\b", low):
        return _close_app_process(close_match.group(1), dry_run=dry_run)

    # 1. Volume controls (very safe, explicit phrases)
    if re.search(r"\b(?:mute(?:\s+the)?\s+(?:volume|sound|audio)|mute\s+laptop)\b", low):
        if not dry_run and not _press_media_key(_VK_VOLUME_MUTE):
            return _format_failure("Volume mute is only supported on Windows.")
        return _format_result("Toggled audio mute")
    if re.search(r"\b(?:volume\s+up|increase\s+(?:the\s+)?volume|turn\s+(?:the\s+)?volume\s+up|louder)\b", low):
        if not dry_run and not _press_media_key(_VK_VOLUME_UP, times=5):
            return _format_failure("Volume control is only supported on Windows.")
        return _format_result("Turned the volume up")
    if re.search(r"\b(?:volume\s+down|decrease\s+(?:the\s+)?volume|lower\s+(?:the\s+)?volume|turn\s+(?:the\s+)?volume\s+down|quieter)\b", low):
        if not dry_run and not _press_media_key(_VK_VOLUME_DOWN, times=5):
            return _format_failure("Volume control is only supported on Windows.")
        return _format_result("Turned the volume down")
    if re.search(r"\b(?:pause(?:\s+(?:the\s+)?(?:song|music|track|video|audio|spotify|youtube))?|resume(?:\s+(?:the\s+)?(?:song|music|track|video|audio|spotify|youtube))?|stop\s+(?:the\s+)?(?:song|music|track|audio)|play\s+pause|play/pause)\b", low):
        if not dry_run and not _press_media_key(_VK_MEDIA_PLAY_PAUSE):
            return _format_failure("Media play/pause is only supported on Windows.")
        return _format_result("Toggled media play/pause")
    if re.search(r"\b(?:next\s+(?:song|track|music|video)|skip(?:\s+(?:this|the))?\s+(?:song|track|music))\b", low):
        if not dry_run and not _press_media_key(_VK_MEDIA_NEXT):
            return _format_failure("Media next track is only supported on Windows.")
        return _format_result("Skipped to the next track")
    if re.search(r"\b(?:previous\s+(?:song|track|music|video)|last\s+song|go\s+back\s+(?:a\s+)?song)\b", low):
        if not dry_run and not _press_media_key(_VK_MEDIA_PREV):
            return _format_failure("Media previous track is only supported on Windows.")
        return _format_result("Went back to the previous track")

    # 2. Spotify playback: "open spotify and play ...", "play any song in spotify"
    spotify_match = _PLAY_ON_SPOTIFY.search(text)
    if spotify_match:
        query = _clean_song_query(spotify_match.group(1) or spotify_match.group(2))
        uri = f"spotify:search:{urllib.parse.quote(query)}"
        web_url = f"https://open.spotify.com/search/{urllib.parse.quote(query)}"
        if not dry_run:
            try:
                os.startfile(uri)  # type: ignore[attr-defined]
            except OSError:
                try:
                    webbrowser.open(web_url, new=2)
                except Exception as exc:
                    return _format_failure(f"Could not open Spotify ({exc}).")
        return _format_result(f"Opened Spotify app search for '{query}'")

    # 3. YouTube playback: "open youtube and play ...", "play any song", "play ... on youtube"
    yt_match = _PLAY_ON_YT.search(text)
    if yt_match and (
        "youtube" in low
        or re.search(r"\b(?:song|songs|music|video|track)\b", low)
    ):
        raw_query = yt_match.group(1)
        query = _clean_song_query(raw_query)
        url, label = await resolve_youtube_video(query)
        if not dry_run:
            try:
                webbrowser.open(url, new=2)
            except Exception as exc:
                return _format_failure(f"Could not open browser for YouTube ({exc}).")
        return _format_result(f"Opened {label} ({url})")

    # 3. YouTube search
    yt_search = _SEARCH_YT.search(text)
    if yt_search:
        query = yt_search.group(1).strip(" .!?")
        url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(query)}"
        if not dry_run:
            webbrowser.open(url, new=2)
        return _format_result(f"Opened YouTube search for '{query}'")

    # 4. Google search
    google_match = _SEARCH_GOOGLE.search(text)
    if google_match:
        query = google_match.group(1).strip(" .!?")
        url = f"https://www.google.com/search?q={urllib.parse.quote_plus(query)}"
        if not dry_run:
            webbrowser.open(url, new=2)
        return _format_result(f"Opened Google search for '{query}'")

    # 6. Open allowlisted websites, built-in Windows apps, or any Desktop/Start Menu installed app
    open_match = _OPEN_PREFIX.search(low)
    if open_match:
        target_phrase = text[open_match.end():].strip(" .!?")
        for key in sorted(_WEBSITES, key=len, reverse=True):
            if re.search(rf"\b{re.escape(key)}\b", low):
                name, url = _WEBSITES[key]
                if not dry_run:
                    webbrowser.open(url, new=2)
                return _format_result(f"Opened {name} in your browser")

        # Prefer reliable Windows 11 native os.startfile() for built-in apps (Calculator, Notepad, Settings, etc.)
        for key in sorted(_BUILTIN_STARTFILE, key=len, reverse=True):
            if re.search(rf"\b{re.escape(key)}\b", low):
                name, uri = _BUILTIN_STARTFILE[key]
                if not dry_run:
                    try:
                        os.startfile(uri)  # type: ignore[attr-defined]
                    except OSError as exc:
                        return _format_failure(f"Could not launch {name} ({exc}).")
                return _format_result(f"Launched {name}")

        # Next check discovered Desktop / Start Menu / Local\Programs executables
        discovered = _find_installed_app(target_phrase)
        if discovered:
            name, path = discovered
            if not dry_run:
                try:
                    os.startfile(str(path))  # type: ignore[attr-defined]
                except OSError as exc:
                    return _format_failure(f"Could not launch {name} ({exc}).")
            return _format_result(f"Launched {name}")

        for key in sorted(_WINDOWS_APPS, key=len, reverse=True):
            if re.search(rf"\b{re.escape(key)}\b", low):
                name, cmd = _WINDOWS_APPS[key]
                if not dry_run:
                    try:
                        _launch_app(cmd)
                    except OSError as exc:
                        return _format_failure(f"Could not launch {name} ({exc}).")
                return _format_result(f"Launched {name}")

        domain_match = _DOMAIN_PATTERN.search(text)
        if domain_match:
            domain = domain_match.group(1).lower()
            url = f"https://{domain}"
            if not dry_run:
                webbrowser.open(url, new=2)
            return _format_result(f"Opened {domain} in your browser")

    # 7. Smart LLM intent fallback for natural phrasing & Telugu/Tamil/Hindi commands
    classified = await _classify_intent_with_gemini(text, settings)
    if classified:
        action, target = classified
        log.info("gemini intent router matched: action=%s target=%s", action, target)
        return await _execute_structured_action(action, target, dry_run=dry_run)

    return None


_CHAIN_SPLIT = re.compile(r"\s+(?:and\s+then|then|and|also|,)\s+", re.IGNORECASE)
_SINGLE_COMPOUND_PLAY = re.compile(
    r"\bopen\s+(?:youtube|spotify)\s+and\s+play\b",
    re.IGNORECASE,
)


async def maybe_desktop_action(
    user_text: str,
    dry_run: bool = False,
    settings: "Settings | None" = None,
) -> str | None:
    """Detect and run one or more safe desktop commands in sequence/parallel.

    Supports chained commands like "open notepad and close calculator" or
    "open chrome and open vs code", while keeping "open youtube and play <song>"
    intact as a single action.
    """
    text = user_text.strip()
    if not text:
        return None

    # Keep "open youtube/spotify and play ..." intact as a single command
    if not _SINGLE_COMPOUND_PLAY.search(text) and _CHAIN_SPLIT.search(text):
        parts = [p.strip(" .!?") for p in _CHAIN_SPLIT.split(text) if p.strip(" .!?")]
        if len(parts) >= 2 and all(len(p) >= 4 for p in parts[:4]):
            results: list[str] = []
            for part in parts[:4]:
                res = await _maybe_single_desktop_action(part, dry_run=dry_run, settings=None)
                if res:
                    results.append(res)
            if results:
                return "\n".join(results)

    return await _maybe_single_desktop_action(text, dry_run=dry_run, settings=settings)
