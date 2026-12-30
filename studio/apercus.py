# -*- coding: utf-8 -*-
"""Petites copies des TikTok (540x960, légères) rangées dans docs/v/<live>/ : le site les lit directement.
Les vidéos HD restent dans les releases (bouton Télécharger) ; un iPhone refuse de lire une vidéo servie par une release.
Usage : apercus.py <live> [dossier des mp4 déjà rendus]   |   apercus.py tout"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
DEPOT = "M2-T/studio-lives"


def petit(src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vf", "scale=540:960,fps=30", "-c:v", "libx264", "-profile:v", "main",
                        "-preset", "veryfast", "-crf", "29", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "80k", "-ac", "2",
                        "-movflags", "+faststart", str(dst)])
    return r.returncode == 0 and dst.exists()


def live(lid, dossier=None):
    f = RACINE / "data" / "lives" / f"{lid}.json"
    if not f.exists():
        return
    garde = {m["video"]: m.get("rendu_le") for m in json.load(open(f, encoding="utf-8")).get("moments", []) if m.get("video")}
    dv = RACINE / "docs" / "v" / lid
    dv.mkdir(parents=True, exist_ok=True)
    etat_f = dv / "etat.json"
    etat = json.loads(etat_f.read_text("utf-8")) if etat_f.exists() else {}
    locaux = {p.name: p for p in Path(dossier).glob("*/*.mp4")} if dossier else {}
    locaux.update({p.name: p for p in Path(dossier).glob("*.mp4")} if dossier else {})
    for nom, date in garde.items():
        if etat.get(nom) == date and (dv / nom).exists() and nom not in locaux:
            continue
        src = locaux.get(nom)
        tmp = None
        if not src:
            tmp = tempfile.mkdtemp()
            subprocess.run(["gh", "release", "download", f"live-{lid}", "-R", DEPOT, "-p", nom, "-D", tmp])
            src = Path(tmp) / nom
        if src.exists() and petit(src, dv / nom):
            etat[nom] = date
            print("aperçu", lid, nom, round((dv / nom).stat().st_size / 1e6, 1), "Mo")
    for p in dv.glob("*.mp4"):
        if p.name not in garde:
            p.unlink()
            etat.pop(p.name, None)
    etat_f.write_text(json.dumps(etat, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    if sys.argv[1] == "tout":
        for x in json.load(open(RACINE / "data" / "index.json", encoding="utf-8")).get("lives", []):
            live(x["id"])
    else:
        live(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
