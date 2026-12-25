"""PA3EFR Bunker Spot Announcer  (Windows 11, Python 3.9+, no extra packages)

Reads WWBOTA spots live, creates C:\\PA3EFR_Bunker\\spot.wav and presses the
Test button in WIRES-X (Sound settings -> ID -> WAVE FILE).
The Test button does not work while you are connected to a room/node. If a
Room ID is filled in, the script disconnects first, transmits and reconnects.
"""
import array, base64, ctypes, datetime as dt, heapq, itertools, json, math, os, queue
import re, subprocess, sys, threading, time, urllib.request, wave
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from xml.sax.saxutils import escape

WINDOWS = sys.platform == "win32"
if WINDOWS:
    import winsound
    from ctypes import wintypes

FOLDER = Path(r"C:\PA3EFR_Bunker") if WINDOWS else Path.cwd() / "PA3EFR_Bunker"
SPOT_WAV = FOLDER / "spot.wav"          # this file is selected in WIRES-X
CONFIG = FOLDER / "config.json"
SEEN = FOLDER / "seen.json"
LOG_FILE = FOLDER / "log.txt"

DEFAULTS = {
    "api_url": "https://api.wwbota.org/spots/?age=1",
    "node": "PA3EFR",
    "freq_min": 7.000,
    "freq_max": 7.200,
    "modes": ["SSB"],
    "voice": "Microsoft Zira Desktop",
    "speech_rate": -1,            # -10 (slow) to 10 (fast)
    "phonetic": False,              # True = Mike Zero Alpha Bravo Charlie
    "lead_in_sec": 0.3,             # silence so the squelch can open
    "volume" : 0.3,
    "max_age_min": 10,          # do not announce older spots
    "repeat_block_hours": 4,          # keep same station/freq/bunker silent this long
    "post_tx_margin_sec": 3,
    "room_id": "",                   # empty = do not disconnect/reconnect
    "wait_after_disconnect_sec": 2,
    "connect_attempts": 6,             # number of reconnect attempts
    "connect_pause_sec": 5,          # delay between attempts
    "automatic": False,
    "button_test": None,               # filled by "Learn Test button"
    "button_stop": None,               # optional
    "wav_format": None,             # [rate, channels, bytes per sample]
}

PHONETIC = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", (
    "Alfa Bravo Charlie Delta Echo Foxtrot Golf Hotel India Juliett Kilo Lima Mike "
    "November Oscar Papa Quebec Romeo Sierra Tango Uniform Victor Whiskey X-ray "
    "Yankee Zulu").split()))
DIGITS = "zero one two three four five six seven eight nine".split()
HOURS = DIGITS + ("ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
                  "eighteen nineteen twenty").split() + [
    "twenty one", "twenty two", "twenty three"]


# Settings names used by the earlier Dutch version, converted automatically.
OLD_KEYS = {
    "fonetisch": "phonetic",
    "stem": "voice",
    "spreeksnelheid": "speech_rate",
    "voorloop_sec": "lead_in_sec",
    "max_leeftijd_min": "max_age_min",
    "herhaal_blok_uren": "repeat_block_hours",
    "marge_na_uitzending_sec": "post_tx_margin_sec",
    "wacht_na_ontkoppelen_sec": "wait_after_disconnect_sec",
    "verbind_pogingen": "connect_attempts",
    "pauze_verbinden_sec": "connect_pause_sec",
    "automatisch": "automatic",
    "knop_test": "button_test",
    "knop_stop": "button_stop",
    "wav_formaat": "wav_format",
}
OLD_BUTTON_KEYS = {"venster": "window", "klasse": "class", "nr": "index", "tekst": "text"}


def upgrade_config(cfg):
    """Translate Dutch setting names, so a learned button keeps working."""
    cfg = {OLD_KEYS.get(k, k): v for k, v in cfg.items()}
    for key in ("button_test", "button_stop"):
        if cfg.get(key):
            cfg[key] = {OLD_BUTTON_KEYS.get(k, k): v for k, v in cfg[key].items()}
    return cfg


# ---------------------------------------------------------------- spot logic
def mhz(spot):
    try:
        f = float(spot.get("freq"))
    except (TypeError, ValueError):
        return None
    return f / 1000 if f > 1000 else f


def is_qrt(spot):
    return (str(spot.get("type", "")).upper() == "QRT"
            or re.search(r"\bQRT\b", str(spot.get("comment") or ""), re.I) is not None)


def rejection_reason(spot, cfg):
    """None if the spot may be announced, otherwise the reason."""
    if not spot.get("call"):
        return "no call"
    if is_qrt(spot):
        return "QRT"
    if str(spot.get("type", "")).upper() == "TEST":
        return "test spot"
    f = mhz(spot)
    if f is None or not cfg["freq_min"] <= f <= cfg["freq_max"]:
        return "other band"
    if str(spot.get("mode", "")).strip().upper() not in cfg["modes"]:
        return "mode not selected"
    return None


def spot_key(spot):
    refs = sorted(str(r.get("reference", "")) for r in spot.get("references") or [])
    return "|".join([spot["call"].upper(), f"{mhz(spot):.3f}", *refs])


def age_min(spot):
    try:
        t = dt.datetime.fromisoformat(str(spot["time"]).replace("Z", "+00:00"))
    except (KeyError, ValueError):
        return 0
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    return (dt.datetime.now(dt.timezone.utc) - t).total_seconds() / 60


def freq_words(f):
    text = f"{f:.4f}"
    if text.endswith("0"):
        text = text[:-1]
    return " ".join("point" if c == "." else DIGITS[int(c)] for c in text)


def clean_call(call):
    """GB/PA3EFR/MM -> PA3EFR: keep only the part that is the actual call."""
    parts = [d for d in call.strip().upper().split("/") if d]
    # A full call contains a digit and ends in a letter.
    echte = [d for d in parts if re.search(r"\d", d) and d[-1].isalpha()]
    return max(reversed(echte or parts), key=len, default=call)


def call_ssml(call, phonetic):
    parts = []
    for i, part in enumerate(call.upper().split("/")):
        if i:
            parts.append("stroke")
        if phonetic:
            parts.append(" ".join(PHONETIC.get(c, DIGITS[int(c)] if c in "0123456789" else "")
                                  for c in part))
        else:
            parts.append(f'<say-as interpret-as="characters">{escape(part)}</say-as>')
    return " ".join(parts)


def spot_text(spot, cfg):
    return (f'Station {call_ssml(clean_call(spot["call"]), cfg["phonetic"])}. <break time="300ms"/> '
            f'Frequency {freq_words(mhz(spot))}.')


def node_text(cfg, hour=None):
    text = f'This is Wires X node {call_ssml(cfg["node"], cfg["phonetic"])}.'
    if hour is not None:
        name = "zero" if hour == 0 else HOURS[hour]
        text += f' <break time="300ms"/> The time is {name} hundred hours.'
    return text


# ---------------------------------------------------------------- audio
def tones(rate):
    """700 Hz and 1200 Hz, 450 ms each, then 100 ms of silence."""
    out = array.array("h")
    fade = int(rate * 0.01)
    for hz in (700, 1200):
        n = int(rate * 0.45)
        for i in range(n):
            gain = min(1.0, i / fade, (n - 1 - i) / fade)
            out.append(int(16000 * gain * math.sin(2 * math.pi * hz * i / rate)))
    out.extend([0] * int(rate * 0.1))
    return out


def speech(ssml, cfg, rate):
    """Speech using the built-in Windows voice (PowerShell / System.Speech)."""
    if not WINDOWS:                                  # for testing only
        return array.array("h", [0] * rate)
    xml = FOLDER / "speech.ssml"
    out = FOLDER / "speech.wav"
    xml.write_text('<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" '
                   f'xml:lang="en-US">{ssml}</speak>', encoding="utf-8")
    voice = cfg["voice"].replace("'", "''")
    script = f"""
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Speech
$s=New-Object System.Speech.Synthesis.SpeechSynthesizer
try {{ $s.SelectVoice('{voice}') }} catch {{ }}
$s.Rate={int(cfg["speech_rate"])}
$f=New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo({rate},[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,[System.Speech.AudioFormat.AudioChannel]::Mono)
$s.SetOutputToWaveFile('{out}',$f)
$s.SpeakSsml([IO.File]::ReadAllText('{xml}',[Text.Encoding]::UTF8))
$s.Dispose()
"""
    code = base64.b64encode(script.encode("utf-16-le")).decode()
    r = subprocess.run(["powershell", "-NoProfile", "-EncodedCommand", code],
                       capture_output=True, timeout=60,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    if r.returncode:
        raise RuntimeError("Creating speech failed: " + r.stderr.decode(errors="ignore")[:300])
    with wave.open(str(out), "rb") as w:
        data = array.array("h")
        data.frombytes(w.readframes(w.getnframes()))
    return data


def detect_format(cfg):
    """Copy the format of the spot.wav that already worked in WIRES-X."""
    if not cfg["wav_format"]:
        try:
            with wave.open(str(SPOT_WAV), "rb") as w:
                rate, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
            if ch not in (1, 2) or width not in (1, 2):
                raise wave.Error("unknown format")
            cfg["wav_format"] = [rate, ch, width]
        except (OSError, EOFError, wave.Error):
            return [16000, 1, 2]
    return cfg["wav_format"]


def apply_volume(mono, volume):
    """Scale the 16-bit samples by a factor (1.0 = original, 0.0 = silent).

    The factor comes from the config (volume) or the volume control on screen.
    """
    try:
        factor = float(volume)
    except (TypeError, ValueError):
        return mono
    if factor == 1.0:
        return mono
    factor = max(0.0, factor)
    return array.array("h", (max(-32768, min(32767, int(x * factor))) for x in mono))


def write_wav(path, mono, fmt, volume=1.0):
    rate, ch, width = fmt
    mono = apply_volume(mono, volume)
    data = mono
    if ch == 2:
        data = array.array("h", (s for x in mono for s in (x, x)))
    raw = bytes((s >> 8) + 128 for s in data) if width == 1 else data.tobytes()
    tmp = path.with_suffix(".tmp")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(ch)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(raw)
    for attempt in range(20):        # WIRES-X may still be holding the file
        try:
            os.replace(tmp, path)
            break
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.5)
    return len(mono) / rate


def make_broadcast(path, ssml, with_tones, cfg):
    fmt = detect_format(cfg)
    rate = fmt[0]
    mono = array.array("h", [0] * int(rate * cfg["lead_in_sec"]))
    if with_tones:
        mono.extend(tones(rate))
    mono.extend(speech(ssml, cfg, rate))
    return write_wav(path, mono, fmt, cfg.get("volume", 1.0))


# ---------------------------------------------------------------- WIRES-X buttons
if WINDOWS:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    ENUM = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [ENUM, wintypes.LPARAM]
    user32.EnumChildWindows.argtypes = [wintypes.HWND, ENUM, wintypes.LPARAM]
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetDlgCtrlID.argtypes = [wintypes.HWND]
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowEnabled.argtypes = [wintypes.HWND]
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                    wintypes.WPARAM, wintypes.LPARAM]

    def _text(h, func):
        buf = ctypes.create_unicode_buffer(256)
        func(h, buf, 256)
        return buf.value

    def _windows(parent=None):
        handles = []

        def callback(h, _):
            handles.append(h)
            return True

        if parent:
            user32.EnumChildWindows(parent, ENUM(callback), 0)
        else:
            user32.EnumWindows(ENUM(callback), 0)
        return handles

    def button_under_mouse():
        p = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(p))
        hit = user32.WindowFromPoint(p)
        if not hit:
            return None
        main_win = user32.GetAncestor(hit, 2)          # GA_ROOT
        candidates = []
        for h in _windows(main_win):
            class_name = _text(h, user32.GetClassNameW)
            r = wintypes.RECT()
            user32.GetWindowRect(h, ctypes.byref(r))
            group_box = (user32.GetWindowLongW(h, -16) & 0xF) == 7
            if ("button" in class_name.lower() and not group_box and user32.IsWindowVisible(h)
                    and r.left <= p.x < r.right and r.top <= p.y < r.bottom):
                candidates.append(((r.right - r.left) * (r.bottom - r.top), h, class_name))
        if not candidates:
            return None
        _, button, class_name = min(candidates, key=lambda k: k[0])
        cid = user32.GetDlgCtrlID(button)
        matches = [h for h in _windows(main_win) if user32.GetDlgCtrlID(h) == cid
                  and _text(h, user32.GetClassNameW) == class_name]
        return {"window": _text(main_win, user32.GetWindowTextW), "class": class_name,
                "id": cid, "index": matches.index(button),
                "text": _text(button, user32.GetWindowTextW)}

    def press(button):
        for top in _windows():
            if (not user32.IsWindowVisible(top)
                    or _text(top, user32.GetWindowTextW) != button["window"]):
                continue
            matches = [h for h in _windows(top) if user32.GetDlgCtrlID(h) == button["id"]
                      and _text(h, user32.GetClassNameW) == button["class"]]
            if len(matches) > button["index"]:
                h = matches[button["index"]]
                if not user32.IsWindowEnabled(h):
                    raise RuntimeError("Button in WIRES-X is greyed out (inactive)")
                user32.SetForegroundWindow(top)
                time.sleep(0.3)
                if not user32.PostMessageW(h, 0x00F5, 0, 0):     # BM_CLICK
                    raise RuntimeError("Click refused (is WIRES-X running as administrator?)")
                return
        raise RuntimeError("Button not found: is Sound settings open in WIRES-X?")

    # ---- WIRES-X Connect menu
    user32.GetMenu.argtypes = [wintypes.HWND]
    user32.GetMenu.restype = wintypes.HMENU
    user32.GetSubMenu.argtypes = [wintypes.HMENU, ctypes.c_int]
    user32.GetSubMenu.restype = wintypes.HMENU
    user32.GetMenuItemCount.argtypes = [wintypes.HMENU]
    user32.GetMenuItemID.argtypes = [wintypes.HMENU, ctypes.c_int]
    user32.GetMenuItemID.restype = wintypes.UINT
    user32.GetMenuStringW.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.LPWSTR,
                                      ctypes.c_int, wintypes.UINT]
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                    wintypes.WPARAM, wintypes.LPCWSTR]

    def _menu_items(menu):
        for i in range(user32.GetMenuItemCount(menu)):
            buf = ctypes.create_unicode_buffer(256)
            user32.GetMenuStringW(menu, i, buf, 256, 0x400)          # MF_BYPOSITION
            yield i, buf.value.replace("&", "").split("\t")[0].strip().lower()

    def _menu_candidates(prefix):
        """All Connect menu items that start with 'prefix'."""
        found = []
        for top in _windows():
            menubar = user32.GetMenu(top) if user32.IsWindowVisible(top) else None
            if not menubar:
                continue
            for i, name in _menu_items(menubar):
                sub = user32.GetSubMenu(menubar, i)
                if not sub or not name.startswith("connect"):
                    continue
                for j, item in _menu_items(sub):
                    if item.startswith(prefix):
                        found.append((item, top, sub, j))
        return found

    def _menu_dump():
        """The full menu of the visible windows as text (for the log)."""
        lines = []
        for top in _windows():
            menubar = user32.GetMenu(top) if user32.IsWindowVisible(top) else None
            if not menubar:
                continue
            name = _text(top, user32.GetWindowTextW)
            for i, item in _menu_items(menubar):
                sub = user32.GetSubMenu(menubar, i)
                if not sub:
                    lines.append(f"{name} > {item}")
                    continue
                for j, subitem in _menu_items(sub):
                    cid = user32.GetMenuItemID(sub, j)
                    lines.append(f"{name} > {item} > {subitem} (id {cid})")
        return lines

    def _menu_command(prefix):
        """Choose the Connect menu item that starts with 'prefix'."""
        for top in _windows():
            menubar = user32.GetMenu(top) if user32.IsWindowVisible(top) else None
            if not menubar:
                continue
            for i, name in _menu_items(menubar):
                sub = user32.GetSubMenu(menubar, i)
                if not sub or not name.startswith("connect"):
                    continue
                for j, item in _menu_items(sub):
                    if item.startswith(prefix):
                        user32.SetForegroundWindow(top)
                        time.sleep(0.3)
                        user32.PostMessageW(top, 0x0111, user32.GetMenuItemID(sub, j), 0)
                        return                                       # WM_COMMAND
        raise RuntimeError(f"Menu item Connect -> '{prefix}' not found in WIRES-X")

    def _button_visible(button):
        for top in _windows():
            if (not user32.IsWindowVisible(top)
                    or _text(top, user32.GetWindowTextW) != button["window"]):
                continue
            matches = [h for h in _windows(top) if user32.GetDlgCtrlID(h) == button["id"]
                      and _text(h, user32.GetClassNameW) == button["class"]]
            if len(matches) > button["index"] and user32.IsWindowVisible(matches[button["index"]]):
                return True
        return False

    def _trees(top):
        return [h for h in _windows(top)
                if "systreeview" in _text(h, user32.GetClassNameW).lower()]

    def _select_sound_settings(button, window):
        for tree in _trees(window):
            for letter in "sound":          # typing in the tree selects the line
                user32.PostMessageW(tree, 0x0102, ord(letter), 0)        # WM_CHAR
        for _ in range(50):
            time.sleep(0.1)
            if _button_visible(button):
                return
        raise RuntimeError("Could not select Sound settings in the settings window")

    def _open_file_settings():
        for top in _windows():
            menubar = user32.GetMenu(top) if user32.IsWindowVisible(top) else None
            if not menubar:
                continue
            for i, name in _menu_items(menubar):
                sub = user32.GetSubMenu(menubar, i)
                if not sub or not name.startswith("file"):
                    continue
                for j, item in _menu_items(sub):
                    if item.startswith("settings"):
                        user32.SetForegroundWindow(top)
                        time.sleep(0.3)
                        user32.PostMessageW(top, 0x0111, user32.GetMenuItemID(sub, j), 0)
                        return
        raise RuntimeError("Menu item File -> Settings not found in WIRES-X")

    def open_sound_settings(button):
        """Make sure Sound settings is visible. Returns the window to close afterwards."""
        if _button_visible(button):
            return None                      # was already open: do not close
        for top in _windows():              # window open, but on another page
            if (user32.IsWindowVisible(top) and _trees(top)
                    and _text(top, user32.GetWindowTextW) == button["window"]):
                _select_sound_settings(button, top)
                return None
        before = set(_windows())
        _open_file_settings()
        for _ in range(50):
            time.sleep(0.1)
            for top in _windows():
                if top not in before and user32.IsWindowVisible(top) and _trees(top):
                    time.sleep(1)
                    try:
                        _select_sound_settings(button, top)
                    except RuntimeError:
                        close_window(top)
                        raise
                    return top
        raise RuntimeError("Settings window not recognised after File -> Settings")

    def close_window(window):
        user32.PostMessageW(window, 0x0010, 0, 0)                   # WM_CLOSE
        for _ in range(30):                    # wait up to 3 s until it is gone
            time.sleep(0.1)
            if not (user32.IsWindow(window) and user32.IsWindowVisible(window)):
                return
        time.sleep(0.5)

    def _settings_window(title):
        """The WIRES-X settings window, if it is open."""
        if not title:
            return None
        for top in _windows():
            if user32.IsWindowVisible(top) and _text(top, user32.GetWindowTextW) == title:
                return top
        return None

    def close_settings(title, maxsec=20):
        """Close the WIRES-X settings window and wait until it is really gone.

        While that window is open, WIRES-X refuses to connect to a room
        (attempt 1 is refused, the next succeeds). So: close first,
        then connect.
        """
        window = _settings_window(title)
        if not window:
            return True
        user32.PostMessageW(window, 0x0010, 0, 0)              # WM_CLOSE
        for i in range(int(maxsec * 10)):
            time.sleep(0.1)
            if not _settings_window(title):
                return True
            if i == 20:                                         # after 2 s, force close again
                user32.PostMessageW(window, 0x0112, 0xF060, 0)  # WM_SYSCOMMAND SC_CLOSE
        return not _settings_window(title)

    def disconnect():
        _menu_command("disconnect")

    def _connect_window():
        """The 'Connect To' window: (window, text field, OK button)."""
        for top in _windows():
            if not user32.IsWindowVisible(top):
                continue
            parts = [(h, _text(h, user32.GetClassNameW).lower()) for h in _windows(top)]
            field = next((h for h, k in parts if k in ("edit", "combobox")), None)
            ok = next((h for h, k in parts if k == "button" and (
                user32.GetDlgCtrlID(h) == 1 or _text(h, user32.GetWindowTextW)
                .replace("&", "").lower() in ("ok", "connect"))), None)
            if field and ok:
                return top, field, ok
        return None, None, None

    def connect(room):
        """Request a connection to 'room'. True if successful.

        An already open dialog is reused, so the script can keep trying
        without leaving a second dialog open.
        WIRES-X refuses the connection while it is still transmitting.
        """
        top, field, ok = _connect_window()
        if field is None:
            candidates = _menu_candidates("connect to")
            candidates.sort(key=lambda k: (len(k[0]), k[0]))   # shortest name first
            for item, window, sub, j in candidates:
                cid = user32.GetMenuItemID(sub, j)
                if not cid:
                    continue                       # submenu without a command
                user32.SetForegroundWindow(window)
                time.sleep(0.3)
                user32.PostMessageW(window, 0x0111, cid, 0)
                for _ in range(100):              # wait up to 10 s for the dialog
                    time.sleep(0.1)
                    top, field, ok = _connect_window()
                    if field:
                        break
                if field:
                    break
        if field is None:
            raise RuntimeError("'Connect To' window not recognised")
        user32.SendMessageW(field, 0x000C, 0, ctypes.c_wchar_p(room))   # WM_SETTEXT
        user32.SetForegroundWindow(top)
        time.sleep(0.3)
        user32.PostMessageW(ok, 0x00F5, 0, 0)            # BM_CLICK
        time.sleep(1.0)
        if user32.IsWindow(top) and user32.IsWindowVisible(top):
            close_window(top)          # otherwise WIRES-X is left with a modal window
            return False                # WIRES-X refused (still transmitting)
        return True
else:
    def button_under_mouse():
        return None

    def press(button):
        print("[simulation] press", button)

    def open_sound_settings(button):
        print("[simulation] open Sound settings")
        return 1

    def close_window(window):
        print("[simulation] close Sound settings")

    def close_settings(title):
        print("[simulation] close settings window:", title)

    def disconnect():
        print("[simulation] disconnect")

    def connect(room):
        print("[simulation] connect to", room)
        return True


# ---------------------------------------------------------------- application
class App:
    def __init__(self, root):
        FOLDER.mkdir(parents=True, exist_ok=True)
        self.root = root
        self.cfg = dict(DEFAULTS)
        try:
            self.cfg.update(upgrade_config(json.loads(CONFIG.read_text(encoding="utf-8"))))
        except (OSError, ValueError):
            pass
        try:
            old_seen = FOLDER / "gezien.json"
            source = SEEN if SEEN.exists() else old_seen
            self.seen = json.loads(source.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.seen = {}
        self.cfg["wav_format"] = self.cfg["wav_format"] or None
        detect_format(self.cfg)
        self.save()
        self.ui = queue.Queue()
        self.pending, self.counter = [], itertools.count()
        self.lock = threading.Condition()
        self.qrt = {}
        self.room_warnd = False
        self.build_ui()
        for task in (self.read_spots, self.transmitter, self.clock):
            threading.Thread(target=task, daemon=True).start()
        self.refresh()

    # ---- screen
    def build_ui(self):
        r = self.root
        r.title("PA3EFR Bunker Spot Announcer")
        r.geometry("760x530")
        frame = ttk.Frame(r, padding=10)
        frame.pack(fill="both", expand=True)
        self.var = {}
        for i, (name, label) in enumerate((("status", "WWBOTA"), ("received", "Last received"),
                                           ("sent", "Last transmitted"),
                                           ("next", "Next hourly ID"))):
            ttk.Label(frame, text=label + ":").grid(row=i, column=0, sticky="w")
            self.var[name] = tk.StringVar(value="-")
            ttk.Label(frame, textvariable=self.var[name]).grid(row=i, column=1, sticky="w", padx=8)
        self.auto = tk.BooleanVar(value=self.cfg["automatic"])
        ttk.Checkbutton(frame, text="Automatic transmission ON", variable=self.auto,
                        command=self.toggle_auto).grid(row=4, column=0, columnspan=2, sticky="w", pady=6)
        row1 = ttk.Frame(frame)
        row1.grid(row=5, column=0, columnspan=2, sticky="w")
        ttk.Button(row1, text="Learn Test button",
                   command=lambda: self.learn("button_test")).pack(side="left")
        ttk.Button(row1, text="Learn Stop button (optional)",
                   command=lambda: self.learn("button_stop")).pack(side="left", padx=4)
        row2 = ttk.Frame(frame)
        row2.grid(row=6, column=0, columnspan=2, sticky="w", pady=4)
        for text, kind, transmit in (("Preview spot", "spot", False),
                                     ("Preview hourly ID", "hour", False),
                                     ("SEND test spot", "spot", True),
                                     ("SEND hourly ID", "hour", True)):
            ttk.Button(row2, text=text, command=lambda s=kind, z=transmit: self.trial(s, z)
                       ).pack(side="left", padx=(0, 4))
        row3 = ttk.Frame(frame)
        row3.grid(row=7, column=0, columnspan=2, sticky="w", pady=(0, 4))
        ttk.Label(row3, text="Room ID to reconnect to (empty = not in a room):"
                  ).pack(side="left")
        self.room = tk.StringVar(value=self.cfg["room_id"])
        ttk.Entry(row3, textvariable=self.room, width=22).pack(side="left", padx=6)
        self.room.trace_add("write", self.save_room)
        row4 = ttk.Frame(frame)
        row4.grid(row=8, column=0, columnspan=2, sticky="w", pady=(0, 4))
        ttk.Label(row4, text="Spot volume (0 - 150%):").pack(side="left")
        self.vol = tk.StringVar(value=f"{round(float(self.cfg.get('volume', 1.0)) * 100)}")
        ttk.Spinbox(row4, from_=0, to=150, increment=5, width=6,
                    textvariable=self.vol).pack(side="left", padx=6)
        ttk.Label(row4, text="% (100 = original volume)").pack(side="left")
        self.vol.trace_add("write", self.save_volume)
        self.textbox = tk.Text(frame, height=15, state="disabled", wrap="word")
        self.textbox.grid(row=9, column=0, columnspan=2, sticky="nsew")
        frame.rowconfigure(9, weight=1)
        frame.columnconfigure(1, weight=1)

    def refresh(self):
        while not self.ui.empty():
            name, value = self.ui.get()
            if name == "log":
                self.textbox.configure(state="normal")
                self.textbox.insert("end", value + "\n")
                if int(self.textbox.index("end-1c").split(".")[0]) > 500:
                    self.textbox.delete("1.0", "2.0")
                self.textbox.see("end")
                self.textbox.configure(state="disabled")
            else:
                self.var[name].set(value)
        now = dt.datetime.now()
        next_hour = now.replace(minute=0, second=0) + dt.timedelta(hours=1)
        self.var["next"].set(next_hour.strftime("%H:%M"))
        self.root.after(300, self.refresh)

    def log(self, text):
        line = f"{dt.datetime.now():%d %b %H:%M:%S}  {text}"
        self.ui.put(("log", line))
        try:
            with LOG_FILE.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass

    def save(self):
        CONFIG.write_text(json.dumps(self.cfg, indent=2), encoding="utf-8")

    def save_volume(self, *_):
        """Volume control in percent -> factor for the wav."""
        try:
            value = float(str(self.vol.get()).replace(",", "."))
        except ValueError:
            return
        value = max(0.0, min(1.5, value / 100.0))
        self.cfg["volume"] = value
        self.save()

    def save_room(self, *_):
        self.cfg["room_id"] = self.room.get().strip()
        self.save()

    def toggle_auto(self):
        if self.auto.get() and not self.cfg["button_test"]:
            self.auto.set(False)
            self.log("Learn the Test button first.")
        self.cfg["automatic"] = self.auto.get()
        self.save()
        if not self.cfg["automatic"]:
            with self.lock:
                self.pending.clear()
        self.log("Automatic transmission " + ("ON" if self.cfg["automatic"] else "OFF"))

    def learn(self, which):
        self.log("Point the mouse at the button in WIRES-X (do not click). I will read it in 5 seconds.")

        def finish():
            button = button_under_mouse()
            if not button:
                self.log("No standard Windows button found under the mouse.")
                return
            self.cfg[which] = button
            self.save()
            self.log(f"Learned: '{button['text']}' in window '{button['window']}' (id {button['id']})")

        self.root.after(5000, finish)

    # ---- queue
    def schedule(self, prio, kind, spot=None, hour=None, transmit=True, trial=False):
        with self.lock:
            heapq.heappush(self.pending, (prio, next(self.counter),
                                           dict(kind=kind, spot=spot, hour=hour, transmit=transmit,
                                                trial=trial, since=time.time())))
            self.lock.notify()

    def trial(self, kind, transmit):
        if transmit and not self.cfg["button_test"]:
            self.log("Learn the Test button first.")
            return
        example = {"call": "M0NOP", "freq": 7.123, "mode": "SSB"}
        self.schedule(0, kind, spot=example, hour=dt.datetime.now().hour,
                  transmit=transmit, trial=True)

    def transmitter(self):
        while True:
            with self.lock:
                while not self.pending:
                    self.lock.wait()
                _, _, item = heapq.heappop(self.pending)
            try:
                self.process(item)
            except Exception as error:
                self.log(f"ERROR: {error}")

    def process(self, item):
        spot, kind = item["spot"], item["kind"]
        if kind == "spot" and not item["trial"]:
            if time.time() - item["since"] > self.cfg["max_age_min"] * 60:
                return self.log(f"Too old, not announced: {spot['call']}")
            if self.qrt.get(spot["call"].upper(), 0) >= item["since"]:
                return self.log(f"QRT in the meantime: {spot['call']}")
        ssml = spot_text(spot, self.cfg) if kind == "spot" else node_text(self.cfg, item["hour"])
        name = f"{spot['call']} {mhz(spot):.3f}" if kind == "spot" else f"hourly ID {item['hour']:02d}:00"
        path = SPOT_WAV if item["transmit"] else FOLDER / "preview.wav"
        duration = make_broadcast(path, ssml, kind == "spot", self.cfg)
        if not item["transmit"]:
            if WINDOWS:
                winsound.PlaySound(str(path), winsound.SND_FILENAME)
            return self.log(f"Previewed: {name}")
        room = str(self.cfg["room_id"]).strip()
        if room:
            disconnect()
            self.log("Disconnected from the room")
        elif not self.room_warnd:
            self.room_warnd = True
            self.log("No Room ID set: WIRES-X stays connected, "
                     "so the Test button stays greyed out")
        opened = None
        try:
            if room:
                time.sleep(self.cfg["wait_after_disconnect_sec"])
            opened = open_sound_settings(self.cfg["button_test"])
            press(self.cfg["button_test"])
            self.log(f"TRANSMITTED: {name}")
            self.ui.put(("sent", f"{name}  ({dt.datetime.now():%H:%M})"))
            margin = max(2.0, float(self.cfg["post_tx_margin_sec"]))
            wait_time = duration + margin
            self.log(f"Transmission {duration:.1f} s; waiting {wait_time:.1f} s until TX is free")
            time.sleep(wait_time)
            if self.cfg["button_stop"]:
                press(self.cfg["button_stop"])
                time.sleep(1)
        finally:
            if opened:
                close_window(opened)
            # close the settings window, or WIRES-X refuses the connection
            close_settings((self.cfg["button_test"] or {}).get("window", ""))
            if room:                      # return to the room, also after an error
                self.reconnect(room)
        # Idle state: if WIRES-X plays its own interval ID, no old spot is heard.
        make_broadcast(SPOT_WAV, node_text(self.cfg), False, self.cfg)

    def reconnect(self, room):
        """Reconnect to the room; keep trying until it succeeds.

        WIRES-X refuses the connection while it is still transmitting, so it
        may be necessary to wait and try again.
        """
        attempts = int(self.cfg.get("connect_attempts", 6))
        pause = float(self.cfg.get("connect_pause_sec", 5))
        title = (self.cfg["button_test"] or {}).get("window", "")
        for attempt in range(1, attempts + 1):
            close_settings(title)           # otherwise WIRES-X refuses the connection
            try:
                if connect(room):
                    self.log(f"Connection requested to room {room}")
                    return True
                self.log(f"Connection to room {room} refused "
                         f"(attempt {attempt}/{attempts})"
                         + (" - Settings window is still open"
                            if WINDOWS and _settings_window(title) else ""))
            except Exception as error:
                self.log(f"Connecting to room {room} failed "
                         f"(attempt {attempt}/{attempts}): {error}")
            if attempt < attempts:
                time.sleep(pause)
        self.log(f"NO connection to room {room} after {attempts} attempts")
        if WINDOWS:
            for line in _menu_dump():
                self.log("  WIRES-X menu: " + line)
        return False

    def clock(self):
        last = None
        while True:
            now = dt.datetime.now()
            block = int(time.time() // 3600)
            if now.minute == 0 and now.second < 30 and block != last:
                last = block
                if self.cfg["automatic"]:
                    self.schedule(1, "hour", hour=now.hour)      # priority over spots (2)
            time.sleep(1)

    # ---- spots
    def handle(self, spot):
        call = str(spot.get("call") or "").upper()
        reason = rejection_reason(spot, self.cfg)
        if reason == "QRT":
            self.qrt[call] = time.time()
        if reason:
            return
        now = time.time()
        self.seen = {k: t for k, t in self.seen.items()
                       if now - t < self.cfg["repeat_block_hours"] * 3600}
        key = spot_key(spot)
        if key in self.seen or age_min(spot) > self.cfg["max_age_min"]:
            return
        self.seen[key] = now
        SEEN.write_text(json.dumps(self.seen), encoding="utf-8")
        name = f"{call} {mhz(spot):.3f} SSB"
        self.log(f"New spot: {name}")
        self.ui.put(("received", f"{name}  ({dt.datetime.now():%H:%M})"))
        if self.cfg["automatic"]:
            self.schedule(2, "spot", spot=spot)

    def read_spots(self):
        while True:
            try:
                request = urllib.request.Request(self.cfg["api_url"], headers={
                    "Accept": "text/event-stream",
                    "User-Agent": "PA3EFR-Bunker-Announcer/1.0"})
                with urllib.request.urlopen(request, timeout=120) as response:
                    self.ui.put(("status", "connected"))
                    data = []
                    for line in response:
                        line = line.decode("utf-8", "replace").rstrip("\r\n")
                        if line.startswith("data:"):
                            data.append(line[5:].lstrip())
                        elif not line and data:
                            try:
                                payload = json.loads("\n".join(data))
                                for spot in payload if isinstance(payload, list) else [payload]:
                                    self.handle(spot)
                            except Exception as error:
                                self.log(f"Unreadable spot skipped: {error}")
                            data = []
                self.ui.put(("status", "connection closed, reconnecting..."))
            except TimeoutError:
                self.ui.put(("status", "no data, reconnecting..."))
            except Exception as error:
                self.ui.put(("status", f"no connection: {error}"))
            time.sleep(5)


if __name__ == "__main__":
    if WINDOWS:
        ctypes.windll.user32.SetProcessDPIAware()
    window = tk.Tk()
    App(window)
    window.mainloop()