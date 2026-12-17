# Setup

**English** · [Français](SETUP.fr.md)

Plan for about an hour. At the end you have the app at `https://kb.example.com` (iPhone and Mac), the Share button, the Claude connector and, if you want it, a live copy in Notion.

## 0. What you need

- Your own copy of the repository: **Fork** it on GitHub (public or private, it holds no data). To get updates later, **Sync fork** on GitHub. If you keep a `.env` locally, never commit it: it's in `.gitignore`.
- On your Mac: `git`, and optionally Docker Desktop to test locally.
- Run `openssl rand -hex 32` twice: the first value is your `KB_API_TOKEN`, the second your `KB_MCP_SECRET`. Keep them in your password manager.

## 1. API keys

| Service | Where | Variable | Note |
|---|---|---|---|
| Claude | [platform.claude.com](https://platform.claude.com) → API Keys | `ANTHROPIC_API_KEY` | Add $10–20 of credits. |
| Voyage AI | [dashboard.voyageai.com](https://dashboard.voyageai.com) → API Keys | `VOYAGE_API_KEY` | Add a payment method to lift the rate limits. Then **Organization → Terms of Service** and opt out of data use for training (needs the payment method and admin rights; it's a one-way switch). |
| X | X developer console → create an app → Keys and tokens | `X_BEARER_TOKEN` | Prepay $10 of credits (pay-per-use, $0.005 per post read). |
| Groq | [console.groq.com](https://console.groq.com) → API Keys | `TRANSCRIPTION_API_KEY` | For audio and video. OpenAI works too (see `.env.example`). |
| Notion (optional) | see step 7 | `NOTION_TOKEN`, `NOTION_PARENT_PAGE_ID` | Live copy of the KB in Notion. |

Set a monthly spending limit in each console (Anthropic, Voyage, Groq). On X, prepaid credits already act as a cap.

## 2. Supabase (database and files)

1. Create a project on [supabase.com](https://supabase.com) in the region closest to you, with a strong database password.
2. **SQL Editor** → New query → paste the whole `supabase/migrations/20261002000000_init.sql` file → **Run**. With the CLI: `supabase link`, then `supabase db push`. Updates need nothing more: the app applies this file again every time it starts (it's safe to re-run), so a new column is in place before the new code uses it. `/api/health` shows `"schema": "ok"`; set `AUTO_MIGRATE=false` to do it by hand instead.
3. In **Storage**, check that the private `kb-files` bucket exists.
4. **Connect** button → **Session pooler** tab → copy the URI into `DATABASE_URL` (replace `[YOUR-PASSWORD]`). Use the *Session* pooler (port 5432), not the *Transaction* pooler (6543).
5. **Project Settings → API Keys**: copy the *secret* key (`sb_secret_…`, or the legacy `service_role` key) into `SUPABASE_SERVICE_KEY`, and the project URL into `SUPABASE_URL`.

Security: every table has row-level security on and no grants for the public roles, so nothing is readable through Supabase's public REST API. Only your backend, connected straight to Postgres, can read it.

Note: on the free plan, Supabase pauses projects that stay inactive for a week. The worker queries the database continuously, but if you ever see a pause, the Pro plan avoids it.

## 3. Railway (API, worker, connector and app)

1. [railway.com](https://railway.com) → **New Project → Deploy from GitHub repo** → pick your fork. The `Dockerfile` is picked up through `railway.json`. If your fork isn't listed, or **Settings → Source** later says *Auto deploy unavailable*, give Railway's GitHub app access to it (GitHub → Settings → Applications → Railway → Configure): without it, Railway never sees new commits.
2. **Variables → Raw Editor**: paste `.env.example` filled in with your values.
3. **Settings → Networking → Generate Domain**. Open `https://<…>.up.railway.app/api/health`: you should get `{"ok": true, …, "storage": "ok"}`. Any other `storage` value (Supabase's answer) means file shares will fail: check `SUPABASE_URL` (`https://<ref>.supabase.co`), `SUPABASE_SERVICE_KEY` (the **secret** `sb_secret_…` key, not the publishable one) and the `kb-files` bucket.
4. Custom domain: **Custom Domain** → `kb.example.com`. Add the **CNAME** `kb` → the target Railway shows, plus the verification TXT record Railway asks for, **where your DNS is managed**: at your registrar (e.g. Namecheap → Advanced DNS), or, if your domain's nameservers point to another host such as Netlify, in that host's DNS settings (Netlify → Domains → your domain → DNS settings → Add new record). Records added at the registrar are ignored when the nameservers point elsewhere.
5. Set `PUBLIC_BASE_URL=https://kb.example.com` in the variables. Railway redeploys on its own.

The service logs (**Deployments** tab) show every processed item: `Traitement …`, then `Prêt … en 12.3s`.

## 4. Install the app

- **iPhone**: Safari → `https://kb.example.com` → Share → **Add to Home Screen**. Open the app and paste your `KB_API_TOKEN`.
- **Mac**: Safari → **File → Add to Dock**, or Chrome → the install icon in the address bar.

## 5. The Share button

See **[SHORTCUT.md](SHORTCUT.md)**.

## 6. The Claude connector

1. On claude.ai: **Settings → Connectors → Add custom connector**.
   - Name: `KB`
   - URL: `https://kb.example.com/mcp/<KB_MCP_SECRET>`
2. In a conversation: **+ → Connectors → KB** (on). The connector is also available in the Claude apps.
3. Try:
   - "Search my KB for what I saved about evaluating agents."
   - "I'm building an agent that triages my email: use find_for_project and draft a plan."
   - "Add this link to my KB: https://…"

**Claude Code** (same server, header auth):

```bash
claude mcp add --transport http kb https://kb.example.com/mcp --header "Authorization: Bearer <KB_MCP_SECRET>"
```

Or simpler: add `export KB_URL=https://kb.example.com` and `export KB_MCP_SECRET=…` to your `~/.zshrc`. The repo's `.mcp.json` then connects your KB whenever you open Claude Code in this folder.

Tools exposed: `search_kb`, `get_item`, `find_for_project`, `get_principles`, `get_digest`, `get_interests`, `add_to_kb`, `list_recent`, `get_related`, `list_actions`, `resurface`, `browse_kb`, `kb_overview`.

For advice in Claude: "Use get_principles with my situation: I've been offered a better-paid job with a lot of travel. Should I take it?" Claude reads your principles and values in full, then your related notes, and answers from them.

A weekly digest with no extra code: create a scheduled task in Claude, e.g. "Every Sunday at 9am, use the KB connector to give me a digest: what I saved this week (list_recent), 3 items to rediscover (resurface) and open to-dos (list_actions)."

The connector URL contains a secret, so treat it like a password. To revoke it, change `KB_MCP_SECRET` in Railway.

## 7. Notion copy (optional, recommended)

Every item gets a page in a Notion database, rewritten whenever it changes: a second copy of your KB outside Supabase, readable everywhere, and an export that's already done.

1. In Notion, create an empty page, e.g. `KB` (it stays private to you).
2. [notion.so/profile/integrations](https://www.notion.so/profile/integrations) (it opens **Developer tools → Connections**) → **New connection** → name `KB`, your workspace, auth type **API token** (not OAuth). In the connection, **Configuration** tab: copy the **API token** (`ntn_…`) into `NOTION_TOKEN`, and keep the default capabilities (read, update, insert content). Use a connection rather than a personal access token: those expire (after a year at most) and see your whole workspace.
3. Give the connection your page: **Content access** tab → **Edit access** → tick `KB`. Or, in the page, **•••** menu (top right) → **Connections** → **+ Add connection** → `KB`. A new connection sees nothing until then; afterwards it only sees this page and what it creates inside it.
4. In the page, **•••** → **Copy link**, and paste the link into `NOTION_PARENT_PAGE_ID` (the full link works, so does the 32-character ID).
5. Optional: `NOTION_SPACES=perso` to copy only the Perso space.
6. Save the variables: Railway redeploys. Within a minute, a **Knowledge base** database appears in the page, then fills up (about 3 items per second). In the app, **Réglages → Copie dans Notion** shows the progress, the last error if any, and a **Synchroniser maintenant** button.

The journal has a database of its own next to it, **Journal**: one page per day written (title « Samedi 21 novembre 2026 », a `Date` column for Notion's calendar view), with that day's notes in order, each at its time. It is written again whenever a note of the day changes; a day left empty goes to the trash. Journal notes don't appear a second time in **Knowledge base**. **Réglages → Copie dans Notion → Ouvrir le journal dans Notion** opens it. Leaving Perso out (`NOTION_SPACES=main`) leaves the journal out too.

**Research papers** (optional): the **Papers** page gives each paper you save (an arXiv link, or a PDF you mark « C'est un papier ») a reading card, and says what it changes for your projects and business ideas. For that second part, the KB reads two databases of yours in Notion, one of projects and one of ideas, every night, and never writes in them: in each, **•••** → **Connections** → add `KB`, then **Copy link**, and paste the links into `NOTION_PROJECTS_DB` and `NOTION_IDEAS_DB`. A page is compared on its text (its text columns, its content and, for an idea, its direct subpages): one that is hardly more than a title is left out and listed on the Papers page. Both variables are optional, and they only need `NOTION_TOKEN`.

Good to know: the copy goes one way, from the app to Notion. Edit in the app; changes made in Notion are overwritten the next time the item changes. Deleting an item in the app moves its page to Notion's trash. If you delete the database, it's recreated and refilled. In Notion, add views: filter `Espace` = `Perso` and group by `Catégorie`, for example.

Language: **Settings → Copy in Notion → Copy language** (French or English). Switching creates a new database with its columns, cards and headings in that language and copies everything into it; the old database stays in Notion until you delete it. The Markdown export has the same choice (**Export language**).

## 8. The tech digest (agent)

Every morning at `DIGEST_HOUR`, the worker reads Hacker News, the Hugging Face papers of the day, the GitHub repos that are taking off, a set of lab and engineer blogs, and the recent posts of the people you follow on X. Claude keeps what matters for you and writes the digest, from the most general to the most technical. On Mondays it also writes the week in review and 4–5 projects for the week.

1. In Railway, keep `DIGEST_ENABLED=true` (and adjust `DIGEST_HOUR`, `DIGEST_TIMEZONE` if needed).
2. In the app, **Digest → Mes intérêts**:
   - write a few sentences about what you want to follow and at what level;
   - add the engineers you like by their X handle (their posts land in « Tes ingénieurs »), and blogs by URL (the RSS feed is found automatically);
   - link your X account (**Relier**): everyone you follow on X from then on is added every morning, before the digest. The agent reads your 5 latest follows ($0.05 of X credits) and goes on while they are new; **Vérifier maintenant** checks right away. **Importer ceux d'avant** adds the accounts you followed before, once, at $0.01 per account (the total is shown first). Unfollowing someone on X doesn't remove them here: pause or remove them in the app;
   - accept or ignore the engineers the agent suggests. People whose tweets you save twice are followed automatically.
3. **Digest → Générer maintenant** to get the first one right away (about a minute). Then it arrives on its own every morning.
4. Vote on entries and projects (thumbs, **Garder**, **Je le fais**): the profile is recomputed every Monday from your saves, your Perso goals and these votes. **Je le fais** saves the project as a note tagged `projet`.
5. Optional, by e-mail: fill `SMTP_*` and `DIGEST_EMAIL_TO`. With Google Workspace or Gmail: `SMTP_HOST=smtp.gmail.com`, `SMTP_PORT=587`, your address in `SMTP_USER`, and an [app password](https://myaccount.google.com/apppasswords) (needs 2-step verification) in `SMTP_PASSWORD`.

Cost: about $0.10–0.20 of Claude API per day, plus $0.005 per X post read (at most `DIGEST_X_MAX_POSTS` a day; set it to 0 to skip X). In Claude, `get_digest` reads the latest digest, so you can discuss it on your plan.

**The Hacker News space** (on by default, `HN_ENABLED`). Every morning at `HN_HOUR` (6, in `DIGEST_TIMEZONE`), the worker takes the `HN_DAILY_COUNT` (30) best Hacker News stories posted in the last 36 hours that aren't in your KB yet, and makes each a card in the **HN** space: the whole article, then its `HN_COMMENTS` (20) first top-level comments. A story whose article can't be read (paywall, a site that refuses servers) still gets a card, from its title and discussion. These cards stay out of your wiki, folders, to-dos, links, digest profile, « À redécouvrir » and Notion copy; **Garder dans la Veille** (or sharing the link yourself) moves one into your Veille, where it is filed and joins the wiki. In **Demander** and in the search bar, choose your saves, HN or both. **HN → Récupérer maintenant** runs it at once (still at most 30 a day). Cost: about $0.05 of Claude API a day; nothing is deleted, about 1.5 GB a year in the database (Supabase Pro). No key needed: the public HN APIs (Algolia and Firebase).

## 9. Backups: don't lose anything

- **The Supabase free plan has no backups.** If the project is deleted or a bad manipulation wipes a table, nothing can be restored. Once your Perso space matters to you, switch to **Pro** ($25/month): daily backups kept 7 days (point-in-time recovery is an add-on).
- **Database backups don't include files** (PDFs, images, audio in Storage). The **Avec les fichiers d'origine** export in **Réglages** does: download it now and then and keep it in iCloud Drive.
- **The Notion copy** (step 7) is a continuous second copy of the text: your notes in full, summaries, sources.
- The plain export (**Télécharger l'export**) is Markdown: it opens in Obsidian and imports into Notion (**Import → Text & Markdown**).

## 10. Start your Perso space

1. In the app, **Perso → Nouvelle note → Principe**. Write 5 to 10 principles, one per note, the way you'd say them to yourself ("Before any big decision, I wait 24 hours and talk to someone I trust."). Then your **values**. Pin the most important ones: they come first in advice.
2. Then, whenever you like: lessons learned, goals, habits, journal, quotes. Without a category, Claude picks one.
3. From the Share button, add `#perso` to your note (and a category: `#leçon`, `#principe`, `#objectif`…) to file a link, a video or a book in Perso. Any item can also be moved between Veille and Perso from its card.
4. **Demander → Conseil**: describe the situation or the decision. The answer cites your notes; tap a number to see which one.

## 11. Check that everything works

1. Share a tweet with the Shortcut: a notification appears.
2. In the app, the card goes from "processing" to a full card within 10–60 seconds.
3. Ask a question in the chat: the answer cites `[1]`, and the source links back to the original tweet.
4. Write a principle in Perso, then ask something in **Conseil**: the principle shows up as source `[1]`.
5. If Notion is set up: the item appears in the Notion database within a minute.
6. **Digest → Générer maintenant**: a digest appears within a minute or two, with links to every source.

## 12. Costs: match the consoles (optional)

**Settings → Costs** shows what each service cost this month and in all, and what's left, in US dollars. Each line says where its figure comes from:

| Service | Figure | Where it comes from |
|---|---|---|
| Claude | **synced** with an Admin key, estimated otherwise | the Claude Console's Cost API: the same figure as the Console's spend this month |
| X | spend estimated, balance **synced** | X's credits endpoint, with `X_BEARER_TOKEN` |
| Voyage AI | estimated | tokens counted by the KB, minus the 200 M free ones (Voyage has no billing API) |
| Groq | estimated | seconds of audio counted by the KB (no billing API) |
| Railway | your plan | the $5/month Hobby minimum, usage included; going over isn't seen (Railway's API has no dollar figures) |
| Supabase, Notion | your plan | what you enter (free by default) |

An estimate counts the KB's own calls at the public price, from the day the KB started measuring. What the same account spends elsewhere (another app, the Workbench, Claude Code on the API) isn't in it, so it can be lower than the console's figure.

To show the Claude Console's exact figure:

1. The Admin API needs a Console organization: if your account is an individual one, set one up in **Settings → Organization**.
2. **Settings → Admin keys → Create admin key** (organization admins only). It starts with `sk-ant-admin01-`.
3. Add it to Railway as `ANTHROPIC_ADMIN_KEY`. The figure refreshes every 10 minutes, and the Console takes a few minutes to count a call.

Weigh it first: an Admin key has full admin rights over the organization (members, workspaces, API keys) and can't be limited to reading costs. The KB only reads the cost report with it, but anyone who can read your Railway variables would get those rights. If that's not worth it, leave it empty and the KB estimates.

The spend limit set in the Console can't be read through the API: enter it with the pencil on the Claude line (**Limite de dépenses mensuelle**), and the app shows what's left this month. A balance shown on a console works the same way: note it, and the app subtracts what the KB spends afterwards.

## 13. One sign-in for several apps (optional)

If you run other private apps on the same domain (say `jobs.example.com` and `tickets.example.com`) behind a shared
sign-in service, the KB can accept its session instead of asking for the token on each device:

1. Set `SSO_URL` in Railway to the service's address (e.g. `https://auth.example.com`). Also set `SSO_EMAIL` to the
   only account it may open the KB for (required: without it the shared sign-in stays off).
2. Open the KB on a device that has no token stored (or **Settings → This device → Sign out**): it sends you to the
   sign-in page and back.

The service must publish its Ed25519 public keys at `<SSO_URL>/api/keys` (`{"domain": …, "keys": [{"kid", "pub"}]}`),
renew sessions at `<SSO_URL>/api/renew`, and set the session in a `__Secure-sso` cookie on the parent domain;
`backend/app/sso.py` describes the token. The KB only checks signatures: it can't create a session. The Shortcut and the
Claude connector keep using `KB_API_TOKEN` and `KB_MCP_SECRET`. Leave `SSO_URL` empty to keep the token only.

## 14. The wiki, and Obsidian (optional sync)

The wiki needs nothing to set up. Once deployed, every item that becomes ready is integrated into the wiki's pages, and the items you already had are integrated too, one after the other (the **Wiki** page shows the queue). Each page is a theme, a concept, a person or a book, in one of five sections (Personal, Research, Reading, Business, Competitive analysis), and cites its sources. Every night after `WIKI_LINT_HOUR` (if the wiki changed that day), Claude reviews it: contradictions, stale claims, duplicates, missing links, orphan pages, and a few ideas of what to dig next, also given to the weekly project ideas. In **Demander**, the **Wiki / Éléments** switch picks where an answer comes from; **Garder dans le wiki** turns a good answer into a page. **Réglages → Wiki et Obsidian** holds your conventions for Claude ("one page per book with its best quotes"…).

**A first look in Obsidian**: **Wiki → Télécharger le coffre (zip)**, unzip, and in [Obsidian](https://obsidian.md) **Open folder as vault** on the `KB-Wiki` folder. The graph view (Cmd+G) comes coloured by section.

**From the app to Obsidian**: **Ouvrir dans Obsidian** on the Wiki page opens the vault, the same button on a page opens that page's note, and **Chercher dans Obsidian** runs Obsidian's search (with what you typed in the filter). These buttons find the vault by its name, `KB-Wiki` by default: if you named the folder otherwise on a device, set it in **Réglages → Wiki et Obsidian → Nom du coffre**, per device (on iPhone, the name the vault has in the Obsidian app).

**Two-way sync**, so that the vault on your Mac stays up to date and your edits come back to the app:

1. On GitHub, create a **private** repository, e.g. `kb-wiki`, and leave it empty: the KB fills it (don't push the zip into it, its notes would count as older than the KB's).
2. Create a token: GitHub → **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**. Repository access: **Only select repositories** → `kb-wiki`. Permissions → Repository permissions → **Contents: Read and write** (Metadata read-only comes with it). Pick an expiry and set yourself a reminder: when it expires, the sync stops and **Réglages** says why.
3. In Railway: `WIKI_GIT_REPO=<you>/kb-wiki` and `WIKI_GIT_TOKEN=github_pat_…` (`WIKI_GIT_BRANCH` if it isn't `main`). Railway redeploys; within two minutes the whole vault is committed. **Réglages → Wiki et Obsidian** shows the last sync and any error.
4. On the Mac, clone it: `git clone https://github.com/<you>/kb-wiki ~/Documents/KB-Wiki` (or with GitHub Desktop), then in Obsidian **Open folder as vault** on that folder.
5. In Obsidian: **Settings → Community plugins → Browse**, install and enable **Git** (the community plugin formerly called Obsidian Git). In its settings, set the auto commit-and-sync interval and the auto pull interval to a few minutes, and turn on pull on startup.

How the two sides meet:

- Edit a page in Obsidian: once the plugin has pushed, the KB reads it within `WIKI_GIT_INTERVAL` seconds and **your version replaces the page** in the app (the previous one stays in the page's history). Renaming a note, moving it to another section's folder, or deleting it does the same in the app. A new note in a section's folder becomes a page.
- If Claude updated a page while you were editing your copy, your version still wins, and the next nightly review puts back the facts of Claude's update that you hadn't seen.
- `index.md`, `log.md` and the notes in `Sources/` are rewritten by the KB: edits there are replaced. `SCHEMA.md` holds your conventions for Claude: edit it there or in the app.
- The KB only overwrites or removes the notes it wrote: your other notes (another folder, a note of yours in `Sources/`) are never touched. A note it can't take, such as a second note with a page's name, is left as it is and listed in **Réglages → Wiki et Obsidian** until you rename it.
- If the repository already had notes the first time: the notes of pages the wiki has get the KB's version (git history keeps yours), the others become pages, and nothing is deleted.
- On iPhone, the app's **Wiki** page reads the same pages; Obsidian on iOS can also use the Git plugin, more slowly.

In Claude, the connector has the wiki too: `wiki_index`, `read_wiki_page`, `search_wiki`, and `write_wiki_page` when you ask Claude to keep an analysis in your wiki.

## 15. Try a new version on a copy before shipping it (optional)

A change waiting on a branch (a new interface, say) can be used for real, on your phone, before it reaches your KB: a second Railway service, the **dev copy**, serves that branch's app and API on its own address, with the same data, while your KB keeps doing all the background work.

1. Railway → your project → **New** → **Empty Service**. Name it `kb-dev` (**Settings**): a service whose name ends in `-dev` is always treated as a copy (below).
2. Your KB service → **Variables → Raw Editor** → copy everything. `kb-dev` → **Variables → Raw Editor** → paste, add `DEV_COPY=true`, and save. Change nothing else (keep `PUBLIC_BASE_URL` your KB's address: it is what Notion, Obsidian and e-mails link to). Sealed variables don't show in the Raw Editor: add them by hand.
3. `kb-dev` → **Settings → Source → Connect Repo** → your fork, then the branch to try. **Deploy** the staged changes.
4. **Settings → Networking → Custom Domain** → `kb-dev.example.com` (a sub-domain of the same domain, so that a shared sign-in, step 13, works there too), with its CNAME and TXT records as in step 3.
5. `https://kb-dev.example.com/api/health` answers `"ok": true, "schema": "off", "storage": "ok"`.

With `DEV_COPY=true` (or a service named `…-dev`) the copy runs no worker (processing, the wiki, the digest and the Notion copy stay with your KB, done once; an item added from the copy is processed by your KB within seconds), never touches the schema (so only try branches that leave `supabase/migrations/` alone), holds at most 5 database connections, hands what runs for a while (writing a digest, more project ideas) and « Synchroniser maintenant » to your KB (through `PUBLIC_BASE_URL` and `KB_API_TOKEN`), and its Settings give your KB's address for the Shortcut and the connector. On an address whose first part ends in `-dev` (or starts with `dev.`), the app shows an orange **DEV** tag and names itself "KB dev", so its home-screen icon is never mistaken for the real one. Turn off Railway's PR environments (Project Settings → Environments) before opening the pull request.

Every push to the branch redeploys the copy. To ship the change, merge the branch: your KB redeploys. Then delete `kb-dev` and its DNS records, or point it at the next branch.

## 16. Error reports (optional)

1. Create a Python project on [Sentry](https://sentry.io) and copy its DSN.
2. Add `SENTRY_DSN` to Railway → Variables, then let the service redeploy.

Only an error's type, its first 300 characters and the stack leave the KB: no request body, header, parameter or local variable. A page that can't be read is reported on its card, not to Sentry. A dev copy (step 15) reports under the `dev` environment.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| The Shortcut shows a 401 error | The token doesn't match `KB_API_TOKEN`. |
| Item failed with "X_BEARER_TOKEN invalide" or "Crédits X API épuisés (402)" | Wrong X key or credits to top up. Then hit **Retraiter** (reprocess). |
| YouTube video without a transcript | YouTube is blocking Railway's IP: set `YOUTUBE_PROXY_URL` (residential proxy). |
| "Fichier trop volumineux" (file too large) | Over `MAX_UPLOAD_MB`: share the link instead of the file. |
| LinkedIn or Instagram: nearly empty card | Content behind a login: share a screenshot. |
| The Claude connector doesn't answer | Test: `curl -X POST https://kb.example.com/mcp/<secret> -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'` |
| Search is empty although the item exists | The item isn't "ready" yet, or `VOYAGE_API_KEY` is missing (check the logs). |
| Notion: "page parente introuvable" | The page isn't connected to the integration (step 7.2), or `NOTION_PARENT_PAGE_ID` points to another page. |
| No HN stories in the morning | `HN_ENABLED=true`? The logs show `Hacker News : 30 stories chaque jour` at startup and `Hacker News : N stories ajoutées` after the run. **HN → Récupérer maintenant** shows the error if HN doesn't answer. |
| No digest in the morning | `DIGEST_ENABLED=true`? The logs show `Digest activé` at startup and `Digest … prêt` each morning. **Régénérer** shows the error if there is one. |
| The wiki doesn't fill | `WIKI_ENABLED=true`? The logs show `Wiki activé` at startup; **Wiki** shows the queue and failed integrations. |
| Obsidian sync: "GitHub 401" or "404" | The token expired, or doesn't have Contents read and write on `WIKI_GIT_REPO`. |
| « Tes ingénieurs » stays empty | Followed people need an X handle, `X_BEARER_TOKEN` and `DIGEST_X_MAX_POSTS` > 0, and X credits. |
| Notion: nothing appears | Check **Réglages → Copie dans Notion**: it lists the missing variable or the last error. |

To rebuild a card after changing a setting, use the **Retraiter** (reprocess) button on the card.
