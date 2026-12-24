#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
FLAC to AppleMusic
==================
Convertit des albums FLAC en ALAC (.m4a) et les envoie dans l'app Musique
d'Apple via le dossier « Ajouter automatiquement à Musique ».

- Les fichiers d'origine ne sont jamais modifiés, déplacés ni supprimés.
- Le travail se fait dans un dossier temporaire, supprimé à la fin.
- Les M4A et MP3, déjà lus par Musique, sont copiés sans réencodage.
- Seule dépendance externe : FFmpeg (ffmpeg + ffprobe).

Utilisation :
    python3 flac_to_apple.py "/chemin/vers/album"
    python3 flac_to_apple.py "/chemin/vers/dossier_d_albums" --dry-run
"""

import argparse
import collections
import functools
import glob
import hashlib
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
VERSION = "0.3.1"

# Extensions reconnues
EXT_FLAC = {".flac"}
# Déjà lus par Musique : copiés sans réencodage
EXT_COPIE = {".mp3", ".m4a"}
# Formats audio non pris en charge par l'outil : comptés comme « titres ignorés »
EXT_AUDIO_IGNORE = {".wav", ".aiff", ".aif", ".ogg", ".opus", ".ape", ".wv",
                    ".wma", ".aac", ".dsf", ".dff", ".alac"}
EXT_IMAGE = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}
# Noms de pochette séparée, par ordre de préférence
NOMS_POCHETTE = ["cover", "folder", "front", "album", "albumart", "artwork"]

# Pochettes en ligne (pour MusicRPC) : {"url": "...", "cle": "..."}, hors du dépôt
CONFIG_POCHETTES = os.path.expanduser("~/.config/flac-to-apple/pochettes.json")

# Albums envoyés à Musique et pas encore tous importés (voir noter_envoi)
FICHIER_ENVOIS = os.path.expanduser("~/.config/flac-to-apple/file-musique.json")

# Genres déjà choisis ou rencontrés, pour les proposer (voir genres_proposes)
FICHIER_GENRES = os.path.expanduser("~/.config/flac-to-apple/genres.json")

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


# Lancé par l'app (--app) : dossier où déposer les vignettes. Sinon None.
APP = None


def evenement(type_, **donnees):
    """Une ligne « @@{json} » que l'app lit, en plus du texte normal."""
    if APP:
        print("@@" + json.dumps(dict(donnees, type=type_), ensure_ascii=False), flush=True)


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
    """
    Fichiers système à ignorer (.DS_Store, .Trashes, ._fichier AppleDouble...).
    « ...And Justice for All » ou « .38 Special » sont de vrais noms.
    """
    return re.match(r"\.[^\W\d]", nom) is not None


def chemin_visible(rel):
    """Un nom qui commence par un point est caché par macOS : on le préfixe d'un « _ »."""
    return os.sep.join("_" + p if p.startswith(".") else p for p in rel.split(os.sep))


def chemin_sortie(rel):
    """Chemin relatif du fichier produit pour un fichier de l'album."""
    if extension(rel) in EXT_FLAC:
        rel = os.path.splitext(rel)[0] + ".m4a"
    return chemin_visible(rel)


def est_disque(nom):
    """Sous-dossier d'un album en plusieurs disques : CD1, Disc 2, Disque 1 - Live, Bonus."""
    return re.match(r"(cd|dis[ck]|disque)[\s._-]*\d+|bonus\b", nom, re.IGNORECASE) is not None


def extension(nom):
    return os.path.splitext(nom)[1].lower()


def contient_audio(dossier, recursif):
    """Indique si un dossier contient des fichiers FLAC, M4A ou MP3."""
    for racine, sous_dossiers, fichiers in os.walk(dossier):
        sous_dossiers[:] = [d for d in sous_dossiers if not est_cache(d)]
        for f in fichiers:
            if not est_cache(f) and extension(f) in EXT_FLAC | EXT_COPIE:
                return True
        if not recursif:
            return False
    return False


def lister_albums(chemin):
    """
    Si le dossier contient directement des titres, ou seulement des disques
    (CD1, CD2...), c'est un album. Sinon, chaque sous-dossier qui contient des
    titres est un album.
    """
    if contient_audio(chemin, recursif=False):
        return [chemin]
    albums = []
    for nom in sorted(os.listdir(chemin)):
        sous = os.path.join(chemin, nom)
        if os.path.isdir(sous) and not est_cache(nom) and contient_audio(sous, True):
            albums.append(sous)
    if albums and all(est_disque(os.path.basename(a)) for a in albums):
        return [chemin]
    return albums


def lister_sources(sources):
    """
    Albums à traiter pour les dossiers et fichiers demandés. Renvoie une liste
    de (nom, dossier, sélection) et la liste des sources sans titre. Sélection :
    None pour tout le dossier, sinon les seuls fichiers demandés.
    """
    albums, vides, fichiers = [], [], {}
    dossiers = [s for s in sources if os.path.isdir(s)]
    # Un dossier déjà compris dans un autre (Album et Album/CD1) n'est pas repris
    dossiers = [d for d in dossiers if not any(d.startswith(p + os.sep) for p in dossiers)]
    for source in dossiers:
        trouves = lister_albums(source)
        albums += [(os.path.basename(a), a, None) for a in trouves
                   if (os.path.basename(a), a, None) not in albums]
        if not trouves:
            vides.append(source)
    for source in sources:
        # Un fichier déjà compris dans un dossier demandé non plus
        if os.path.isdir(source) or any(source.startswith(d + os.sep) for d in dossiers):
            continue
        fichiers.setdefault(os.path.dirname(source), []).append(os.path.basename(source))
    for dossier, noms in fichiers.items():
        if not any(extension(n) in EXT_FLAC | EXT_COPIE for n in noms):
            vides += [os.path.join(dossier, n) for n in noms]
            continue
        nom = os.path.splitext(noms[0])[0] if len(noms) == 1 else os.path.basename(dossier)
        albums.append((nom, dossier, sorted(noms)))
    return albums, vides


def inventaire_album(album, selection=None):
    """
    Classe les fichiers d'un album (ou la seule sélection). Renvoie un dict de
    listes de chemins relatifs : flac, copies (MP3 et M4A), ignores (audio non pris en charge),
    extras.
    """
    if selection is not None:
        chemins = selection
    else:
        chemins = []
        for racine, sous_dossiers, fichiers in os.walk(album):
            sous_dossiers[:] = sorted(d for d in sous_dossiers if not est_cache(d))
            chemins += [os.path.relpath(os.path.join(racine, f), album)
                        for f in sorted(fichiers) if not est_cache(f)]
    inv = {"flac": [], "copies": [], "ignores": [], "extras": []}
    for rel in chemins:
        ext = extension(rel)
        if ext in EXT_FLAC:
            inv["flac"].append(rel)
        elif ext in EXT_COPIE:
            inv["copies"].append(rel)
        elif ext in EXT_AUDIO_IGNORE:
            inv["ignores"].append(rel)
        else:
            inv["extras"].append(rel)
    # « 01.flac » et « 01.m4a » donneraient le même fichier : on garde le FLAC
    produits = {chemin_sortie(r).lower() for r in inv["flac"]}
    doubles = [r for r in inv["copies"] if chemin_sortie(r).lower() in produits]
    inv["copies"] = [r for r in inv["copies"] if r not in doubles]
    inv["ignores"] += doubles
    return inv


def tailles(album, inv):
    """{chemin produit: taille du fichier d'origine} pour les titres d'un album."""
    return {chemin_sortie(r): os.path.getsize(os.path.join(album, r))
            for r in inv["flac"] + inv["copies"]}


def trouver_pochette(dossier, noms_connus=False):
    """
    Cherche une pochette séparée (cover.jpg, folder.png...) dans un dossier.
    `noms_connus` : ne pas se contenter d'une image au nom quelconque.
    """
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
    if len(images) == 1 and not noms_connus:
        return os.path.join(dossier, images[0])
    return None


def pochette_titre(album, rel, selection=None):
    """
    Pochette séparée d'un titre : celle de son dossier, sinon, pour un disque
    (CD1, CD2...), celle du dossier au-dessus. Pour des fichiers choisis un par
    un (dans Téléchargements par exemple), seuls les noms connus comptent.
    """
    dossier = os.path.dirname(rel)
    while True:
        trouvee = trouver_pochette(os.path.join(album, dossier), selection is not None)
        if trouvee or not est_disque(os.path.basename(dossier)):
            return trouvee
        dossier = os.path.dirname(dossier)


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


def codec_image(fichier):
    """Vrai format d'une image (ou de la pochette d'un FLAC), sans se fier à l'extension."""
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=codec_name", "-of", "default=nw=1:nk=1", fichier],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return res.stdout.strip() if res.returncode == 0 else ""


def duree_flac(fichier):
    """Durée annoncée par l'en-tête du FLAC, en secondes. None si elle n'y est pas."""
    with open(fichier, "rb") as f:
        debut = f.read(10)
        # Certains FLAC commencent par un tag ID3v2 : on le saute
        saut = 0
        if len(debut) == 10 and debut[:3] == b"ID3":
            saut = 10 + (debut[6] << 21 | debut[7] << 14 | debut[8] << 7 | debut[9])
        f.seek(saut)
        bloc = f.read(26)
    if len(bloc) < 26 or bloc[:4] != b"fLaC":
        return None
    # 64 bits : fréquence (20), canaux (3), bits (5), nombre d'échantillons (36)
    champs = int.from_bytes(bloc[18:26], "big")
    frequence, echantillons = champs >> 44, champs & ((1 << 36) - 1)
    return echantillons / frequence if frequence and echantillons else None


def duree_audio(fichier):
    """Durée de la piste audio d'un fichier converti, en secondes. None si inconnue."""
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream=duration", "-of", "default=nw=1:nk=1", fichier],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        return float(res.stdout.strip())
    except ValueError:
        return None


def separer_genres(brut):
    """
    « Gothic Rock;Deathrock » → deux genres. La virgule sépare aussi, sauf dans
    un genre qui en contient : « Folk, World, & Country » (Discogs).
    """
    genres = []
    for bout in re.split(r"[;|]", brut):
        parts = re.findall(r"\s*Folk, World,? & Country|[^,]+", bout, re.IGNORECASE)
        if any(re.match(r"\s*(&|and\s)", p) for p in parts):
            parts = [bout]  # « A, B, & C » : une énumération, donc un seul genre
        genres += [p.strip() for p in parts if p.strip()]
    return list(dict.fromkeys(genres))


def numeros_avec_total(t):
    """
    Piste et disque avec leur total (« 3/12 »), quand le FLAC le range dans un
    tag à part, que ffmpeg ne reprend pas. Renvoie {"track": ..., "disc": ...}.
    """
    numeros = {}
    for champ, noms in (("track", ("tracktotal", "totaltracks")),
                        ("disc", ("disctotal", "totaldiscs"))):
        numero = t.get(champ, "").strip()
        total = next((t[n].strip() for n in noms if t.get(n, "").strip()), "")
        if re.fullmatch(r"[0-9]+", numero) and re.fullmatch(r"[0-9]+", total):
            numeros[champ] = "{}/{}".format(numero, total)
    return numeros


def artiste_album(t):
    """Artiste de l'album d'après les tags, sinon artiste du titre."""
    return (t.get("album_artist") or t.get("albumartist") or t.get("artist") or "").strip()


def lire_genres():
    """Genres déjà utilisés : {"artistes": {artiste: genre}, "recents": [genre...]}."""
    try:
        with open(FICHIER_GENRES, encoding="utf-8") as f:
            memoire = json.load(f)
        if isinstance(memoire["artistes"], dict) and isinstance(memoire["recents"], list):
            return memoire
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {"artistes": {}, "recents": []}


def noter_genre(artiste, genre, choisi):
    """
    Retient le genre d'un artiste, pour le proposer la prochaine fois. Un genre
    `choisi` à la main passe toujours avant un genre lu dans les tags.
    """
    memoire = lire_genres()
    cle, recents = normaliser(artiste), memoire["recents"]
    if artiste and (choisi or cle not in memoire["artistes"]):
        memoire["artistes"][cle] = genre
    if choisi:
        recents = [genre] + [g for g in recents if g != genre]
    elif genre not in recents:
        recents = recents + [genre]
    memoire["recents"] = recents[:6]
    try:
        os.makedirs(os.path.dirname(FICHIER_GENRES), exist_ok=True)
        with open(FICHIER_GENRES + ".tmp", "w", encoding="utf-8") as f:
            json.dump(memoire, f, ensure_ascii=False)
        os.replace(FICHIER_GENRES + ".tmp", FICHIER_GENRES)
    except OSError:
        pass  # simple confort : sans cette mémoire, il y a juste moins de propositions


@functools.lru_cache(maxsize=None)
def genres_voisins(racine):
    """[(artiste, genre)] des albums rangés à côté (40 dossiers au plus, 2 niveaux)."""
    trouves, vus = [], 0
    for dossier, sous_dossiers, fichiers in os.walk(racine):
        sous_dossiers[:] = sorted(d for d in sous_dossiers if not est_cache(d))
        if os.path.relpath(dossier, racine).count(os.sep) >= 1:
            sous_dossiers[:] = []
        titres = sorted(f for f in fichiers if not est_cache(f)
                        and extension(f) in EXT_FLAC | EXT_COPIE)
        if not titres:
            continue
        t = tags(os.path.join(dossier, titres[0]))
        trouves += [(normaliser(artiste_album(t)), g)
                    for g in separer_genres(t.get("genre", ""))[:1]]
        vus += 1
        if vus >= 40:
            break
    return trouves


def genres_proposes(artiste, album):
    """
    Genres à proposer pour un album qui n'en a pas, le plus probable d'abord :
    celui du même artiste, puis ceux des albums voisins, puis les derniers utilisés.
    """
    # Deux niveaux au-dessus (« complete/pseudo/album »), sans remonter jusqu'au
    # dossier personnel : macOS demanderait l'accès à Documents, Bureau...
    maison = os.path.expanduser("~")
    voisins, racine = [], os.path.dirname(album)
    if not (maison + os.sep).startswith(racine.rstrip(os.sep) + os.sep):
        dessus = os.path.dirname(racine)
        if not (maison + os.sep).startswith(dessus.rstrip(os.sep) + os.sep) and dessus != "/Volumes":
            racine = dessus
        voisins = genres_voisins(racine)
    memoire, nom = lire_genres(), normaliser(artiste)
    propositions = [memoire["artistes"].get(nom)] if nom else []
    propositions += [g for a, g in voisins if a and a == nom]
    propositions += [g for g, _ in collections.Counter(g for _, g in voisins).most_common()]
    propositions += memoire["recents"]
    return list(dict.fromkeys(g for g in propositions if g))[:6]


def genres_choisis(nom, album, inv, tags_titres, vignette=None):
    """
    Genre à donner à chaque titre : ({chemin relatif: genre}, [(artiste, genre,
    choisi)]). La question n'est posée que si l'album n'a aucun genre, ou s'il
    en a plusieurs (tous les titres sont regardés). Le choix se fait album par
    album : un dossier d'artiste peut en contenir plusieurs. La mémoire des
    genres n'est pas touchée ici : elle est mise à jour quand l'album est réussi.
    """
    groupes = {}
    for rel in inv["flac"] + inv["copies"]:
        t = tags_titres[rel]
        titre = t.get("album", "").strip()
        artiste = (t.get("album_artist") or t.get("albumartist") or "").strip()
        cle = (titre.lower(), artiste.lower()) if titre else os.path.dirname(rel)
        groupes.setdefault(cle, (titre or os.path.dirname(rel) or nom, artiste_album(t), []))[2].append(rel)

    choix, notes = {}, []
    for titre, artiste, titres in groupes.values():
        # Tous les genres de tous les titres de l'album, sans doublon
        genres = []
        for r in titres:
            for g in separer_genres(tags_titres[r].get("genre", "")):
                if g.casefold() not in {x.casefold() for x in genres}:
                    genres.append(g)
        if len(genres) == 1:
            notes.append((artiste, genres[0], False))
            continue
        affiche = titre if len(groupes) > 1 or APP else nom
        genre = choisir_genre(affiche, artiste, genres or genres_proposes(artiste, album),
                              absent=not genres, vignette=vignette)
        if genre:
            info("    Genre gardé pour « {} » : {}".format(affiche, genre))
            notes.append((artiste, genre, True))
            choix.update((rel, genre) for rel in titres)
    return choix, notes


def choisir_genre(nom_album, artiste, genres, absent, vignette=None):
    """
    Demande quel genre garder, dans l'app ou dans une fenêtre. `absent` : les
    fichiers n'ont aucun genre, `genres` sont des propositions. Renvoie le genre,
    ou None pour garder les tags tels quels.
    """
    if APP:
        evenement("genre", album=nom_album, artiste=artiste, genres=genres, absent=absent,
                  pochette=vignette)
        reponse = sys.stdin.readline()
        if not reponse:  # l'app a été quittée
            raise KeyboardInterrupt
        try:
            return (json.loads(reponse).get("genre") or "").strip() or None
        except (ValueError, AttributeError):
            return None
    if absent:
        script = ('on run a\nreturn text returned of (display dialog "Aucun genre dans « " & item 1 of a '
                  '& " ». Lequel lui donner ?" with title "Genre" default answer item 2 of a '
                  'buttons {"Sans genre", "Garder"} default button "Garder" cancel button "Sans genre")\nend run')
        arguments = [nom_album, genres[0] if genres else ""]
    else:
        script = ('on run a\nset g to items 2 thru -1 of a\nreturn choose from list g with title "Genre" '
                  'with prompt "Genre à garder pour « " & item 1 of a & " » :" default items {item 1 of g} '
                  'OK button name "Garder" cancel button name "Tous"\nend run')
        arguments = [nom_album] + genres
    res = subprocess.run(["osascript", "-e", script] + arguments, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True)
    choix = res.stdout.strip()
    return None if not choix or choix == "false" else choix


def fiche_album(nom, inv, tags_titres, genres):
    """Ce que l'app affiche : titre, artiste, genre et nombre de titres."""
    titres = inv["flac"] + inv["copies"]
    albums = {tags_titres[r].get("album", "").strip() for r in titres}
    artistes = {artiste_album(tags_titres[r]) for r in titres}
    propre = next((g for g in (tags_titres[r].get("genre", "") for r in titres) if g), "")
    return {"titre": (albums.pop() if len(albums) == 1 else "") or nom,
            "artiste": artistes.pop() if len(artistes) == 1 else "Plusieurs artistes",
            "genre": next(iter(genres.values()), "") or ", ".join(separer_genres(propre)),
            "titres": len(titres)}


def vignette_album(album, inv, selection):
    """Pochette de l'album en JPEG, dans le dossier donné par l'app. None si aucune."""
    if not APP:
        return None
    for rel in (inv["flac"] + inv["copies"])[:3]:
        image = jpeg_pochette(os.path.join(album, rel), pochette_titre(album, rel, selection))
        if image:
            chemin = os.path.join(APP, hashlib.sha1(image).hexdigest()[:16] + ".jpg")
            os.makedirs(APP, exist_ok=True)
            with open(chemin, "wb") as f:
                f.write(image)
            return chemin
    return None


def convertir_flac(source, destination, pochette_dossier, genre=None):
    """
    Convertit un FLAC en ALAC (.m4a) en gardant les métadonnées et la
    pochette. Une pochette inutilisable est laissée de côté : elle ne fait pas
    échouer le titre. Lève RuntimeError si le son n'est pas converti en entier.
    """
    # Pochettes possibles, dans l'ordre : celle du FLAC, celle du dossier, aucune
    essais = [p for p in (source, pochette_dossier) if p and codec_image(p)] + [None]
    changes = numeros_avec_total(tags(source))
    if genre:
        changes["genre"] = genre  # un seul genre, choisi
    for pochette in essais:
        echec = lancer_conversion(source, destination, pochette, changes)
        if not echec:
            break
    if echec:
        raise RuntimeError("conversion impossible, FLAC sans doute abîmé : " + echec)
    if pochette is None and (len(essais) > 1 or pochette_dossier):
        info("    ⚠ pochette illisible, titre converti sans elle")

    # ffmpeg peut s'arrêter sans erreur sur un FLAC coupé : on compare les durées
    attendue, obtenue = duree_flac(source), duree_audio(destination)
    if obtenue is None:
        raise RuntimeError("fichier converti illisible")
    if attendue is not None and abs(attendue - obtenue) > 0.01:
        raise RuntimeError("FLAC incomplet ou abîmé ({:.1f} s lues sur {:.1f} s)"
                           .format(obtenue, attendue))


def lancer_conversion(source, destination, pochette, changes):
    """
    Lance ffmpeg. `pochette` : source, une image, ou None. `changes` : tags qui
    remplacent ceux du FLAC. Renvoie l'erreur, ou None.
    """
    # -xerror : une erreur de lecture arrête tout, au lieu de sauter un bout de son
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror",
           "-y", "-i", source]

    if pochette == source:
        cmd += ["-map", "0:a:0", "-map", "0:v:0"]  # première image du FLAC
    elif pochette:
        cmd += ["-i", pochette, "-map", "0:a:0", "-map", "1:v:0"]
    else:
        cmd += ["-map", "0:a:0"]

    if pochette:
        # JPEG et PNG tels quels, le reste (webp, bmp...) → JPEG
        copie = codec_image(pochette) in {"mjpeg", "png"}
        # (1re image d'un gif animé ; pas de -frames:v 1, qui couperait aussi le son)
        cmd += ["-c:v", "copy"] if copie else ["-c:v", "mjpeg", "-vf", "select=eq(n\\,0)"]
        cmd += ["-disposition:v:0", "attached_pic"]  # l'image = pochette
    cmd += ["-c:a", "alac",                   # encodage sans perte Apple
            "-map_metadata", "0"]             # tags du FLAC (titre, artiste...)
    for champ, valeur in changes.items():
        cmd += ["-metadata", "{}={}".format(champ, valeur)]
    cmd += ["-f", "ipod", destination]

    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True)
    if res.returncode != 0 or not os.path.isfile(destination):
        return res.stderr.strip() or "ffmpeg a échoué"
    return None


def codec_audio(fichier):
    """Codec de la piste audio (« alac », « aac », « mp3 »...). Vide si illisible."""
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream=codec_name", "-of", "default=nw=1:nk=1", fichier],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return res.stdout.strip() if res.returncode == 0 else ""


def copier_titre(source, destination, pochette_dossier, genre=None):
    """
    Copie un M4A ou un MP3, sans toucher au son. Le fichier n'est réécrit que
    pour lui donner un genre, ou une pochette s'il n'en a pas (M4A seulement).
    Lève RuntimeError si Musique ne peut pas le lire.
    """
    codec = codec_audio(source)
    if codec not in {"alac", "aac", "mp3"}:
        raise RuntimeError("fichier illisible" if not codec
                           else "format non lu par Musique ({})".format(codec))
    if codec == "alac":  # sans perte : un fichier coupé ou abîmé se voit au décodage
        res = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", source,
                              "-map", "0:a:0", "-f", "null", "-"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        if res.returncode != 0:
            raise RuntimeError("M4A sans doute abîmé : " + res.stderr.strip())

    m4a = extension(source) == ".m4a"
    integree = a_pochette_integree(source)
    ajout = pochette_dossier if m4a and not integree and pochette_dossier else None
    codec_ajout = codec_image(ajout) if ajout else ""
    if not genre and not codec_ajout:
        shutil.copy2(source, destination)
        return

    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", source]
    if codec_ajout:
        cmd += ["-i", ajout, "-map", "0:a:0", "-map", "1:v:0", "-c:a", "copy"]
        cmd += (["-c:v", "copy"] if codec_ajout in {"mjpeg", "png"}
                else ["-c:v", "mjpeg", "-vf", "select=eq(n\\,0)"])
    else:
        cmd += ["-map", "0:a:0"] + (["-map", "0:v:0"] if integree else []) + ["-c", "copy"]
    if codec_ajout or integree:
        cmd += ["-disposition:v:0", "attached_pic"]
    cmd += ["-map_metadata", "0"] + (["-metadata", "genre=" + genre] if genre else [])
    cmd += ["-f", "ipod"] if m4a else ["-id3v2_version", "3", "-f", "mp3"]
    res = subprocess.run(cmd + [destination], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if res.returncode != 0 or codec_audio(destination) != codec:
        info("    ⚠ {} non ajouté(e), fichier copié tel quel".format(
            "genre" if genre else "pochette"))
        shutil.copy2(source, destination)


def traiter_album(album, inv, dossier_travail, genres, copier_extras=True, selection=None):
    """
    Copie la structure de l'album dans dossier_travail, convertit les FLAC,
    copie M4A, MP3 et extras. `genres` : genre à garder par titre (voir genres_choisis).
    Lève RuntimeError au premier titre en échec.
    """
    total = len(inv["flac"]) + len(inv["copies"])
    n = 0

    for rel in inv["flac"]:
        n += 1
        src = os.path.join(album, rel)
        dst = os.path.join(dossier_travail, chemin_sortie(rel))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        info("    [{}/{}] Conversion : {}".format(n, total, rel))
        try:
            convertir_flac(src, dst, pochette_titre(album, rel, selection),
                           genres.get(rel))
        except RuntimeError as e:
            raise RuntimeError("« {} » : {}".format(rel, e))

    for rel in inv["copies"]:
        n += 1
        info("    [{}/{}] Copie : {}".format(n, total, rel))
        dst = os.path.join(dossier_travail, chemin_sortie(rel))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        try:
            copier_titre(os.path.join(album, rel), dst, pochette_titre(album, rel, selection),
                         genres.get(rel))
        except RuntimeError as e:
            raise RuntimeError("« {} » : {}".format(rel, e))

    if not copier_extras:
        return
    for rel in inv["extras"]:
        dst = os.path.join(dossier_travail, chemin_visible(rel))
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
        image = jpeg_pochette(fichier, pochette_dossier)
        if not image:
            continue  # un autre titre de l'album en a peut-être une
        vues.update(cles)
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


class ImportEnAttente(Exception):
    """L'album est dans la file de Musique, mais pas encore importé."""


def meme_titre(a, b):
    """Vrai si deux fichiers ont les mêmes titre, artiste et album (ou si `a` n'en a aucun)."""
    ta, tb = ([t.get(c, "").strip() for c in ("title", "artist", "album")]
              for t in (tags(a), tags(b)))
    return ta == tb or not any(ta)


def lire_envois():
    """
    Envois notés par noter_envoi : {dossier: {"ino", "titres", "refus"}}. Une
    entrée abîmée est ignorée, sans gêner les autres.
    """
    try:
        with open(FICHIER_ENVOIS, encoding="utf-8") as f:
            envois = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(envois, dict):
        return {}
    return {c: e for c, e in envois.items()
            if isinstance(e, dict) and isinstance(e.get("ino"), int)
            and isinstance(e.get("titres"), dict) and isinstance(e.get("refus"), list)
            and all(isinstance(r, list) and len(r) == 2 for r in e["refus"])}


def noter_envoi(cible, titres, refus):
    """
    Note un album envoyé en entier à Musique : ses titres ({chemin: taille du
    fichier d'origine}) et les refus déjà présents. Au prochain lancement, on
    sait ainsi exactement ce qui est dans la file. Renvoie l'envoi noté.
    """
    try:
        ino = os.stat(cible).st_ino
    except OSError:
        ino = 0  # Musique a déjà tout pris
    envoi = {"ino": ino, "titres": titres, "refus": sorted(refus)}
    envois = {c: e for c, e in lire_envois().items() if os.path.isdir(c)}
    envois[cible] = envoi
    try:
        os.makedirs(os.path.dirname(FICHIER_ENVOIS), exist_ok=True)
        with open(FICHIER_ENVOIS + ".tmp", "w", encoding="utf-8") as f:
            json.dump(envois, f, ensure_ascii=False)
        os.replace(FICHIER_ENVOIS + ".tmp", FICHIER_ENVOIS)
    except OSError as e:
        info("    ⚠ envoi non noté ({}) : ne relancez pas cet album avant son import".format(e))
    return dict(envoi, cible=cible)


def envois_en_file(dossier_ajout, titres):
    """
    Envois précédents encore dans la file de Musique (arrêt, ou import trop
    long) qui contiennent des titres de cet album. Compare aussi les tailles :
    deux albums peuvent avoir les mêmes noms de fichiers (« CD1/01 »).
    """
    trouves = []
    for cible, envoi in lire_envois().items():
        if (os.path.dirname(cible) != dossier_ajout or not titres_restants(cible)
                or os.stat(cible).st_ino != envoi["ino"]):
            continue
        communs = [t for t in titres if t in envoi["titres"]]
        if communs and all(titres[t] == envoi["titres"][t] for t in communs):
            trouves.append(dict(envoi, cible=cible))
    return trouves


def envoyer_album(travail, cible):
    """Déplace l'album terminé. S'il est arrêté en route, ne laisse pas un bout d'album."""
    try:
        shutil.move(travail, cible)
    except BaseException:  # Ctrl-C compris ; `cible` n'existait pas avant (nom_libre)
        shutil.rmtree(cible, ignore_errors=True)
        raise


def lancer_musique():
    """Musique n'importe que si l'app est ouverte : on la lance en fond."""
    if subprocess.run(["pgrep", "-x", "Music"],
                      stdout=subprocess.DEVNULL).returncode != 0:
        info("    Ouverture de l'app Musique en arrière-plan...")
        subprocess.run(["open", "-g", "-a", "Music"])


def titres_restants(dossier):
    """Chemins des fichiers audio encore présents (pas encore importés)."""
    restants = []
    for racine, _, fichiers in os.walk(dossier):
        for f in fichiers:
            if extension(f) in EXT_COPIE and not est_cache(f):
                restants.append(os.path.join(racine, f))
    return restants


def titres_refuses(dossier_ajout):
    """Titres rangés par Musique dans « Not Added » : {(chemin, n° de fichier)}."""
    return {(f, os.stat(f).st_ino)
            for not_added in glob.glob(os.path.join(glob.escape(dossier_ajout), "Not Added*"))
            for f in titres_restants(not_added)}


def nom_refuse(refuse, titre):
    """Vrai si le fichier refusé vient de ce titre, même numéroté (« 02 1.m4a »)."""
    base, ext = os.path.splitext(os.path.basename(refuse))
    return os.path.basename(titre) in (base + ext, re.sub(r" \d+$", "", base) + ext)


def attendre_import(envois, dossier_ajout, delai, sources):
    """
    Attend que Musique ait pris tous les titres des envois. Les fichiers en
    plus (images, PDF...) ne sont pas importés : Musique les range dans
    « Not Added ». `sources` : {chemin produit: fichier d'origine}. Renvoie la
    liste des titres refusés depuis l'envoi. Lève ImportEnAttente si le délai
    est dépassé.
    """
    lancer_musique()
    debut = time.time()
    while any(titres_restants(e["cible"]) for e in envois):
        if time.time() - debut > delai:
            raise ImportEnAttente("pas encore importé après {} s".format(delai))
        time.sleep(2)
    # Titres refusés : Musique les a mis dans « Not Added »
    refuses = set()
    for envoi in envois:
        anciens = {tuple(r) for r in envoi["refus"]}
        for f, _ in titres_refuses(dossier_ajout) - anciens:
            refuses.update(t for t, source in sources.items()
                           if t in envoi["titres"]
                           and nom_refuse(f, t)
                           and meme_titre(f, source))
    return sorted(refuses)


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
    p.add_argument("chemins", nargs="*", metavar="chemin",
                   help="un ou plusieurs dossiers (album, ou dossier contenant "
                        "plusieurs albums) ou fichiers FLAC/M4A/MP3 (sans chemin : une fenêtre permet de le choisir)")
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
    p.add_argument("--app", metavar="DOSSIER", help=argparse.SUPPRESS)
    p.add_argument("--version", action="version",
                   version="{} {}".format(NOM_OUTIL, VERSION))
    return p.parse_args()


def main():
    global APP
    args = analyser_arguments()
    APP = args.app
    entete()

    if not args.chemins:
        choisi = choisir_dossier()
        if not choisi:
            erreur("Aucun dossier choisi.")
            return 2
        args.chemins = [choisi]

    # Sans doublons
    sources = list(dict.fromkeys(os.path.abspath(os.path.expanduser(c)) for c in args.chemins))
    for source in sources:
        if not os.path.exists(source):
            erreur("Dossier ou fichier introuvable : {}".format(source))
            return 2

    if not verifier_ffmpeg() and not args.dry_run:
        return 2

    pochettes = config_pochettes()
    if args.pochettes_seules:
        if not pochettes:
            erreur("Pochettes en ligne non configurées ({}).".format(CONFIG_POCHETTES))
            return 2
        albums, _ = lister_sources(sources)
        for nom, album, selection in albums:
            info("▶ {}".format(nom))
            inv = inventaire_album(album, selection)
            fichiers = [(os.path.join(album, r), pochette_titre(album, r, selection))
                        for r in inv["flac"] + inv["copies"]]
            if args.dry_run:
                info("    enverrait la pochette en ligne")
                continue
            envoyer_pochettes(fichiers, pochettes)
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

    reussis, attentes, echecs, ignores = [], [], [], []
    albums, vides = lister_sources(sources)
    for source in vides:
        erreur("Aucun fichier FLAC, M4A ou MP3 trouvé dans : {}".format(source))
        echecs.append((os.path.basename(source), "aucun fichier FLAC, M4A ou MP3 trouvé"))
    if not albums:
        return 1

    for source in sources:
        info("Source      : {}".format(source))
    info("Destination : {}".format(dest))
    info("Albums      : {}{}\n".format(len(albums),
                                       "  (simulation --dry-run)" if args.dry_run else ""))

    extras_envoyes = False
    # Musique n'importe pas les fichiers en plus (images, PDF...) : il les
    # entasse dans « Not Added ». On ne les copie donc que vers --dest.
    copier_extras = bool(args.dest)

    # Un seul dossier temporaire pour toute la session, supprimé à la fin
    dossier_temp = None if args.dry_run else tempfile.mkdtemp(prefix="flac-to-apple-")
    try:
        # Les choix de genre se font tous au début : ensuite, plus aucune fenêtre
        # ne bloque la conversion. {n° d'album: (envois en file, reste à faire,
        # genres) ou erreur}
        prevus = {}
        if not args.dry_run:
            info("Préparation : lecture des tags...")
            for i, (nom, album, selection) in enumerate(albums, 1):
                try:
                    inv = inventaire_album(album, selection)
                    envois = [] if args.dest else envois_en_file(dest, tailles(album, inv))
                    deja = {t for e in envois for t in e["titres"]}
                    reste = dict(inv, flac=[r for r in inv["flac"] if chemin_sortie(r) not in deja],
                                 copies=[r for r in inv["copies"] if chemin_sortie(r) not in deja])
                    tags_titres = {r: tags(os.path.join(album, r))
                                   for r in inv["flac"] + inv["copies"]}
                    vignette = vignette_album(album, inv, selection)
                    genres, notes = genres_choisis(nom, album, reste, tags_titres, vignette)
                    fiche = dict(fiche_album(nom, inv, tags_titres, genres), pochette=vignette)
                    prevus[i] = (envois, reste, genres, fiche, notes)
                except Exception as e:  # signalé quand vient le tour de l'album
                    prevus[i] = e
            info("")

        for i, (nom, album, selection) in enumerate(albums, 1):
            info("▶ Album {}/{} : {}".format(i, len(albums), nom))
            inv = inventaire_album(album, selection)
            ignores += [os.path.join(nom, r) for r in inv["ignores"]]
            for r in inv["ignores"]:
                info("    – ignoré ({}) : {}".format("déjà là en FLAC" if extension(r) in EXT_COPIE
                                                   else "format non pris en charge", r))

            if args.dry_run:
                for r in inv["flac"]:
                    info("    convertirait en ALAC : {}".format(r))
                for r in inv["copies"]:
                    info("    copierait            : {}".format(r))
                for r in (inv["extras"] if copier_extras else []):
                    info("    copierait (en plus)  : {}".format(r))
                info("    → serait déplacé vers : {}\n".format(
                    os.path.join(dest, chemin_visible(nom))))
                reussis.append(nom)
                continue

            travail = os.path.join(dossier_temp, chemin_visible(nom))
            try:
                if isinstance(prevus[i], Exception):
                    raise prevus[i]
                envois, reste, genres, fiche, notes = prevus[i]
                evenement("album", **fiche)
                if envois:
                    info("    Déjà dans la file de Musique : pas ajouté une 2e fois"
                         if not reste["flac"] + reste["copies"] else
                         "    Une partie est déjà dans la file de Musique : ajout du reste")
                if reste["flac"] or reste["copies"]:
                    os.makedirs(travail)
                    traiter_album(album, reste, travail, genres, copier_extras, selection)
                    if pochettes:
                        envoyer_pochettes(
                            [(os.path.join(travail, chemin_sortie(r)),
                              pochette_titre(album, r, selection) if r in reste["copies"] else None)
                             for r in reste["flac"] + reste["copies"]],
                            pochettes)
                    # Album complet : on l'envoie à Musique
                    cible = nom_libre(dest, chemin_visible(nom))
                    refus = set() if args.dest else titres_refuses(dest)
                    titres = tailles(album, reste)
                    envoyer_album(travail, cible)
                    if not args.dest:
                        envois.append(noter_envoi(cible, titres, refus))
                    info("    → envoyé vers {}".format(cible))
                if attendre:
                    info("    Attente de l'import par Musique...")
                    sources_titres = {chemin_sortie(r): os.path.join(album, r)
                                      for r in inv["flac"] + inv["copies"]}
                    refuses = attendre_import(envois, dest, args.timeout, sources_titres)
                    if refuses:
                        raise RuntimeError("titres refusés par Musique : "
                                           + ", ".join(refuses))
                    info("    ✓ importé dans Musique")
                extras_envoyes = extras_envoyes or (copier_extras and bool(inv["extras"]))
                reussis.append(nom)
                for artiste, genre, choisi in notes:
                    noter_genre(artiste, genre, choisi=choisi)
                evenement("importe", **fiche)
            except ImportEnAttente as e:
                # Déjà dans la file : ce n'est pas un échec, Musique le prendra plus tard
                info("    … {} : il reste dans la file, Musique l'importera "
                     "une fois ouverte".format(e))
                attentes.append(nom)
                for artiste, genre, choisi in notes:
                    noter_genre(artiste, genre, choisi=choisi)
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
    if attentes:
        print("  Albums en attente : {}".format(len(attentes)))
        for n in attentes:
            print("    … {}  (dans la file de Musique, pas encore importé)".format(n))
    print("  Albums en échec : {}".format(len(echecs)))
    for n, raison in echecs:
        print("    ✗ {}  ({})".format(n, raison.splitlines()[0][:120]))
    print("  Titres ignorés  : {}".format(len(ignores)))
    for r in ignores:
        print("    – " + r)
    if extras_envoyes and attendre:
        print("\n  Note : Musique n'importe pas les fichiers en plus (images, "
              "PDF...).\n  Il les range dans le sous-dossier « Not Added ».")
    return 1 if echecs or attentes else 0


if __name__ == "__main__":
    sys.exit(main())
