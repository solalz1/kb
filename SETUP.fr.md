# Mise en route

[English](SETUP.md) · **Français**

Compte environ une heure. À la fin, tu as l'app sur `https://kb.example.com` (iPhone et Mac), le bouton Partager, le connecteur dans Claude et, si tu le veux, une copie à jour dans Notion.

## 0. Ce qu'il te faut

- Ta propre copie du dépôt : **Fork** sur GitHub (public ou privé, il ne contient aucune donnée). Pour récupérer les mises à jour ensuite, **Sync fork** sur GitHub. Si tu gardes un `.env` en local, ne le commite jamais : il est dans `.gitignore`.
- Sur le Mac : `git`, et éventuellement Docker Desktop pour tester en local.
- `openssl rand -hex 32`, lancé deux fois : la première valeur sera `KB_API_TOKEN`, la seconde `KB_MCP_SECRET`. Garde-les dans ton gestionnaire de mots de passe.

## 1. Les clés API

| Service | Où | Variable | Remarque |
|---|---|---|---|
| Claude | [platform.claude.com](https://platform.claude.com) → API Keys | `ANTHROPIC_API_KEY` | Ajoute 10 à 20 $ de crédits. |
| Voyage AI | [dashboard.voyageai.com](https://dashboard.voyageai.com) → API Keys | `VOYAGE_API_KEY` | Ajoute un moyen de paiement pour lever les limites de débit. Puis **Organization → Terms of Service** : refuse l'usage de tes données pour l'entraînement (« opt out » ; il faut le moyen de paiement et les droits admin, et c'est définitif). |
| X | Console développeur X → crée une app → Keys and tokens | `X_BEARER_TOKEN` | Prépaie 10 $ de crédits (pay-per-use, 0,005 $ par post lu). |
| Groq | [console.groq.com](https://console.groq.com) → API Keys | `TRANSCRIPTION_API_KEY` | Pour l'audio et la vidéo. OpenAI marche aussi (voir `.env.example`). |
| Notion (facultatif) | voir l'étape 7 | `NOTION_TOKEN`, `NOTION_PARENT_PAGE_ID` | Copie de la KB dans Notion, tenue à jour. |

Fixe une limite de dépense mensuelle sur chaque console (Anthropic, Voyage, Groq). Côté X, les crédits prépayés servent déjà de plafond.

## 2. Supabase (base de données et fichiers)

1. Crée un projet sur [supabase.com](https://supabase.com), **région Paris (eu-west-3)**, avec un mot de passe de base solide.
2. **SQL Editor** → New query → colle tout le fichier `supabase/migrations/20261002000000_init.sql` → **Run**. Avec la CLI : `supabase link` puis `supabase db push`. Les mises à jour ne demandent rien de plus : l'app réapplique ce fichier à chaque démarrage (il peut être relancé sans risque), donc une nouvelle colonne est en place avant que le nouveau code s'en serve. `/api/health` affiche `"schema": "ok"` ; mets `AUTO_MIGRATE=false` pour le faire à la main.
3. Vérifie dans **Storage** que le bucket privé `kb-files` existe.
4. Bouton **Connect** → onglet **Session pooler** → copie l'URI dans `DATABASE_URL` (remplace `[YOUR-PASSWORD]`). Prends bien le *Session* pooler (port 5432), pas le *Transaction* pooler (6543).
5. **Project Settings → API Keys** : copie la clé *secret* (`sb_secret_…`, ou l'ancienne `service_role`) dans `SUPABASE_SERVICE_KEY`, et l'URL du projet dans `SUPABASE_URL`.

Sécurité : les tables ont le RLS activé et aucun accès pour les rôles publics. Rien n'est lisible via l'API REST publique de Supabase. Seul ton backend, connecté directement à Postgres, y accède.

À savoir : sur le plan gratuit, Supabase met en pause les projets inactifs pendant une semaine. Le worker interroge la base en continu, mais si tu constates une pause, le plan Pro l'évite.

## 3. Railway (l'API, le worker, le connecteur et l'app)

1. [railway.com](https://railway.com) → **New Project → Deploy from GitHub repo** → choisis ton fork. Le `Dockerfile` est détecté via `railway.json`. Si ton fork n'apparaît pas, ou si **Settings → Source** affiche plus tard *Auto deploy unavailable*, donne accès à ton fork à l'app GitHub de Railway (GitHub → Settings → Applications → Railway → Configure) : sans elle, Railway ne voit jamais les nouveaux commits.
2. Onglet **Variables → Raw Editor** : colle le contenu de `.env.example` rempli avec tes valeurs.
3. **Settings → Networking → Generate Domain**. Ouvre `https://<…>.up.railway.app/api/health` : la réponse attendue est `{"ok": true, …, "storage": "ok"}`. Toute autre valeur de `storage` (la réponse de Supabase) veut dire que les fichiers partagés échoueront : vérifie `SUPABASE_URL` (`https://<ref>.supabase.co`), `SUPABASE_SERVICE_KEY` (la clé **secrète** `sb_secret_…`, pas la clé publishable) et le bucket `kb-files`.
4. Domaine perso : **Custom Domain** → `kb.example.com`. Ajoute le **CNAME** `kb` → la cible indiquée par Railway, et le TXT de vérification demandé, **là où ton DNS est géré** : chez ton registrar (ex. Namecheap → Advanced DNS) ou, si les serveurs de noms de ton domaine pointent vers un autre hébergeur comme Netlify, dans les réglages DNS de cet hébergeur (Netlify → Domains → ton domaine → DNS settings → Add new record). Un enregistrement ajouté chez le registrar est ignoré quand les serveurs de noms pointent ailleurs.
5. Mets `PUBLIC_BASE_URL=https://kb.example.com` dans les variables. Railway redéploie tout seul.

Les logs du service (onglet **Deployments**) montrent chaque élément traité : `Traitement …` puis `Prêt … en 12.3s`.

## 4. Installer l'app

- **iPhone** : Safari → `https://kb.example.com` → Partager → **Sur l'écran d'accueil**. Ouvre l'app et colle `KB_API_TOKEN`.
- **Mac** : Safari → **Fichier → Ajouter au Dock**, ou Chrome → icône d'installation dans la barre d'adresse.

## 5. Le bouton Partager

Voir **[SHORTCUT.fr.md](SHORTCUT.fr.md)**.

## 6. Le connecteur dans Claude

1. Sur claude.ai : **Paramètres → Connecteurs → Ajouter un connecteur personnalisé**.
   - Nom : `KB`
   - URL : `https://kb.example.com/mcp/<KB_MCP_SECRET>`
2. Dans une conversation : **+ → Connecteurs → KB** (activé). Le connecteur est aussi disponible dans les apps Claude.
3. Essaie :
   - « Cherche dans ma KB ce que j'ai sauvé sur l'évaluation des agents. »
   - « Je démarre un agent qui trie mes emails : utilise find_for_project et fais-moi un plan. »
   - « Ajoute ce lien à ma KB : https://… »

**Claude Code** (même serveur, avec en-tête) :

```bash
claude mcp add --transport http kb https://kb.example.com/mcp --header "Authorization: Bearer <KB_MCP_SECRET>"
```

Ou, plus simple : dans ton `~/.zshrc`, ajoute `export KB_URL=https://kb.example.com` et `export KB_MCP_SECRET=…`. Le fichier `.mcp.json` du dépôt branche alors ta KB automatiquement quand tu ouvres Claude Code dans ce dossier.

Outils exposés : `search_kb`, `get_item`, `find_for_project`, `get_principles`, `get_digest`, `get_interests`, `add_to_kb`, `list_recent`, `get_related`, `list_actions`, `resurface`, `browse_kb`, `kb_overview`.

Pour un conseil dans Claude : « Utilise get_principles avec ma situation : on me propose un poste mieux payé mais avec beaucoup de déplacements. J'accepte ? » Claude lit tes principes et tes valeurs en entier, puis tes notes proches, et répond à partir d'eux.

Digest hebdomadaire sans rien coder : crée dans Claude une tâche planifiée « Chaque dimanche à 9 h, avec le connecteur KB, fais-moi un digest : ce que j'ai sauvé cette semaine (list_recent), 3 éléments à redécouvrir (resurface) et les actions en attente (list_actions) ».

L'URL du connecteur contient un secret : traite-la comme un mot de passe. Pour la révoquer, change `KB_MCP_SECRET` dans Railway.

## 7. Copie dans Notion (facultatif, conseillé)

Chaque élément a sa page dans une base Notion, réécrite à chaque modification : une deuxième copie de ta KB hors de Supabase, lisible partout, et un export déjà fait.

1. Dans Notion, crée une page vide, par exemple `KB` (elle reste privée).
2. [notion.so/profile/integrations](https://www.notion.so/profile/integrations) (la page s'appelle maintenant **Developer tools → Connections**) → **New connection** → nom `KB`, ton espace de travail, type **API token** (pas OAuth). Dans la connexion, onglet **Configuration** : copie l'**API token** (`ntn_…`) dans `NOTION_TOKEN`, et garde les capacités par défaut (lire, modifier, insérer du contenu). Prends une connexion plutôt qu'un jeton personnel (*personal access token*) : ceux-là expirent (au bout d'un an au plus) et voient tout ton espace de travail.
3. Donne ta page à la connexion : onglet **Content access** → **Edit access** → coche `KB`. Ou, dans la page, menu **•••** (en haut à droite) → **Connexions** → **+ Ajouter une connexion** → `KB`. Une connexion neuve ne voit rien avant ça ; ensuite, elle ne voit que cette page et ce qu'elle y crée.
4. Dans la page, **•••** → **Copier le lien**, et colle le lien dans `NOTION_PARENT_PAGE_ID` (le lien complet marche, l'identifiant de 32 caractères aussi).
5. Facultatif : `NOTION_SPACES=perso` pour ne copier que l'espace Perso.
6. Enregistre les variables : Railway redéploie. En moins d'une minute, une base **Knowledge base** apparaît dans la page, puis se remplit (environ 3 éléments par seconde). Dans l'app, **Réglages → Copie dans Notion** montre l'avancement, la dernière erreur s'il y en a une, et un bouton **Synchroniser maintenant**.

Le journal a sa propre base à côté, **Journal** : une page par jour écrit (titre « Samedi 21 novembre 2026 », une colonne `Date` pour la vue calendrier de Notion), avec les notes de ce jour dans l'ordre, chacune à son heure. Elle est réécrite dès qu'une note du jour change ; un jour vidé part à la corbeille. Les notes du journal n'apparaissent pas une deuxième fois dans **Knowledge base**. **Réglages → Copie dans Notion → Ouvrir le journal dans Notion** l'ouvre. Sans Perso dans la copie (`NOTION_SPACES=main`), pas de journal non plus.

**Papiers de recherche** (facultatif) : la page **Papiers** donne à chaque papier que tu sauvegardes (un lien arXiv, ou un PDF marqué « C'est un papier ») une fiche de lecture, et dit ce qu'il change pour tes projets et tes idées de business. Pour cette deuxième partie, la KB lit chaque nuit deux de tes bases Notion, une de projets et une d'idées, sans jamais y écrire : dans chacune, **•••** → **Connexions** → ajoute `KB`, puis **Copier le lien**, et colle les liens dans `NOTION_PROJECTS_DB` et `NOTION_IDEAS_DB`. Une page est comparée sur son texte (ses colonnes de texte, son contenu et, pour une idée, ses sous-pages directes) : celle qui n'a guère qu'un titre est laissée de côté et listée sur la page Papiers. Les deux variables sont facultatives, et n'ont besoin que de `NOTION_TOKEN`.

À savoir : la copie va dans un seul sens, de l'app vers Notion. Modifie dans l'app ; une retouche faite dans Notion est écrasée à la modification suivante de l'élément. Supprimer un élément dans l'app met sa page à la corbeille Notion. Si tu supprimes la base, elle est recréée et re-remplie. Dans Notion, ajoute des vues : par exemple un filtre `Espace` = `Perso`, groupé par `Catégorie`.

Langue : **Réglages → Copie dans Notion → Langue de la copie** (français ou anglais). En changer crée une nouvelle base avec ses colonnes, ses fiches et ses intitulés dans cette langue et y recopie tout ; l'ancienne base reste dans Notion jusqu'à ce que tu la supprimes. L'export Markdown a le même choix (**Langue de l'export**).

## 8. Le digest tech (agent de veille)

Chaque matin à `DIGEST_HOUR`, le worker lit Hacker News, les papiers du jour de Hugging Face, les dépôts GitHub qui décollent, une sélection de blogs de labs et d'ingénieurs, et les posts récents des personnes que tu suis sur X. Claude garde ce qui compte pour toi et écrit le digest, du plus général au plus technique. Le lundi, il écrit aussi la semaine en bref et 4 ou 5 projets pour la semaine.

1. Dans Railway, garde `DIGEST_ENABLED=true` (et ajuste `DIGEST_HOUR`, `DIGEST_TIMEZONE` si besoin).
2. Dans l'app, **Digest → Mes intérêts** :
   - écris quelques phrases sur ce que tu veux suivre et à quel niveau ;
   - ajoute les ingénieurs que tu aimes par leur compte X (leurs posts arrivent dans « Tes ingénieurs »), et des blogs par leur adresse (le flux RSS est trouvé tout seul) ;
   - relie ton compte X (**Relier**) : chaque personne que tu suis sur X à partir de là est ajoutée chaque matin, avant le digest. L'agent lit tes 5 derniers abonnements (0,05 $ de crédits X) et continue tant qu'ils sont nouveaux ; **Vérifier maintenant** vérifie tout de suite. **Importer ceux d'avant** ajoute les comptes que tu suivais déjà, une seule fois, à 0,01 $ par compte (le total s'affiche avant). Te désabonner de quelqu'un sur X ne le retire pas ici : mets-le en pause ou retire-le dans l'app ;
   - accepte ou ignore les ingénieurs que l'agent te suggère. Les personnes dont tu sauvegardes deux tweets sont suivies automatiquement.
3. **Digest → Générer maintenant** pour avoir le premier tout de suite (environ une minute). Ensuite, il arrive seul chaque matin.
4. Vote sur les éléments et les projets (pouces, **Garder**, **Je le fais**) : le profil est recalculé chaque lundi à partir de tes sauvegardes, de tes objectifs Perso et de ces votes. **Je le fais** enregistre le projet comme une note taguée `projet`.
5. Facultatif, par e-mail : remplis `SMTP_*` et `DIGEST_EMAIL_TO`. Avec Google Workspace ou Gmail : `SMTP_HOST=smtp.gmail.com`, `SMTP_PORT=587`, ton adresse dans `SMTP_USER`, et un [mot de passe d'application](https://myaccount.google.com/apppasswords) (il faut la validation en deux étapes) dans `SMTP_PASSWORD`.

Coût : environ 0,10 à 0,20 $ d'API Claude par jour, plus 0,005 $ par post X lu (au plus `DIGEST_X_MAX_POSTS` par jour ; mets 0 pour ne pas lire X). Dans Claude, `get_digest` lit le dernier digest : tu peux en discuter avec ton abonnement.

**L'espace Hacker News** (activé par défaut, `HN_ENABLED`). Chaque matin à `HN_HOUR` (6 h, dans `DIGEST_TIMEZONE`), le worker prend les `HN_DAILY_COUNT` (30) meilleures stories Hacker News publiées dans les 36 dernières heures et absentes de ta KB, et en fait des fiches dans l'espace **HN** : l'article complet, puis ses `HN_COMMENTS` (20) premiers commentaires de premier niveau. Une story dont l'article est illisible (paywall, site qui refuse les serveurs) a quand même sa fiche, tirée du titre et de la discussion. Ces fiches restent hors de ton wiki, de tes dossiers, de tes « À faire », des liens, du profil du digest, de « À redécouvrir » et de la copie Notion ; **Garder dans la Veille** (ou partager toi-même le lien) en fait passer une dans ta Veille, où elle est rangée et entre dans le wiki. Dans **Demander** et dans la barre de recherche, choisis tes enregistrements, HN ou les deux. **HN → Récupérer maintenant** lance un passage tout de suite (toujours 30 par jour au plus). Coût : environ 0,05 $ d'API Claude par jour ; rien n'est supprimé, environ 1,5 Go par an dans la base (Supabase Pro). Aucune clé : les API publiques de HN (Algolia et Firebase).

## 9. Sauvegardes : ne rien perdre

- **Le plan gratuit de Supabase n'a aucune sauvegarde.** Si le projet est supprimé ou qu'une fausse manipulation vide une table, rien n'est récupérable. Dès que ton espace Perso compte pour toi, passe en **Pro** (25 $/mois) : sauvegarde quotidienne gardée 7 jours (la restauration à la minute près est une option payante).
- **Les sauvegardes de la base n'incluent pas les fichiers** (PDF, images, audio dans Storage). L'export **Avec les fichiers d'origine** des **Réglages**, si : télécharge-le de temps en temps et range-le dans iCloud Drive.
- **La copie Notion** (étape 7) est une deuxième copie continue du texte : tes notes en entier, les résumés, les sources.
- L'export simple (**Télécharger l'export**) est en Markdown : il s'ouvre dans Obsidian et s'importe dans Notion (**Importer → Texte et Markdown**).

## 10. Démarrer ton espace Perso

1. Dans l'app, **Perso → Nouvelle note → Principe**. Écris 5 à 10 principes, un par note, comme tu te les dirais (« Avant une grosse décision, j'attends 24 heures et j'en parle à quelqu'un de confiance. »). Puis tes **valeurs**. Épingle les plus importants : ils passent en premier dans les conseils.
2. Ensuite, au fil de l'eau : leçons, objectifs, habitudes, journal, citations. Sans catégorie, Claude en choisit une.
3. Depuis le bouton Partager, ajoute `#perso` dans ta note (et une catégorie : `#leçon`, `#principe`, `#objectif`…) pour ranger un lien, une vidéo ou un livre dans Perso. Tout élément peut aussi passer de Veille à Perso depuis sa fiche.
4. **Demander → Conseil** : décris la situation ou la décision. La réponse cite tes notes ; touche un numéro pour voir laquelle.

## 11. Vérifier que tout marche

1. Partage un tweet avec le Raccourci : une notification « Ajouté à ta KB ✓ » apparaît.
2. Dans l'app, la fiche passe de « Lecture et résumé en cours… » à une fiche complète en 10 à 60 secondes.
3. Pose une question dans **Demander** : la réponse cite `[1]`, et la source renvoie vers le tweet original.
4. Écris un principe dans Perso, puis pose une question en mode **Conseil** : le principe apparaît comme source `[1]`.
5. Si Notion est configuré : l'élément apparaît dans la base Notion en moins d'une minute.
6. **Digest → Générer maintenant** : un digest apparaît en une à deux minutes, avec le lien de chaque source.

## 12. Coûts : coller aux consoles (facultatif)

**Réglages → Coûts** montre ce que chaque service a coûté ce mois-ci et en tout, et ce qu'il reste, en dollars US. Chaque ligne dit d'où vient son chiffre :

| Service | Chiffre | D'où il vient |
|---|---|---|
| Claude | **synchronisé** avec une clé Admin, estimé sinon | l'API Cost de la Console Claude : le même chiffre que les dépenses du mois dans la Console |
| X | dépenses estimées, solde **synchronisé** | l'API des crédits X, avec `X_BEARER_TOKEN` |
| Voyage AI | estimé | les tokens comptés par la KB, moins les 200 M gratuits (Voyage n'a pas d'API de facturation) |
| Groq | estimé | les secondes d'audio comptées par la KB (pas d'API de facturation) |
| Railway | ton forfait | le minimum de 5 $/mois de l'offre Hobby, usage compris ; un dépassement n'est pas vu (l'API de Railway ne donne pas de montants) |
| Supabase, Notion | ton forfait | ce que tu indiques (gratuit par défaut) |

Une estimation compte les appels de la KB au prix public, depuis le jour où la KB a commencé à mesurer. Ce que le même compte dépense ailleurs (une autre app, le Workbench, Claude Code sur l'API) n'y est pas : elle peut donc être plus basse que le chiffre de la console.

Pour afficher le chiffre exact de la Console Claude :

1. L'API Admin demande une organisation dans la Console : si ton compte est individuel, crée-la dans **Settings → Organization**.
2. **Settings → Admin keys → Create admin key** (réservé aux admins de l'organisation). Elle commence par `sk-ant-admin01-`.
3. Ajoute-la dans Railway en `ANTHROPIC_ADMIN_KEY`. Le chiffre se met à jour toutes les 10 minutes, et la Console met quelques minutes à compter un appel.

Pèse-le d'abord : une clé Admin a tous les droits d'administration sur l'organisation (membres, workspaces, clés API) et ne peut pas être limitée à la lecture des coûts. La KB ne s'en sert que pour lire le rapport de coûts, mais quiconque lit tes variables Railway aurait ces droits. Si ça n'en vaut pas la peine, laisse-la vide : la KB estime.

La limite de dépenses réglée dans la Console ne se lit pas par l'API : indique-la avec le crayon de la ligne Claude (**Limite de dépenses mensuelle**), et l'app affiche ce qu'il reste ce mois-ci. Un solde affiché sur une console marche pareil : note-le, et l'app soustrait ce que la KB dépense ensuite.

## 13. Une seule connexion pour plusieurs apps (facultatif)

Si tu as d'autres apps privées sur le même domaine (par exemple `jobs.example.com` et `tickets.example.com`) derrière un
service de connexion commun, la KB peut accepter sa session au lieu de demander le jeton sur chaque appareil :

1. Mets dans Railway `SSO_URL` à l'adresse du service (par exemple `https://auth.example.com`). Mets aussi `SSO_EMAIL` au
   seul compte autorisé à ouvrir la KB (obligatoire : sans lui, la connexion commune reste coupée).
2. Ouvre la KB sur un appareil sans jeton enregistré (ou **Réglages → Cet appareil → Se déconnecter**) : elle t'envoie
   sur la page de connexion, puis te ramène.

Le service doit publier ses clés publiques Ed25519 à `<SSO_URL>/api/keys` (`{"domain": …, "keys": [{"kid", "pub"}]}`),
renouveler les sessions à `<SSO_URL>/api/renew` et poser la session dans un cookie `__Secure-sso` sur le domaine parent ;
`backend/app/sso.py` décrit le jeton. La KB vérifie seulement les signatures : elle ne peut pas créer de session. Le
Raccourci et le connecteur Claude gardent `KB_API_TOKEN` et `KB_MCP_SECRET`. Laisse `SSO_URL` vide pour garder le jeton
seul.

## 14. Le wiki, et Obsidian (synchro facultative)

Le wiki n'a rien à configurer. Une fois déployé, chaque élément qui devient prêt est intégré aux pages du wiki, et les éléments que tu avais déjà y sont intégrés aussi, l'un après l'autre (la page **Wiki** montre la file). Chaque page est un thème, un concept, une personne ou un livre, dans une des cinq sections (Personnel, Recherche, Lectures, Business, Concurrence), et cite ses sources. Chaque nuit après `WIKI_LINT_HOUR` (si le wiki a changé dans la journée), Claude le relit : contradictions, infos périmées, doublons, liens manquants, pages orphelines, et quelques pistes à creuser, reprises aussi dans les idées de projets de la semaine. Dans **Demander**, le bouton **Wiki / Éléments** choisit d'où vient la réponse ; **Garder dans le wiki** fait d'une bonne réponse une page. **Réglages → Wiki et Obsidian** garde tes conventions pour Claude (« une page par livre avec ses meilleures citations »…).

**Un premier coup d'œil dans Obsidian** : **Wiki → Télécharger le coffre (zip)**, décompresse, et dans [Obsidian](https://obsidian.md) **Ouvrir un dossier comme coffre** sur le dossier `KB-Wiki`. La vue graphe (Cmd+G) arrive colorée par section.

**De l'app à Obsidian** : **Ouvrir dans Obsidian** sur la page Wiki ouvre le coffre, le même bouton sur une page ouvre sa note, et **Chercher dans Obsidian** lance la recherche d'Obsidian (avec ce que tu as tapé dans le filtre). Ces boutons trouvent le coffre par son nom, `KB-Wiki` par défaut : si tu as nommé le dossier autrement sur un appareil, indique-le dans **Réglages → Wiki et Obsidian → Nom du coffre**, appareil par appareil (sur iPhone, le nom du coffre dans l'app Obsidian).

**Synchro dans les deux sens**, pour que le coffre de ton Mac reste à jour et que tes modifications reviennent dans l'app :

1. Sur GitHub, crée un dépôt **privé**, par exemple `kb-wiki`, et laisse-le vide : la KB le remplit (n'y pousse pas le zip, ses notes compteraient comme plus anciennes que celles de la KB).
2. Crée un jeton : GitHub → **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**. Repository access : **Only select repositories** → `kb-wiki`. Permissions → Repository permissions → **Contents : Read and write** (Metadata en lecture vient avec). Choisis une expiration et mets-toi un rappel : quand il expire, la synchro s'arrête et **Réglages** dit pourquoi.
3. Dans Railway : `WIKI_GIT_REPO=<toi>/kb-wiki` et `WIKI_GIT_TOKEN=github_pat_…` (`WIKI_GIT_BRANCH` si ce n'est pas `main`). Railway redéploie ; en deux minutes, tout le coffre est poussé dans le dépôt. **Réglages → Wiki et Obsidian** montre la dernière synchro et l'erreur éventuelle.
4. Sur le Mac, clone-le : `git clone https://github.com/<toi>/kb-wiki ~/Documents/KB-Wiki` (ou avec GitHub Desktop), puis dans Obsidian **Ouvrir un dossier comme coffre** sur ce dossier.
5. Dans Obsidian : **Réglages → Modules complémentaires → Parcourir**, installe et active **Git** (le module communautaire autrefois appelé Obsidian Git). Dans ses réglages, mets l'intervalle de commit-and-sync automatique et celui de pull automatique à quelques minutes, et active le pull au démarrage.

Comment les deux côtés se rejoignent :

- Tu modifies une page dans Obsidian : une fois que le module l'a poussée, la KB la lit en moins de `WIKI_GIT_INTERVAL` secondes et **ta version remplace la page** dans l'app (la précédente reste dans l'historique de la page). Renommer une note, la déplacer dans le dossier d'une autre section ou la supprimer fait de même dans l'app. Une nouvelle note dans le dossier d'une section devient une page.
- Si Claude a mis à jour une page pendant que tu modifiais ta copie, ta version l'emporte quand même, et la relecture de la nuit remet les faits de la mise à jour de Claude que tu n'avais pas vus.
- `index.md`, `log.md` et les notes de `Sources/` sont réécrits par la KB : une modification y est remplacée. `SCHEMA.md` contient tes conventions pour Claude : modifie-les là ou dans l'app.
- La KB n'écrase ou ne supprime que les notes qu'elle a écrites : tes autres notes (un autre dossier, une note à toi dans `Sources/`) ne sont jamais touchées. Une note qu'elle ne peut pas prendre, par exemple une deuxième note au nom d'une page, reste telle quelle et apparaît dans **Réglages → Wiki et Obsidian** jusqu'à ce que tu la renommes.
- Si le dépôt avait déjà des notes la première fois : les notes des pages que le wiki a prennent la version de la KB (l'historique git garde les tiennes), les autres deviennent des pages, et rien n'est supprimé.
- Sur iPhone, la page **Wiki** de l'app lit les mêmes pages ; Obsidian sur iOS peut aussi utiliser le module Git, plus lentement.

Dans Claude, le connecteur a aussi le wiki : `wiki_index`, `read_wiki_page`, `search_wiki`, et `write_wiki_page` quand tu demandes à Claude de garder une analyse dans ton wiki.

## 15. Essayer une nouvelle version sur une copie avant de la mettre en prod (facultatif)

Une modification qui attend sur une branche (une nouvelle interface, par exemple) peut s'utiliser pour de vrai, sur ton téléphone, avant d'arriver dans ta KB : un deuxième service Railway, la **copie dev**, sert l'app et l'API de cette branche à sa propre adresse, avec les mêmes données, pendant que ta KB continue de faire tout le travail de fond.

1. Railway → ton projet → **New** → **Empty Service**. Nomme-le `kb-dev` (**Settings**) : un service dont le nom finit par `-dev` est toujours traité comme une copie (plus bas).
2. Ton service KB → **Variables → Raw Editor** → copie tout. `kb-dev` → **Variables → Raw Editor** → colle, ajoute `DEV_COPY=true` et enregistre. Ne change rien d'autre (garde `PUBLIC_BASE_URL` à l'adresse de ta KB : c'est vers elle que pointent Notion, Obsidian et les e-mails). Les variables scellées n'apparaissent pas dans le Raw Editor : ajoute-les à la main.
3. `kb-dev` → **Settings → Source → Connect Repo** → ton fork, puis la branche à essayer. **Deploy** pour appliquer les changements en attente.
4. **Settings → Networking → Custom Domain** → `kb-dev.example.com` (un sous-domaine du même domaine, pour que la connexion commune de l'étape 13 y marche aussi), avec son CNAME et son TXT comme à l'étape 3.
5. `https://kb-dev.example.com/api/health` répond `"ok": true, "schema": "off", "storage": "ok"`.

Avec `DEV_COPY=true` (ou un service nommé `…-dev`), la copie ne fait tourner aucun worker (les traitements, le wiki, le digest et la copie Notion restent à ta KB, faits une seule fois ; un élément ajouté depuis la copie est traité par ta KB en quelques secondes), ne touche jamais au schéma (n'essaie ainsi que des branches qui laissent `supabase/migrations/` intact), n'ouvre que 5 connexions à la base, confie à ta KB ce qui dure (écrire un digest, d'autres idées de projets) et « Synchroniser maintenant » (par `PUBLIC_BASE_URL` et `KB_API_TOKEN`), et ses Réglages donnent l'adresse de ta KB pour le Raccourci et le connecteur. Sur une adresse dont la première partie finit par `-dev` (ou qui commence par `dev.`), l'app affiche un badge orange **DEV** et se nomme « KB dev » : son icône sur l'écran d'accueil ne se confond pas avec la vraie. Désactive les « PR environments » de Railway (Project Settings → Environments) avant d'ouvrir la pull request.

Chaque modification poussée sur la branche redéploie la copie. Pour mettre la nouveauté en prod, fusionne la branche : ta KB se redéploie. Ensuite, supprime `kb-dev` et ses enregistrements DNS, ou fais-lui suivre la branche suivante.

## 16. Rapports d'erreurs (facultatif)

1. Crée un projet Python sur [Sentry](https://sentry.io) et copie son DSN.
2. Ajoute `SENTRY_DSN` dans Railway → Variables, puis laisse le service se redéployer.

Seuls le type d'une erreur, ses 300 premiers caractères et la pile d'appels quittent la KB : aucun corps de requête, en-tête, paramètre ni variable locale. Une page illisible est signalée sur sa fiche, pas à Sentry. Une copie de développement (étape 15) envoie ses rapports dans l'environnement `dev`.

## Dépannage

| Symptôme | Cause probable |
|---|---|
| Le Raccourci affiche une erreur 401 | Jeton différent de `KB_API_TOKEN`. |
| Fiche en erreur « X_BEARER_TOKEN invalide » ou « Crédits X API épuisés (402) » | Clé X erronée ou crédits à recharger. Puis **Retraiter**. |
| Vidéo YouTube sans transcription | YouTube bloque l'IP de Railway : renseigne `YOUTUBE_PROXY_URL` (proxy résidentiel). |
| « Fichier trop volumineux » | Plus de `MAX_UPLOAD_MB` : partage le lien plutôt que le fichier. |
| LinkedIn ou Instagram : fiche presque vide | Contenu derrière un login : partage une capture d'écran. |
| Le connecteur Claude ne répond pas | Teste : `curl -X POST https://kb.example.com/mcp/<secret> -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'` |
| Recherche vide alors que la fiche existe | La fiche n'est pas encore « prête », ou `VOYAGE_API_KEY` manque (voir les logs). |
| Notion : « page parente introuvable » | La page n'est pas connectée à l'intégration (étape 7.2), ou `NOTION_PARENT_PAGE_ID` pointe vers une autre page. |
| Pas de stories HN le matin | `HN_ENABLED=true` ? Les logs affichent `Hacker News : 30 stories chaque jour` au démarrage et `Hacker News : N stories ajoutées` après le passage. **HN → Récupérer maintenant** affiche l'erreur si HN ne répond pas. |
| Pas de digest le matin | `DIGEST_ENABLED=true` ? Les logs affichent `Digest activé` au démarrage et `Digest … prêt` chaque matin. **Régénérer** affiche l'erreur s'il y en a une. |
| Le wiki ne se remplit pas | `WIKI_ENABLED=true` ? Les logs affichent `Wiki activé` au démarrage ; la page **Wiki** montre la file et les intégrations en erreur. |
| Synchro Obsidian : « GitHub 401 » ou « 404 » | Le jeton a expiré, ou n'a pas Contents en lecture et écriture sur `WIKI_GIT_REPO`. |
| « Tes ingénieurs » reste vide | Il faut un compte X pour chaque personne suivie, `X_BEARER_TOKEN`, `DIGEST_X_MAX_POSTS` > 0 et des crédits X. |
| Notion : rien n'apparaît | Regarde **Réglages → Copie dans Notion** : la variable manquante ou la dernière erreur y est indiquée. |

Pour reconstruire une fiche après un changement de réglage : bouton **Retraiter** dans la fiche.
