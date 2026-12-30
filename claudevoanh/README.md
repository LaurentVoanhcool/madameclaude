# ClaudeVoanh

ClaudeVoanh est une application locale Windows qui réunit trois couches :

1. **agnes-hub-go** : passerelle locale qui agrège les clés Agnes, met les requêtes en file d’attente, change de compte sur les réponses 429 et continue les réponses tronquées.
2. **agnes-harness (AGH)** : exécution des agents de développement dans des sessions Plan, Implement et Review.
3. **Interface FastAPI** : saisie des clés, lancement des workflows et consultation des journaux dans le navigateur.

Tous les services écoutent sur **127.0.0.1**. L’application n’expose aucun service sur le réseau local ou Internet.

## Prérequis

- Windows 10 ou 11.
- Python 3.10 ou supérieur.
- Git.
- `mise` pour AGH : l’installateur tente de l’installer avec `winget install jdx.mise`. AGH utilise alors son Node.js 24.20.0 épinglé.
- Go est facultatif : il sert uniquement à compiler le hub si l’exécutable Windows ne peut pas être téléchargé.

L’installateur tente d’installer les dépendances manquantes avec `winget`. Si `winget` est absent ou si l’installation automatique échoue, les liens de téléchargement sont affichés.

## Installation

1. Décompresse le projet.
2. Ouvre le dossier `claudevoanh/`.
3. Double-clique sur **install.ps1** et laisse PowerShell terminer.
4. Double-clique sur **start.bat**.

`start.bat` peut aussi lancer `install.ps1` automatiquement si `.venv` ou l’exécutable du hub est absent. Il démarre le hub sur le port **4142**, AGH sur le port **4180** lorsque son build est disponible, puis l’interface sur **http://127.0.0.1:5000**.

## Configuration des clés

1. Ouvre **http://127.0.0.1:5000**.
2. Colle tes clés Agnes dans le grand champ **Clés API Agnes**, une par ligne.
3. Clique sur **Enregistrer les clés**.

Les clés valides doivent commencer par `cpk-` ou `sk-` et contenir plus de 20 caractères. Les lignes vides sont ignorées. Les doublons et les lignes invalides sont refusés avec une raison, sans afficher la clé en clair.

Les clés sont enregistrées dans `config/keys.txt`, fichier local ignoré par Git, puis synchronisées dans le pool du hub melalui son API locale. L’interface et les journaux n’affichent que les six premiers caractères suivis de `…`.

Le hub utilise par défaut le mot de passe `admin123`. Ouvre **http://127.0.0.1:4142/console**, connecte-toi et change immédiatement ce mot de passe. Si tu le changes, mets aussi la nouvelle valeur dans `admin_password` dans `config/hub.local.json` pour que l’API locale puisse synchroniser les comptes.

Une clé proxy `sk-agnes-…` est créée automatiquement par le hub. Elle est stockée dans les fichiers locaux ignorés par Git `config/runtime.json` et `config/harness.local.json`. Ne la partage pas.

## Configuration d’AGH

Si le build AGH est disponible, `start.bat` ouvre son interface sur **http://127.0.0.1:4180**.

Pour la première utilisation :

1. Ouvre **Settings → Models & accounts → Add account → OpenAI-compatible endpoint**.
2. Renseigne :
   - **Base URL** : `http://127.0.0.1:4142/v1`
   - **API key** : la clé proxy visible dans `config/harness.local.json`
   - **Model** : `agnes-auto`
3. Teste la connexion, enregistre le compte et sélectionne `agnes-auto` dans une nouvelle session.

Les fichiers `config/hub.json` et `config/harness.json` sont des templates. Les configurations effectives sont dans `config/hub.local.json`, `config/harness.local.json` et `config/runtime.json`, tous ignorés par Git.

AGH ne charge pas automatiquement les fichiers Claude Code de `workspace/subagents/` comme des rôles natifs. Le lanceur ClaudeVoanh lit leur chemin dans chaque tâche et demande au sous-agent de les utiliser comme persona. Les agents externes sont copiés par `install.ps1` ; le persona `coder.md` est fourni avec le projet.

## Lancement d’un workflow

1. Décris la tâche dans **Workflow de développement**.
2. Choisis entre 1 et 10 sous-agents.
3. Clique sur **Lancer le workflow**.

Le workflow exécuté est :

- **Plan** : un architecte produit le plan.
- **Implement** : les codeurs travaillent en parallèle par groupes de quatre maximum. Avec 10 codeurs, trois étapes sont utilisées : 4, 4 puis 2.
- **Review** : un reviewer examine les résultats et les fichiers produits.

Chaque codeur travaille dans son propre dossier `workspace/agents/coder-N/` pour limiter les conflits d’écriture. Les journaux sont affichés dans l’interface toutes les deux secondes et sauvegardés dans `logs/` après masquage des secrets.

## Tests

Les tests hors ligne ne consomment aucun quota Agnes et n’appellent pas de vrai service externe :

```powershell
.venv\Scripts\python.exe tests\test_e2e.py
```

Ils vérifient l’interface, le textarea des clés, l’enregistrement et le masquage de trois clés synthétiques de longueur valide, le rejet des clés trop courtes, le découpage des workflows et l’absence de fuite dans les journaux.

Pour tester aussi les services réellement démarrés :

```powershell
$env:CLAUDEVOANH_LIVE = "1"
.venv\Scripts\python.exe tests\test_e2e.py
```

Le mode live appelle une vraie completion `agnes-auto` et consomme donc des quotas. Il exige que le hub, AGH et l’interface web soient démarrés et qu’une clé proxy ait été créée.

## Dépannage

- **Double-clic sur `install.ps1` bloqué par la politique d’exécution** : lance `powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1`.
- **Port 4142 ou 5000 déjà utilisé** : arrête l’instance précédente ou change le port dans `config/hub.local.json` puis redémarre.
- **Hub hors ligne** : vérifie que `vendor/agnes-hub-go/agnes-hub-go.exe` existe et que la fenêtre du hub ne montre pas d’erreur de port.
- **Authentification du hub refusée** : vérifie `admin_password` dans `config/hub.local.json`.
- **AGH non prêt** : vérifie que `mise` est installé, que le build `vendor/agnes-harness/packages/cli/dist/local/agnes.mjs` existe et les messages de `install.ps1`. Un dossier AGH incomplet est automatiquement renommé avec le suffixe `-incomplet-` avant un nouveau clone.
- **AGH demande un compte de modèle** : suis la configuration OpenAI-compatible décrite plus haut.
- **Un clone externe a échoué** : l’installateur continue les autres étapes. Vérifie la connexion et relance `install.ps1`. Si un dossier existe mais est incomplet, il est sauvegardé avec le suffixe `-incomplet-` avant un nouveau clone.
- **Réponse AGH incomplète ou worktree** : les sessions AGH peuvent utiliser leurs propres règles d’isolation. Vérifie les journaux dans `logs/` et les fichiers produits dans `workspace/agents/`.

## Arborescence

```text
claudevoanh/
  install.ps1
  start.bat
  requirements.txt
  web/
    server.py
    static/
      index.html
      app.js
  config/
    hub.json
    harness.json
  workspace/
    subagents/
      coder.md
  tests/
    test_e2e.py
  logs/
  vendor/
  agents-src/
```

Les dépôts tiers restent soumis à leurs propres licences : `liem0352/agnes-hub-go`, `AgnesAI-Labs/agnes-harness` et `Ralpberry-Labs/claude-code-agents`.
