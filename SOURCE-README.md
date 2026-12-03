# Aleph OCR v0.6 — sources

Application Windows hors ligne par défaut pour l'OCR hébreu carré et Rachi,
propulsée par **DictaRashi** (DICTA — entraîné sur plus d'un million de lignes de livres rabbiniques),
avec détection visuelle des blocs multi-colonnes RTL et mode « Haute précision IA »
100 % optionnel (clé API utilisateur ou serveur local compatible OpenAI/Ollama).

## Nouveautés de la v0.6.0

- **Modèle Rachi de référence : DictaRashi** (CC BY-NC 4.0) : remplace l'ancien `heb_rashi` (2× plus léger, `3,1 Mo` au lieu de `6,4 Mo`) et élimine les confusions classiques (`ד/ר`, `פ/ע`, mots carrés dans un paragraphe Rachi) — **100 %** sur `demo-rashi`, **99,51 %** sur la grande colonne *Chaar HaKavanot*, **99,62 %** sur les notes mixtes carré/Rachi.
- **Prétraitement calibré** : normalisation bidirectionnelle de la hauteur de ligne vers la plage optimale Tesseract LSTM, netteté adaptative sur scans flous, et normalisation typographique des abréviations (`רש""י` / `רשייי` → `רש״י`).
- **Zéro dépendance `numpy` & poids ultra-léger** (~51 MiB installateur / ~61 MiB portable), chargement différé PDF et format `BMP` direct vers Tesseract.
- **Vérification automatique des mises à jour (désactivable)** : contrôle discret au démarrage contre GitHub Releases et propose de télécharger/lancer la mise à jour (option activable/désactivable dans Réglages → Général).

- **Arbitrage automatique Carré / Rachi** : en mode `Auto`, quand un scan ancien est ambigu ou produit une confiance faible, Aleph OCR compare rapidement `heb` et `heb_rashi` (par bande représentative sur les grandes colonnes) à l'aide d'un score de plausibilité hébraïque (sans dictionnaire ni remplacement de mots). Sur le benchmark réel *Chaar HaKavanot* (p. 185), la précision passe de ~67–74 % à **97,6–98,9 %** hors ligne.
- **Prétraitement adaptatif** : agrandissement automatique des petites captures d'écran, redressement optionnel (`deskew`) et normalisation locale du contraste sur les scans jaunis/peu contrastés.
- **Détection visuelle de blocs multi-colonnes RTL** : bouton « Détecter les blocs » qui affiche des cadres numérotés `1, 2, 3…` en ordre droite-à-gauche (cliquables pour inclure/exclure) puis exécute l'OCR en parallèle.
- **Sélecteur rapide d'écriture & copie auto** : bascule `Auto / Carré / Rachi` dans la barre principale, raccourci coller (`Ctrl+Shift+V`), et option de copie automatique dans le presse-papiers.
- **Mode « Haute précision IA » 100 % optionnel** : aucun appel réseau par défaut ; s'exécute uniquement sur clic explicite avec Google Gemini, OpenAI ou un serveur compatible OpenAI (ex. Ollama local). La clé API est chiffrée localement via Windows DPAPI.
- **Base de code assainie** : architecture `OcrBackend` découplée, suppression des anciens écrans legacy v0.2/v0.3, bundle Tesseract limité aux seuls binaires d'exécution.

## Exécuter depuis les sources

Avec Python 3.14 64 bits sous Windows :

```powershell
work\.venv\Scripts\python.exe work\aleph\app.py
```

## Lancer les tests

```powershell
work\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp=work/test-run work/test_core.py work/test_v04.py work/test_v05.py
```

## Construire l'installateur et l'exécutable portable

```powershell
work\.venv\Scripts\python.exe work\build_release.py
```

Les livrables sont générés dans `outputs/` (`AlephOCR-Setup.exe` et `AlephOCR.exe`).
