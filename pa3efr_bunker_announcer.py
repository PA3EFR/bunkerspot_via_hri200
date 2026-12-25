"""PA3EFR Bunker Spot Announcer  (Windows 11, Python 3.9+, geen extra pakketten)

Leest WWBOTA-spots live, maakt C:\\PA3EFR_Bunker\\spot.wav en drukt op de
Test-knop in WIRES-X (Sound settings -> ID -> WAVE FILE).
De Test-knop werkt niet zolang je met een room/node verbonden bent. Is er een
Room-ID ingevuld, dan ontkoppelt het script eerst, zendt uit en verbindt terug.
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

MAP = Path(r"C:\PA3EFR_Bunker") if WINDOWS else Path.cwd() / "PA3EFR_Bunker"
SPOT_WAV = MAP / "spot.wav"          # dit bestand is in WIRES-X geselecteerd
CONFIG = MAP / "config.json"
GEZIEN = MAP / "gezien.json"
LOGBOEK = MAP / "logboek.txt"

STANDAARD = {
    "api_url": "https://api.wwbota.org/spots/?age=1",
    "node": "PA3EFR",
    "freq_min": 7.000,
    "freq_max": 7.200,
    "modes": ["SSB"],
    "stem": "Microsoft Zira Desktop",
    "spreeksnelheid": -1,            # -10 (traag) t/m 10 (snel)
    "fonetisch": False,              # True = Mike Zero Alpha Bravo Charlie
    "voorloop_sec": 0.3,             # stilte zodat de squelch kan openen
    "volume" : 0.3,
    "max_leeftijd_min": 10,          # oudere spots niet meer omroepen
    "herhaal_blok_uren": 4,          # zelfde station/freq/bunker zolang stil
    "marge_na_uitzending_sec": 3,
    "room_id": "",                   # leeg = niet ontkoppelen/terugverbinden
    "wacht_na_ontkoppelen_sec": 2,
    "verbind_pogingen": 6,             # hoe vaak proberen terug te verbinden
    "pauze_verbinden_sec": 5,          # wachttijd tussen de pogingen
    "automatisch": False,
    "knop_test": None,               # wordt gevuld met "Test-knop aanleren"
    "knop_stop": None,               # optioneel
    "wav_formaat": None,             # [rate, kanalen, bytes per sample]
}

NAVO = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", (
    "Alfa Bravo Charlie Delta Echo Foxtrot Golf Hotel India Juliett Kilo Lima Mike "
    "November Oscar Papa Quebec Romeo Sierra Tango Uniform Victor Whiskey X-ray "
    "Yankee Zulu").split()))
CIJFERS = "zero one two three four five six seven eight nine".split()
UREN = CIJFERS + ("ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
                  "eighteen nineteen twenty").split() + [
    "twenty one", "twenty two", "twenty three"]


# ---------------------------------------------------------------- spotlogica
def mhz(spot):
    try:
        f = float(spot.get("freq"))
    except (TypeError, ValueError):
        return None
    return f / 1000 if f > 1000 else f


def is_qrt(spot):
    return (str(spot.get("type", "")).upper() == "QRT"
            or re.search(r"\bQRT\b", str(spot.get("comment") or ""), re.I) is not None)


def afwijsreden(spot, cfg):
    """None als de spot omgeroepen mag worden, anders de reden."""
    if not spot.get("call"):
        return "geen call"
    if is_qrt(spot):
        return "QRT"
    if str(spot.get("type", "")).upper() == "TEST":
        return "testspot"
    f = mhz(spot)
    if f is None or not cfg["freq_min"] <= f <= cfg["freq_max"]:
        return "andere band"
    if str(spot.get("mode", "")).strip().upper() not in cfg["modes"]:
        return "geen SSB"
    return None


def sleutel(spot):
    refs = sorted(str(r.get("reference", "")) for r in spot.get("references") or [])
    return "|".join([spot["call"].upper(), f"{mhz(spot):.3f}", *refs])


def leeftijd_min(spot):
    try:
        t = dt.datetime.fromisoformat(str(spot["time"]).replace("Z", "+00:00"))
    except (KeyError, ValueError):
        return 0
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    return (dt.datetime.now(dt.timezone.utc) - t).total_seconds() / 60


def freq_woorden(f):
    tekst = f"{f:.4f}"
    if tekst.endswith("0"):
        tekst = tekst[:-1]
    return " ".join("point" if c == "." else CIJFERS[int(c)] for c in tekst)


def zuivere_call(call):
    """GB/PA3EFR/MM -> PA3EFR: houd alleen het deel dat de eigenlijke call is."""
    delen = [d for d in call.strip().upper().split("/") if d]
    # Een volledige call bevat een cijfer en eindigt op een letter.
    echte = [d for d in delen if re.search(r"\d", d) and d[-1].isalpha()]
    return max(reversed(echte or delen), key=len, default=call)


def call_ssml(call, fonetisch):
    delen = []
    for i, deel in enumerate(call.upper().split("/")):
        if i:
            delen.append("stroke")
        if fonetisch:
            delen.append(" ".join(NAVO.get(c, CIJFERS[int(c)] if c in "0123456789" else "")
                                  for c in deel))
        else:
            delen.append(f'<say-as interpret-as="characters">{escape(deel)}</say-as>')
    return " ".join(delen)


def spot_tekst(spot, cfg):
    return (f'Station {call_ssml(zuivere_call(spot["call"]), cfg["fonetisch"])}. <break time="300ms"/> '
            f'Frequency {freq_woorden(mhz(spot))}.')


def node_tekst(cfg, uur=None):
    tekst = f'This is Wires X node {call_ssml(cfg["node"], cfg["fonetisch"])}.'
    if uur is not None:
        naam = "zero" if uur == 0 else UREN[uur]
        tekst += f' <break time="300ms"/> The time is {naam} hundred hours.'
    return tekst


# ---------------------------------------------------------------- audio
def tonen(rate):
    """700 Hz en 1200 Hz, elk 450 ms, daarna 100 ms stilte."""
    uit = array.array("h")
    fade = int(rate * 0.01)
    for hz in (700, 1200):
        n = int(rate * 0.45)
        for i in range(n):
            demp = min(1.0, i / fade, (n - 1 - i) / fade)
            uit.append(int(16000 * demp * math.sin(2 * math.pi * hz * i / rate)))
    uit.extend([0] * int(rate * 0.1))
    return uit


def spraak(ssml, cfg, rate):
    """Spraak via de ingebouwde Windows-stem (PowerShell / System.Speech)."""
    if not WINDOWS:                                  # alleen om te kunnen testen
        return array.array("h", [0] * rate)
    xml = MAP / "spraak.ssml"
    uit = MAP / "spraak.wav"
    xml.write_text('<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" '
                   f'xml:lang="en-US">{ssml}</speak>', encoding="utf-8")
    stem = cfg["stem"].replace("'", "''")
    script = f"""
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Speech
$s=New-Object System.Speech.Synthesis.SpeechSynthesizer
try {{ $s.SelectVoice('{stem}') }} catch {{ }}
$s.Rate={int(cfg["spreeksnelheid"])}
$f=New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo({rate},[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,[System.Speech.AudioFormat.AudioChannel]::Mono)
$s.SetOutputToWaveFile('{uit}',$f)
$s.SpeakSsml([IO.File]::ReadAllText('{xml}',[Text.Encoding]::UTF8))
$s.Dispose()
"""
    code = base64.b64encode(script.encode("utf-16-le")).decode()
    r = subprocess.run(["powershell", "-NoProfile", "-EncodedCommand", code],
                       capture_output=True, timeout=60,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    if r.returncode:
        raise RuntimeError("Spraak maken mislukt: " + r.stderr.decode(errors="ignore")[:300])
    with wave.open(str(uit), "rb") as w:
        data = array.array("h")
        data.frombytes(w.readframes(w.getnframes()))
    return data


def bepaal_formaat(cfg):
    """Neem het formaat over van de spot.wav die al in WIRES-X werkte."""
    if not cfg["wav_formaat"]:
        try:
            with wave.open(str(SPOT_WAV), "rb") as w:
                rate, ch, breedte = w.getframerate(), w.getnchannels(), w.getsampwidth()
            if ch not in (1, 2) or breedte not in (1, 2):
                raise wave.Error("onbekend formaat")
            cfg["wav_formaat"] = [rate, ch, breedte]
        except (OSError, EOFError, wave.Error):
            return [16000, 1, 2]
    return cfg["wav_formaat"]


def pas_volume(mono, volume):
    """Schaal de 16-bits samples met een factor (1.0 = origineel, 0.0 = stil).

    De factor komt uit de config (volume) of uit de volumeknop in het scherm.
    """
    try:
        factor = float(volume)
    except (TypeError, ValueError):
        return mono
    if factor == 1.0:
        return mono
    factor = max(0.0, factor)
    return array.array("h", (max(-32768, min(32767, int(x * factor))) for x in mono))


def schrijf_wav(pad, mono, formaat, volume=1.0):
    rate, ch, breedte = formaat
    mono = pas_volume(mono, volume)
    data = mono
    if ch == 2:
        data = array.array("h", (s for x in mono for s in (x, x)))
    ruw = bytes((s >> 8) + 128 for s in data) if breedte == 1 else data.tobytes()
    tmp = pad.with_suffix(".tmp")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(ch)
        w.setsampwidth(breedte)
        w.setframerate(rate)
        w.writeframes(ruw)
    for poging in range(20):        # WIRES-X kan het bestand nog even vasthouden
        try:
            os.replace(tmp, pad)
            break
        except PermissionError:
            if poging == 19:
                raise
            time.sleep(0.5)
    return len(mono) / rate


def maak_uitzending(pad, ssml, met_tonen, cfg):
    formaat = bepaal_formaat(cfg)
    rate = formaat[0]
    mono = array.array("h", [0] * int(rate * cfg["voorloop_sec"]))
    if met_tonen:
        mono.extend(tonen(rate))
    mono.extend(spraak(ssml, cfg, rate))
    return schrijf_wav(pad, mono, formaat, cfg.get("volume", 1.0))


# ---------------------------------------------------------------- WIRES-X knoppen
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

    def _tekst(h, functie):
        buf = ctypes.create_unicode_buffer(256)
        functie(h, buf, 256)
        return buf.value

    def _vensters(ouder=None):
        lijst = []

        def terug(h, _):
            lijst.append(h)
            return True

        if ouder:
            user32.EnumChildWindows(ouder, ENUM(terug), 0)
        else:
            user32.EnumWindows(ENUM(terug), 0)
        return lijst

    def knop_onder_muis():
        p = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(p))
        raak = user32.WindowFromPoint(p)
        if not raak:
            return None
        hoofd = user32.GetAncestor(raak, 2)          # GA_ROOT
        kandidaten = []
        for h in _vensters(hoofd):
            klasse = _tekst(h, user32.GetClassNameW)
            r = wintypes.RECT()
            user32.GetWindowRect(h, ctypes.byref(r))
            groepskader = (user32.GetWindowLongW(h, -16) & 0xF) == 7
            if ("button" in klasse.lower() and not groepskader and user32.IsWindowVisible(h)
                    and r.left <= p.x < r.right and r.top <= p.y < r.bottom):
                kandidaten.append(((r.right - r.left) * (r.bottom - r.top), h, klasse))
        if not kandidaten:
            return None
        _, knop, klasse = min(kandidaten, key=lambda k: k[0])
        cid = user32.GetDlgCtrlID(knop)
        gelijk = [h for h in _vensters(hoofd) if user32.GetDlgCtrlID(h) == cid
                  and _tekst(h, user32.GetClassNameW) == klasse]
        return {"venster": _tekst(hoofd, user32.GetWindowTextW), "klasse": klasse,
                "id": cid, "nr": gelijk.index(knop),
                "tekst": _tekst(knop, user32.GetWindowTextW)}

    def druk(knop):
        for top in _vensters():
            if (not user32.IsWindowVisible(top)
                    or _tekst(top, user32.GetWindowTextW) != knop["venster"]):
                continue
            gelijk = [h for h in _vensters(top) if user32.GetDlgCtrlID(h) == knop["id"]
                      and _tekst(h, user32.GetClassNameW) == knop["klasse"]]
            if len(gelijk) > knop["nr"]:
                h = gelijk[knop["nr"]]
                if not user32.IsWindowEnabled(h):
                    raise RuntimeError("Knop in WIRES-X is grijs (niet actief)")
                user32.SetForegroundWindow(top)
                time.sleep(0.3)
                if not user32.PostMessageW(h, 0x00F5, 0, 0):     # BM_CLICK
                    raise RuntimeError("Klik geweigerd (draait WIRES-X als administrator?)")
                return
        raise RuntimeError("Knop niet gevonden: staat Sound settings in WIRES-X open?")

    # ---- Connect-menu van WIRES-X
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

    def _menu_kandidaten(begin):
        """Alle Connect-menu-items die met 'begin' beginnen."""
        gevonden = []
        for top in _vensters():
            balk = user32.GetMenu(top) if user32.IsWindowVisible(top) else None
            if not balk:
                continue
            for i, naam in _menu_items(balk):
                sub = user32.GetSubMenu(balk, i)
                if not sub or not naam.startswith("connect"):
                    continue
                for j, item in _menu_items(sub):
                    if item.startswith(begin):
                        gevonden.append((item, top, sub, j))
        return gevonden

    def _menu_tekst():
        """Het volledige menu van de zichtbare vensters, als tekst (voor het log)."""
        regels = []
        for top in _vensters():
            balk = user32.GetMenu(top) if user32.IsWindowVisible(top) else None
            if not balk:
                continue
            naam = _tekst(top, user32.GetWindowTextW)
            for i, item in _menu_items(balk):
                sub = user32.GetSubMenu(balk, i)
                if not sub:
                    regels.append(f"{naam} > {item}")
                    continue
                for j, subitem in _menu_items(sub):
                    cid = user32.GetMenuItemID(sub, j)
                    regels.append(f"{naam} > {item} > {subitem} (id {cid})")
        return regels

    def _menu_opdracht(begin):
        """Kies in het Connect-menu het item dat met 'begin' begint."""
        for top in _vensters():
            balk = user32.GetMenu(top) if user32.IsWindowVisible(top) else None
            if not balk:
                continue
            for i, naam in _menu_items(balk):
                sub = user32.GetSubMenu(balk, i)
                if not sub or not naam.startswith("connect"):
                    continue
                for j, item in _menu_items(sub):
                    if item.startswith(begin):
                        user32.SetForegroundWindow(top)
                        time.sleep(0.3)
                        user32.PostMessageW(top, 0x0111, user32.GetMenuItemID(sub, j), 0)
                        return                                       # WM_COMMAND
        raise RuntimeError(f"Menu-item Connect -> '{begin}' niet gevonden in WIRES-X")

    def _knop_zichtbaar(knop):
        for top in _vensters():
            if (not user32.IsWindowVisible(top)
                    or _tekst(top, user32.GetWindowTextW) != knop["venster"]):
                continue
            gelijk = [h for h in _vensters(top) if user32.GetDlgCtrlID(h) == knop["id"]
                      and _tekst(h, user32.GetClassNameW) == knop["klasse"]]
            if len(gelijk) > knop["nr"] and user32.IsWindowVisible(gelijk[knop["nr"]]):
                return True
        return False

    def _bomen(top):
        return [h for h in _vensters(top)
                if "systreeview" in _tekst(h, user32.GetClassNameW).lower()]

    def _kies_sound_settings(knop, venster):
        for boom in _bomen(venster):
            for letter in "sound":          # typen in de boom selecteert de regel
                user32.PostMessageW(boom, 0x0102, ord(letter), 0)        # WM_CHAR
        for _ in range(50):
            time.sleep(0.1)
            if _knop_zichtbaar(knop):
                return
        raise RuntimeError("Sound settings kiezen in het instellingenvenster is niet gelukt")

    def _open_file_settings():
        for top in _vensters():
            balk = user32.GetMenu(top) if user32.IsWindowVisible(top) else None
            if not balk:
                continue
            for i, naam in _menu_items(balk):
                sub = user32.GetSubMenu(balk, i)
                if not sub or not naam.startswith("file"):
                    continue
                for j, item in _menu_items(sub):
                    if item.startswith("settings"):
                        user32.SetForegroundWindow(top)
                        time.sleep(0.3)
                        user32.PostMessageW(top, 0x0111, user32.GetMenuItemID(sub, j), 0)
                        return
        raise RuntimeError("Menu-item File -> Settings niet gevonden in WIRES-X")

    def open_geluid(knop):
        """Zorg dat Sound settings zichtbaar is. Geeft terug welk venster straks dicht moet."""
        if _knop_zichtbaar(knop):
            return None                      # stond al open: niet sluiten
        for top in _vensters():              # venster open, maar op een andere pagina
            if (user32.IsWindowVisible(top) and _bomen(top)
                    and _tekst(top, user32.GetWindowTextW) == knop["venster"]):
                _kies_sound_settings(knop, top)
                return None
        voor = set(_vensters())
        _open_file_settings()
        for _ in range(50):
            time.sleep(0.1)
            for top in _vensters():
                if top not in voor and user32.IsWindowVisible(top) and _bomen(top):
                    time.sleep(1)
                    try:
                        _kies_sound_settings(knop, top)
                    except RuntimeError:
                        sluit_venster(top)
                        raise
                    return top
        raise RuntimeError("Instellingenvenster niet herkend na File -> Settings")

    def sluit_venster(venster):
        user32.PostMessageW(venster, 0x0010, 0, 0)                   # WM_CLOSE
        for _ in range(30):                    # max 3 sec wachten tot het weg is
            time.sleep(0.1)
            if not (user32.IsWindow(venster) and user32.IsWindowVisible(venster)):
                return
        time.sleep(0.5)

    def _settings_venster(titel):
        """Het WIRES-X-instellingenvenster, als het open staat."""
        if not titel:
            return None
        for top in _vensters():
            if user32.IsWindowVisible(top) and _tekst(top, user32.GetWindowTextW) == titel:
                return top
        return None

    def sluit_settings(titel, maxsec=20):
        """Sluit het WIRES-X-instellingenvenster en wacht tot het echt weg is.

        Zolang dat venster open is, weigert WIRES-X een verbinding met een room
        (poging 1 wordt dan geweigerd, de volgende lukt). Dus: eerst dicht,
        dan verbinden.
        """
        venster = _settings_venster(titel)
        if not venster:
            return True
        user32.PostMessageW(venster, 0x0010, 0, 0)              # WM_CLOSE
        for i in range(int(maxsec * 10)):
            time.sleep(0.1)
            if not _settings_venster(titel):
                return True
            if i == 20:                                         # na 2 s nog eens hard sluiten
                user32.PostMessageW(venster, 0x0112, 0xF060, 0)  # WM_SYSCOMMAND SC_CLOSE
        return not _settings_venster(titel)

    def verbreek():
        _menu_opdracht("disconnect")

    def _connect_venster():
        """Het 'Connect To'-venster: (venster, tekstveld, ok-knop)."""
        for top in _vensters():
            if not user32.IsWindowVisible(top):
                continue
            delen = [(h, _tekst(h, user32.GetClassNameW).lower()) for h in _vensters(top)]
            veld = next((h for h, k in delen if k in ("edit", "combobox")), None)
            ok = next((h for h, k in delen if k == "button" and (
                user32.GetDlgCtrlID(h) == 1 or _tekst(h, user32.GetWindowTextW)
                .replace("&", "").lower() in ("ok", "connect"))), None)
            if veld and ok:
                return top, veld, ok
        return None, None, None

    def verbind(room):
        """Vraag een verbinding met 'room' aan. True als het gelukt is.

        Een dialoog die al open staat wordt opnieuw gebruikt, zodat het script
        kan blijven proberen zonder een tweede dialoog open te laten staan.
        WIRES-X weigert de verbinding zolang er nog uitgezonden wordt.
        """
        top, veld, ok = _connect_venster()
        if veld is None:
            kandidaten = _menu_kandidaten("connect to")
            kandidaten.sort(key=lambda k: (len(k[0]), k[0]))   # kortste naam eerst
            for item, venster, sub, j in kandidaten:
                cid = user32.GetMenuItemID(sub, j)
                if not cid:
                    continue                       # submenu zonder commando
                user32.SetForegroundWindow(venster)
                time.sleep(0.3)
                user32.PostMessageW(venster, 0x0111, cid, 0)
                for _ in range(100):              # 10 sec wachten op het dialoog
                    time.sleep(0.1)
                    top, veld, ok = _connect_venster()
                    if veld:
                        break
                if veld:
                    break
        if veld is None:
            raise RuntimeError("Venster 'Connect To' niet herkend")
        user32.SendMessageW(veld, 0x000C, 0, ctypes.c_wchar_p(room))   # WM_SETTEXT
        user32.SetForegroundWindow(top)
        time.sleep(0.3)
        user32.PostMessageW(ok, 0x00F5, 0, 0)            # BM_CLICK
        time.sleep(1.0)
        if user32.IsWindow(top) and user32.IsWindowVisible(top):
            sluit_venster(top)          # anders blijft WIRES-X met een modaal venster staan
            return False                # WIRES-X weigerde de verbinding (er wordt nog gezonden)
        return True
else:
    def knop_onder_muis():
        return None

    def druk(knop):
        print("[simulatie] druk op", knop)

    def open_geluid(knop):
        print("[simulatie] Sound settings openen")
        return 1

    def sluit_venster(venster):
        print("[simulatie] Sound settings sluiten")

    def sluit_settings(titel):
        print("[simulatie] instellingenvenster sluiten:", titel)

    def verbreek():
        print("[simulatie] ontkoppelen")

    def verbind(room):
        print("[simulatie] verbinden met", room)
        return True


# ---------------------------------------------------------------- programma
class App:
    def __init__(self, root):
        MAP.mkdir(parents=True, exist_ok=True)
        self.root = root
        self.cfg = dict(STANDAARD)
        try:
            self.cfg.update(json.loads(CONFIG.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
        try:
            self.gezien = json.loads(GEZIEN.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.gezien = {}
        self.cfg["wav_formaat"] = self.cfg["wav_formaat"] or None
        bepaal_formaat(self.cfg)
        self.bewaar()
        self.ui = queue.Queue()
        self.wachtrij, self.teller = [], itertools.count()
        self.slot = threading.Condition()
        self.qrt = {}
        self.room_warnd = False
        self.bouw_scherm()
        for taak in (self.lees_spots, self.zender, self.klok):
            threading.Thread(target=taak, daemon=True).start()
        self.ververs()

    # ---- scherm
    def bouw_scherm(self):
        r = self.root
        r.title("PA3EFR Bunker Spot Announcer")
        r.geometry("760x530")
        kader = ttk.Frame(r, padding=10)
        kader.pack(fill="both", expand=True)
        self.var = {}
        for i, (naam, label) in enumerate((("status", "WWBOTA"), ("ontvangen", "Laatst ontvangen"),
                                           ("uitgezonden", "Laatst uitgezonden"),
                                           ("volgende", "Volgende uurmelding"))):
            ttk.Label(kader, text=label + ":").grid(row=i, column=0, sticky="w")
            self.var[naam] = tk.StringVar(value="-")
            ttk.Label(kader, textvariable=self.var[naam]).grid(row=i, column=1, sticky="w", padx=8)
        self.auto = tk.BooleanVar(value=self.cfg["automatisch"])
        ttk.Checkbutton(kader, text="Automatisch uitzenden AAN", variable=self.auto,
                        command=self.schakel).grid(row=4, column=0, columnspan=2, sticky="w", pady=6)
        rij1 = ttk.Frame(kader)
        rij1.grid(row=5, column=0, columnspan=2, sticky="w")
        ttk.Button(rij1, text="Test-knop aanleren",
                   command=lambda: self.leer("knop_test")).pack(side="left")
        ttk.Button(rij1, text="Stop-knop aanleren (optie)",
                   command=lambda: self.leer("knop_stop")).pack(side="left", padx=4)
        rij2 = ttk.Frame(kader)
        rij2.grid(row=6, column=0, columnspan=2, sticky="w", pady=4)
        for tekst, soort, zenden in (("Beluister spot", "spot", False),
                                     ("Beluister uurmelding", "uur", False),
                                     ("ZEND testspot", "spot", True),
                                     ("ZEND uurmelding", "uur", True)):
            ttk.Button(rij2, text=tekst, command=lambda s=soort, z=zenden: self.proef(s, z)
                       ).pack(side="left", padx=(0, 4))
        rij3 = ttk.Frame(kader)
        rij3.grid(row=7, column=0, columnspan=2, sticky="w", pady=(0, 4))
        ttk.Label(rij3, text="Room-ID om naar terug te verbinden (leeg = niet in een room):"
                  ).pack(side="left")
        self.room = tk.StringVar(value=self.cfg["room_id"])
        ttk.Entry(rij3, textvariable=self.room, width=22).pack(side="left", padx=6)
        self.room.trace_add("write", self.bewaar_room)
        rij4 = ttk.Frame(kader)
        rij4.grid(row=8, column=0, columnspan=2, sticky="w", pady=(0, 4))
        ttk.Label(rij4, text="Volume van de spot (0 - 150%):").pack(side="left")
        self.vol = tk.StringVar(value=f"{round(float(self.cfg.get('volume', 1.0)) * 100)}")
        ttk.Spinbox(rij4, from_=0, to=150, increment=5, width=6,
                    textvariable=self.vol).pack(side="left", padx=6)
        ttk.Label(rij4, text="% (1 = origineel volume)").pack(side="left")
        self.vol.trace_add("write", self.bewaar_volume)
        self.tekstvak = tk.Text(kader, height=15, state="disabled", wrap="word")
        self.tekstvak.grid(row=9, column=0, columnspan=2, sticky="nsew")
        kader.rowconfigure(9, weight=1)
        kader.columnconfigure(1, weight=1)

    def ververs(self):
        while not self.ui.empty():
            naam, waarde = self.ui.get()
            if naam == "log":
                self.tekstvak.configure(state="normal")
                self.tekstvak.insert("end", waarde + "\n")
                if int(self.tekstvak.index("end-1c").split(".")[0]) > 500:
                    self.tekstvak.delete("1.0", "2.0")
                self.tekstvak.see("end")
                self.tekstvak.configure(state="disabled")
            else:
                self.var[naam].set(waarde)
        nu = dt.datetime.now()
        volgend = nu.replace(minute=0, second=0) + dt.timedelta(hours=1)
        self.var["volgende"].set(volgend.strftime("%H:%M"))
        self.root.after(300, self.ververs)

    def log(self, tekst):
        regel = f"{dt.datetime.now():%d-%m %H:%M:%S}  {tekst}"
        self.ui.put(("log", regel))
        try:
            with LOGBOEK.open("a", encoding="utf-8") as f:
                f.write(regel + "\n")
        except OSError:
            pass

    def bewaar(self):
        CONFIG.write_text(json.dumps(self.cfg, indent=2), encoding="utf-8")

    def bewaar_volume(self, *_):
        """Volume van het slot in procenten -> factor voor de wav."""
        try:
            waarde = float(str(self.vol.get()).replace(",", "."))
        except ValueError:
            return
        waarde = max(0.0, min(1.5, waarde / 100.0))
        self.cfg["volume"] = waarde
        self.bewaar()

    def bewaar_room(self, *_):
        self.cfg["room_id"] = self.room.get().strip()
        self.bewaar()

    def schakel(self):
        if self.auto.get() and not self.cfg["knop_test"]:
            self.auto.set(False)
            self.log("Eerst de Test-knop aanleren.")
        self.cfg["automatisch"] = self.auto.get()
        self.bewaar()
        if not self.cfg["automatisch"]:
            with self.slot:
                self.wachtrij.clear()
        self.log("Automatisch uitzenden " + ("AAN" if self.cfg["automatisch"] else "UIT"))

    def leer(self, welke):
        self.log("Zet de muis op de knop in WIRES-X (niet klikken). Over 5 seconden lees ik hem uit.")

        def klaar():
            knop = knop_onder_muis()
            if not knop:
                self.log("Geen standaard Windows-knop gevonden onder de muis.")
                return
            self.cfg[welke] = knop
            self.bewaar()
            self.log(f"Aangeleerd: '{knop['tekst']}' in venster '{knop['venster']}' (id {knop['id']})")

        self.root.after(5000, klaar)

    # ---- wachtrij
    def plan(self, prio, soort, spot=None, uur=None, zenden=True, proef=False):
        with self.slot:
            heapq.heappush(self.wachtrij, (prio, next(self.teller),
                                           dict(soort=soort, spot=spot, uur=uur, zenden=zenden,
                                                proef=proef, sinds=time.time())))
            self.slot.notify()

    def proef(self, soort, zenden):
        if zenden and not self.cfg["knop_test"]:
            self.log("Eerst de Test-knop aanleren.")
            return
        voorbeeld = {"call": "M0NOP", "freq": 7.123, "mode": "SSB"}
        self.plan(0, soort, spot=voorbeeld, uur=dt.datetime.now().hour,
                  zenden=zenden, proef=True)

    def zender(self):
        while True:
            with self.slot:
                while not self.wachtrij:
                    self.slot.wait()
                _, _, item = heapq.heappop(self.wachtrij)
            try:
                self.verwerk(item)
            except Exception as fout:
                self.log(f"FOUT: {fout}")

    def verwerk(self, item):
        spot, soort = item["spot"], item["soort"]
        if soort == "spot" and not item["proef"]:
            if time.time() - item["sinds"] > self.cfg["max_leeftijd_min"] * 60:
                return self.log(f"Te oud, niet omgeroepen: {spot['call']}")
            if self.qrt.get(spot["call"].upper(), 0) >= item["sinds"]:
                return self.log(f"Intussen QRT: {spot['call']}")
        ssml = spot_tekst(spot, self.cfg) if soort == "spot" else node_tekst(self.cfg, item["uur"])
        naam = f"{spot['call']} {mhz(spot):.3f}" if soort == "spot" else f"uurmelding {item['uur']:02d}:00"
        pad = SPOT_WAV if item["zenden"] else MAP / "beluister.wav"
        duur = maak_uitzending(pad, ssml, soort == "spot", self.cfg)
        if not item["zenden"]:
            if WINDOWS:
                winsound.PlaySound(str(pad), winsound.SND_FILENAME)
            return self.log(f"Beluisterd: {naam}")
        room = str(self.cfg["room_id"]).strip()
        if room:
            verbreek()
            self.log("Ontkoppeld van de room")
        elif not self.room_warnd:
            self.room_warnd = True
            self.log("Geen Room-ID ingesteld: WIRES-X blijft verbonden, "
                     "daarom blijft de Test-knop grijs")
        geopend = None
        try:
            if room:
                time.sleep(self.cfg["wacht_na_ontkoppelen_sec"])
            geopend = open_geluid(self.cfg["knop_test"])
            druk(self.cfg["knop_test"])
            self.log(f"UITGEZONDEN: {naam}")
            self.ui.put(("uitgezonden", f"{naam}  ({dt.datetime.now():%H:%M})"))
            marge = max(2.0, float(self.cfg["marge_na_uitzending_sec"]))
            wachttijd = duur + marge
            self.log(f"Uitzending {duur:.1f} s; wacht {wachttijd:.1f} s tot de TX vrij is")
            time.sleep(wachttijd)
            if self.cfg["knop_stop"]:
                druk(self.cfg["knop_stop"])
                time.sleep(1)
        finally:
            if geopend:
                sluit_venster(geopend)
            # het instellingenvenster moet dicht, anders weigert WIRES-X de verbinding
            sluit_settings((self.cfg["knop_test"] or {}).get("venster", ""))
            if room:                      # ook na een fout terug naar de room
                self.terug_verbinden(room)
        # Ruststand: als WIRES-X zelf zijn interval-ID afspeelt, hoor je geen oude spot.
        maak_uitzending(SPOT_WAV, node_tekst(self.cfg), False, self.cfg)

    def terug_verbinden(self, room):
        """Verbind terug met de room; blijf proberen tot het lukt.

        WIRES-X weigert de verbinding zolang er nog uitgezonden wordt, dus het
        kan nodig zijn te wachten en het opnieuw te proberen.
        """
        pogingen = int(self.cfg.get("verbind_pogingen", 6))
        pauze = float(self.cfg.get("pauze_verbinden_sec", 5))
        titel = (self.cfg["knop_test"] or {}).get("venster", "")
        for poging in range(1, pogingen + 1):
            sluit_settings(titel)           # WIRES-X weigert de verbinding anders
            try:
                if verbind(room):
                    self.log(f"Verbinding gevraagd met room {room}")
                    return True
                self.log(f"Verbinden met room {room} geweigerd "
                         f"(poging {poging}/{pogingen})"
                         + (" - Settings-venster staat nog open"
                            if WINDOWS and _settings_venster(titel) else ""))
            except Exception as fout:
                self.log(f"Verbinden met room {room} mislukt "
                         f"(poging {poging}/{pogingen}): {fout}")
            if poging < pogingen:
                time.sleep(pauze)
        self.log(f"GEEN verbinding met room {room} na {pogingen} pogingen")
        if WINDOWS:
            for regel in _menu_tekst():
                self.log("  WIRES-X menu: " + regel)
        return False

    def klok(self):
        laatste = None
        while True:
            nu = dt.datetime.now()
            blok = int(time.time() // 3600)
            if nu.minute == 0 and nu.second < 30 and blok != laatste:
                laatste = blok
                if self.cfg["automatisch"]:
                    self.plan(1, "uur", uur=nu.hour)      # voorrang boven spots (2)
            time.sleep(1)

    # ---- spots
    def behandel(self, spot):
        call = str(spot.get("call") or "").upper()
        reden = afwijsreden(spot, self.cfg)
        if reden == "QRT":
            self.qrt[call] = time.time()
        if reden:
            return
        nu = time.time()
        self.gezien = {k: t for k, t in self.gezien.items()
                       if nu - t < self.cfg["herhaal_blok_uren"] * 3600}
        key = sleutel(spot)
        if key in self.gezien or leeftijd_min(spot) > self.cfg["max_leeftijd_min"]:
            return
        self.gezien[key] = nu
        GEZIEN.write_text(json.dumps(self.gezien), encoding="utf-8")
        naam = f"{call} {mhz(spot):.3f} SSB"
        self.log(f"Nieuwe spot: {naam}")
        self.ui.put(("ontvangen", f"{naam}  ({dt.datetime.now():%H:%M})"))
        if self.cfg["automatisch"]:
            self.plan(2, "spot", spot=spot)

    def lees_spots(self):
        while True:
            try:
                vraag = urllib.request.Request(self.cfg["api_url"], headers={
                    "Accept": "text/event-stream",
                    "User-Agent": "PA3EFR-Bunker-Announcer/1.0"})
                with urllib.request.urlopen(vraag, timeout=120) as antwoord:
                    self.ui.put(("status", "verbonden"))
                    data = []
                    for regel in antwoord:
                        regel = regel.decode("utf-8", "replace").rstrip("\r\n")
                        if regel.startswith("data:"):
                            data.append(regel[5:].lstrip())
                        elif not regel and data:
                            try:
                                inhoud = json.loads("\n".join(data))
                                for spot in inhoud if isinstance(inhoud, list) else [inhoud]:
                                    self.behandel(spot)
                            except Exception as fout:
                                self.log(f"Onleesbare spot overgeslagen: {fout}")
                            data = []
                self.ui.put(("status", "verbinding gesloten, opnieuw verbinden..."))
            except TimeoutError:
                self.ui.put(("status", "stil, opnieuw verbinden..."))
            except Exception as fout:
                self.ui.put(("status", f"geen verbinding: {fout}"))
            time.sleep(5)


if __name__ == "__main__":
    if WINDOWS:
        ctypes.windll.user32.SetProcessDPIAware()
    venster = tk.Tk()
    App(venster)
    venster.mainloop()