# -*- coding: utf-8 -*-
"""Studio Lives (M2) : moteur.
Live Twitch (lien) ou fichier du PC -> son -> transcription (Parakeet) -> chat -> notes par seconde
-> 4 à 6 meilleurs moments -> cadrage (suivi du visage dans la cam) -> rendu TikTok 1080x1920.
Tout tourne sur le PC, sans rien de payant. Les temps des moments sont TOUJOURS en secondes du live."""
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

ICI = Path(__file__).resolve().parent
BASE = ICI.parent                                           # C:\Users\mnizi\ShortsAuto
DONNEES = ICI / "lives"
SORTIES = BASE / "A-poster" / "TikTok-lives"
REGLAGES_F = ICI / "reglages.json"
FLAGS = 0x08000000 if os.name == "nt" else 0               # pas de fenêtre noire sous Windows
HZ = 16000
W, H = 1080, 1920

for p in (BASE / "App" / "libs", BASE / "outils" / "opencv4"):
    if p.exists() and str(p) not in sys.path:
        sys.path.append(str(p))

REGLAGES = {
    "chaine_twitch": "m2zoo",
    "nb_moments": 5,
    "duree_min": 35, "duree_max": 100,
    "cam": {"x": 0.0, "y": 0.0, "l": 0.3203, "h": 0.3194},  # cadre de la cam dans l'image du live (fractions)
    "cam_part": 0.34,                                       # hauteur de la cam dans le TikTok
    "cam_zoom": 1.15,                                       # 1 = cam entière ; plus = resserré sur le visage
    "jeu": {"y": 0.0, "h": 0.86},                           # partie haute du jeu (le live incruste des sous-titres en bas)
    "jeu_zoom": 1.0,
    "silences": True, "musique": True, "musique_db": -21, "carte_fin": True, "ouverture": True, "sous_titres": True,
    "accroche": True,                                       # le TikTok s'ouvre sur 2 s du pic, puis reprend depuis le début
    "titre_tout": False,                                     # titre affiché pendant tout le TikTok
    "titre_y": 0.50,                                        # centre de la bulle (fraction de la hauteur)
    "auto": True,                                           # dès qu'un live Twitch est fini : analyse + export tout seuls
    "auto_jours": 4,
    "personne": "je",                                       # "je" (son compte) ou "il" (compte de clips : « M2 ... »)
    "attendre_jeu": True,
    "programmes": ["obs64.exe", "obs32.exe", "valorant-win64-shipping.exe", "valorant.exe", "robloxplayerbeta.exe",
                   "fortniteclient-win64-shipping.exe", "gta5.exe", "gta5_enhanced.exe", "gtavi.exe", "twitchstudio.exe"],
    "coeurs": 4,
    "parakeet": str(BASE / "modeles" / "parakeet-tdt-0.6b-v3-int8"),
    "twitchdownloader": str(BASE / "outils" / "twitchdownloader" / "TwitchDownloaderCLI.exe"),
    "son_photo": str(BASE / "sons" / "appareil-photo.wav"),
    "sons_ouverture": str(ICI / "sons-ouverture"),          # sons au choix pour le début (appareil-photo, fah, ...)
    "son_ouverture": "rizz",
    "fin_duree": 3.0,
    "fin_apres": "",                                        # écran de fin plein écran (mp4 avec son) collé APRÈS le TikTok ; remplace la carte slime
    "fin_mov": str(BASE / "ClipsTwitch" / "habillage" / "fin-live.mov"),
    "fin_wav": str(BASE / "ClipsTwitch" / "habillage" / "fin-live.wav"),
    "musiques": str(ICI / "musiques"),                      # sous-dossiers par ambiance : drole, hype, chill, tension
    "diarisation": str(BASE / "modeles" / "diarisation"),   # qui parle (M2 seul ou en discussion)
    "police": str(ICI / "ui" / "polices" / "LuckiestGuy-Regular.ttf"),
    "visage_modele": str(ICI / "modeles" / "blaze_face_short_range.tflite"),
}


def lire_json(f, defaut=None):
    for _ in range(5):
        try:
            return json.loads(Path(f).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return defaut
        except (OSError, ValueError):
            time.sleep(.05)
    return defaut


_vj = threading.Lock()


def ecrire_json(f, d):
    f = Path(f)
    f.parent.mkdir(parents=True, exist_ok=True)
    with _vj:
        t = f.with_name(f.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
        t.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        for _ in range(30):
            try:
                t.replace(f)
                return
            except PermissionError:
                time.sleep(.05)
        t.replace(f)


def reglages():
    r = json.loads(json.dumps(REGLAGES))
    for k, v in (lire_json(REGLAGES_F, {}) or {}).items():
        if isinstance(v, dict) and isinstance(r.get(k), dict):
            r[k].update(v)
        else:
            r[k] = v
    return r


def sauver_reglages(maj):
    cur = lire_json(REGLAGES_F, {}) or {}
    cur.update(maj)
    ecrire_json(REGLAGES_F, cur)


def ffmpeg():
    f = shutil.which("ffmpeg")
    if f:
        return f
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa
        return "ffmpeg"


def ffprobe():
    f = shutil.which("ffprobe")
    if f:
        return f
    return str(Path(ffmpeg()).with_name("ffprobe" + (".exe" if os.name == "nt" else "")))


def lancer(cmd, **k):
    return subprocess.run([str(c) for c in cmd], capture_output=True, creationflags=FLAGS, **k)


def info_video(f):
    r = lancer([ffprobe(), "-v", "error", "-show_entries", "format=duration:stream=index,codec_type,width,height,r_frame_rate",
                "-of", "json", f])
    d = json.loads(r.stdout or b"{}")
    v = next((s for s in d.get("streams", []) if s.get("codec_type") == "video"), {})
    a = [s for s in d.get("streams", []) if s.get("codec_type") == "audio"]
    num, _, den = (v.get("r_frame_rate") or "30/1").partition("/")
    fps = float(num) / float(den or 1) if float(den or 1) else 30
    return {"duree": float(d.get("format", {}).get("duration") or 0), "w": v.get("width", 1920), "h": v.get("height", 1080),
            "fps": round(fps, 2), "pistes_son": len(a)}


# ------------------------------------------------------------------ garde : jamais pendant un jeu / OBS / un autre gros calcul
class Arret(Exception):
    pass


def programme_genant():
    r = reglages()
    if not r.get("attendre_jeu", True):
        return None
    try:
        import psutil
    except Exception:  # noqa
        return None
    noms = {p.lower() for p in r["programmes"]}
    moi = os.getpid()
    for p in psutil.process_iter(["name", "ppid"]):
        n = (p.info.get("name") or "").lower()
        if n in noms:
            return n.replace(".exe", "")
    return None


# ------------------------------------------------------------------ Twitch
def id_vod(url):
    m = re.search(r"(?:videos?/|v=)(\d{6,})", url) or re.fullmatch(r"\s*(\d{6,})\s*", url)
    return m.group(1) if m else None


def vods_recents(chaine, n=8):
    import yt_dlp
    o = {"quiet": True, "extract_flat": True, "playlistend": n, "skip_download": True}
    with yt_dlp.YoutubeDL(o) as y:
        d = y.extract_info(f"https://www.twitch.tv/{chaine}/videos?filter=archives&sort=time", download=False)
    res = []
    for e in (d.get("entries") or [])[:n]:
        res.append({"id": str(e.get("id", "")).lstrip("v"), "titre": e.get("title") or "", "duree": e.get("duration"),
                    "date": e.get("timestamp") or e.get("upload_date"), "url": e.get("url") or f"https://www.twitch.tv/videos/{e.get('id')}",
                    "image": (e.get("thumbnails") or [{}])[-1].get("url")})
    return res


def infos_vod(vid):
    import yt_dlp
    with yt_dlp.YoutubeDL({"quiet": True, "skip_download": True}) as y:
        d = y.extract_info(f"https://www.twitch.tv/videos/{vid}", download=False)
    chap = [{"debut": c.get("start_time", 0), "fin": c.get("end_time", 0), "jeu": c.get("title", "")} for c in d.get("chapters") or []]
    return {"titre": d.get("title", ""), "duree": float(d.get("duration") or 0), "chapitres": chap,
            "date": d.get("timestamp"), "image": d.get("thumbnail")}


def telecharger_son_vod(vid, sortie, avance):
    import yt_dlp

    def crochet(d):
        if d.get("status") == "downloading":
            t, f = d.get("total_bytes") or d.get("total_bytes_estimate"), d.get("downloaded_bytes")
            if t and f:
                avance(min(.99, f / t))
            elif d.get("fragment_count"):
                avance(min(.99, (d.get("fragment_index") or 0) / d["fragment_count"]))
    o = {"quiet": True, "format": "bestaudio/worst", "outtmpl": str(sortie.with_suffix(".%(ext)s")), "progress_hooks": [crochet],
         "concurrent_fragment_downloads": 4, "ffmpeg_location": ffmpeg(), "noprogress": True}
    with yt_dlp.YoutubeDL(o) as y:
        y.download([f"https://www.twitch.tv/videos/{vid}"])
    f = next(sortie.parent.glob(sortie.stem + ".*"))
    return f


def telecharger_chat(vid, sortie):
    r = reglages()
    exe = Path(r["twitchdownloader"])
    if not exe.exists():
        return False
    p = lancer([exe, "chatdownload", "--id", vid, "-o", sortie, "--compression", "None", "-t", "4", "--collision", "Overwrite"])
    return sortie.exists()


def telecharger_section(vid, a, b, sortie):
    """Seulement le morceau du live utile (quelques dizaines de secondes), en qualité source."""
    r = reglages()
    exe = Path(r["twitchdownloader"])
    sortie.parent.mkdir(parents=True, exist_ok=True)
    part = sortie.with_name(sortie.stem + ".part.mp4")
    if exe.exists():
        t = time.time()
        for essai in range(2):                               # parfois le téléchargement reste bloqué : on coupe et on recommence
            try:
                lancer([exe, "videodownload", "--id", vid, "-b", str(int(a)), "-e", str(int(math.ceil(b))), "-o", part, "--ffmpeg-path", ffmpeg(),
                        "-t", "4", "--collision", "Overwrite"], timeout=150)
                break
            except subprocess.TimeoutExpired:
                part.unlink(missing_ok=True)
                print(f"téléchargement bloqué ({int(a)}-{int(b)}), essai {essai + 2}", flush=True)
        print(f"passage {int(a)}-{int(b)} : {time.time() - t:.0f} s", flush=True)
    if not part.exists() or part.stat().st_size < 10000:
        import yt_dlp
        o = {"quiet": True, "format": "best", "outtmpl": str(part), "download_ranges": yt_dlp.utils.download_range_func(None, [(a, b)]),
             "force_keyframes_at_cuts": False, "ffmpeg_location": ffmpeg(), "noprogress": True}
        with yt_dlp.YoutubeDL(o) as y:
            y.download([f"https://www.twitch.tv/videos/{vid}"])
    part.replace(sortie)
    # le début réel du fichier : TwitchDownloader coupe pile, yt-dlp à l'image clé -> on garde a
    return sortie


def caler(fichier, wav, a):
    """Vrai temps du live au début d'un morceau téléchargé (le découpage démarre souvent sur l'image clé d'avant) :
    on compare son son avec celui du live entier. Renvoie le décalage en secondes du live."""
    r = lancer([ffmpeg(), "-v", "error", "-i", fichier, "-t", "25", "-map", "0:a:0", "-ac", "1", "-ar", "2000", "-f", "s16le", "-"])
    y = np.frombuffer(r.stdout, np.int16).astype(np.float32)
    x = lire_wav(wav)
    i0 = max(0, int((a - 8) * HZ))
    z = np.asarray(x[i0:i0 + 41 * HZ], np.float32)[::8]          # 16 kHz -> 2 kHz
    if len(y) < 4000 or len(z) < len(y):
        return float(a)
    y = (y - y.mean()) / (y.std() + 1e-6)
    z = (z - z.mean()) / (z.std() + 1e-6)
    n = 1 << int(np.ceil(np.log2(len(z) + len(y))))
    c = np.fft.irfft(np.fft.rfft(z, n) * np.conj(np.fft.rfft(y, n)), n)[:len(z) - len(y) + 1]
    k = int(np.argmax(c))
    if c[k] / len(y) < .2:                                         # pas sûr : on garde le temps demandé
        return float(a)
    return round(i0 / HZ + k / 2000, 3)


# ------------------------------------------------------------------ son et transcription
def extraire_son(source, piste, sortie):
    r = lancer([ffmpeg(), "-v", "error", "-y", "-i", source, "-map", piste, "-ac", "1", "-ar", str(HZ), "-c:a", "pcm_s16le", sortie])
    if not Path(sortie).exists():
        r = lancer([ffmpeg(), "-v", "error", "-y", "-i", source, "-map", "0:a:0", "-ac", "1", "-ar", str(HZ), "-c:a", "pcm_s16le", sortie])
    if not Path(sortie).exists():
        raise RuntimeError("Impossible de lire le son du live : " + r.stderr.decode("utf-8", "replace")[-300:])


def lire_wav(f):
    """Lecture sans tout charger (un live de 4 h = 460 Mo)."""
    with open(f, "rb") as fh:
        tete = fh.read(4096)
    i = tete.find(b"data")
    return np.memmap(f, np.int16, "r", offset=i + 8)


def energie(x, pas=HZ // 10):
    n = len(x) // pas
    res = np.zeros(n, np.float32)
    for k in range(0, n, 36000):                           # par blocs d'1 h
        f = min(n, k + 36000)
        b = np.asarray(x[k * pas:f * pas], np.float32).reshape(-1, pas) / 32768
        res[k:k + len(b)] = 20 * np.log10(np.sqrt((b ** 2).mean(1)) + 1e-5)
    return res                                              # dB tous les 0,1 s


def _coupes(e, debut, fin, mini=16, maxi=26):
    """Morceaux de 16 à 26 s coupés au moment le plus calme (e = énergie tous les 0,1 s)."""
    a, res = debut, []
    while fin - a > maxi * 10:
        i0, i1 = a + mini * 10, a + maxi * 10
        c = i0 + int(np.argmin(e[i0:i1]))
        res.append((a, c))
        a = c
    res.append((a, fin))
    return res


def _mots(jetons, temps, durees, t0):
    mots = []
    for i, (j, t) in enumerate(zip(jetons, temps)):
        d = durees[i] if durees and i < len(durees) else .08
        a, b = t0 + t, t0 + t + max(d, .04)
        if mots and not j.startswith((" ", "▁")) and mots[-1]["m"][-1:] not in "'’":
            mots[-1]["m"] += j
            mots[-1]["f"] = b
        else:
            mots.append({"d": a, "f": b, "m": j.strip(" ▁")})
    res = []
    for m in mots:
        if not re.search(r"\w", m["m"]) and res:
            res[-1]["m"] += m["m"]
        elif m["m"]:
            m["f"] = max(m["f"], m["d"] + .06)
            res.append(m)
    return res


def transcrire(wav, sortie, avance, attendre):
    """Transcription de tout le live, reprise possible (enregistre au fur et à mesure)."""
    import sherpa_onnx
    r = reglages()
    d = Path(r["parakeet"])
    if not (d / "encoder.int8.onnx").exists():
        raise RuntimeError("Moteur de transcription introuvable : " + str(d))
    rec = sherpa_onnx.OfflineRecognizer.from_transducer(
        encoder=str(d / "encoder.int8.onnx"), decoder=str(d / "decoder.int8.onnx"), joiner=str(d / "joiner.int8.onnx"),
        tokens=str(d / "tokens.txt"), model_type="nemo_transducer", num_threads=int(r["coeurs"]))
    x = lire_wav(wav)
    e = energie(x)
    etat = lire_json(sortie, None) or {"mots": [], "fait": 0}
    morceaux = _coupes(e, 0, len(e))
    for k, (a, b) in enumerate(morceaux):
        if b <= etat["fait"]:
            continue
        attendre()
        y = np.asarray(x[a * HZ // 10:b * HZ // 10], np.float32) / 32768
        if len(y) > HZ // 4 and float(np.abs(y).max()) > .004:
            s = rec.create_stream()
            s.accept_waveform(HZ, y)
            rec.decode_stream(s)
            res = s.result
            etat["mots"] += _mots(list(res.tokens), list(res.timestamps), list(getattr(res, "durations", []) or []), a / 10)
        etat["fait"] = b
        if k % 20 == 0 or k == len(morceaux) - 1:
            ecrire_json(sortie, etat)
        avance((k + 1) / len(morceaux))
    m = etat["mots"]
    for u, v in zip(m, m[1:]):
        u["f"] = max(u["d"] + .03, min(u["f"], v["d"]))
    etat["mots"] = [{"d": round(w["d"], 2), "f": round(w["f"], 2), "m": w["m"]} for w in m]
    etat["fini"] = True
    ecrire_json(sortie, etat)
    return etat["mots"]


def phrases(mots, blanc=.8, maxi=14.0):
    res, g = [], []
    for i, w in enumerate(mots):
        g.append(w)
        s = mots[i + 1] if i + 1 < len(mots) else None
        if s is None or w["m"][-1:] in ".!?…" or s["d"] - w["f"] > blanc or w["f"] - g[0]["d"] > maxi:
            res.append({"d": g[0]["d"], "f": w["f"], "t": re.sub(r"(['’]) ", r"\1", " ".join(x["m"] for x in g))})
            g = []
    return res


# ------------------------------------------------------------------ chat
RIRE_CHAT = re.compile(r"(kekw|lul|omegalul|icant|xd|mdr|ptdr|lol|haha|ahah|😂|🤣|💀|jpp|lmao|pepelaugh|clip|ratio|\?\?|!!)", re.I)


def lire_chat(f):
    d = lire_json(f, None)
    if not d:
        return []
    res = []
    for c in d.get("comments", []):
        t = c.get("content_offset_seconds")
        body = (c.get("message") or {}).get("body") or ""
        if t is not None:
            res.append((float(t), body))
    return res


# ------------------------------------------------------------------ notes par seconde et choix des moments
RIRE = re.compile(r"\b(mdr+|ptdr+|ah ?ah+|ha ?ha+|hahaha+|jpp|je suis mort|mort de rire|hihi)\b", re.I)
RAGE = re.compile(r"\b(ta m[eè]re|nique|ntm|putain|wesh|ferme ta|t'es nul|arr[eê]te|tg|fils de|connard|batard|enfoir[eé]|rage|pourquoi|sérieux|serieux|abus[eé]|c'est pas possible)\b", re.I)
CHOC = re.compile(r"\b(quoi+|non+|oh+|attends|c'est quoi|jamais|wow|incroyable|j'ai peur|au secours|aide|oh mon dieu|mais non|nan nan|regardez|t'as vu|dingue|fou|ouf)\b", re.I)
PUB = re.compile(r"\b(abonne|abonnez|follow|sub|prime|code créateur|code createur|instant gaming|lien en bio|discord)\b", re.I)


def lisser(v, k):
    if k <= 1:
        return v
    return np.convolve(v, np.ones(k) / k, "same")


def zscore_local(v, fen=600):
    """Écart à la normale des 10 dernières minutes (le niveau change pendant un live)."""
    n = len(v)
    if n == 0:
        return v
    c = np.cumsum(np.insert(v, 0, 0))
    c2 = np.cumsum(np.insert(v * v, 0, 0))
    i = np.arange(n)
    a, b = np.maximum(0, i - fen // 2), np.minimum(n, i + fen // 2)
    m = (c[b] - c[a]) / (b - a)
    s = np.sqrt(np.maximum((c2[b] - c2[a]) / (b - a) - m * m, 1e-6))
    return (v - m) / s


def notes(duree, e, mots, chat):
    n = int(duree) + 1
    # voix : niveau max par seconde, cris (pics forts)
    e1 = e[:len(e) // 10 * 10].reshape(-1, 10)
    fort = np.zeros(n)
    fort[:len(e1)] = np.percentile(e1, 90, axis=1)[:n]
    z_voix = np.clip(zscore_local(fort), -2, 4)
    # mots
    parole, rire, rage, choc, pub = (np.zeros(n) for _ in range(5))
    for w in mots:
        s = int(w["d"])
        if s >= n:
            continue
        parole[s] += 1
        m = w["m"].lower()
        if RIRE.search(m): rire[s] += 1
        if RAGE.search(m): rage[s] += 1
        if CHOC.search(m): choc[s] += 1
        if "!" in m or "?" in m: choc[s] += .3
    ph = phrases(mots)
    for p in ph:                                            # expressions de plusieurs mots
        t = p["t"].lower()
        s = int(p["d"])
        if s < n:
            rire[s] += len(RIRE.findall(t)) * .5
            rage[s] += len(RAGE.findall(t)) * .5
            if PUB.search(t): pub[s:int(p["f"]) + 1] = 1
    # chat
    msg, rire_c = np.zeros(n), np.zeros(n)
    for t, b in chat:
        s = int(t)
        if 0 <= s < n:
            msg[s] += 1
            if RIRE_CHAT.search(b): rire_c[s] += 1
    z_chat = np.clip(zscore_local(lisser(msg, 8)), -2, 5) if msg.sum() > 50 else np.zeros(n)
    z_rirec = np.clip(zscore_local(lisser(rire_c, 8)), -2, 5) if rire_c.sum() > 10 else np.zeros(n)
    debit = lisser(parole, 6)
    score = (1.0 * lisser(z_voix, 4) + 2.2 * lisser(rire, 8) + 1.4 * lisser(rage, 8) + 0.9 * lisser(choc, 8)
             + 0.25 * np.clip(debit - 1, 0, 3))
    # le chat réagit quelques secondes APRES le moment : on le ramène en arrière
    decal = 6
    score[:-decal] += 1.3 * z_chat[decal:] + 1.6 * z_rirec[decal:]
    score -= 3 * pub
    score[:30] -= 5                                          # pas l'écran d'attente du début
    score[-30:] -= 5
    return {"score": np.round(score, 3).tolist(), "voix": np.round(z_voix, 2).tolist(), "chat": msg.astype(int).tolist()}


def fenetre(pic, ph, dmin, dmax, duree):
    """Du début de la phrase qui installe la situation (~20-40 s avant le pic) à la fin des réactions (~8-25 s après).
    M2 préfère des TikTok longs (30 s à 1 min 30) qui racontent quelque chose, plutôt que des bouts de 10 s."""
    avant = [p for p in ph if p["d"] <= pic - 12]
    a = pic - 25
    for p in reversed(avant):
        if pic - p["d"] >= 20:
            a = p["d"]
            break
    a = max(a, pic - 40)
    apres = [p for p in ph if p["f"] >= pic + 3]
    b = pic + 8
    for p in apres:                                          # on garde les réactions qui suivent, jusqu'à un vrai blanc
        if p["f"] > pic + 25:
            break
        b = p["f"]
        if p["f"] >= pic + 8 and (apres.index(p) + 1 >= len(apres) or apres[apres.index(p) + 1]["d"] - p["f"] > 2.5):
            break
    if b - a < dmin:
        b = a + dmin
    if b - a > dmax:
        a = b - dmax
    return round(max(0, a - .2), 2), round(min(duree, b + .35), 2)


def choisir(sc, mots, duree, nb, dmin=18, dmax=55, reserve=10):
    s = np.array(sc)
    ph = phrases(mots)
    pris, res = np.zeros(len(s), bool), []
    ordre = np.argsort(-lisser(s, 5))
    for i in ordre:
        if len(res) >= nb + reserve:
            break
        if pris[max(0, i - 60):i + 60].any():
            continue
        a, b = fenetre(int(i), ph, dmin, dmax, duree)
        if pris[int(a):int(b) + 1].any():
            continue
        pris[max(0, int(a) - 10):int(b) + 10] = True
        res.append({"pic": int(i), "debut": a, "fin": b, "note": round(float(lisser(s, 5)[i]), 2)})
    return res


def texte_entre(mots, a, b):
    return re.sub(r"(['’]) ", r"\1", " ".join(w["m"] for w in mots if a <= w["d"] < b))


# ------------------------------------------------------------------ titres, légende, hashtags
TAGS_JEU = {"valorant": ["#valorant", "#valorantfr"], "roblox": ["#roblox", "#robloxfr"], "fortnite": ["#fortnite", "#fortnitefr"],
            "grand theft auto": ["#gta", "#gtarp"], "gta": ["#gta"], "minecraft": ["#minecraft"], "just chatting": ["#irl"],
            "discussion": ["#irl"], "counter-strike": ["#cs2"], "league of legends": ["#lol"], "fall guys": ["#fallguys"]}


def jeu_a(chapitres, t, defaut=""):
    for c in chapitres or []:
        if c["debut"] <= t < (c["fin"] or 1e9):
            return c["jeu"]
    return defaut


def hashtags(jeu, txt):
    tags = ["#m2zoo"]
    j = (jeu or "").lower()
    for k, v in TAGS_JEU.items():
        if k in j:
            tags += v
            break
    if RIRE.search(txt):
        tags.append("#drole")
    elif RAGE.search(txt):
        tags.append("#rage")
    tags += ["#twitch", "#pourtoi"]
    out = []
    for t in tags:
        if t not in out:
            out.append(t)
    return out[:6]


def titre_secours(txt, pers):
    """Sans IA locale : la phrase la plus forte du moment, courte."""
    ph = [p.strip() for p in re.split(r"(?<=[.!?…])\s+", txt) if len(p.strip()) > 8]
    def force(p):
        return 3 * len(RIRE.findall(p)) + 2 * len(RAGE.findall(p)) + len(CHOC.findall(p)) + p.count("!") + p.count("?") - abs(len(p.split()) - 7) * .2
    best = max(ph, key=force) if ph else txt
    mots = best.split()
    if len(mots) > 9:
        mots = mots[:9]
    t = " ".join(mots).strip(" ,.;")
    return t[:1].upper() + t[1:] if t else "Moment du live"


OLLAMA = "http://127.0.0.1:11434"


def ollama_modele():
    import urllib.request
    try:
        with urllib.request.urlopen(OLLAMA + "/api/tags", timeout=2) as r:
            noms = [m["name"] for m in json.load(r)["models"]]
    except Exception:  # noqa
        return None
    return next((n for p in ("qwen2.5", "qwen", "llama3", "mistral", "gemma") for n in noms if n.startswith(p)), noms[0] if noms else None)


class IALocale:
    """Allume Ollama le temps d'écrire (s'il est installé), puis le referme."""
    def __enter__(self):
        self.p = None
        exe = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe"
        if os.name == "nt" and exe.is_file() and not ollama_modele():
            try:
                self.p = subprocess.Popen([str(exe), "serve"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                          creationflags=0x08000000 | 0x4000)
                fin = time.time() + 25
                while time.time() < fin and not ollama_modele() and self.p.poll() is None:
                    time.sleep(.5)
            except OSError:
                self.p = None
        return self

    def __exit__(self, *a):
        if self.p and self.p.poll() is None:
            try:
                import psutil
                for q in psutil.Process(self.p.pid).children(recursive=True):
                    q.kill()
            except Exception:  # noqa
                pass
            self.p.kill()


def demander_ia(consigne, delai=300):
    import urllib.request
    m = ollama_modele()
    if not m:
        return None
    corps = json.dumps({"model": m, "prompt": consigne, "stream": False, "format": "json",
                        "options": {"temperature": .7, "num_ctx": 4096, "num_thread": int(reglages()["coeurs"])}, "keep_alive": "2m"}).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(OLLAMA + "/api/generate", corps, {"Content-Type": "application/json"}), timeout=delai) as r:
            return json.loads(json.load(r)["response"])
    except Exception:  # noqa
        return None


def consigne_ia(txt, jeu, pers):
    qui = "à la première personne (c'est M2 qui poste sur son compte)" if pers == "je" else "à la 3e personne (« M2 ... »), jamais « je »"
    return (f"Tu es monteur TikTok pour M2 (streamer français, Twitch m2zoo). Jeu : {jeu or 'inconnu'}.\n"
            f"Voici ce qui est dit pendant un moment de son live :\n«{txt[:1500]}»\n\n"
            "Réponds en JSON : {\"note\": 0 à 10 (drôle, choquant, rage, retournement : est-ce que les gens regardent jusqu'au bout ?), "
            f"\"titre\": accroche de 3 à 8 mots écrite en haut de la vidéo, {qui}, sans emoji, sans hashtag, "
            "\"legende\": légende TikTok d'une phrase, 1 emoji maximum, qui donne envie de regarder, "
            "\"hashtags\": 3 hashtags en minuscules liés au moment}. Pas de gros mots dans le titre. Français naturel, pas de style IA.")


# ------------------------------------------------------------------ segments (coupes) d'un moment
def segments(mo, mots):
    """Morceaux gardés, en secondes du live : [début, fin] moins les blancs > 1,5 s (option) et les morceaux retirés."""
    a, b = mo["debut"], mo["fin"]
    garde = [[a, b]]
    if mo.get("silences", True):
        ws = [w for w in mots if w["f"] > a and w["d"] < b]
        trous, prev = [], a
        # on ne coupe que les vrais blancs (> 1,5 s) : l'action du jeu sans parole (kill, clutch) reste
        for w in ws:
            if w["d"] - prev > 1.5:
                trous.append([prev + .35, w["d"] - .25])
            prev = max(prev, w["f"])
        if b - prev > 1.5:
            trous.append([prev + .35, b - .05])
        pic = mo.get("pic")
        if pic is not None:                                  # autour du pic, on laisse tout (c'est là que ça se passe)
            trous = moins(trous, [[pic - 5, pic + 4]])
        garde = moins(garde, trous)
    garde = moins(garde, mo.get("retraits", []))
    reste = moins(garde, mo.get("sans_visage", []))         # M2 hors de la cam (scène pause, chaise vide) : on enlève
    if sum(y - x for x, y in reste) >= 10:
        garde = reste
    res = [[round(x, 3), round(y, 3)] for x, y in garde if y - x >= .12]
    acc = accroche(mo, mots)
    return ([acc] + res) if acc and res else res


def accroche(mo, mots):
    """2 s du moment le plus fort, montrées tout au début (le spectateur sait pourquoi il reste), puis on reprend du début.
    mo["accroche"] : False pour couper, ou [début, fin] choisis à la main."""
    v = mo.get("accroche", reglages().get("accroche", True))
    if not v:
        return None
    if isinstance(v, (list, tuple)) and len(v) == 2:
        return [round(float(v[0]), 3), round(float(v[1]), 3)]
    a, b, pic = mo["debut"], mo["fin"], mo.get("pic")
    if pic is None or b - a < 14 or pic - a < 5:
        return None
    ws = [w for w in mots if a <= w["d"] and w["f"] <= b]
    if not ws:
        return None
    ph = phrases(ws, blanc=.5, maxi=6)
    # la phrase qui contient le pic (sinon celle qui le suit)
    p = next((x for x in ph if x["d"] - .3 <= pic <= x["f"] + .3), None) or next((x for x in ph if x["d"] >= pic), None)
    if not p or p["d"] - a < 4:
        return None
    d = p["d"] - .08
    dedans = [w for w in ws if w["d"] >= p["d"] and w["f"] <= p["f"]]
    f = d + 1.0
    for w in dedans:                                        # on s'arrête sur une fin de mot, entre 1,2 et 2,6 s
        if w["f"] - d <= 2.6:
            f = w["f"]
    f = max(f, d + 1.2)
    return [round(d, 3), round(f + .1, 3)]


def moins(garde, trous):
    for ta, tb in sorted(trous):
        n = []
        for x, y in garde:
            if tb <= x or ta >= y:
                n.append([x, y])
            else:
                if ta > x: n.append([x, ta])
                if tb < y: n.append([tb, y])
        garde = n
    return garde


def blocs(mo):
    """Morceaux entre les marqueurs « couper ici » (pour les retirer d'un clic)."""
    pts = sorted({mo["debut"], mo["fin"], *[t for t in mo.get("marqueurs", []) if mo["debut"] < t < mo["fin"]]})
    r = {tuple(x) for x in mo.get("retraits", [])}
    return [{"d": x, "f": y, "retire": (x, y) in r} for x, y in zip(pts, pts[1:])]


# ------------------------------------------------------------------ cadrage : suivi du visage dans la cam
_det = None


def detecteur():
    global _det
    if _det is None:
        _det = False
        mod = Path(reglages()["visage_modele"])
        try:
            import mediapipe as mp
            from mediapipe.tasks.python import vision, BaseOptions
            if mod.exists():
                _det = ("mp", vision.FaceDetector.create_from_options(vision.FaceDetectorOptions(
                    base_options=BaseOptions(model_asset_path=str(mod)), min_detection_confidence=.45)), mp)
        except Exception:  # noqa
            _det = False
        if not _det:
            try:
                import cv2
                _det = ("cv", cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml"), cv2)
            except Exception:  # noqa
                _det = False
    return _det


def visages(img):
    """img : RGB uint8 -> [(cx, cy, w, h, confiance)] en fractions de l'image."""
    d = detecteur()
    if not d:
        return []
    hh, ww = img.shape[:2]
    if d[0] == "mp":
        mp = d[2]
        r = d[1].detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(img)))
        out = []
        for f in r.detections:
            b = f.bounding_box
            out.append(((b.origin_x + b.width / 2) / ww, (b.origin_y + b.height / 2) / hh, b.width / ww, b.height / hh, f.categories[0].score))
        return out
    cv2 = d[2]
    g = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)
    f = d[1].detectMultiScale(g, 1.1, 5, minSize=(24, 24))
    return [((x + w / 2) / ww, (y + h / 2) / hh, w / ww, h / hh, .6) for x, y, w, h in f]


def image(fichier, t, crop=None, larg=640):
    vf = (f"crop={crop}," if crop else "") + f"scale={larg}:-2"
    r = lancer([ffmpeg(), "-v", "error", "-ss", f"{max(0, t):.2f}", "-i", fichier, "-frames:v", "1", "-vf", vf + ",format=rgb24",
                "-f", "rawvideo", "-"])
    if not r.stdout:
        return None
    a = np.frombuffer(r.stdout, np.uint8)
    hh = len(a) // (larg * 3)
    return a[:hh * larg * 3].reshape(hh, larg, 3) if hh else None


def suivre_visage(fichier, t0, t1, cam, vw, vh, n=8):
    """Position médiane du visage DANS la cam (fractions de la cam), ou None."""
    cx, cy, cw, ch = int(cam["x"] * vw), int(cam["y"] * vh), int(cam["l"] * vw), int(cam["h"] * vh)
    cw, ch = min(cw, vw - cx) // 2 * 2, min(ch, vh - cy) // 2 * 2
    pts = []
    for k in range(n):
        t = t0 + (t1 - t0) * (k + .5) / n
        im = image(fichier, t, f"{cw}:{ch}:{cx}:{cy}", 480)
        if im is None:
            continue
        v = sorted(visages(im), key=lambda f: -f[2] * f[3] * f[4])
        if v:
            pts.append(v[0][:4])
    if not pts:
        return None
    p = np.median(np.array(pts), axis=0)
    return {"x": round(float(p[0]), 4), "y": round(float(p[1]), 4), "l": round(float(p[2]), 4), "h": round(float(p[3]), 4), "vus": len(pts)}


def sans_visage(fichier, t0, t1, cam, vw, vh, off=0.0, pas=1.0, mini=4.0):
    """Passages (temps du live) où on ne voit pas M2 dans la cam pendant au moins `mini` secondes."""
    cx, cy = int(cam["x"] * vw), int(cam["y"] * vh)
    cw, ch = min(int(cam["l"] * vw), vw - cx) // 2 * 2, min(int(cam["h"] * vh), vh - cy) // 2 * 2
    ts = list(np.arange(t0, t1, pas))
    vu = []
    for t in ts:
        im = image(fichier, t, f"{cw}:{ch}:{cx}:{cy}", 320)
        vu.append(bool(im is not None and visages(im)))
    zones, i = [], 0
    while i < len(ts):
        if vu[i]:
            i += 1
            continue
        j = i
        while j < len(ts) and not vu[j]:
            j += 1
        a, b = ts[i] - pas / 2, (ts[j - 1] + pas / 2) if j > i else ts[i]
        if b - a >= mini:
            zones.append([round(a + off, 2), round(min(b, t1) + off, 2)])
        i = j
    return zones


def detecter_cam(ims):
    """Cadre réel de la cam collée en haut à gauche, trouvé sur plusieurs images du live : son bord droit et son bord bas
    sont les seules lignes nettes présentes au même endroit sur toutes les images. None si pas sûr."""
    from PIL import Image
    g = [np.asarray(Image.fromarray(i).convert("L").resize((960, 540)), dtype=np.float32) for i in ims if i is not None]
    if len(g) < 4:
        return None
    Hh, Ww = g[0].shape

    def bord(axe, lim):
        prof = []
        for a in g:
            if axe == 0:
                prof.append(np.median(np.abs(a[:lim, 1:] - a[:lim, :-1]), axis=0))
            else:
                prof.append(np.median(np.abs(a[1:, :lim] - a[:-1, :lim]), axis=1))
        pr = np.median(np.array(prof), axis=0)
        n = Ww if axe == 0 else Hh
        a0, a1 = int(n * .15), int(n * .42)
        k = a0 + int(np.argmax(pr[a0:a1]))
        return (k + 1) / n, float(pr[k])
    l, sl = bord(0, int(Hh * .15))
    h, sh = bord(1, max(8, int(Ww * l * .9)))
    l, sl = bord(0, max(8, int(Hh * h * .9)))
    forme = (l * 16) / (h * 9)
    if min(sl, sh) < 12 or not 1.2 <= forme <= 2.3:
        return None
    return {"x": 0.0, "y": 0.0, "l": round(l, 4), "h": round(h, 4)}


def chercher_cam(fichier, t0, t1, vw, vh, cam):
    """Si le visage n'est pas dans le cadre de cam habituel (scène différente), on décale le cadre sur le visage."""
    pts = []
    for k in range(6):
        im = image(fichier, t0 + (t1 - t0) * (k + .5) / 6, None, 960)
        if im is None:
            continue
        v = [f for f in visages(im) if f[4] > .5]
        if v:
            pts.append(max(v, key=lambda f: f[2] * f[3])[:2])
    if not pts:
        return cam, False
    dans = [cam["x"] <= x <= cam["x"] + cam["l"] and cam["y"] <= y <= cam["y"] + cam["h"] for x, y in pts]
    if any(dans) or len(pts) < 4:                           # vu au moins une fois à sa place, ou trop peu de preuves : on ne bouge pas
        return cam, True
    fx, fy = np.median(np.array(pts), axis=0)
    if np.std(np.array(pts), axis=0).max() > .08:           # visages à des endroits différents : pas une vraie autre scène
        return cam, True
    nx = min(max(fx - cam["l"] / 2, 0), 1 - cam["l"])
    ny = min(max(fy - cam["h"] / 2, 0), 1 - cam["h"])
    return {**cam, "x": round(float(nx), 4), "y": round(float(ny), 4)}, True


def cadres(mo, vw, vh, r):
    """Rectangles (pixels de la source) de la cam et du jeu pour le TikTok. Même calcul pour l'aperçu et le rendu."""
    cam = mo.get("cam") or r["cam"]
    camh = int(H * mo.get("cam_part", r["cam_part"])) // 2 * 2
    jeuh = H - camh
    # cam : on garde le ratio du TikTok (1080 x camh), resserré autour du visage
    cx, cy, cl, chh = cam["x"] * vw, cam["y"] * vh, cam["l"] * vw, cam["h"] * vh
    ratio = W / camh
    z = max(1.0, float(mo.get("cam_zoom", r["cam_zoom"])))
    if cl / chh > ratio:
        h0 = chh / z; w0 = h0 * ratio
    else:
        w0 = cl / z; h0 = w0 / ratio
    vis = mo.get("visage")
    fx = cx + (vis["x"] if vis else .5) * cl
    fy = cy + (vis["y"] if vis else .45) * chh
    x0 = min(max(fx - w0 / 2, cx), cx + cl - w0)
    y0 = min(max(fy - h0 * .45, cy), cy + chh - h0)
    camr = [int(x0) // 2 * 2, int(y0) // 2 * 2, int(w0) // 2 * 2, int(h0) // 2 * 2]
    # jeu : grande zone, ratio 1080 x jeuh, centrée sur jeu_x (déplaçable)
    j = mo.get("jeu") or r["jeu"]
    jy, jh = j.get("y", 0) * vh, j.get("h", .86) * vh
    jz = max(1.0, float(mo.get("jeu_zoom", r["jeu_zoom"])))
    gh = jh / jz
    gw = gh * W / jeuh
    if gw > vw:
        gw = vw; gh = gw * jeuh / W
    centre = mo.get("jeu_x", .5) * vw
    gx = min(max(centre - gw / 2, 0), vw - gw)
    bord = cx + cl                                          # la cam mord un peu sur le jeu : on décale le jeu plutôt que montrer une bande floue
    if mo.get("jeu_x") is None and cx < vw * .1 and gx < bord <= gx + gw * .15 and bord + gw <= vw:
        gx = bord + 4
    gy = jy + (jh - gh) * mo.get("jeu_yc", .5)
    jeur = [int(gx) // 2 * 2, int(gy) // 2 * 2, int(gw) // 2 * 2, int(gh) // 2 * 2]
    camsrc = [int(cx) // 2 * 2, int(cy) // 2 * 2, int(cl) // 2 * 2, int(chh) // 2 * 2]
    return {"cam": camr, "cam_entiere": camsrc, "jeu": jeur, "camh": camh, "jeuh": jeuh}


# ------------------------------------------------------------------ rendu
def ass_temps(t):
    t = max(0, t)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def groupes_sous_titres(mots, segs, corrections=None, maj=True):
    """Mots -> groupes de 1-2 mots, en temps du TikTok. corrections : {"temps": "nouveau texte"}."""
    corr = {round(float(k), 2): v for k, v in (corrections or {}).items()}

    items, o = [], 0.0
    for a, b in segs:
        for w in mots:
            if not (a - .05 <= w["d"] < b):
                continue
            txt = corr.get(round(w["d"], 2), w["m"]).strip()
            if not txt:
                continue
            t0, t1 = o + max(w["d"] - a, 0), o + min(w["f"], b) - a
            if items and items[-1][0] >= o and (txt.startswith(("'", "’")) or items[-1][2].endswith(("'", "’"))):
                items[-1][2] += txt; items[-1][1] = t1; continue
            items.append([t0, max(t1, t0 + .12), txt])
        o += b - a
    gr, i = [], 0
    while i < len(items):
        g = [items[i]]
        if (i + 1 < len(items) and len(items[i][2]) + len(items[i + 1][2]) <= 11 and items[i + 1][0] - items[i][1] < .25
                and items[i][2][-1:] not in ".!?,"):
            g.append(items[i + 1])
        gr.append(g)
        i += len(g)
    total = sum(b - a for a, b in segs)
    res = []
    for k, g in enumerate(gr):
        a = g[0][0]
        b = gr[k + 1][0][0] if k + 1 < len(gr) else g[-1][1] + .4
        b = min(b, g[-1][1] + .45, total)
        if b > a:
            t = " ".join(x[2] for x in g)
            t = t.upper() if maj else t
            t = re.sub(r"\s+([?!])", "\u00a0\\1", t)
            res.append({"d": round(a, 3), "f": round(b, 3), "t": t})
    return res


def tete_agent(nom, dossier):
    """Petite tête ronde d'un agent Valorant (icône officielle servie par valorant-api.com), gardée en cache. None si introuvable."""
    import urllib.request
    from PIL import Image, ImageDraw
    cle = re.sub(r"[^a-z0-9]", "", str(nom).lower())
    if not cle:
        return None
    dossier = Path(dossier); dossier.mkdir(parents=True, exist_ok=True)
    f = dossier / f"{cle}.png"
    if f.exists():
        return str(f)
    try:
        liste = dossier / "agents.json"
        if not liste.exists():
            rq = urllib.request.Request("https://valorant-api.com/v1/agents?isPlayableCharacter=true", headers={"User-Agent": "studio"})
            liste.write_bytes(urllib.request.urlopen(rq, timeout=30).read())
        ag = next((x for x in json.loads(liste.read_text("utf-8"))["data"]
                   if re.sub(r"[^a-z0-9]", "", x["displayName"].lower()) == cle), None)
        if not ag:
            return None
        rq = urllib.request.Request(ag["displayIcon"], headers={"User-Agent": "studio"})
        brut = dossier / f"{cle}-brut.png"
        brut.write_bytes(urllib.request.urlopen(rq, timeout=30).read())
        ic = Image.open(brut).convert("RGBA").resize((196, 196), Image.LANCZOS)
        T = 220
        img = Image.new("RGBA", (T, T), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse([4, 4, T - 4, T - 4], fill=(24, 20, 34, 255))
        masque = Image.new("L", (T, T), 0)
        ImageDraw.Draw(masque).ellipse([10, 10, T - 10, T - 10], fill=255)
        calque = Image.new("RGBA", (T, T), (0, 0, 0, 0))
        calque.alpha_composite(ic, (12, 14))
        img.paste(calque, (0, 0), Image.composite(calque.split()[3], Image.new("L", (T, T), 0), masque))
        d.ellipse([4, 4, T - 4, T - 4], outline="white", width=7)
        img.save(f)
        return str(f)
    except Exception as e:  # noqa
        print("tête d'agent introuvable :", nom, e, file=sys.stderr)
        return None


def temps_tiktok(liste, segs, D):
    """Passages donnés en temps du live -> temps du TikTok monté."""
    o, res = 0.0, []
    for a, b in segs:
        res += [[round(o + max(float(x), a) - a, 2), round(min(D, o + min(float(y), b) - a), 2)] for x, y in liste if y > a and x < b]
        o += b - a
    return [i for i in res if i[1] - i[0] > .05]


def tours_voix(mo, segs):
    """{rang de la voix (2, 3...): [[début, fin] en temps du TikTok]} ; la voix 1 = celle qui parle le plus (M2)."""
    sg = (mo.get("dialogue") or {}).get("seg") or []
    temps = {}
    for a, b, k in sg:
        temps[k] = temps.get(k, 0) + b - a
    ordre = sorted(temps, key=lambda k: -temps[k])
    res = {}
    for rang, k in enumerate(ordre[1:], start=2):
        iv, o = [], 0.0
        for a, b in segs:
            for x, y, kk in sg:
                if kk == k and y > a and x < b:
                    iv.append([o + max(x, a) - a, o + min(y, b) - a])
            o += b - a
        iv.sort()
        fus = []
        for x, y in iv:
            if fus and x - fus[-1][1] < .45:
                fus[-1][1] = max(fus[-1][1], y)
            else:
                fus.append([x, y])
        res[rang] = [[round(x, 2), round(y + .15, 2)] for x, y in fus if y - x >= .3][:40]
    return res


POLICES_SOUS = {  # clé -> (nom pour les sous-titres, gras)
    "inter-black": ("Inter Black", 0), "inter-extrabold": ("Inter ExtraBold", 0), "inter-bold": ("Inter", 1),
    "arial": ("Liberation Sans", 1), "cartoon": ("Luckiest Guy", 0)}
EMOJI_POLICES = ("/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf", "C:/Windows/Fonts/seguiemj.ttf")


def _est_emoji(c):
    o = ord(c)
    return o >= 0x1F000 or 0x2600 <= o <= 0x27BF or 0x2B00 <= o <= 0x2BFF


def bulle(texte, sortie, police):
    """Titre façon texte natif de TikTok (modèle envoyé par M2 le 29/12) : noir sur bandes blanches arrondies,
    une bande par ligne, minuscules, emoji en couleur."""
    from PIL import Image, ImageDraw, ImageFont
    import textwrap
    pt = Path(police).with_name("Inter-SemiBold.otf")
    T = 72
    font = ImageFont.truetype(str(pt if pt.exists() else police), T)
    emo = next((f for f in EMOJI_POLICES if Path(f).exists()), None)
    efont = None
    if emo:
        try:
            efont = ImageFont.truetype(emo, 109)
        except Exception:  # noqa
            efont = None
    texte = texte.replace("\ufe0f", "")
    if not efont:
        texte = "".join(c for c in texte if not _est_emoji(c)).strip()
    lignes = texte.split("|") if "|" in texte else textwrap.wrap(texte, 24) or [""]
    d0 = ImageDraw.Draw(Image.new("RGB", (10, 10)))

    def morceaux(l):
        r, cur = [], ""
        for c in l:
            if _est_emoji(c):
                if cur: r.append(("t", cur)); cur = ""
                r.append(("e", c))
            else:
                cur += c
        if cur: r.append(("t", cur))
        return r

    def larg(l):
        return sum(d0.textlength(x, font=font) if k == "t" else T * 1.08 for k, x in morceaux(l))
    lh, padx, ray = 102, 34, 28
    ws = [larg(l) for l in lignes]
    hh = lh * len(lignes) + 40
    img = Image.new("RGBA", (W, hh), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for i, w in enumerate(ws):
        d.rounded_rectangle([W / 2 - w / 2 - padx, 20 + i * lh - (2 if i else 0), W / 2 + w / 2 + padx, 20 + (i + 1) * lh], radius=ray, fill="white")
    asc = font.getbbox("Hg")
    for i, (l, w) in enumerate(zip(lignes, ws)):
        x, y = W / 2 - w / 2, 20 + i * lh + (lh - (asc[3] - asc[1])) / 2 - asc[1]
        for k, t in morceaux(l):
            if k == "t":
                d.text((x, y), t, font=font, fill="black")
                x += d0.textlength(t, font=font)
            else:
                g = Image.new("RGBA", (136, 128), (0, 0, 0, 0))
                ImageDraw.Draw(g).text((0, 0), t, font=efont, embedded_color=True)
                bb = g.getbbox()
                if bb:
                    g = g.crop(bb).resize((T, T), Image.LANCZOS)
                    img.alpha_composite(g, (int(x + T * .04), int(20 + i * lh + (lh - T) / 2)))
                x += T * 1.08
    img.save(sortie)
    return hh + 50


def encodeur():
    """Carte graphique AMD si elle répond, sinon processeur (4 fils)."""
    global _enc
    try:
        return _enc
    except NameError:
        pass
    r = lancer([ffmpeg(), "-v", "error", "-f", "lavfi", "-i", "color=black:s=640x360:r=30:d=0.3", "-c:v", "h264_amf", "-f", "null", "-"])
    _enc = ["-c:v", "h264_amf", "-quality", "quality", "-rc", "cqp", "-qp_i", "18", "-qp_p", "20"] if r.returncode == 0 and os.name == "nt" \
        else ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-threads", str(reglages()["coeurs"])]
    return _enc


AMBIANCES = ("drole", "hype", "chill", "tension")


def son_ouverture(mo, r):
    """Le petit son reconnaissable du début : celui choisi pour ce TikTok, sinon celui par défaut, sinon l'appareil photo."""
    d = Path(r.get("sons_ouverture") or "")
    for nom in (mo.get("son_ouverture"), r.get("son_ouverture")):
        if nom and d.exists():
            f = next((x for x in d.glob(nom + ".*")), None)
            if f:
                return str(f)
    return r["son_photo"] if Path(r["son_photo"]).exists() else None


def ambiance(mo):
    """L'ambiance musicale d'un moment : choisie par Claude, sinon devinée à partir de ce qui est dit."""
    a = mo.get("ambiance")
    if a in AMBIANCES:
        return a
    t = mo.get("texte") or ""
    n = {"drole": 2 * len(RIRE.findall(t)) + (1 if (mo.get("dialogue") or {}).get("discussion") else 0),
         "hype": len(re.findall(r"\b(ace|clutch|one ?tap|kill|tu[eé]|abattu|gagn|victoire|missile|ultime|envoie)", t, re.I)),
         "tension": len(re.findall(r"\b(dernier|derni[eè]re|seul|1 ?v ?[1-5]|spike|peur|attention|vite)", t, re.I)),
         "chill": 0}
    m = max(n, key=n.get)
    return m if n[m] > 0 else "drole"


def choisir_musique(mo, r):
    d = Path(r["musiques"])
    if mo.get("musique_fichier") and (d / mo["musique_fichier"]).exists():
        return d / mo["musique_fichier"]
    ext = (".mp3", ".wav", ".m4a", ".ogg")
    ms = sorted(f for f in (d / ambiance(mo)).glob("*") if f.suffix.lower() in ext) if (d / ambiance(mo)).exists() else []
    if not ms:
        ms = sorted(f for f in d.rglob("*") if f.suffix.lower() in ext) if d.exists() else []
    if not ms:
        return None
    return ms[sum(map(ord, mo["id"])) % len(ms)]                 # toujours la même pour un moment (hash() change à chaque lancement)


_diar = None


def dialogue(wav, a, b):
    """Qui parle entre a et b (secondes du live) : nombre de voix, nombre d'échanges. {} si le modèle manque."""
    global _diar
    d = Path(reglages()["diarisation"])
    if _diar is None:
        _diar = False
        try:
            import sherpa_onnx as so
            seg, emb = d / "segmentation.int8.onnx", d / "voix.onnx"
            if seg.exists() and emb.exists():
                n = int(reglages()["coeurs"])
                cfg = so.OfflineSpeakerDiarizationConfig(
                    segmentation=so.OfflineSpeakerSegmentationModelConfig(
                        pyannote=so.OfflineSpeakerSegmentationPyannoteModelConfig(model=str(seg)), num_threads=n),
                    embedding=so.SpeakerEmbeddingExtractorConfig(model=str(emb), num_threads=n),
                    clustering=so.FastClusteringConfig(num_clusters=-1, threshold=0.6), min_duration_on=0.3, min_duration_off=0.5)
                _diar = so.OfflineSpeakerDiarization(cfg)
        except Exception:  # noqa
            _diar = False
    if not _diar:
        return {}
    x = lire_wav(wav)
    y = np.asarray(x[int(a * HZ):int(b * HZ)], np.float32) / 32768
    if len(y) < HZ * 3:
        return {}
    segs = [(s.start + a, s.end + a, s.speaker) for s in _diar.process(y).sort_by_start_time()]
    temps = {}
    for s0, s1, k in segs:
        temps[k] = temps.get(k, 0) + s1 - s0
    voix = [k for k, t in temps.items() if t >= 2.5]
    tours = sum(1 for u, v in zip(segs, segs[1:]) if u[2] != v[2] and u[2] in voix and v[2] in voix)
    return {"voix": len(voix), "tours": tours, "discussion": len(voix) >= 2 and tours >= 3,
            "seg": [[round(s0, 2), round(s1, 2), k] for s0, s1, k in segs]}


def immobile(video, cadre, pas=4, seuil=4.0):
    """Le jeu montre-t-il quelque chose ? Vrai = image figée (attente, phase d'achats) ou boutique ouverte, toutes les 1/pas s de la vidéo coupée."""
    x, y, w, h = cadre
    r = lancer([ffmpeg(), "-v", "error", "-i", video, "-an", "-vf", f"fps={pas},crop={w}:{h}:{x}:{y},scale=96:96,format=rgb24", "-f", "rawvideo", "-"])
    im = np.frombuffer(r.stdout, np.uint8)[:len(r.stdout) // 27648 * 27648].reshape(-1, 96, 96, 3).astype(np.float32)
    if len(im) < 2:
        return []
    d = np.r_[0, np.abs(np.diff(im.mean(3), axis=0)).mean((1, 2))]
    sat, lum = (im.max(3) - im.min(3)).mean((1, 2)), im.mean((1, 2, 3))
    boutique = (sat < 30) & (lum > 25) & (lum < 66)
    return [bool(v < seuil or v > 40 or q) for v, q in zip(d, boutique)]      # > 40 : simple ouverture ou fermeture de menu


def eclaircir(video, cadre):
    """Cam sombre (lampe éteinte) : filtre qui la remonte doucement ; vide si elle est déjà claire."""
    x, y, w, h = cadre
    r = lancer([ffmpeg(), "-v", "error", "-i", video, "-an", "-vf", f"fps=1/3,crop={w}:{h}:{x}:{y},scale=64:36,format=gray", "-f", "rawvideo", "-"])
    im = np.frombuffer(r.stdout, np.uint8)
    lum = float(im.mean()) if len(im) else 90.0
    print(f"cam : luminosité {lum:.0f}/255", flush=True)
    if lum >= 48:
        return ""
    return f"eq=gamma={min(1.55, (66 / max(lum, 20)) ** .55):.2f}:saturation=1.12,"


def bandeau(ims):
    """Bandeau fixe (pseudo, réseaux) en bas à gauche de la cam : (bord droit, bord haut, bord gauche) en fractions, ou None."""
    ims = [i for i in ims if i is not None]
    if len(ims) < 3:
        return None
    pile = np.stack([np.asarray(i)[..., :3].min(axis=2) for i in ims])
    h, l = pile.shape[1:]
    fixe = (pile.min(axis=0) > 205) & (pile.max(axis=0) - pile.min(axis=0) < 45)
    fixe[:int(h * .75)] = False
    fixe[:, int(l * .5):] = False
    if fixe.sum() < h * l * .003:
        return None
    ys, xs = np.where(fixe)
    return float(np.percentile(xs, 99.5) / l + .015), float(np.percentile(ys, .5) / h - .015), max(0.0, float(np.percentile(xs, .5) / l - .015))


def plans(mots, segs, D, fige, pas=4, mini=2.0, maxi=4.5):
    """Changements de plan calés sur les phrases (jamais plus d'un toutes les 2 s) : [début, fin, visage en grand ?, zoom cam, zoom jeu].
    Visage en grand quand le jeu ne montre rien (écran d'achat) et que quelqu'un parle."""
    dep, o, prev, ws = [0.0], 0.0, None, []
    for a, b in segs:
        if o > 0:
            dep.append(o)
        for w in mots:
            if a - .05 <= w["d"] < b:
                t = o + max(0, w["d"] - a)
                ws.append((t, o + min(w["f"], b) - a))
                if prev is not None and (t - prev[1] > .22 or prev[0][-1:] in ".!?"):
                    dep.append(max(0, t - .04))
                elif prev is not None:
                    dep.append(-t)                            # simple début de mot : seulement si le plan dure trop
                prev = (w["m"].strip(), o + min(w["f"], b) - a)
        o += b - a
    fins = {round(x, 3) for x in np.cumsum([0] + [b - a for a, b in segs])}
    cou = [0.0]
    for t in sorted(dep, key=abs):
        fort, t = t >= 0, abs(t)
        if D - t < 1.2 or t - cou[-1] < mini:
            continue
        if fort or t - cou[-1] > maxi or round(t, 3) in fins:
            cou.append(round(t, 3))
    cou.append(D)
    res, n, avant = [], 0, False
    zc, zj = (1.0, 1.12, 1.04, 1.16), (1.0, 1.10, 1.18, 1.05)
    for a, b in zip(cou, cou[1:]):
        f = fige[int(a * pas):max(int(a * pas) + 1, int(b * pas))]
        parle = sum(max(0, min(b, y) - max(a, x)) for x, y in ws) > .35 * (b - a)
        gros = bool(f) and sum(f) / len(f) > .6 and parle
        res.append([a, b, gros, zc[n % 4], zj[n % 4]])
        n += 1
    return res


def rendre(live, mo, mots, sortie, avance=lambda x: None, attendre=lambda: None):
    """Rendu final d'un moment. sortie : chemin .mp4"""
    r = reglages()
    src = mo["fichier"]                                     # fichier lu (section téléchargée ou fichier du live)
    off = mo.get("decalage", 0.0)                           # temps du live au début de ce fichier
    vi = info_video(src)
    vw, vh, fps = vi["w"], vi["h"], (60 if vi["fps"] > 45 else 30)
    segs = segments(mo, mots)
    if len(segs) > 1 and segs[0][0] > segs[1][0] and not isinstance(mo.get("accroche"), (list, tuple)):
        cam = mo.get("cam") or r["cam"]                     # accroche seulement si on voit M2 dans la cam à ce moment-là
        cx, cy = int(cam["x"] * vw), int(cam["y"] * vh)
        cw, ch = min(int(cam["l"] * vw), vw - cx) // 2 * 2, min(int(cam["h"] * vh), vh - cy) // 2 * 2
        vus = 0
        for t in (segs[0][0] + .3, (segs[0][0] + segs[0][1]) / 2, segs[0][1] - .2):
            im = image(src, t - off, f"{cw}:{ch}:{cx}:{cy}", 480)
            vus += bool(im is not None and visages(im))
        if vus < 2:
            segs = segs[1:]
    if not segs:
        raise RuntimeError("Rien à garder dans ce moment.")
    D = sum(b - a for a, b in segs)
    apres = r.get("fin_apres") if mo.get("carte_fin", r["carte_fin"]) and r.get("fin_apres") and Path(r["fin_apres"]).exists() and D > 8 else None
    c = cadres(mo, vw, vh, r)
    camh, jeuh = c["camh"], c["jeuh"]
    tmp = Path(sortie).with_suffix(".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    attendre()
    # 1) montage des morceaux gardés (coupe exacte)
    a0 = max(0, min(x for x, _ in segs) - off - 2)
    parts, fc = [], []
    # une entrée par morceau : si l'accroche vient de la fin, un seul fichier lu en entier remplissait toute la mémoire
    ent = []
    for i, (a, b) in enumerate(segs):
        ent += ["-threads", "2", "-ss", f"{max(0, a - off):.3f}", "-t", f"{b - a:.3f}", "-i", src]
        fc.append(f"[{i}:v]setpts=PTS-STARTPTS,fps={fps}[v{i}];"
                  f"[{i}:a]asetpts=PTS-STARTPTS,afade=t=in:d=0.012,afade=t=out:st={max(0, b - a - .012):.4f}:d=0.012[a{i}]")
        parts.append(f"[v{i}][a{i}]")
    fc.append("".join(parts) + f"concat=n={len(segs)}:v=1:a=1[v][a]")
    coupe = tmp / "coupe.mkv"
    p = lancer([ffmpeg(), "-v", "error", "-y", *ent,
                "-filter_complex", ";".join(fc), "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "12",
                "-threads", str(r["coeurs"]), "-c:a", "pcm_s16le", "-ar", "48000", coupe])
    if not coupe.exists():
        raise RuntimeError("Découpe impossible : " + p.stderr.decode("utf-8", "replace")[-400:])
    avance(.3)
    attendre()
    # 2) sous-titres + bulle
    ouv = .7 if mo.get("ouverture", r["ouverture"]) else 0
    pol = Path(r["police"])
    sp_cle = mo.get("sous_police", r.get("sous_police", "inter-black"))
    sp_nom, sp_gras = POLICES_SOUS.get(sp_cle, POLICES_SOUS["inter-black"])
    sp_taille = int(min(150, max(40, float(mo.get("sous_taille", r.get("sous_taille", 80))))))
    sp_maj = mo.get("sous_maj", r.get("sous_maj", True))
    sp_penche = mo.get("sous_penche", r.get("sous_penche", sp_cle == "cartoon"))
    ass = ["[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}", "WrapStyle: 0", "", "[V4+ Styles]",
           "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
           "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
           f"Style: Sub,{sp_nom},{sp_taille},&H00FFFFFF,&H00FFFFFF,&H00000000,&H90000000,{sp_gras},0,0,0,100,100,1,0,1,{max(4, round(sp_taille * .075))},{3 if sp_cle != 'cartoon' else 4},5,60,60,0,1",
           "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    titre_tout = mo.get("titre_tout", r["titre_tout"])
    ty = float(mo.get("titre_y", r["titre_y"]))
    suby = int(camh + jeuh * (.52 if titre_tout and ty < .55 else .40))
    if mo.get("sous_y") is not None:                        # placé à la main dans la retouche
        suby = int(H * min(.95, max(.05, float(mo["sous_y"]))))
    titre = (mo.get("titre") or "").strip()
    bh = bulle(titre, tmp / "bulle.png", str(pol)) if titre else 0
    # titre sur plusieurs lignes : tant qu'il est affiché, les sous-titres passent juste en dessous
    t_titre = 0.0 if mo.get("plans", r.get("plans", True)) else ouv
    bas_titre = int(H * ty - (bh - 90) / 2 - 20) + bh - 45 if titre else 0
    fin_titre = 1e9 if titre_tout else t_titre + 3.6
    suby0 = suby if mo.get("sous_y") is not None else max(suby, bas_titre + sp_taille // 2 + 26)
    if mo.get("sous_titres", r["sous_titres"]):
        for k, g in enumerate(groupes_sous_titres(mots, segs, mo.get("corrections"), sp_maj)):
            a = max(g["d"], t_titre + .05)
            if g["f"] <= a:
                continue
            rot = (3 if k % 2 == 0 else -2) if sp_penche else 0
            ass.append(f"Dialogue: 1,{ass_temps(a)},{ass_temps(g['f'])},Sub,,0,0,0,,"
                       f"{{\\pos({W // 2},{suby0 if a < fin_titre else suby})\\frz{rot}\\fscx116\\fscy116\\t(0,80,\\fscx100\\fscy100)}}{g['t']}")
    (tmp / "s.ass").write_text("\n".join(ass) + "\n", encoding="utf-8")
    # 3) zooms : un cran différent à chaque coupe + lente poussée
    bornes, o = [], 0
    for a, b in segs:
        bornes.append((o, o + b - a)); o += b - a
    pl = plans(mots, segs, D, immobile(coupe, c["jeu"])) if mo.get("plans", r.get("plans", True)) else []
    if pl:
        print("plans :", [(round(a, 1), "visage" if g else "jeu") for a, b, g, _, _ in pl], flush=True)
    zt = "+".join(f"{.10 if i % 2 else 0}*between(t\\,{x:.3f}\\,{y:.3f})" for i, (x, y) in enumerate(bornes) if y - x > .2) or "0"
    zexpr = f"(1+0.05*t/{D:.3f}+{zt})"
    zcam = ""
    band = None
    if pl:
        ce = c["cam_entiere"]
        band = bandeau([image(coupe, D * q, f"{ce[2]}:{ce[3]}:{ce[0]}:{ce[1]}", 480) for q in (.05, .25, .45, .65, .85)])
        if band:                                             # bandeau du pseudo : toujours entier dans la petite cam, les zooms partent de son coin
            lb = int(min(ce[2], ce[3] * W / camh)) // 2 * 2
            hb = int(lb * camh / W) // 2 * 2
            vb = (mo.get("visage") or {"x": .5})["x"]
            xb = max(0, min(vb * ce[2] - lb / 2, band[2] * ce[2] - 4, ce[2] - lb))
            c["cam"] = [ce[0] + int(xb) // 2 * 2, ce[1] + ce[3] - hb, lb, hb]
        zexpr = "(" + "+".join(f"{zj:.2f}*gte(t\\,{a:.3f})*lt(t\\,{b + (9 if b >= D else 0):.3f})" for a, b, _, _, zj in pl) + ")"
        zc = "(" + "+".join(f"{z:.2f}*gte(t\\,{a:.3f})*lt(t\\,{b + (9 if b >= D else 0):.3f})" for a, b, _, z, _ in ([(a, b, v, min(z, 1.12), y) for a, b, v, z, y in pl] if band else pl)) + ")"
        # positions calculées depuis le zoom lui-même : crop ne remet pas toujours iw et ih à jour pendant un zoom
        zcam = f"scale=w='trunc({W}*{zc}/2)*2':h=-2:eval=frame:flags=bicubic,crop={W}:{camh}:'{W}*({zc}-1)*{0 if band else .5}':'{camh}*({zc}-1)*{1 if band else .4}',"
    clair = eclaircir(coupe, c["cam"])
    cr, ce, jr = c["cam"], c["cam_entiere"], c["jeu"]
    # le jeu peut passer sous le cadre de la cam : on floute cette zone pour ne pas voir la cam deux fois
    ix0, iy0 = max(jr[0], ce[0]), max(jr[1], ce[1])
    ix1, iy1 = min(jr[0] + jr[2], ce[0] + ce[2]), min(jr[1] + jr[3], ce[1] + ce[3])
    masque = ""
    if ix1 - ix0 > 4 and iy1 - iy0 > 4:
        mx, my, mw, mh = (ix0 - jr[0]) // 2 * 2, (iy0 - jr[1]) // 2 * 2, (ix1 - ix0) // 2 * 2, (iy1 - iy0) // 2 * 2
        lr = max(1, min(30, min(mw, mh) // 2 - 1))
        crr = max(0, min(15, min(mw, mh) // 4 - 1))
        masque = f"split=2[jx][jy];[jy]crop={mw}:{mh}:{mx}:{my},boxblur=luma_radius={lr}:luma_power=3:chroma_radius={crr}:chroma_power=3,eq=brightness=-0.1[jb];[jx][jb]overlay={mx}:{my},"
    fc = [f"[0:v]split=3[s1][s2][s3]",
          f"[s1]crop={cr[2]}:{cr[3]}:{cr[0]}:{cr[1]},{clair}scale={W}:{camh}:flags=lanczos,{zcam}unsharp=5:5:0.6,setsar=1[cam]",
          f"[s2]crop={jr[2]}:{jr[3]}:{jr[0]}:{jr[1]},{masque}scale={W}:{jeuh}:flags=lanczos,"
          f"scale=w='{W}*{zexpr}':h=-2:eval=frame:flags=bicubic,crop={W}:{jeuh}:'{W}*({zexpr}-1)/2':'{jeuh}*({zexpr}-1)*0.2',setsar=1[jeu]",
          f"[cam][jeu]vstack=inputs=2,fps={fps}[base]"]
    entrees = ["-i", coupe]
    n_in = 1
    if pl:
        # visage en grand par-dessus le haut du TikTok : dès la première image (qui s'ouvre), puis quand le jeu est figé
        gh_ = int(H * .52) // 2 * 2
        ferme = max(ouv, .7) + .25 if ouv else 0
        gros = [[0, ferme]] if ferme else []
        for a, b, v, _, _ in pl:
            if v:
                if gros and a - gros[-1][1] < 1.0:
                    gros[-1][1] = b
                else:
                    gros.append([a, b])
        if not gros:
            fc.append("[s3]nullsink"); fc.append("[base]null[v1]")
        else:
            # recadré sur le visage à chaque plan (il bouge), placé haut : le titre passe sous le menton, jamais sur la bouche
            hg = int(ce[3] / 1.22) // 2 * 2
            lg = min(int(hg * W / gh_), ce[2]) // 2 * 2
            vis0 = mo.get("visage") or {"x": .5, "y": .5}
            posx, posy = [], []
            for a, b in ([[0, ferme]] if ferme else []) + [[max(a, ferme), b] for a, b, v, *_ in pl if v and b > ferme + .2]:
                vs = []
                for q in (.1, .5, .9):
                    im = image(coupe, a + (b - a) * q, f"{ce[2]}:{ce[3]}:{ce[0]}:{ce[1]}", 480)
                    f = sorted(visages(im), key=lambda f: -f[2] * f[3] * f[4])[:1] if im is not None else []
                    vs += [f[0][:2]] if f else []
                vx, vy = np.median(np.array(vs), axis=0) if vs else (vis0["x"], vis0["y"])
                x_ = int(min(max(ce[0] + vx * ce[2] - lg / 2, ce[0]), ce[0] + ce[2] - lg))
                y_ = int(min(max(ce[1] + vy * ce[3] - hg * .43, ce[1]), ce[1] + ce[3] - hg))
                if band:                                     # bandeau du pseudo : le cadre s'arrête juste au-dessus plutôt que de le couper
                    xb = int(ce[0] + band[0] * ce[2])
                    if ferme and a == 0 and xb + lg <= ce[0] + ce[2] and ce[0] + vx * ce[2] - xb > lg * .24:
                        x_ = max(x_, xb)                      # à l'ouverture le titre est là : on passe à droite du bandeau, le menton reste au-dessus du titre
                    else:
                        y_ = max(ce[1], min(y_, int(ce[1] + band[1] * ce[3]) - hg))
                fin_ = b if b < D else b + 9
                posx.append(f"{x_}*gte(t\\,{a:.3f})*lt(t\\,{fin_:.3f})"); posy.append(f"{y_}*gte(t\\,{a:.3f})*lt(t\\,{fin_:.3f})")
            qg = "+".join(f"gte(t,{a:.3f})*lt(t,{b:.3f})" for a, b in gros)
            zg = "1+" + (f"0.12*max(0\\,1-t/0.45)+" if ouv else "") + "+".join(f"{(i % 3) * .07:.2f}*gte(t\\,{a:.3f})*lt(t\\,{b:.3f})" for i, (a, b, *_ ) in enumerate(pl))
            fc.append(f"[s3]crop={lg}:{hg}:{'+'.join(posx)}:{'+'.join(posy)},{clair}scale={W}:{gh_}:flags=lanczos,scale=w='trunc({W}*({zg})/2)*2':h=-2:eval=frame:flags=bicubic,"
                      f"crop={W}:{gh_}:'{W}*({zg}-1)/2':'{gh_}*({zg}-1)*0.25',unsharp=5:5:0.8,setsar=1,fps={fps}[gros]")
            fc.append(f"[base][gros]overlay=0:0:enable='{qg}'[v1]")
            if ouv:                                          # petit flash de l'appareil photo quand le plan s'ouvre, jamais sur la première image
                fc.append(f"color=white:s={W}x{H}:r={fps}:d=0.22,format=rgba,colorchannelmixer=aa=0.55,fade=t=out:st=0.02:d=0.2:alpha=1,setpts=PTS+{ferme:.3f}/TB[flash]")
                fc.append(f"[v1][flash]overlay=0:0:eof_action=pass:enable='between(t,{ferme:.3f},{ferme + .22:.3f})'[v1f]")
    elif ouv:
        fc.append(f"[s3]crop={ce[2]}:{ce[3]}:{ce[0]}:{ce[1]},trim=0:{ouv},setpts=PTS-STARTPTS,split=2[o1][o2]")
        fc.append(f"[o1]scale={W // 4}:{H // 4}:force_original_aspect_ratio=increase,crop={W // 4}:{H // 4},gblur=sigma=10,"
                  f"scale={W}:{H},eq=brightness=-0.18,setsar=1[fond]")
        fc.append(f"[o2]scale=w='{int(W * .95)}*(1+0.05*max(0\\,1-t/0.4))':h=-2:eval=frame:flags=lanczos[oz]")
        fc.append(f"[fond][oz]overlay=x=(W-w)/2:y={int(H * .42)}-h/2,fps={fps},setsar=1[ouv]")
        fc.append(f"[base]trim={ouv},setpts=PTS-STARTPTS[reste]")
        fc.append(f"[ouv][reste]concat=n=2:v=1:a=0,fade=t=in:st=0:d=0.25:color=white[v1]")
    else:
        fc.append("[s3]nullsink")
        fc.append("[base]null[v1]")
    cur = "v1f" if pl and ouv else "v1"
    FIN_D = float(r.get("fin_duree", 3.0))
    fin_prevu = mo.get("carte_fin", r["carte_fin"]) and Path(r["fin_mov"]).exists() and D > 8 and not apres
    if titre:
        entrees += ["-loop", "1", "-t", f"{D:.3f}", "-i", tmp / "bulle.png"]
        tb0 = t_titre + (.05 if t_titre else 0)
        tb1 = (D - (FIN_D if fin_prevu else 0) - .25) if titre_tout else t_titre + 3.4
        fc.append(f"[{n_in}:v]format=rgba,{f'fade=t=in:st={tb0}:d=0.12:alpha=1,' if tb0 else ''}fade=t=out:st={tb1}:d=0.2:alpha=1[bu]")
        yb = int(H * ty - (bh - 90) / 2 - 20)
        xb = int(W * (float(mo.get("titre_x", .5)) - .5))
        fc.append(f"[{cur}][bu]overlay={xb}:{yb}:enable='between(t,{tb0},{tb1 + .2})'[v2]")
        cur = "v2"; n_in += 1
    fin_ok = mo.get("carte_fin", r["carte_fin"]) and Path(r["fin_mov"]).exists() and D > 8 and not apres
    FIN = float(r.get("fin_duree", 3.0))
    if fin_ok:
        entrees += (["-c:v", "libvpx-vp9"] if str(r["fin_mov"]).endswith(".webm") else []) + ["-i", r["fin_mov"]]
        fc.append(f"[{n_in}:v]fps={fps},format=rgba,setpts=PTS-STARTPTS+{D - FIN:.3f}/TB[fm]")
        fc.append(f"[{cur}][fm]overlay=0:0:eof_action=pass[v3]")
        cur = "v3"; n_fin = n_in; n_in += 1
    tetes = mo.get("tetes") or {}                            # {"2": "jett"} : tête de l'agent quand cette voix parle
    if tetes:
        tv = tours_voix(mo, segs)
        for rang, nom in tetes.items():
            su = (mo.get("parle") or {}).get(str(rang))      # temps connus (en temps du live) : plus sûrs que la séparation des voix
            iv = temps_tiktok(su, segs, D) if su else tv.get(int(rang)) or []
            iv = [[max(x, .7), y] for x, y in iv if y > 1]   # pas pendant l'ouverture ; posée dans le coin de la cam, jamais sur le titre
            png = tete_agent(nom, Path(r.get("agents") or (Path(tmp).parent / "agents"))) if iv and nom else None
            if not png:
                continue
            entrees += ["-loop", "1", "-t", f"{D:.3f}", "-i", png]
            quand = "+".join(f"between(t,{x},{y})" for x, y in iv)
            fc.append(f"[{n_in}:v]format=rgba[tt{n_in}]")
            fc.append(f"[{cur}][tt{n_in}]overlay=x={W - 240}:y='{camh - 245}+10*sin(2*PI*2.6*t)':enable='{quand}'[vt{n_in}]")
            cur = f"vt{n_in}"; n_in += 1
    anc = []                                                 # « ancien » : vieille image et vieille radio quand un coéquipier parle
    if mo.get("ancien"):
        if isinstance(mo["ancien"], list):
            anc = temps_tiktok(mo["ancien"], segs, D)
        else:
            for iv in tours_voix(mo, segs).values():
                anc += iv
        anc = [[round(max(0, x - .1), 2), round(min(D, y + .2), 2)] for x, y in sorted(anc) if y - x >= .5][:40]
    quand_anc = "+".join(f"between(t,{x},{y})" for x, y in anc)
    if anc:
        fc.append(f"[{cur}]colorchannelmixer=.393:.769:.189:0:.349:.686:.168:0:.272:.534:.131:enable='{quand_anc}',"
                  f"noise=alls=26:allf=t:enable='{quand_anc}',eq=contrast=1.15:brightness=-0.04:enable='{quand_anc}'[vanc]")
        cur = "vanc"
    ass_chemin = str(tmp / "s.ass").replace("\\", "/").replace(":", "\\:")
    fdir = str(pol.parent).replace("\\", "/").replace(":", "\\:")
    fc.append(f"[{cur}]ass='{ass_chemin}':fontsdir='{fdir}',format=yuv420p[vout]")
    # 4) son : voix du live, clic photo, musique douce qui s'efface sous la voix, carte de fin
    radio = (f",highpass=f=450:enable='{quand_anc}',lowpass=f=2700:enable='{quand_anc}',"
             f"acrusher=bits=9:mix=0.35:mode=log:enable='{quand_anc}'") if anc else ""
    sons = [f"[0:a]aresample=48000{radio},asplit=2[voix][cle]"]
    mix = ["[voix]"]
    son_ouv = son_ouverture(mo, r)
    if ouv and son_ouv:
        entrees += ["-i", son_ouv]
        sons.append(f"[{n_in}:a]aresample=48000,volume=0.9[clic]"); mix.append("[clic]"); n_in += 1
    mus = choisir_musique(mo, r) if mo.get("musique", r["musique"]) else None
    if mus:
        entrees += ["-stream_loop", "-1", "-i", mus]
        db = mo.get("musique_db", r["musique_db"])
        sons.append(f"[{n_in}:a]aresample=48000,atrim=0:{D:.3f},volume={db}dB,afade=t=in:d=0.6,afade=t=out:st={max(0, D - 1.5):.2f}:d=1.5[m0]")
        sons.append("[m0][cle]sidechaincompress=threshold=0.04:ratio=4:attack=15:release=300[mus]")
        mix.append("[mus]"); n_in += 1
    else:
        sons.append("[cle]anullsink")
    if fin_ok and Path(r["fin_wav"]).exists():
        entrees += ["-i", r["fin_wav"]]
        sons.append(f"[{n_in}:a]aresample=48000,adelay={int((D - FIN) * 1000)}:all=1,volume=-6dB[fin]"); mix.append("[fin]"); n_in += 1
    sons.append(f"{''.join(mix)}amix=inputs={len(mix)}:normalize=0:duration=first,loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[aout]")
    part = Path(sortie).with_suffix(".part.mp4")
    attendre()
    cmd = [ffmpeg(), "-v", "error", "-y", *entrees, "-filter_complex", ";".join(fc + sons), "-map", "[vout]", "-map", "[aout]",
           "-t", f"{D:.3f}", *encodeur(), "-r", str(fps), "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", part]
    pr = subprocess.Popen([str(x) for x in cmd], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=FLAGS)
    abaisser(pr.pid)
    t_r = time.time()
    try:
        _, err = pr.communicate(timeout=1500)
    except subprocess.TimeoutExpired:
        pr.kill(); _, err = pr.communicate()
        print("rendu bloqué, coupé après 25 min", flush=True)
    print(f"rendu {mo.get('id')} : {D:.0f} s de vidéo en {time.time() - t_r:.0f} s", flush=True)
    if pr.returncode != 0 or not part.exists():
        if "h264_amf" in cmd:
            globals()["_enc"] = ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-threads", str(r["coeurs"])]
            return rendre(live, mo, mots, sortie, avance, attendre)
        txt = err.decode("utf-8", "replace")
        prem = [l for l in txt.splitlines() if re.search(r"error|invalid|no such|unable|failed|cannot|not found|mismatch", l, re.I)][:6]
        print("FFMPEG", " ".join(str(c) for c in cmd)[:4000], file=sys.stderr)
        raise RuntimeError("Rendu impossible : " + " | ".join(prem) + " ... " + txt[-400:])
    # volume final : mesuré puis remis à -14 LUFS (le réglage en direct restait 2 à 5 dB trop bas)
    ms = lancer([ffmpeg(), "-hide_banner", "-nostats", "-i", part, "-vn", "-af", "ebur128", "-f", "null", "-"]).stderr.decode("utf-8", "replace")
    niv = re.findall(r"I:\s+(-?[\d.]+) LUFS", ms)
    if niv and .5 < -14 - float(niv[-1]) < 15:
        fort = Path(sortie).with_suffix(".son.part.mp4")
        rs = lancer([ffmpeg(), "-v", "error", "-y", "-i", part, "-c:v", "copy", "-af", f"volume={-14 - float(niv[-1]) + .4:.2f}dB,alimiter=limit=0.7:attack=4:release=60:level=false,aresample=48000",
                     "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", fort])
        if rs.returncode == 0 and fort.exists():
            fort.replace(part)
    if apres:                                                # on colle l'écran de fin (fond noir, Twitch, FAH) après la dernière image
        p2 = Path(sortie).with_suffix(".fin.part.mp4")
        c2 = [ffmpeg(), "-v", "error", "-y", "-i", part, "-i", apres, "-filter_complex",
              f"[0:v]fps={fps},format=yuv420p,setsar=1[a];[1:v]scale={W}:{H},fps={fps},format=yuv420p,setsar=1[b];[a][b]concat=n=2:v=1:a=0[v];"
              "[0:a]aresample=48000[x];[1:a]aresample=48000,volume=-5dB,aformat=channel_layouts=stereo[y];[x]aformat=channel_layouts=stereo[x2];[x2][y]concat=n=2:v=0:a=1[au]",
              "-map", "[v]", "-map", "[au]", *encodeur(), "-r", str(fps), "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", p2]
        rr = lancer(c2)
        if rr.returncode == 0 and p2.exists():
            part.unlink(missing_ok=True)
            part = p2
            D += info_video(apres)["duree"]
        else:
            print("écran de fin non collé :", rr.stderr.decode("utf-8", "replace")[-300:], file=sys.stderr)
    Path(sortie).unlink(missing_ok=True)
    part.replace(sortie)
    shutil.rmtree(tmp, ignore_errors=True)
    avance(1)
    return {"duree": round(D, 2), "fichier": str(sortie)}


def abaisser(pid):
    try:
        import psutil
        p = psutil.Process(pid)
        p.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 10)
    except Exception:  # noqa
        pass
