#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
FLAC to Apple
=============
Convertit des albums FLAC en ALAC (.m4a) et les envoie dans l'app Musique
d'Apple via le dossier « Ajouter automatiquement à Musique ».

- Les fichiers d'origine ne sont jamais modifiés, déplacés ni supprimés.
- Le travail se fait dans un dossier temporaire, supprimé à la fin.
- Seule dépendance externe : FFmpeg (ffmpeg + ffprobe).

Utilisation :
    python3 flac_to_apple.py "/chemin/vers/album"
    python3 flac_to_apple.py "/chemin/vers/dossier_d_albums" --dry-run
"""

import argparse
import glob
import os
import shutil
import subprocess
import sys
import tempfile
import time

NOM_OUTIL = "FLAC to Apple"
VERSION = "0.1"

# Extensions reconnues
EXT_FLAC = {".flac"}
EXT_MP3 = {".mp3"}
# Formats audio non pris en charge par l'outil : comptés comme « titres ignorés »
EXT_AUDIO_IGNORE = {".wav", ".aiff", ".aif", ".ogg", ".opus", ".ape", ".wv",
                    ".wma", ".m4a", ".aac", ".dsf", ".dff", ".alac"}
EXT_IMAGE = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}
# Noms de pochette séparée, par ordre de préférence
NOMS_POCHETTE = ["cover", "folder", "front", "album", "albumart", "artwork"]

# Dossier d'ajout automatique de Musique (le nom réel varie selon les Mac :
# « Media » ou « Media.localized », d'où le motif glob)
MOTIF_AJOUT_AUTO = os.path.expanduser(
    "~/Music/Music/Media*/Automatically Add to Music*")


# ---------------------------------------------------------------------------
# Affichage
# ---------------------------------------------------------------------------

def entete():
    print("=" * 60)
    print("  {}  v{}  —  FLAC → ALAC → Musique".format(NOM_OUTIL, VERSION))
    print("=" * 60)


def info(msg):
    print(msg, flush=True)


def erreur(msg):
    print("  ✗ " + msg, file=sys.stderr, flush=True)


# ---------------------------------------------------------------------------
# Vérifications au lancement
# ---------------------------------------------------------------------------

def verifier_ffmpeg():
    """Vérifie que ffmpeg et ffprobe sont installés. Renvoie True si oui."""
    manquants = [p for p in ("ffmpeg", "ffprobe") if shutil.which(p) is None]
    if manquants:
        erreur("Introuvable : {}.".format(", ".join(manquants)))
        print("\n  FFmpeg est nécessaire. Pour l'installer avec Homebrew :\n"
              "      brew install ffmpeg\n"
              "  (Homebrew : https://brew.sh)\n", file=sys.stderr)
        return False
    return True


def trouver_dossier_ajout_auto():
    """Cherche le dossier « Automatically Add to Music » de l'app Musique."""
    candidats = [c for c in glob.glob(MOTIF_AJOUT_AUTO) if os.path.isdir(c)]
    return candidats[0] if candidats else None


# ---------------------------------------------------------------------------
# Repérage des albums et des fichiers
# ---------------------------------------------------------------------------

def est_cache(nom):
    """Fichiers système à ignorer (.DS_Store, ._fichier AppleDouble, etc.)."""
    return nom.startswith(".")


def extension(nom):
    return os.path.splitext(nom)[1].lower()


def contient_audio(dossier, recursif):
    """Indique si un dossier contient des fichiers FLAC ou MP3."""
    for racine, sous_dossiers, fichiers in os.walk(dossier):
        sous_dossiers[:] = [d for d in sous_dossiers if not est_cache(d)]
        for f in fichiers:
            if not est_cache(f) and extension(f) in EXT_FLAC | EXT_MP3:
                return True
        if not recursif:
            return False
    return False


def lister_albums(chemin):
    """
    Si le dossier contient directement des titres, c'est un album (avec ses
    éventuels sous-dossiers CD1, CD2...). Sinon, chaque sous-dossier qui
    contient des titres est un album.
    """
    if contient_audio(chemin, recursif=False):
        return [chemin]
    albums = []
    for nom in sorted(os.listdir(chemin)):
        sous = os.path.join(chemin, nom)
        if os.path.isdir(sous) and not est_cache(nom) and contient_audio(sous, True):
            albums.append(sous)
    return albums


def inventaire_album(album):
    """
    Classe les fichiers d'un album. Renvoie un dict de listes de chemins
    relatifs : flac, mp3, ignores (audio non pris en charge), extras.
    """
    inv = {"flac": [], "mp3": [], "ignores": [], "extras": []}
    for racine, sous_dossiers, fichiers in os.walk(album):
        sous_dossiers[:] = sorted(d for d in sous_dossiers if not est_cache(d))
        for f in sorted(fichiers):
            if est_cache(f):
                continue
            rel = os.path.relpath(os.path.join(racine, f), album)
            ext = extension(f)
            if ext in EXT_FLAC:
                inv["flac"].append(rel)
            elif ext in EXT_MP3:
                inv["mp3"].append(rel)
            elif ext in EXT_AUDIO_IGNORE:
                inv["ignores"].append(rel)
            else:
                inv["extras"].append(rel)
    return inv


def trouver_pochette(dossier):
    """Cherche une pochette séparée (cover.jpg, folder.png...) dans un dossier."""
    try:
        fichiers = [f for f in os.listdir(dossier) if not est_cache(f)]
    except OSError:
        return None
    images = [f for f in fichiers if extension(f) in EXT_IMAGE]
    # 1) noms connus, par ordre de préférence
    for prefere in NOMS_POCHETTE:
        for f in images:
            if os.path.splitext(f)[0].lower() == prefere:
                return os.path.join(dossier, f)
    # 2) sinon, s'il n'y a qu'une seule image, on la prend
    if len(images) == 1:
        return os.path.join(dossier, images[0])
    return None


# ---------------------------------------------------------------------------
# Conversion
# ---------------------------------------------------------------------------

def a_pochette_integree(fichier):
    """Utilise ffprobe pour savoir si le FLAC contient déjà une pochette."""
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v",
         "-show_entries", "stream=index", "-of", "csv=p=0", fichier],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return res.returncode == 0 and res.stdout.strip() != ""


def convertir_flac(source, destination, pochette_dossier):
    """
    Convertit un FLAC en ALAC (.m4a) en gardant les métadonnées et la
    pochette. Lève RuntimeError en cas d'échec.
    """
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
           "-i", source]

    if a_pochette_integree(source):
        # Pochette déjà dans le FLAC : on garde la première image
        cmd += ["-map", "0:a:0", "-map", "0:v:0", "-c:v", "copy"]
    elif pochette_dossier:
        # Pochette séparée : on l'ajoute comme 2e entrée
        cmd += ["-i", pochette_dossier, "-map", "0:a:0", "-map", "1:v:0"]
        if extension(pochette_dossier) in {".jpg", ".jpeg", ".png"}:
            cmd += ["-c:v", "copy"]
        else:
            cmd += ["-c:v", "mjpeg"]  # webp, bmp... → JPEG
    else:
        cmd += ["-map", "0:a:0"]

    if "-c:v" in cmd:
        cmd += ["-disposition:v:0", "attached_pic"]  # l'image = pochette
    cmd += ["-c:a", "alac",                   # encodage sans perte Apple
            "-map_metadata", "0",             # tags du FLAC (titre, artiste...)
            "-f", "ipod", destination]

    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True)
    if res.returncode != 0 or not os.path.isfile(destination):
        raise RuntimeError(res.stderr.strip() or "ffmpeg a échoué")


def traiter_album(album, inv, dossier_travail):
    """
    Copie la structure de l'album dans dossier_travail, convertit les FLAC,
    copie MP3 et extras. Lève RuntimeError au premier titre en échec.
    """
    total = len(inv["flac"]) + len(inv["mp3"])
    n = 0

    for rel in inv["flac"]:
        n += 1
        src = os.path.join(album, rel)
        dst = os.path.join(dossier_travail, os.path.splitext(rel)[0] + ".m4a")
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        info("    [{}/{}] Conversion : {}".format(n, total, rel))
        try:
            convertir_flac(src, dst, trouver_pochette(os.path.dirname(src)))
        except RuntimeError as e:
            raise RuntimeError("« {} » : {}".format(rel, e))

    for rel in inv["mp3"]:
        n += 1
        info("    [{}/{}] Copie MP3  : {}".format(n, total, rel))
        dst = os.path.join(dossier_travail, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(os.path.join(album, rel), dst)

    for rel in inv["extras"]:
        dst = os.path.join(dossier_travail, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(os.path.join(album, rel), dst)
    if inv["extras"]:
        info("    + {} fichier(s) en plus copié(s) (pochette, livret...)"
             .format(len(inv["extras"])))


# ---------------------------------------------------------------------------
# Envoi vers Musique
# ---------------------------------------------------------------------------

def nom_libre(dossier_parent, nom):
    """Évite d'écraser un dossier existant : « Album », « Album (2) »..."""
    cible = os.path.join(dossier_parent, nom)
    i = 2
    while os.path.exists(cible):
        cible = os.path.join(dossier_parent, "{} ({})".format(nom, i))
        i += 1
    return cible


def lancer_musique():
    """Musique n'importe que si l'app est ouverte : on la lance en fond."""
    if subprocess.run(["pgrep", "-x", "Music"],
                      stdout=subprocess.DEVNULL).returncode != 0:
        info("    Ouverture de l'app Musique en arrière-plan...")
        subprocess.run(["open", "-g", "-a", "Music"])


def titres_restants(dossier):
    """Liste les fichiers audio encore présents (pas encore importés)."""
    restants = []
    for racine, _, fichiers in os.walk(dossier):
        for f in fichiers:
            if extension(f) in {".m4a", ".mp3"} and not est_cache(f):
                restants.append(f)
    return restants


def attendre_import(dossier_album, dossier_ajout, delai):
    """
    Attend que Musique ait pris tous les titres du dossier. Les fichiers en
    plus (images, PDF...) ne sont pas importés : Musique les range dans
    « Not Added ». Renvoie la liste des titres refusés par Musique.
    """
    noms_titres = set(titres_restants(dossier_album))
    lancer_musique()
    debut = time.time()
    while titres_restants(dossier_album):
        if time.time() - debut > delai:
            raise RuntimeError("Musique n'a pas importé l'album en {} s "
                               "(l'app est-elle ouverte ?)".format(delai))
        time.sleep(2)
    # Titres refusés : Musique les a mis dans « Not Added »
    refuses = []
    for not_added in glob.glob(os.path.join(dossier_ajout, "Not Added*")):
        for racine, _, fichiers in os.walk(not_added):
            refuses += [f for f in fichiers if f in noms_titres]
    return refuses


# ---------------------------------------------------------------------------
# Programme principal
# ---------------------------------------------------------------------------

def analyser_arguments():
    p = argparse.ArgumentParser(
        prog="flac-to-apple",
        description="{} : convertit des albums FLAC en ALAC (.m4a) et les "
                    "ajoute à l'app Musique d'Apple. Les fichiers d'origine "
                    "ne sont jamais modifiés.".format(NOM_OUTIL),
        epilog="Exemple : flac-to-apple \"/Volumes/Disque/Musique/Mon album\"")
    p.add_argument("chemin", help="dossier d'un album, ou dossier contenant "
                                  "plusieurs albums")
    p.add_argument("--dry-run", action="store_true",
                   help="affiche ce qui serait fait, sans rien convertir")
    p.add_argument("--dest", help="dossier de destination (par défaut : "
                                  "« Ajouter automatiquement à Musique »)")
    p.add_argument("--no-wait", action="store_true",
                   help="ne pas attendre l'import par Musique")
    p.add_argument("--timeout", type=int, default=600,
                   help="attente max de l'import par album, en secondes "
                        "(défaut : 600)")
    p.add_argument("--version", action="version",
                   version="{} {}".format(NOM_OUTIL, VERSION))
    return p.parse_args()


def main():
    args = analyser_arguments()
    entete()

    source = os.path.abspath(os.path.expanduser(args.chemin))
    if not os.path.isdir(source):
        erreur("Dossier introuvable : {}".format(source))
        return 2

    if not verifier_ffmpeg() and not args.dry_run:
        return 2

    # Destination : --dest ou le dossier d'ajout automatique de Musique
    if args.dest:
        dest = os.path.abspath(os.path.expanduser(args.dest))
        attendre = False  # hors dossier Musique, rien à attendre
        if not os.path.isdir(dest) and not args.dry_run:
            os.makedirs(dest)
    else:
        dest = trouver_dossier_ajout_auto()
        attendre = not args.no_wait
        if dest is None:
            erreur("Dossier « Automatically Add to Music » introuvable.")
            print("  Ouvrez une fois l'app Musique, ou indiquez un dossier "
                  "avec --dest.", file=sys.stderr)
            return 2

    albums = lister_albums(source)
    if not albums:
        erreur("Aucun fichier FLAC ou MP3 trouvé dans : {}".format(source))
        return 1

    info("Source      : {}".format(source))
    info("Destination : {}".format(dest))
    info("Albums      : {}{}\n".format(len(albums),
                                       "  (simulation --dry-run)" if args.dry_run else ""))

    reussis, echecs, ignores = [], [], []
    extras_envoyes = False

    # Un seul dossier temporaire pour toute la session, supprimé à la fin
    dossier_temp = None if args.dry_run else tempfile.mkdtemp(prefix="flac-to-apple-")
    try:
        for i, album in enumerate(albums, 1):
            nom = os.path.basename(album.rstrip(os.sep))
            info("▶ Album {}/{} : {}".format(i, len(albums), nom))
            inv = inventaire_album(album)
            ignores += [os.path.join(nom, r) for r in inv["ignores"]]
            for r in inv["ignores"]:
                info("    – ignoré (format non pris en charge) : {}".format(r))

            if args.dry_run:
                for r in inv["flac"]:
                    info("    convertirait en ALAC : {}".format(r))
                for r in inv["mp3"]:
                    info("    copierait (MP3)      : {}".format(r))
                for r in inv["extras"]:
                    info("    copierait (en plus)  : {}".format(r))
                info("    → serait déplacé vers : {}\n".format(
                    os.path.join(dest, nom)))
                reussis.append(nom)
                continue

            travail = os.path.join(dossier_temp, nom)
            try:
                os.makedirs(travail)
                traiter_album(album, inv, travail)
                # Album complet : on l'envoie à Musique
                cible = nom_libre(dest, nom)
                shutil.move(travail, cible)
                info("    → envoyé vers {}".format(cible))
                if attendre:
                    info("    Attente de l'import par Musique...")
                    refuses = attendre_import(cible, dest, args.timeout)
                    if refuses:
                        raise RuntimeError("titres refusés par Musique : "
                                           + ", ".join(refuses))
                    info("    ✓ importé dans Musique")
                extras_envoyes = extras_envoyes or bool(inv["extras"])
                reussis.append(nom)
            except Exception as e:  # un album raté n'arrête pas les autres
                erreur("Échec de l'album « {} » : {}".format(nom, e))
                echecs.append((nom, str(e)))
                # Nettoie le travail partiel de cet album (dans le temp)
                if os.path.isdir(travail):
                    shutil.rmtree(travail, ignore_errors=True)
            info("")
    except KeyboardInterrupt:
        erreur("Interrompu par l'utilisateur.")
        return 130
    finally:
        # On ne supprime QUE le dossier temporaire créé par l'outil
        if dossier_temp and os.path.basename(dossier_temp).startswith("flac-to-apple-"):
            shutil.rmtree(dossier_temp, ignore_errors=True)

    # Résumé final
    print("=" * 60)
    print("  {} — Résumé{}".format(NOM_OUTIL, " (simulation)" if args.dry_run else ""))
    print("=" * 60)
    print("  {} : {}".format("Albums à traiter" if args.dry_run else "Albums réussis ", len(reussis)))
    for n in reussis:
        print("    ✓ " + n)
    print("  Albums en échec : {}".format(len(echecs)))
    for n, raison in echecs:
        print("    ✗ {}  ({})".format(n, raison.splitlines()[0][:120]))
    print("  Titres ignorés  : {}".format(len(ignores)))
    for r in ignores:
        print("    – " + r)
    if extras_envoyes and attendre:
        print("\n  Note : Musique n'importe pas les fichiers en plus (images, "
              "PDF...).\n  Il les range dans le sous-dossier « Not Added ».")
    return 1 if echecs else 0


if __name__ == "__main__":
    sys.exit(main())
