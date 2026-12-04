#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
FLAC to AppleMusic
==================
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
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.request

NOM_OUTIL = "FLAC to AppleMusic"
VERSION = "0.2.1"

# Extensions reconnues
EXT_FLAC = {".flac"}
EXT_MP3 = {".mp3"}
# Formats audio non pris en charge par l'outil : comptés comme « titres ignorés »
EXT_AUDIO_IGNORE = {".wav", ".aiff", ".aif", ".ogg", ".opus", ".ape", ".wv",
                    ".wma", ".m4a", ".aac", ".dsf", ".dff", ".alac"}
EXT_IMAGE = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}
# Noms de pochette séparée, par ordre de préférence
NOMS_POCHETTE = ["cover", "folder", "front", "album", "albumart", "artwork"]

# Pochettes en ligne (pour MusicRPC) : {"url": "...", "cle": "..."}, hors du dépôt
CONFIG_POCHETTES = os.path.expanduser("~/.config/flac-to-apple/pochettes.json")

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


def genres_album(album, inv):
    """Genres du premier titre de l'album : « Gothic Rock;Deathrock » → ['Gothic Rock', 'Deathrock']."""
    for rel in inv["flac"]:
        brut = tags(os.path.join(album, rel)).get("genre", "")
        genres = [g.strip() for g in re.split(r"[;,|]", brut) if g.strip()]
        return list(dict.fromkeys(genres))
    return []


def choisir_genre(nom_album, genres):
    """
    Plusieurs genres : une fenêtre propose d'en garder un (le premier par
    défaut). Renvoie le genre choisi, ou None pour garder les tags tels quels.
    """
    if len(genres) < 2:
        return None
    liste = ", ".join('"{}"'.format(g.replace("\\", "").replace('"', "")) for g in genres)
    nom = nom_album.replace("\\", "").replace('"', "")
    script = ('choose from list {{{}}} with title "Genre" with prompt '
              '"Genre à garder pour « {} » :" default items {{"{}"}} '
              'OK button name "Garder" cancel button name "Tous"'
              ).format(liste, nom, genres[0].replace("\\", "").replace('"', ""))
    res = subprocess.run(["osascript", "-e", script], stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True)
    choix = res.stdout.strip()
    return None if not choix or choix == "false" else choix


def convertir_flac(source, destination, pochette_dossier, genre=None):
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
            "-map_metadata", "0"]             # tags du FLAC (titre, artiste...)
    if genre:
        cmd += ["-metadata", "genre=" + genre]  # un seul genre, choisi
    cmd += ["-f", "ipod", destination]

    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True)
    if res.returncode != 0 or not os.path.isfile(destination):
        raise RuntimeError(res.stderr.strip() or "ffmpeg a échoué")


def traiter_album(album, inv, dossier_travail, genre=None, copier_extras=True):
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
            convertir_flac(src, dst, trouver_pochette(os.path.dirname(src)), genre)
        except RuntimeError as e:
            raise RuntimeError("« {} » : {}".format(rel, e))

    for rel in inv["mp3"]:
        n += 1
        info("    [{}/{}] Copie MP3  : {}".format(n, total, rel))
        dst = os.path.join(dossier_travail, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(os.path.join(album, rel), dst)

    if not copier_extras:
        return
    for rel in inv["extras"]:
        dst = os.path.join(dossier_travail, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(os.path.join(album, rel), dst)
    if inv["extras"]:
        info("    + {} fichier(s) en plus copié(s) (pochette, livret...)"
             .format(len(inv["extras"])))


# ---------------------------------------------------------------------------
# Pochettes en ligne (pour MusicRPC et Discord)
# ---------------------------------------------------------------------------

def config_pochettes():
    """Lit l'adresse du Worker et la clé d'envoi. None si non configuré."""
    try:
        with open(CONFIG_POCHETTES, encoding="utf-8") as f:
            conf = json.load(f)
        if str(conf.get("url", "")).startswith("https://") and conf.get("cle"):
            return conf
    except (OSError, ValueError):
        pass
    return None


def normaliser(texte):
    return unicodedata.normalize("NFC", texte).strip().lower()


def cle_pochette(artiste_album, album):
    """
    Empreinte FNV-1a 64 bits de « artiste de l'album \n album », en hexa.
    Doit rester identique au calcul de MusicRPC (Swift).
    """
    h = 0xcbf29ce484222325
    for octet in (normaliser(artiste_album) + "\n" + normaliser(album)).encode("utf-8"):
        h = ((h ^ octet) * 0x100000001b3) & 0xFFFFFFFFFFFFFFFF
    return "{:016x}".format(h)


def tags(fichier):
    """Tags d'un fichier audio, clés en minuscules (FLAC : ARTIST, M4A : artist)."""
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format_tags", "-of", "json", fichier],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        bruts = json.loads(res.stdout)["format"]["tags"]
    except (ValueError, KeyError):
        return {}
    return {k.lower(): v for k, v in bruts.items()}


def cles_fichier(fichier):
    """
    Clés de pochette d'un titre : artiste de l'album (sinon artiste), et
    aussi l'artiste du titre s'il diffère (compilations, featurings), au cas
    où Musique ne donne pas l'artiste de l'album à MusicRPC.
    """
    t = tags(fichier)
    album = t.get("album", "")
    if not album.strip():
        return []
    artiste = t.get("artist", "")
    artiste_album = t.get("album_artist") or t.get("albumartist") or artiste
    return list(dict.fromkeys(cle_pochette(a, album) for a in (artiste_album, artiste)))


def jpeg_pochette(fichier, pochette_dossier=None):
    """Pochette du fichier (ou du dossier), en JPEG de 512 px max. None si aucune."""
    source = fichier if a_pochette_integree(fichier) else pochette_dossier
    if not source:
        return None
    res = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", source, "-map", "0:v:0",
         "-frames:v", "1", "-vf", "scale='min(512,iw)':-2", "-q:v", "3",
         "-f", "mjpeg", "pipe:1"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return res.stdout if res.returncode == 0 and res.stdout[:3] == b"\xff\xd8\xff" else None


def envoyer_pochettes(fichiers, conf):
    """
    Envoie une pochette par album (clé distincte) au Worker. Une erreur ici
    n'est qu'un avertissement : l'album reste importé. `fichiers` : liste de
    (titre, pochette_du_dossier_ou_None).
    """
    vues, envoyees = set(), 0
    for fichier, pochette_dossier in fichiers:
        cles = [c for c in cles_fichier(fichier) if c not in vues]
        if not cles:
            continue
        vues.update(cles)
        image = jpeg_pochette(fichier, pochette_dossier)
        if not image:
            continue
        for cle in cles:
            if envoyer_pochette(cle, image, conf):
                envoyees += 1
    if envoyees:
        info("    ✓ pochette en ligne pour Discord")


def envoyer_pochette(cle, image, conf):
    """Envoie une pochette JPEG au Worker. Renvoie True si c'est fait."""
    req = urllib.request.Request(
        "{}/{}.jpg".format(conf["url"].rstrip("/"), cle), data=image, method="PUT",
        headers={"Authorization": "Bearer " + conf["cle"], "Content-Type": "image/jpeg",
                 "User-Agent": "FLAC-to-AppleMusic/" + VERSION})
    try:
        urllib.request.urlopen(req, timeout=20).close()
        return True
    except Exception as e:
        info("    ⚠ pochette non envoyée ({})".format(e))
        return False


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

def choisir_dossier():
    """Ouvre la fenêtre « Choisir un dossier » de macOS. None si annulé."""
    res = subprocess.run(
        ["osascript", "-e", 'POSIX path of (choose folder with prompt '
         '"Choisissez un album, ou un dossier qui contient plusieurs albums")'],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    return res.stdout.strip() or None


def analyser_arguments():
    p = argparse.ArgumentParser(
        prog="flac-to-apple",
        description="{} : convertit des albums FLAC en ALAC (.m4a) et les "
                    "ajoute à l'app Musique d'Apple. Les fichiers d'origine "
                    "ne sont jamais modifiés.".format(NOM_OUTIL),
        epilog="Exemple : flac-to-apple \"/Volumes/Disque/Musique/Mon album\"")
    p.add_argument("chemin", nargs="?",
                   help="dossier d'un album, ou dossier contenant plusieurs "
                        "albums (sans chemin : une fenêtre permet de le choisir)")
    p.add_argument("--dry-run", action="store_true",
                   help="affiche ce qui serait fait, sans rien convertir")
    p.add_argument("--dest", help="dossier de destination (par défaut : "
                                  "« Ajouter automatiquement à Musique »)")
    p.add_argument("--no-wait", action="store_true",
                   help="ne pas attendre l'import par Musique")
    p.add_argument("--timeout", type=int, default=600,
                   help="attente max de l'import par album, en secondes "
                        "(défaut : 600)")
    p.add_argument("--pochettes-seules", action="store_true",
                   help="envoie seulement les pochettes en ligne (albums déjà "
                        "importés), sans rien convertir ni importer")
    p.add_argument("--version", action="version",
                   version="{} {}".format(NOM_OUTIL, VERSION))
    return p.parse_args()


def main():
    args = analyser_arguments()
    entete()

    if not args.chemin:
        args.chemin = choisir_dossier()
        if not args.chemin:
            erreur("Aucun dossier choisi.")
            return 2

    source = os.path.abspath(os.path.expanduser(args.chemin))
    if not os.path.isdir(source):
        erreur("Dossier introuvable : {}".format(source))
        return 2

    if not verifier_ffmpeg() and not args.dry_run:
        return 2

    pochettes = config_pochettes()
    if args.pochettes_seules:
        if not pochettes:
            erreur("Pochettes en ligne non configurées ({}).".format(CONFIG_POCHETTES))
            return 2
        albums = lister_albums(source)
        for album in albums:
            info("▶ {}".format(os.path.basename(album.rstrip(os.sep))))
            inv = inventaire_album(album)
            fichiers = [os.path.join(album, r) for r in inv["flac"] + inv["mp3"]]
            if args.dry_run:
                info("    enverrait la pochette en ligne")
                continue
            envoyer_pochettes([(f, trouver_pochette(os.path.dirname(f))) for f in fichiers],
                              pochettes)
        return 0 if albums else 1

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
    # Musique n'importe pas les fichiers en plus (images, PDF...) : il les
    # entasse dans « Not Added ». On ne les copie donc que vers --dest.
    copier_extras = bool(args.dest)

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
                for r in (inv["extras"] if copier_extras else []):
                    info("    copierait (en plus)  : {}".format(r))
                info("    → serait déplacé vers : {}\n".format(
                    os.path.join(dest, nom)))
                reussis.append(nom)
                continue

            travail = os.path.join(dossier_temp, nom)
            try:
                os.makedirs(travail)
                genre = choisir_genre(nom, genres_album(album, inv))
                if genre:
                    info("    Genre gardé : {}".format(genre))
                traiter_album(album, inv, travail, genre, copier_extras)
                if pochettes:
                    envoyer_pochettes(
                        [(os.path.join(travail, os.path.splitext(r)[0] + ".m4a"), None)
                         for r in inv["flac"]]
                        + [(os.path.join(travail, r), trouver_pochette(os.path.dirname(os.path.join(album, r))))
                           for r in inv["mp3"]],
                        pochettes)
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
                extras_envoyes = extras_envoyes or (copier_extras and bool(inv["extras"]))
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
