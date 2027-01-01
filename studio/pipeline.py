# -*- coding: utf-8 -*-
"""Studio Lives EN LIGNE (GitHub Actions) : rien ne tourne sur le PC de M2.
  python studio/pipeline.py veille            -> nouveau live Twitch fini ? on le découpe
  python studio/pipeline.py lien <url>        -> un live, un clip Twitch ou une vidéo (lien) envoyé par M2
  python studio/pipeline.py refaire <live> <moment|tout>  -> refait des TikTok après une modif sur la page
Sorties : out/<live>/*.mp4 (mis en ligne par le workflow) et data/lives/<live>.json (+ -mots.json)."""
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import moteur as M  # noqa: E402

M.DONNEES = RACINE / "travail" / "lives"
M.SORTIES = RACINE / "out"
A = RACINE / "assets"
M.REGLAGES.update({
    "parakeet": os.environ.get("PARAKEET", str(RACINE / "modeles" / "parakeet-tdt-0.6b-v3-int8")),
    "twitchdownloader": str(RACINE / "outils" / "TwitchDownloaderCLI"),
    "son_photo": str(A / "appareil-photo.wav"), "sons_ouverture": str(A / "sons-ouverture"), "agents": str(RACINE / "modeles" / "agents"), "fin_apres": str(A / "fin-twitch.mp4"),
    "fin_mov": str(A / "fin-live.webm"), "fin_wav": str(A / "fin-live.wav"),
    "musiques": str(A / "musiques"), "police": str(A / "polices" / "LuckiestGuy-Regular.ttf"),
    "visage_modele": str(A / "modeles" / "blaze_face_short_range.tflite"),
    "diarisation": str(RACINE / "modeles" / "diarisation"),
    "attendre_jeu": False, "coeurs": os.cpu_count() or 2,
})
import studio_lives as S  # noqa: E402

S.attendre = lambda: None                                   # pas de jeu ni d'OBS sur un serveur GitHub
S.ajouter = lambda *a, **k: None                            # tout se fait dans l'ordre, ici même
DATA = RACINE / "data" / "lives"
DATA.mkdir(parents=True, exist_ok=True)
CHAMPS = ("id", "rang", "debut", "fin", "pic", "note_finale", "titre", "legende", "hashtags", "jeu_nom", "texte", "retraits", "marqueurs",
          "corrections", "silences", "musique", "carte_fin", "ouverture", "sous_titres", "cam_zoom", "jeu_zoom", "jeu_x", "cam_part",
          "titre_tout", "titre_y", "visage", "cam", "accroche", "ambiance", "dialogue", "musique_fichier", "sans_visage", "son_ouverture", "morceaux", "titre_x", "sous_y", "sous_police", "sous_taille", "sous_maj", "sous_penche", "tetes", "parle", "ancien", "silences", "plans")


def publier(lid):
    """Écrit le résumé du live (pour la page) et range les vidéos dans out/<live>/."""
    lv = S.charger(lid)
    res = {"id": lid, "vod": lv.get("vod"), "type": lv["type"], "titre": lv.get("titre") or lv.get("nom"), "url": lv.get("url"),
           "date": lv.get("date_live") or lv.get("date") or lv.get("cree"), "duree": lv.get("duree"), "chapitres": lv.get("chapitres"), "cam": lv.get("cam"),
           "w": lv.get("w"), "h": lv.get("h"), "maj": time.time(), "moments": [], "reserve": [],
           "titres_claude": lv.get("titres_claude")}
    ancien = M.lire_json(DATA / f"{lid}.json", {}) or {}
    anciens = {m["id"]: m for m in ancien.get("moments", [])}
    for m in lv.get("moments", []):
        d = {k: m.get(k) for k in CHAMPS if m.get(k) is not None}
        r = m.get("rendu")
        if r:
            d["video"] = Path(r["fichier"]).name
            d["duree"] = r["duree"]
            d["rendu_le"] = r["date"]
        elif m["id"] in anciens:
            for k in ("video", "duree", "rendu_le"):
                if k in anciens[m["id"]]: d[k] = anciens[m["id"]][k]
        res["moments"].append(d)
    res["reserve"] = [{k: m.get(k) for k in ("id", "debut", "fin", "pic", "titre", "texte", "note_finale", "legende", "hashtags", "jeu_nom", "dialogue")}
                      for m in lv.get("reserve", [])]
    M.ecrire_json(DATA / f"{lid}.json", res)
    t = S.dossier(lid) / "transcription.json"
    if t.exists():
        shutil.copy(t, DATA / f"{lid}-mots.json")
    indexer()


def indexer():
    """Refait la liste des lives à partir des fichiers : deux montages en même temps ne peuvent plus s'effacer l'un l'autre."""
    L = []
    for f in DATA.glob("*.json"):
        if f.name.endswith("-mots.json"):
            continue
        d = M.lire_json(f, {}) or {}
        if d.get("id"):
            L.append({"id": d["id"], "vod": d.get("vod"), "titre": d.get("titre"), "date": d.get("date")})
    L.sort(key=lambda x: -(x["date"] or 0))
    M.ecrire_json(RACINE / "data" / "index.json", {"lives": L, "maj": time.time()})


def nouveau(source, titre=None, date=None, auto=False):
    vid = M.id_vod(source) if ("twitch.tv/videos" in source or re.fullmatch(r"\d{6,}", source.strip())) else None
    lid = ("v" + vid) if vid else time.strftime("c%m%d%H%M%S")
    if (DATA / f"{lid}.json").exists() and vid:
        print("déjà fait :", lid)
        return None
    shutil.rmtree(S.dossier(lid), ignore_errors=True)
    S.dossier(lid).mkdir(parents=True)
    base = {"id": lid, "cree": time.time(), "cam": M.reglages()["cam"], "moments": [], "reserve": [], "auto": False,
            "etat": {"etape": "attente"}, "date_live": date}
    if vid and not date:                                     # la vraie date du live, pas celle de l'ajout
        try:
            d = M.infos_vod(vid).get("date")
            base["date_live"] = d if isinstance(d, (int, float)) else None
        except Exception:  # noqa
            pass
    if vid:
        lv = {**base, "type": "twitch", "vod": vid, "nom": titre or f"Live {vid}", "titre": titre, "url": f"https://www.twitch.tv/videos/{vid}"}
    elif (RACINE / source).is_file():                        # clip déposé sur le site (dossier depot/)
        f = S.dossier(lid) / "source.mp4"
        shutil.copy(RACINE / source, f)
        lv = {**base, "type": "fichier", "source": str(f), "nom": titre or Path(source).stem, "titre": titre or Path(source).stem,
              "url": source, "clip": True, "date_live": date or time.time()}
    else:                                                    # clip Twitch, TikTok, YouTube… : on télécharge la vidéo entière
        import yt_dlp
        f = S.dossier(lid) / "source.mp4"
        with yt_dlp.YoutubeDL({"quiet": True, "format": "bv*[height<=1080]+ba/b", "merge_output_format": "mp4", "outtmpl": str(f),
                               "ffmpeg_location": M.ffmpeg()}) as y:
            inf = y.extract_info(source, download=True)
        lv = {**base, "type": "fichier", "source": str(f), "nom": inf.get("title") or "Clip", "titre": inf.get("title"), "url": source,
              "clip": True, "date_live": date or inf.get("timestamp")}
    S.sauver(lv)
    return lid


def noter(lid):
    """Dit au workflow quel live mettre en ligne (vidéos -> release live-<id>)."""
    M.SORTIES.mkdir(parents=True, exist_ok=True)
    (M.SORTIES / "dernier.txt").write_text(lid, encoding="utf-8")


def traiter(lid):
    noter(lid)
    t0 = time.time()
    S.analyser(lid)
    lv = S.charger(lid)
    print(f"analyse {time.time() - t0:.0f} s, {len(lv['moments'])} moments")
    publier(lid)                                             # la page voit déjà les moments pendant le rendu
    for m in lv["moments"]:
        t1 = time.time()
        try:
            S.rendre(lid, m["id"])
            print(f"rendu {m['id']} {time.time() - t1:.0f} s")
        except Exception as e:  # noqa
            print("ERREUR rendu", m["id"], e)
        publier(lid)


def restaurer(lid):
    """Remet en place un live déjà traité (sur un nouveau serveur) pour refaire des TikTok."""
    d = M.lire_json(DATA / f"{lid}.json")
    if not d:
        raise SystemExit("live inconnu " + lid)
    S.dossier(lid).mkdir(parents=True, exist_ok=True)
    mots = M.lire_json(DATA / f"{lid}-mots.json", {}) or {}
    mots["fini"] = True
    M.ecrire_json(S.dossier(lid) / "transcription.json", mots)
    lv = S.charger(lid) or {}
    lv.update({"id": lid, "type": d["type"], "vod": d.get("vod"), "titre": d.get("titre"), "nom": d.get("titre"), "url": d.get("url"),
               "duree": d.get("duree"), "chapitres": d.get("chapitres"), "cam": d.get("cam"), "w": d.get("w"), "h": d.get("h"),
               "cree": d.get("date") or time.time(), "date_live": d.get("date"), "etat": {"etape": "pret"},
               "titres_claude": d.get("titres_claude")})
    lv["moments"] = [dict(m) for m in d["moments"]]
    lv["reserve"] = d.get("reserve", [])
    if d["type"] == "fichier":
        f = S.dossier(lid) / "source.mp4"
        if not f.exists() and (RACINE / str(d["url"])).is_file():
            shutil.copy(RACINE / d["url"], f)
        if not f.exists():
            import yt_dlp
            with yt_dlp.YoutubeDL({"quiet": True, "format": "bv*[height<=1080]+ba/b", "merge_output_format": "mp4", "outtmpl": str(f),
                                   "ffmpeg_location": M.ffmpeg()}) as y:
                y.download([d["url"]])
        lv["source"] = str(f)
    S.sauver(lv)
    if d["type"] == "twitch" and not (S.dossier(lid) / "son.wav").exists():
        brut = M.telecharger_son_vod(d["vod"], S.dossier(lid) / "son-brut", lambda a: None)
        M.extraire_son(brut, "0:a:0", S.dossier(lid) / "son.wav")
        brut.unlink(missing_ok=True)
    return lv


def refaire(lid, quoi):
    noter(lid)
    """Les modifs de la page arrivent dans data/demandes/<live>.json : {moments: [{id, ...champs}], ajouts: [{t}|{reserve}]}."""
    lv = restaurer(lid)
    dem = M.lire_json(RACINE / "data" / "demandes" / f"{lid}.json", {}) or {}
    lv.update({k: v for k, v in (dem.get("live") or {}).items() if k in ("titres_claude", "titre")})
    for a in dem.get("ajouts", []):
        mo = None
        if a.get("id") and any(x["id"] == a["id"] for x in lv["moments"]):
            continue                                         # déjà ajouté à un passage précédent
        if a.get("reserve"):
            mo = next((x for x in lv["reserve"] if x["id"] == a["reserve"]), None)
            if mo:
                lv["reserve"].remove(mo)
        elif a.get("histoire"):                              # plusieurs passages du live mis bout à bout
            mc = [[round(float(x), 2), round(float(y), 2)] for x, y in a["histoire"]]
            mo = {"id": a.get("id") or "h" + os.urandom(3).hex(), "morceaux": mc, "debut": mc[0][0], "fin": mc[-1][1],
                  "titre": a.get("titre") or "", "legende": a.get("legende") or "", "ambiance": a.get("ambiance"),
                  "hashtags": a.get("hashtags") or M.hashtags("", ""), "accroche": False}
            for k in ("ancien", "parle", "silences", "retraits", "son_ouverture"):
                if a.get(k) is not None:
                    mo[k] = a[k]
            if a.get("pic") is not None:
                mo["pic"] = float(a["pic"])
                mo.pop("accroche")
        else:
            t = float(a["t"])
            mo = {"id": a.get("id") or os.urandom(4).hex(), "debut": round(max(0, t - 3), 2), "fin": round(t + 25, 2), "pic": t,
                  "titre": a.get("titre") or "", "legende": "", "hashtags": M.hashtags("", "")}
        if mo:
            mo["rang"] = max([x.get("rang", 0) for x in lv["moments"]] + [0]) + 1
            lv["moments"].append(mo)
    for e in dem.get("moments", []):
        mo = next((x for x in lv["moments"] if x["id"] == e["id"]), None)
        if mo:
            if e.get("enlever"):
                lv["moments"].remove(mo)
                continue
            mo.update({k: v for k, v in e.items() if k in CHAMPS and k != "id"})
    S.sauver(lv)
    ids = [m["id"] for m in lv["moments"]] if quoi == "tout" else [x for x in quoi.split(",") if x]
    for i in ids:
        if not any(m["id"] == i for m in lv["moments"]):
            continue
        S.preparer(lid, i)
        S.rendre(lid, i)
    publier(lid)
    (RACINE / "data" / "demandes" / f"{lid}.json").unlink(missing_ok=True)


def veille():
    r = M.reglages()
    idx = M.lire_json(RACINE / "data" / "index.json", {"lives": []}) or {"lives": []}
    faits = {x.get("vod") for x in idx["lives"]}
    vods = M.vods_recents(r["chaine_twitch"], 6)
    limite = time.time() - 86400 * float(r.get("auto_jours", 4))
    f_ign = RACINE / "data" / "ignores.json"
    ignores = set(M.lire_json(f_ign, []) or [])
    for i, v in enumerate(vods):
        if v["id"] in faits:
            continue
        if v["id"] in ignores:
            continue
        d = v.get("date")
        if not isinstance(d, (int, float)) and i > 0:        # la liste Twitch ne donne pas toujours la date : on la demande
            try:
                d = M.infos_vod(v["id"]).get("date")
            except Exception:  # noqa
                d = None
        if isinstance(d, (int, float)) and d < limite:
            ignores.add(v["id"])                             # vieux live : on ne le monte pas tout seul
            M.ecrire_json(f_ign, sorted(ignores)) if hasattr(M, "ecrire_json") else f_ign.write_text(json.dumps(sorted(ignores)), encoding="utf-8")
            continue
        if i == 0 and S.en_live(r["chaine_twitch"]):
            print("live en cours, on attend la fin")
            continue
        lid = nouveau(v["id"], v.get("titre"), d if isinstance(d, (int, float)) else None, auto=True)
        if lid:
            traiter(lid)
            return lid                                       # un live par passage (le suivant au prochain tour)
    print("rien de nouveau")
    return None


if __name__ == "__main__":
    a = sys.argv[1:]
    if not a or a[0] == "veille":
        veille()
    elif a[0] == "lien":
        lid = nouveau(a[1])
        if lid:
            traiter(lid)
    elif a[0] == "index":
        indexer()
    elif a[0] == "refaire":
        refaire(a[1], a[2] if len(a) > 2 else "tout")
