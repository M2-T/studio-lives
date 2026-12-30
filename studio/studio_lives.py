# -*- coding: utf-8 -*-
"""Studio Lives (M2) : petit serveur local (http://127.0.0.1:8770) qui s'ouvre dans Chrome.
Un seul gros calcul à la fois, en priorité basse, en pause si OBS ou un jeu est ouvert."""
import json
import mimetypes
import os
import queue
import re
import secrets
import shutil
import sys
import threading
import time
import traceback
import webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import moteur as M  # noqa: E402

PORT = int(os.environ.get("STUDIO_LIVES_PORT", "8770"))
UI = M.ICI / "ui"
M.DONNEES.mkdir(parents=True, exist_ok=True)
JOURNAL = M.ICI / "journal.txt"
_vl = threading.RLock()


def log(t):
    with open(JOURNAL, "a", encoding="utf-8") as f:
        f.write(time.strftime("%d/%m %H:%M:%S ") + t + "\n")


# ------------------------------------------------------------------ données d'un live
def dossier(lid):
    return M.DONNEES / lid


def charger(lid):
    return M.lire_json(dossier(lid) / "live.json")


def sauver(lv):
    with _vl:
        M.ecrire_json(dossier(lv["id"]) / "live.json", lv)


def maj(lid, f):
    with _vl:
        lv = charger(lid)
        f(lv)
        sauver(lv)
        return lv


def etat(lid, etape=None, avance=None, message=None, erreur=None):
    def f(lv):
        e = lv.setdefault("etat", {})
        if etape is not None: e["etape"] = etape
        if avance is not None: e["avance"] = round(avance, 3)
        if message is not None: e["message"] = message
        e["erreur"] = erreur
    maj(lid, f)


_mots_cache = {}


def mots(lid):
    f = dossier(lid) / "transcription.json"
    if not f.exists():
        return []
    k = (lid, f.stat().st_mtime)
    if k not in _mots_cache:
        _mots_cache.clear()
        lv = charger(lid) or {}
        ws = (M.lire_json(f, {}) or {}).get("mots", [])
        for c in lv.get("corrections_globales", []):
            pass
        _mots_cache[k] = ws
    return _mots_cache[k]


def moment(lv, mid):
    for m in lv.get("moments", []) + lv.get("reserve", []):
        if m["id"] == mid:
            return m
    return None


def vue_moment(lv, m):
    ws = mots(lv["id"])
    d = dict(m)
    d["segments"] = M.segments(m, ws)
    d["blocs"] = M.blocs(m)
    d["duree_finale"] = round(sum(b - a for a, b in d["segments"]), 2)
    vw, vh = lv.get("w", 1920), lv.get("h", 1080)
    r = M.reglages()
    mm = dict(m); mm.setdefault("cam", lv.get("cam"))
    d["cadres"] = M.cadres(mm, vw, vh, r)
    a, b = m["debut"] - 25, m["fin"] + 25
    d["mots"] = [w for w in ws if a <= w["d"] <= b]
    d["sous_titres"] = M.groupes_sous_titres(ws, d["segments"], m.get("corrections"))
    for k, v in (("silences", r["silences"]), ("musique", r["musique"]), ("carte_fin", r["carte_fin"]),
                 ("ouverture", r["ouverture"]), ("sous_titres", r["sous_titres"]), ("cam_zoom", r["cam_zoom"]),
                 ("jeu_zoom", r["jeu_zoom"]), ("jeu_x", .5), ("cam_part", r["cam_part"]), ("titre_tout", r["titre_tout"]), ("titre_y", r["titre_y"])):
        d.setdefault(k, v)
    d["pret"] = bool(m.get("fichier")) and Path(m["fichier"]).exists()
    return d


# ------------------------------------------------------------------ file de travail (un seul calcul à la fois)
travaux = queue.Queue()
en_cours = {"travail": None, "pause": None, "forcer": False}


def attendre():
    """Pause tant qu'OBS ou un jeu tourne (sauf si M2 a cliqué « Forcer »)."""
    while True:
        if en_cours.get("forcer"):
            en_cours["pause"] = None
            return
        g = M.programme_genant()
        if not g:
            en_cours["pause"] = None
            return
        en_cours["pause"] = g
        time.sleep(15)


def ajouter(nom, lid, mid=None):
    for t in list(travaux.queue):
        if t == (nom, lid, mid):
            return
    travaux.put((nom, lid, mid))
    if mid:
        def f(lv):
            m = moment(lv, mid)
            if m: m["etat"] = "en attente" if nom == "rendre" else "préparation en attente"
        maj(lid, f)


def ouvrier():
    while True:
        t = travaux.get()
        en_cours["travail"] = t
        nom, lid, mid = t
        try:
            {"analyser": analyser, "preparer": preparer, "rendre": rendre}[nom](lid, mid)
        except Exception as e:  # noqa
            log(f"ERREUR {t}: {traceback.format_exc()}")
            msg = str(e)[:400]
            if mid:
                def f(lv):
                    m = moment(lv, mid)
                    if m: m["etat"] = "erreur : " + msg
                maj(lid, f)
            else:
                etat(lid, erreur=msg)
        finally:
            en_cours["travail"] = None
            en_cours["forcer"] = False


# ------------------------------------------------------------------ étapes
def analyser(lid, _=None):
    lv = charger(lid)
    d = dossier(lid)
    r = M.reglages()
    wav = d / "son.wav"
    if lv["type"] == "twitch":
        if not lv.get("duree"):
            etat(lid, "infos", 0, "Lecture des infos du live sur Twitch")
            inf = M.infos_vod(lv["vod"])
            maj(lid, lambda x: x.update(inf))
        if not wav.exists():
            etat(lid, "son", 0, "Téléchargement du son du live (pas la vidéo entière)")
            brut = M.telecharger_son_vod(lv["vod"], d / "son-brut", lambda a: etat(lid, avance=a))
            attendre()
            etat(lid, "son", .99, "Préparation du son")
            M.extraire_son(brut, "0:a:0", wav)
            brut.unlink(missing_ok=True)
        if not (d / "chat.json").exists() and not lv.get("chat_essaye"):
            etat(lid, "chat", 0, "Téléchargement du chat (les réactions des viewers)")
            ok = M.telecharger_chat(lv["vod"], d / "chat.json")
            maj(lid, lambda x: x.update(chat_essaye=True, chat=ok))
    else:
        vi = M.info_video(lv["source"])
        maj(lid, lambda x: x.update(duree=vi["duree"], w=vi["w"], h=vi["h"], fps=vi["fps"]))
        if not wav.exists():
            attendre()
            etat(lid, "son", 0, "Lecture du son du fichier")
            piste = "0:a:1" if vi["pistes_son"] >= 3 else "0:a:0"      # enregistrement OBS : piste 2 = micro seul
            M.extraire_son(lv["source"], piste, wav)
    lv = charger(lid)
    tr = d / "transcription.json"
    if not (M.lire_json(tr, {}) or {}).get("fini"):
        attendre()
        etat(lid, "transcription", 0, "Transcription de tout le live")
        t0 = time.time()

        def av(a):
            reste = (time.time() - t0) / max(a, 1e-3) * (1 - a)
            etat(lid, avance=a, message=f"Transcription de tout le live (encore ~{max(1, int(reste / 60))} min)")
        M.transcrire(wav, tr, av, attendre)
    ws = mots(lid)
    etat(lid, "moments", 0, "Recherche des meilleurs moments")
    e = M.energie(M.lire_wav(wav))
    chat = M.lire_chat(d / "chat.json")
    duree = lv.get("duree") or len(e) / 10
    n = M.notes(duree, e, ws, chat)
    M.ecrire_json(d / "notes.json", n)
    if duree <= 150:                                                      # un clip déposé : on le monte en entier
        a = max(0, (ws[0]["d"] - .3) if ws else 0)
        cands = [{"pic": int(duree / 2), "debut": round(a, 2), "fin": round(duree, 2), "note": 1.0}]
    else:
        cands = M.choisir(n["score"], ws, duree, int(r["nb_moments"]) + 6, r["duree_min"], r["duree_max"], reserve=10)
    # qui parle : un vrai échange (pote en vocal, chat lu à voix haute et réponse) vaut souvent plus qu'un monologue
    etat(lid, "moments", .5, "Qui parle dans chaque moment")
    for c in cands:
        try:
            c["dialogue"] = M.dialogue(wav, c["debut"], c["fin"])
        except Exception:  # noqa
            c["dialogue"] = {}
        if c["dialogue"].get("discussion"):
            c["note"] = round(c["note"] + .4 + .05 * min(c["dialogue"]["tours"], 8), 2)
        c.pop("seg", None)
    # IA locale (Ollama) : note + titre + légende ; sinon titres de secours
    etat(lid, "titres", 0, "Titres et hashtags")
    with M.IALocale():
        ia = bool(M.ollama_modele())
        for k, c in enumerate(cands):
            txt = M.texte_entre(ws, c["debut"], c["fin"])
            jeu = M.jeu_a(lv.get("chapitres"), c["pic"], lv.get("jeu", ""))
            rep = M.demander_ia(M.consigne_ia(txt, jeu, r["personne"])) if ia and k < 14 else None
            c["id"] = secrets.token_hex(4)
            c["jeu_nom"] = jeu
            c["texte"] = txt
            tags = M.hashtags(jeu, txt)
            if rep and isinstance(rep, dict):
                c["note_ia"] = rep.get("note")
                c["titre"] = str(rep.get("titre") or "").strip().strip('"')[:60] or M.titre_secours(txt, r["personne"])
                lg = str(rep.get("legende") or "").strip()
                extra = [("#" + str(h).lstrip("#").lower().replace(" ", "")) for h in (rep.get("hashtags") or [])][:3]
                tags = (tags[:3] + [h for h in extra if h not in tags] + tags[3:])[:7]
                c["legende"] = lg or c["titre"]
            else:
                c["titre"] = M.titre_secours(txt, r["personne"])
                c["legende"] = c["titre"]
            c["hashtags"] = tags
            etat(lid, avance=(k + 1) / len(cands))
    for c in cands:                                                       # la note de l'IA compte autant que les signaux
        c["note_finale"] = round(c["note"] + (float(c.get("note_ia") or 0) - 5) * .35 if isinstance(c.get("note_ia"), (int, float)) else c["note"], 2)
    cands.sort(key=lambda c: -c["note_finale"])
    nb = int(r["nb_moments"])
    gardes = sorted(cands[:nb], key=lambda c: c["debut"])
    for i, c in enumerate(gardes):
        c["rang"] = i + 1
    maj(lid, lambda x: x.update(moments=gardes, reserve=cands[nb:], ia=ia))
    etat(lid, "preparation", 0, "Préparation des moments (cadrage de la cam)")
    for c in gardes:
        preparer(lid, c["id"])
    if charger(lid).get("auto") or lv.get("clip"):                       # mode automatique : on exporte tout de suite
        for c in gardes:
            ajouter("rendre", lid, c["id"])
    etat(lid, "pret", 1, "Prêt : vérifie, retouche, puis exporte", None)


def histoire_prete(m):
    return bool(m.get("fichier") and Path(m["fichier"]).exists() and m.get("carte")
                and [[c[0], c[1]] for c in m["carte"]] == [[round(a, 2), round(b, 2)] for a, b in m["morceaux"]])


def preparer_histoire(lv, m, d, set_m):
    """TikTok « histoire » : plusieurs passages du live mis bout à bout. On fabrique une seule vidéo (temps virtuel)."""
    r = M.reglages()
    parts, carte, o = [], [], 0.0
    dos = d / "sections" / f"{m['id']}-histoire"
    shutil.rmtree(dos, ignore_errors=True)
    dos.mkdir(parents=True)
    for i, (a, b) in enumerate(m["morceaux"]):
        a, b = float(a), float(b)
        set_m(etat=f"téléchargement du passage {i + 1}/{len(m['morceaux'])}")
        f = M.telecharger_section(lv["vod"], max(0, a - 3), b + 3, dos / f"brut{i}.mp4")
        dec = M.caler(f, d / "son.wav", float(int(max(0, a - 3)))) if (d / "son.wav").exists() else float(int(max(0, a - 3)))
        p = dos / f"p{i}.mp4"
        rr = M.lancer([M.ffmpeg(), "-v", "error", "-y", "-ss", f"{a - dec:.3f}", "-i", f, "-t", f"{b - a:.3f}", "-vf", "fps=60",
                  "-c:v", "libx264", "-preset", "veryfast", "-crf", "14", "-threads", str(r["coeurs"]),
                  "-c:a", "aac", "-b:a", "256k", "-ar", "48000", p])
        if rr.returncode or not p.exists():
            raise RuntimeError("histoire : découpe ratée " + rr.stderr.decode(errors="ignore")[-300:])
        f.unlink(missing_ok=True)
        dur = M.info_video(p)["duree"]
        parts.append(p)
        carte.append([round(a, 2), round(b, 2), round(o, 3)])
        o += dur
    (dos / "liste.txt").write_text("".join(f"file '{x.name}'\n" for x in parts), encoding="utf-8")
    h = dos / "histoire.mp4"
    M.lancer([M.ffmpeg(), "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", dos / "liste.txt", "-c", "copy", h])
    vi = M.info_video(h)
    set_m(fichier=str(h), decalage=0.0, section=[0, round(vi["duree"], 2)], carte=carte)
    if not lv.get("w"):
        maj(lv["id"], lambda x: x.update(w=vi["w"], h=vi["h"], fps=vi["fps"]))


def vue_histoire(m, ws):
    """Le moment et ses mots en temps virtuel (celui de la vidéo assemblée)."""
    carte = m["carte"]

    def v(t):
        for a, b, o in carte:
            if a - .3 <= t <= b + .3:
                return round(o + min(max(t - a, 0), b - a), 3)
        return None
    tot = carte[-1][2] + carte[-1][1] - carte[-1][0]
    mm = dict(m, debut=0.0, fin=round(tot, 3), pic=v(m["pic"]) if m.get("pic") is not None else None,
              retraits=[[v(x), v(y)] for x, y in m.get("retraits", []) if v(x) is not None and v(y) is not None],
              accroche=m.get("accroche", None) if not isinstance(m.get("accroche"), list) else None)
    if m.get("parle"):
        mm["parle"] = {k: [[v(x), v(y)] for x, y in l if v(x) is not None and v(y) is not None] for k, l in m["parle"].items()}
    if isinstance(m.get("ancien"), list):
        mm["ancien"] = [[v(x), v(y)] for x, y in m["ancien"] if v(x) is not None and v(y) is not None]
    if mm["pic"] is None:
        mm.pop("pic")
    if mm.get("accroche") is None:
        mm.pop("accroche", None)
    corr = {round(float(k), 2): v for k, v in (m.get("corrections") or {}).items()}
    if corr:                                                 # corrections données en temps du live : on les applique ici
        ws = [dict(w, m=corr.get(round(w["d"], 2), w["m"])) for w in ws]
        mm["corrections"] = {}
    mv = []
    for a, b, o in carte:
        mv += [dict(w, d=round(o + w["d"] - a, 3), f=round(o + min(w["f"], b) - a, 3)) for w in ws if a - .05 <= w["d"] < b]
    return mm, mv


def preparer(lid, mid):
    """Récupère la vidéo du moment (live Twitch : seulement ce morceau) et suit le visage dans la cam."""
    lv = charger(lid)
    m = moment(lv, mid)
    if not m:
        return
    d = dossier(lid)

    def set_m(**k):
        def f(x):
            mm = moment(x, mid)
            if mm: mm.update(k)
        return maj(lid, f)
    if m.get("morceaux") and lv["type"] == "twitch":
        if not histoire_prete(m):
            preparer_histoire(lv, m, d, set_m)
    elif lv["type"] == "twitch":
        a, b = max(0, m["debut"] - 20), min(lv.get("duree") or 1e9, m["fin"] + 20)
        sec = m.get("section")
        if not (sec and sec[0] <= m["debut"] and sec[1] >= m["fin"] and m.get("fichier") and Path(m["fichier"]).exists()):
            set_m(etat="téléchargement de la vidéo")
            attendre()
            f = M.telecharger_section(lv["vod"], a, b, d / "sections" / f"{mid}-{int(a)}.mp4")
            vi = M.info_video(f)
            dec = M.caler(f, d / "son.wav", float(int(a))) if (d / "son.wav").exists() else float(int(a))
            set_m(fichier=str(f), decalage=dec, section=[round(dec, 2), round(dec + vi["duree"], 2)])
            if not lv.get("w"):
                maj(lid, lambda x: x.update(w=vi["w"], h=vi["h"], fps=vi["fps"]))
    else:
        set_m(fichier=lv["source"], decalage=0.0, section=[0, lv.get("duree") or 0])
    lv = charger(lid)
    m = moment(lv, mid)
    set_m(etat="suivi du visage")
    attendre()
    vw, vh = lv.get("w", 1920), lv.get("h", 1080)
    t0, t1 = m["debut"] - m.get("decalage", 0), m["fin"] - m.get("decalage", 0)
    if m.get("morceaux") and m.get("carte"):
        t0, t1 = 0.0, m["section"][1]
    if not lv.get("cam_auto"):                               # cadre réel de la cam, mesuré une fois par live sur ses images
        try:
            dc = M.detecter_cam([M.image(m["fichier"], t0 + (t1 - t0) * (k + .5) / 8, None, 960) for k in range(8)])
        except Exception:  # noqa
            dc = None
        if dc:
            def fcam(x):
                x["cam"] = dc; x["cam_auto"] = True
                for mo in x.get("moments", []):
                    mo.pop("cam", None)
            lv = maj(lid, fcam)
            m = moment(lv, mid)
            print("cam détectée :", dc, flush=True)
    cam = m.get("cam") or lv.get("cam") or M.reglages()["cam"]
    cam2, vu = M.chercher_cam(m["fichier"], t0, t1, vw, vh, cam)
    vis = M.suivre_visage(m["fichier"], t0, t1, cam2, vw, vh)
    k = {"visage": vis, "etat": "prêt"}
    try:
        k["sans_visage"] = M.sans_visage(m["fichier"], t0, t1, cam2, vw, vh, m.get("decalage", 0)) if vis else []
    except Exception:  # noqa
        k["sans_visage"] = []
    if cam2 != cam:
        k["cam"] = cam2
    if (m.get("tetes") or m.get("ancien") is True) and m.get("morceaux"):
        try:                                                 # histoire : on écoute la vidéo assemblée (temps virtuel)
            w = Path(m["fichier"]).with_suffix(".wav")
            M.extraire_son(m["fichier"], "0:a:0", w)
            k["dialogue"] = M.dialogue(w, 0.0, t1)
        except Exception as e:  # noqa
            print("dialogue histoire :", e, flush=True)
    elif (m.get("tetes") or m.get("ancien") is True) and (d / "son.wav").exists():
        try:                                                 # qui parle quand, pour afficher la tête de l'agent
            k["dialogue"] = M.dialogue(d / "son.wav", m["debut"], m["fin"])
        except Exception:  # noqa
            pass
    set_m(**k)


def rendre(lid, mid):
    lv = charger(lid)
    m = moment(lv, mid)
    if not m:
        return
    if (not histoire_prete(m)) if m.get("morceaux") else (not m.get("fichier") or not Path(m["fichier"]).exists() or (m.get("section") and (m["debut"] < m["section"][0] or m["fin"] > m["section"][1]))):
        preparer(lid, mid)
        lv = charger(lid)
        m = moment(lv, mid)
    attendre()

    def set_m(**k):
        def f(x):
            mm = moment(x, mid)
            if mm: mm.update(k)
        maj(lid, f)
    set_m(etat="rendu 0 %")
    nom = re.sub(r"[^a-z0-9]+", "-", (m.get("titre") or "moment").lower().translate(str.maketrans("àâäéèêëîïôöùûüç", "aaaeeeeiioouuuc"))).strip("-")[:40]
    jour = time.strftime("%Y-%m-%d", time.localtime(lv.get("cree", time.time())))
    out = M.SORTIES / f"{jour}-{lv['id']}" / f"{m.get('rang', 0)}-{nom or 'moment'}.mp4"
    out.parent.mkdir(parents=True, exist_ok=True)
    mm = dict(m)
    mm.setdefault("cam", lv.get("cam"))
    ws = mots(lid)
    if m.get("morceaux"):
        mm, ws = vue_histoire(mm, ws)
    res = M.rendre(lv, mm, ws, out, lambda a: set_m(etat=f"rendu {int(a * 100)} %"), attendre)
    tags = " ".join(m.get("hashtags", []))
    out.with_suffix(".txt").write_text(f"TITRE (dans la vidéo) : {m.get('titre', '')}\n\nLÉGENDE TIKTOK :\n{m.get('legende', '')}\n\n{tags}\n",
                                       encoding="utf-8")
    set_m(etat="exporté", rendu={"fichier": str(out), "duree": res["duree"], "date": time.time()})


# ------------------------------------------------------------------ serveur
class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def envoyer(self, code, corps, type_="application/json; charset=utf-8", entetes=None):
        if isinstance(corps, (dict, list)):
            corps = json.dumps(corps, ensure_ascii=False).encode()
        elif isinstance(corps, str):
            corps = corps.encode()
        self.send_response(code)
        self.send_header("Content-Type", type_)
        self.send_header("Content-Length", str(len(corps)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (entetes or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(corps)

    def fichier(self, f, type_=None):
        f = Path(f)
        if not f.exists():
            return self.envoyer(404, {"erreur": "introuvable"})
        taille = f.stat().st_size
        type_ = type_ or mimetypes.guess_type(str(f))[0] or "application/octet-stream"
        rg = self.headers.get("Range")
        a, b = 0, taille - 1
        if rg and rg.startswith("bytes="):
            x, _, y = rg[6:].split(",")[0].partition("-")
            if x:
                a = int(x); b = int(y) if y else min(taille - 1, a + 8 * 1024 * 1024)
            else:
                a = max(0, taille - int(y))
            b = min(b, taille - 1)
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {a}-{b}/{taille}")
        else:
            self.send_response(200)
        self.send_header("Content-Type", type_)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(b - a + 1))
        self.end_headers()
        try:
            with open(f, "rb") as fh:
                fh.seek(a)
                reste = b - a + 1
                while reste > 0:
                    bloc = fh.read(min(1 << 20, reste))
                    if not bloc:
                        break
                    self.wfile.write(bloc)
                    reste -= len(bloc)
        except (ConnectionError, BrokenPipeError):
            pass

    def corps(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def do_GET(self):
        u = urlparse(self.path)
        p = unquote(u.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if p in ("/", "/index.html"):
                return self.fichier(UI / "index.html", "text/html; charset=utf-8")
            if p.startswith("/ui/"):
                f = (UI / p[4:]).resolve()
                if UI.resolve() in f.parents:
                    return self.fichier(f)
                return self.envoyer(403, {})
            if p == "/api/etat":
                lives = []
                for f in sorted(M.DONNEES.glob("*/live.json"), key=lambda x: -x.stat().st_mtime):
                    lv = M.lire_json(f, {}) or {}
                    lives.append({k: lv.get(k) for k in ("id", "nom", "titre", "type", "duree", "etat", "cree")} |
                                 {"nb": len(lv.get("moments", [])), "exportes": sum(1 for m in lv.get("moments", []) if m.get("rendu"))})
                t = en_cours["travail"]
                return self.envoyer(200, {"lives": lives, "travail": list(t) if t else None, "pause": en_cours["pause"],
                                          "file": [list(x) for x in list(travaux.queue)], "reglages": M.reglages()})
            if p == "/api/tous":
                return self.envoyer(200, tous())
            if p == "/api/twitch/vods":
                return self.envoyer(200, M.vods_recents(q.get("chaine") or M.reglages()["chaine_twitch"]))
            m = re.fullmatch(r"/api/live/(\w+)", p)
            if m:
                lv = charger(m.group(1))
                if not lv:
                    return self.envoyer(404, {"erreur": "live introuvable"})
                lv = dict(lv)
                lv["moments"] = [vue_moment(lv, x) for x in lv.get("moments", [])]
                lv["reserve"] = [{k: x.get(k) for k in ("id", "debut", "fin", "titre", "note_finale", "texte", "jeu_nom")} for x in lv.get("reserve", [])]
                lv["reglages"] = M.reglages()
                return self.envoyer(200, lv)
            m = re.fullmatch(r"/api/live/(\w+)/moment/(\w+)", p)
            if m:
                lv = charger(m.group(1)); mo = moment(lv, m.group(2))
                return self.envoyer(200, vue_moment(lv, mo)) if mo else self.envoyer(404, {})
            m = re.fullmatch(r"/api/live/(\w+)/phrases", p)
            if m:
                return self.envoyer(200, M.phrases(mots(m.group(1))))
            m = re.fullmatch(r"/api/live/(\w+)/notes", p)
            if m:
                n = M.lire_json(dossier(m.group(1)) / "notes.json", {}) or {}
                return self.envoyer(200, {"score": n.get("score", [])})
            m = re.fullmatch(r"/media/(\w+)/(\w+)", p)
            if m:
                lv = charger(m.group(1)); mo = moment(lv, m.group(2))
                return self.fichier(mo["fichier"], "video/mp4") if mo and mo.get("fichier") else self.envoyer(404, {})
            m = re.fullmatch(r"/rendu/(\w+)/(\w+)", p)
            if m:
                lv = charger(m.group(1)); mo = moment(lv, m.group(2))
                return self.fichier(mo["rendu"]["fichier"], "video/mp4") if mo and mo.get("rendu") else self.envoyer(404, {})
            return self.envoyer(404, {"erreur": "inconnu"})
        except Exception as e:  # noqa
            log("GET " + traceback.format_exc())
            return self.envoyer(500, {"erreur": str(e)})

    def do_PUT(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path != "/api/deposer":
                return self.envoyer(404, {})
            nom = Path(q.get("nom") or "clip.mp4").name
            ext = Path(nom).suffix.lower() if Path(nom).suffix.lower() in (".mp4", ".mov", ".mkv", ".webm", ".m4v") else ".mp4"
            lid = time.strftime("%m%d%H%M") + secrets.token_hex(2)
            dossier(lid).mkdir(parents=True, exist_ok=True)
            f = dossier(lid) / ("source" + ext)
            n = int(self.headers.get("Content-Length") or 0)
            with open(f, "wb") as fh:
                while n > 0:
                    b = self.rfile.read(min(1 << 20, n))
                    if not b:
                        break
                    fh.write(b); n -= len(b)
            vi = M.info_video(f)
            lv = {"id": lid, "type": "fichier", "source": str(f), "nom": Path(nom).stem, "titre": Path(nom).stem, "cree": time.time(),
                  "cam": M.reglages()["cam"], "moments": [], "reserve": [], "clip": vi["duree"] <= 150,
                  "etat": {"etape": "attente", "avance": 0, "message": "En attente"}}
            sauver(lv)
            ajouter("analyser", lid)
            return self.envoyer(200, {"id": lid})
        except Exception as e:  # noqa
            log("PUT " + traceback.format_exc())
            return self.envoyer(500, {"erreur": str(e)})

    def do_POST(self):
        p = unquote(urlparse(self.path).path)
        try:
            c = self.corps()
            if p == "/api/lives":
                src = (c.get("source") or "").strip().strip('"')
                lid = time.strftime("%m%d%H%M") + secrets.token_hex(2)
                vid = M.id_vod(src)
                if vid and "twitch" in src or (vid and not Path(src).exists()):
                    lv = {"id": lid, "type": "twitch", "vod": vid, "nom": c.get("nom") or f"Live Twitch {vid}", "url": src}
                elif Path(src).exists():
                    lv = {"id": lid, "type": "fichier", "source": str(Path(src)), "nom": c.get("nom") or Path(src).stem}
                else:
                    return self.envoyer(400, {"erreur": "Colle le lien d'un live Twitch (twitch.tv/videos/...) ou le chemin d'une vidéo du PC."})
                lv.update(cree=time.time(), cam=M.reglages()["cam"], moments=[], reserve=[], etat={"etape": "attente", "avance": 0, "message": "En attente"})
                if c.get("titre"):
                    lv["titre"] = c["titre"]
                sauver(lv)
                ajouter("analyser", lid)
                return self.envoyer(200, {"id": lid})
            if p == "/api/forcer":
                en_cours["forcer"] = True
                return self.envoyer(200, {"ok": True})
            if p == "/api/reglages":
                M.sauver_reglages(c)
                return self.envoyer(200, M.reglages())
            m = re.fullmatch(r"/api/live/(\w+)/relancer", p)
            if m:
                ajouter("analyser", m.group(1))
                return self.envoyer(200, {"ok": True})
            m = re.fullmatch(r"/api/live/(\w+)/cam", p)
            if m:                                       # nouveau cadre de cam pour tout le live (et par défaut pour les suivants)
                cam = {k: round(float(c[k]), 4) for k in ("x", "y", "l", "h")}
                def f(lv):
                    lv["cam"] = cam; lv["cam_auto"] = True
                    for mo in lv.get("moments", []):
                        mo.pop("cam", None); mo.pop("visage", None)
                lv = maj(m.group(1), f)
                M.sauver_reglages({"cam": cam})
                for mo in lv.get("moments", []):
                    ajouter("preparer", lv["id"], mo["id"])
                return self.envoyer(200, {"ok": True})
            m = re.fullmatch(r"/api/live/(\w+)/moment/(\w+)", p)
            if m:
                permis = {"debut", "fin", "titre", "legende", "hashtags", "retraits", "marqueurs", "corrections", "silences", "musique",
                          "carte_fin", "ouverture", "sous_titres", "cam_zoom", "jeu_zoom", "jeu_x", "jeu_yc", "cam_part", "musique_fichier", "visage", "titre_tout", "titre_y"}
                res = {}

                def f(lv):
                    mo = moment(lv, m.group(2))
                    for k, v in c.items():
                        if k in permis:
                            mo[k] = v
                    if "debut" in c or "fin" in c:
                        mo["debut"], mo["fin"] = round(float(mo["debut"]), 3), round(float(mo["fin"]), 3)
                        if mo["fin"] - mo["debut"] < 2:
                            mo["fin"] = mo["debut"] + 2
                    mo.pop("rendu_perime", None)
                    if mo.get("rendu"):
                        mo["rendu_perime"] = True
                    res["sec"] = mo.get("section")
                    res["mo"] = mo
                lv = maj(m.group(1), f)
                mo = res["mo"]
                if lv["type"] == "twitch" and res["sec"] and (mo["debut"] < res["sec"][0] or mo["fin"] > res["sec"][1]):
                    ajouter("preparer", lv["id"], mo["id"])
                return self.envoyer(200, vue_moment(lv, moment(lv, m.group(2))))
            m = re.fullmatch(r"/api/live/(\w+)/ajouter", p)
            if m:                                       # nouveau TikTok à partir d'un moment choisi dans la transcription / réserve
                lid = m.group(1)
                nid = {}

                def f(lv):
                    if c.get("reserve"):
                        mo = next(x for x in lv["reserve"] if x["id"] == c["reserve"])
                        lv["reserve"].remove(mo)
                    else:
                        t = float(c["t"])
                        mo = {"id": secrets.token_hex(4), "debut": round(max(0, t - 3), 2), "fin": round(t + 25, 2), "pic": t, "note": 0,
                              "titre": c.get("titre") or "", "legende": "", "hashtags": M.hashtags(lv.get("jeu", ""), "")}
                    mo["rang"] = max([x.get("rang", 0) for x in lv["moments"]] + [0]) + 1
                    lv["moments"].append(mo)
                    nid["id"] = mo["id"]
                maj(lid, f)
                ajouter("preparer", lid, nid["id"])
                return self.envoyer(200, {"id": nid["id"]})
            m = re.fullmatch(r"/api/live/(\w+)/retirer/(\w+)", p)
            if m:
                def f(lv):
                    mo = next(x for x in lv["moments"] if x["id"] == m.group(2))
                    lv["moments"].remove(mo)
                    lv["reserve"].insert(0, mo)
                maj(m.group(1), f)
                return self.envoyer(200, {"ok": True})
            m = re.fullmatch(r"/api/live/(\w+)/rendre", p)
            if m:
                lv = charger(m.group(1))
                ids = c.get("ids") or [x["id"] for x in lv["moments"]]
                for i in ids:
                    ajouter("rendre", lv["id"], i)
                return self.envoyer(200, {"ok": True})
            m = re.fullmatch(r"/api/live/(\w+)/dossier", p)
            if m:
                lv = charger(m.group(1))
                d = M.SORTIES / f"{time.strftime('%Y-%m-%d', time.localtime(lv.get('cree', time.time())))}-{lv['id']}"
                d.mkdir(parents=True, exist_ok=True)
                if os.name == "nt":
                    os.startfile(str(d))  # noqa
                return self.envoyer(200, {"dossier": str(d)})
            return self.envoyer(404, {"erreur": "inconnu"})
        except Exception as e:  # noqa
            log("POST " + traceback.format_exc())
            return self.envoyer(500, {"erreur": str(e)})


# ------------------------------------------------------------------ automatique : un live fini -> TikTok prêts
def en_live(chaine):
    import yt_dlp
    try:
        with yt_dlp.YoutubeDL({"quiet": True, "skip_download": True, "no_warnings": True}) as y:
            d = y.extract_info(f"https://www.twitch.tv/{chaine}", download=False)
        return bool(d and d.get("is_live", True))
    except Exception:  # noqa
        return False                                    # hors ligne : yt-dlp refuse la chaîne


def veille():
    """Toutes les 10 min : un nouveau live Twitch terminé ? On le découpe tout seul (sans rien publier)."""
    time.sleep(20)
    while True:
        try:
            r = M.reglages()
            if r.get("auto") and not M.programme_genant():
                connus = {(M.lire_json(f, {}) or {}).get("vod") for f in M.DONNEES.glob("*/live.json")} | set(r.get("auto_vus", []))
                vods = M.vods_recents(r["chaine_twitch"], 6)
                limite = time.time() - 86400 * float(r.get("auto_jours", 4))
                live_en_cours = None
                for i, v in enumerate(vods):
                    if v["id"] in connus:
                        continue
                    date = v.get("date")
                    if isinstance(date, (int, float)) and date < limite:
                        continue
                    if not isinstance(date, (int, float)) and i >= 3:
                        continue
                    if i == 0:
                        if live_en_cours is None:
                            live_en_cours = en_live(r["chaine_twitch"])
                        if live_en_cours:
                            continue                    # le live tourne encore : on attend la fin
                    lid = time.strftime("%m%d%H%M") + secrets.token_hex(2)
                    lv = {"id": lid, "type": "twitch", "vod": v["id"], "nom": v["titre"] or f"Live {v['id']}", "titre": v["titre"],
                          "url": v["url"], "cree": time.time(), "date_live": date if isinstance(date, (int, float)) else None,
                          "cam": r["cam"], "moments": [], "reserve": [], "auto": True,
                          "etat": {"etape": "attente", "avance": 0, "message": "Live trouvé tout seul, en attente"}}
                    sauver(lv)
                    M.sauver_reglages({"auto_vus": (r.get("auto_vus", []) + [v["id"]])[-60:]})
                    log(f"auto : nouveau live {v['id']} {v['titre']}")
                    ajouter("analyser", lid)
        except Exception:  # noqa
            log("veille " + traceback.format_exc())
        time.sleep(600)


def tous():
    """Tous les TikTok, rangés par live (le plus récent d'abord)."""
    res = []
    for f in M.DONNEES.glob("*/live.json"):
        lv = M.lire_json(f, {}) or {}
        t = lv.get("date_live") or lv.get("cree") or 0
        mos = []
        for m in sorted(lv.get("moments", []), key=lambda x: x.get("rang", 0)):
            mos.append({k: m.get(k) for k in ("id", "rang", "titre", "legende", "hashtags", "etat", "rendu", "rendu_perime", "debut", "fin")})
        res.append({"id": lv.get("id"), "titre": lv.get("titre") or lv.get("nom"), "date": t, "type": lv.get("type"), "auto": lv.get("auto"),
                    "etat": lv.get("etat"), "duree": lv.get("duree"), "moments": mos})
    res.sort(key=lambda x: -(x["date"] or 0))
    return res


def ouvrir_chrome(url):
    """Dans Chrome (demande de M2), sinon le navigateur par défaut."""
    if os.name == "nt":
        for c in (Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe",
                  Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Google/Chrome/Application/chrome.exe",
                  Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe"):
            if c.is_file():
                import subprocess
                subprocess.Popen([str(c), url])
                return
    webbrowser.open(url)


def principal():
    # reprise : un live resté au milieu de l'analyse repart tout seul
    for f in M.DONNEES.glob("*/live.json"):
        lv = M.lire_json(f, {}) or {}
        if lv.get("etat", {}).get("etape") not in ("pret", None) and not lv.get("etat", {}).get("erreur"):
            ajouter("analyser", lv["id"])
    threading.Thread(target=ouvrier, daemon=True).start()
    threading.Thread(target=veille, daemon=True).start()
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    except OSError:
        ouvrir_chrome(f"http://127.0.0.1:{PORT}/")         # déjà ouvert : on montre juste la page
        return
    log("démarrage")
    if "--sans-navigateur" not in sys.argv:
        ouvrir_chrome(f"http://127.0.0.1:{PORT}/")
    srv.serve_forever()


if __name__ == "__main__":
    principal()
