<p align="center"><img src="docs/icone.png" width="128" alt="Icône FLAC to Apple"></p>

<h1 align="center">FLAC to Apple</h1>

<p align="center">
  Glissez un album FLAC. Il arrive dans l'app Musique, en ALAC, sans perte.<br>
  <sub>macOS · Python 3 · FFmpeg · v0.2</sub>
</p>

---

## Pourquoi

L'app Musique d'Apple ne lit pas le FLAC. Elle lit l'**ALAC** (Apple Lossless), qui offre la même qualité, sans perte. FLAC to Apple fait la conversion et l'import en une seule étape, en gardant les tags et les pochettes.

## Fonctionnalités

- **Sans perte** : chaque `.flac` devient un `.m4a` ALAC, à la même résolution (16 ou 24 bits, jusqu'à 192 kHz).
- **Métadonnées conservées** : titre, artiste, artiste de l'album, album, numéro de piste, année et genre.
- **Pochette** : celle du FLAC est gardée. S'il n'en a pas, l'outil intègre `cover.jpg`, `folder.png`… trouvé dans le dossier.
- **MP3** : copiés tels quels, sans réencodage.
- **Import automatique** : chaque album terminé part dans le dossier « Ajouter automatiquement à Musique ». L'outil attend ensuite que Musique l'ait importé.
- **Originaux intacts** : rien n'est modifié, déplacé ni supprimé. Le travail se fait dans un dossier temporaire, effacé à la fin, même en cas d'erreur.
- **Plusieurs albums d'un coup** : si un album échoue, l'outil passe au suivant et le signale dans le résumé.

## Installation

1. Installez FFmpeg (avec [Homebrew](https://brew.sh)) :

   ```bash
   brew install ffmpeg
   ```

2. Récupérez le projet :

   ```bash
   git clone https://github.com/Ligrade/flac-to-apple.git
   ```

3. Construisez l'app (il faut Xcode ou les Command Line Tools) :

   ```bash
   cd flac-to-apple && zsh app/build.sh
   ```

   **FLAC to Apple.app** apparaît dans le dossier. Glissez-la dans Applications ou dans le Dock.

## Utilisation

### Avec l'app

Ouvrez **FLAC to Apple**, puis au choix :

- glissez un dossier d'album dans la fenêtre ;
- déposez-le sur l'icône de l'app dans le Dock ;
- cliquez sur **Choisir un dossier…**.

La fenêtre affiche l'album et le titre en cours. Une petite animation confirme la fin, puis l'app revient à « Glissez un album ici », prête pour le suivant. Le bouton **Arrêter** interrompt proprement la conversion.

### En ligne de commande

```bash
python3 flac_to_apple.py "/chemin/vers/album"
python3 flac_to_apple.py "/chemin/vers/dossier_d_albums" --dry-run
```

| Option | Rôle |
|---|---|
| `--dry-run` | montre ce qui serait fait, sans rien convertir |
| `--dest DOSSIER` | envoie dans un autre dossier que celui de Musique |
| `--no-wait` | n'attend pas l'import par Musique |
| `--timeout N` | attente maximale de l'import par album, en secondes (600 par défaut) |

Pour taper simplement `flac-to-apple "/chemin/vers/album"`, ajoutez cet alias dans `~/.zshrc` :

```bash
alias flac-to-apple='python3 "/chemin/vers/flac-to-apple/flac_to_apple.py"'
```

## Bon à savoir

- **Album ou bibliothèque ?** Un dossier qui contient directement des titres est un album (sous-dossiers `CD1`, `CD2`… compris). Sinon, chacun de ses sous-dossiers est traité comme un album.
- **Autres formats** : `.wav`, `.ogg`, `.ape`… sont ignorés et listés dans le résumé.
- **Fichiers en plus** : Musique n'importe pas les images, PDF ou livrets. Il les range dans le sous-dossier « Not Added » du dossier d'ajout automatique.
- **Musique doit être ouverte** pour importer. L'outil la lance en arrière-plan si besoin.

## Structure

```
flac_to_apple.py      outil en ligne de commande (le moteur)
app/FLACtoApple.swift app macOS SwiftUI, qui lance le moteur
app/build.sh          construit FLAC to Apple.app
app/icone.swift       dessine l'icône
```
