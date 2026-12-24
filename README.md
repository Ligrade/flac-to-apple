<p align="center"><img src="docs/icone.png" width="128" alt="Icône FLAC to AppleMusic"></p>

<h1 align="center">FLAC to AppleMusic</h1>

<p align="center">
  Glissez un album FLAC, M4A ou MP3. Il arrive dans l'app Musique, sans perte.<br>
  <sub>macOS · Python 3 · FFmpeg · v0.3.1</sub>
</p>

---

## Pourquoi

L'app Musique d'Apple ne lit pas le FLAC. Elle lit l'**ALAC** (Apple Lossless), qui offre la même qualité, sans perte. FLAC to AppleMusic fait la conversion et l'import en une seule étape, en gardant les tags et les pochettes.

## Fonctionnalités

- **Sans perte** : chaque `.flac` devient un `.m4a` ALAC, à la même résolution (16 ou 24 bits, jusqu'à 192 kHz).
- **Métadonnées conservées** : titre, artiste, artiste de l'album, album, numéro et total de pistes et de disques, année et genre.
- **Pochette** : celle du FLAC est gardée. S'il n'en a pas, l'outil intègre `cover.jpg`, `folder.png`… trouvé dans le dossier. Une image illisible est laissée de côté, sans bloquer l'album.
- **FLAC abîmé signalé** : un fichier coupé ou corrompu met l'album en échec, au lieu d'arriver incomplet dans Musique.
- **M4A et MP3** : copiés sans réencodage. Le fichier reste identique, sauf si un genre ou une pochette lui est ajouté. Un M4A sans pochette reçoit celle du dossier. Un M4A sans perte abîmé est signalé, comme un FLAC.
- **Genre proposé** : si les fichiers n'ont pas de genre, l'app en propose, d'après l'artiste, les albums voisins et vos derniers choix. Rien n'est cherché sur Internet.
- **Import automatique** : chaque album terminé part dans le dossier « Ajouter automatiquement à Musique ». L'outil attend ensuite que Musique l'ait importé. Si c'est trop long, l'album est annoncé « en attente » : il reste dans la file, et le relancer pendant ce temps ne l'ajoute pas deux fois.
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

   **FLAC to AppleMusic.app** est installée dans /Applications (et remplacée à chaque construction). Glissez-la dans le Dock si vous voulez.

## Utilisation

### Avec l'app

Ouvrez **FLAC to AppleMusic**, puis au choix :

- glissez un ou plusieurs dossiers d'albums dans la fenêtre (ou des fichiers FLAC, M4A et MP3 : seuls ceux-là sont pris) ;
- déposez-le sur l'icône de l'app dans le Dock ;
- cliquez sur **Choisir un dossier…**.

La fenêtre affiche la pochette, l'album et le titre en cours. Les deux derniers albums ajoutés restent visibles en bas ; au survol, une croix permet d'en retirer un de cette liste (il reste dans Musique). Une petite animation confirme la fin, puis l'app revient à « Glissez un album ici », prête pour le suivant. En cas d'échec ou de titres ignorés, le message reste affiché avec **Voir les détails**. Le bouton **Arrêter** interrompt proprement la conversion.

Pour que **Choisir un dossier…** s'ouvre toujours au même endroit :

```bash
defaults write fr.dynamicpage.flac-to-apple DossierImport "~/Downloads"
```

### En ligne de commande

```bash
python3 flac_to_apple.py "/chemin/vers/album" "/chemin/vers/autre_album"
python3 flac_to_apple.py "/chemin/vers/dossier_d_albums" --dry-run
```

| Option | Rôle |
|---|---|
| `--dry-run` | montre ce qui serait fait, sans rien convertir |
| `--dest DOSSIER` | envoie dans un autre dossier que celui de Musique |
| `--no-wait` | n'attend pas l'import par Musique |
| `--timeout N` | attente maximale de l'import par album, en secondes (600 par défaut) |
| `--pochettes-seules` | envoie seulement les pochettes en ligne (albums déjà importés), sans convertir ni importer |

Pour taper simplement `flac-to-apple "/chemin/vers/album"`, ajoutez cet alias dans `~/.zshrc` :

```bash
alias flac-to-apple='python3 "/chemin/vers/flac-to-apple/flac_to_apple.py"'
```

## Pochettes dans Discord (MusicRPC)

Discord n'affiche une pochette que depuis une adresse web publique. Pour les albums absents d'Apple Music, l'outil envoie la pochette de chaque album importé à un petit Worker Cloudflare (dossier [`worker/`](worker/)). [MusicRPC](https://github.com/Ligrade/AppleMusicRPC) la retrouve ensuite à partir de l'artiste et de l'album.

1. Déployez le Worker : créez un espace KV (`npx wrangler kv namespace create pochettes-musique`), remplacez l'id de `worker/wrangler.jsonc` par le vôtre, puis `npx wrangler deploy` et `npx wrangler secret put CLE_ENVOI` (une clé longue et aléatoire).
2. Créez `~/.config/flac-to-apple/pochettes.json` (hors du dépôt) :

   ```json
   { "url": "https://pochettes-musique.<votre-sous-domaine>.workers.dev", "cle": "<CLE_ENVOI>" }
   ```

3. Dans MusicRPC : `defaults write io.github.ligrade.AppleMusicRPC CoversURL https://pochettes-musique.<votre-sous-domaine>.workers.dev`

Sans ce fichier, rien n'est envoyé. Pour un album déjà importé : `python3 flac_to_apple.py --pochettes-seules "/chemin/vers/album"`.

## Bon à savoir

- **Album ou bibliothèque ?** Un dossier qui contient directement des titres, ou seulement des disques (`CD1`, `Disc 2`, `Bonus`…), est un album. La pochette placée à côté des disques sert pour tous. Sinon, chacun de ses sous-dossiers est traité comme un album.
- **Choix du genre** : la question est posée si un album n'a pas de genre ou en a plusieurs, toujours au début, avant la première conversion. Le genre choisi pour un artiste est retenu dans `~/.config/flac-to-apple/genres.json`.
- **Même titre en FLAC et en M4A** : le FLAC est gardé, le M4A est ignoré.
- **Autres formats** : `.wav`, `.ogg`, `.ape`… sont ignorés et listés dans le résumé.
- **Fichiers en plus** : Musique n'importe pas les images, PDF ou livrets. L'outil ne les lui envoie donc pas (ils resteraient dans « Not Added »). Avec `--dest`, ils sont copiés avec l'album.
- **Musique doit être ouverte** pour importer. L'outil la lance en arrière-plan si besoin.

## Structure

```
flac_to_apple.py      outil en ligne de commande (le moteur)
app/FLACtoApple.swift app macOS SwiftUI, qui lance le moteur
app/build.sh          construit FLAC to AppleMusic.app
app/icone.swift       dessine l'icône
```
