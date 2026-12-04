<p align="center"><img src="docs/icone.png" width="128" alt="Icône FLAC to Apple"></p>

<h1 align="center">FLAC to Apple</h1>

<p align="center">Convertit vos albums FLAC en ALAC (Apple Lossless) et les ajoute directement à l'app Musique sur macOS.</p>

---

## Ce que fait l'outil

- Convertit chaque `.flac` en `.m4a` ALAC avec FFmpeg, **sans perte**, en gardant les métadonnées (titre, artiste, album, piste, année, genre…) et la pochette.
- Intègre la pochette séparée (`cover.jpg`, `folder.png`…) quand le FLAC n'en a pas.
- Copie les `.mp3` tels quels, ainsi que les fichiers en plus (pochette, livret…).
- Envoie chaque album terminé dans le dossier « Ajouter automatiquement à Musique », puis attend que Musique l'ait importé.
- **Ne modifie jamais vos fichiers d'origine** : tout se fait dans un dossier temporaire, supprimé à la fin.
- Si un album échoue, passe au suivant et affiche un résumé (réussis, échecs, titres ignorés).

## Prérequis

- macOS avec l'app Musique
- Python 3 (fourni avec macOS)
- FFmpeg :

```bash
brew install ffmpeg
```

## L'app (glisser-déposer)

Construisez l'app une fois (Xcode ou les Command Line Tools sont nécessaires) :

```bash
zsh app/build.sh
```

Puis ouvrez **FLAC to Apple.app** et glissez un dossier d'album dans la fenêtre, déposez-le sur l'icône du Dock, ou cliquez sur « Choisir un dossier… ». La case « Simulation » montre ce qui serait fait sans rien convertir.

## En ligne de commande

```bash
python3 flac_to_apple.py "/chemin/vers/album"
python3 flac_to_apple.py "/chemin/vers/dossier_d_albums" --dry-run
```

| Option | Rôle |
|---|---|
| `--dry-run` | affiche ce qui serait fait, sans rien convertir |
| `--dest DOSSIER` | autre dossier de destination que celui de Musique |
| `--no-wait` | ne pas attendre l'import par Musique |
| `--timeout N` | attente max de l'import par album, en secondes (600 par défaut) |

Alias pratique, à ajouter dans `~/.zshrc` :

```bash
alias flac-to-apple='python3 "/chemin/vers/flac_to_apple.py"'
```

## Bon à savoir

- Un dossier qui contient directement des titres est traité comme un album (sous-dossiers `CD1`, `CD2`… compris). Sinon, chacun de ses sous-dossiers est un album.
- Les formats autres que FLAC et MP3 (`.wav`, `.ogg`…) sont ignorés et listés dans le résumé.
- Musique n'importe pas les fichiers en plus (images, PDF…) : il les range dans le sous-dossier « Not Added ».
