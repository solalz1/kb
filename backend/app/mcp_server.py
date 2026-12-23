"""Serveur MCP : ta knowledge base comme connecteur dans Claude (web, desktop, mobile) et Claude Code."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import anyio
from mcp.server.mcpserver import MCPServer

from . import chat, db, folders, journal, papers, pipeline, search
from .config import get_settings
from .formatting import item_markdown
from .search import ITEM_FIELDS
from .taxonomy import SAVED_SPACES, normalize_category, normalize_space

INSTRUCTIONS = """Knowledge base personnelle de l'utilisateur, en trois espaces :
- Veille (space="main") : tweets, articles, vidéos, PDF, images, notes qu'il a sauvegardés, chacun résumé, taggé, indexé.
- Perso (space="perso") : son développement personnel. Ses principes, valeurs, leçons, objectifs, habitudes,
  réflexions, son journal, des citations et ressources qui l'inspirent.
- HN (space="hn") : chaque matin, les 30 meilleures stories Hacker News du jour, avec l'article et les meilleurs
  commentaires. C'est l'actualité tech du jour, pas ce qu'il a choisi de garder : dis-le quand tu t'en sers
  (« sur HN… »). space="mine" = ses enregistrements seuls (Veille + Perso).

Outils :
- kb_overview donne la carte de la KB (volume, types, tags, personnes et outils les plus présents) : utile pour
  savoir quoi chercher.
- search_kb : recherche sémantique + mots-clés, à relancer avec d'autres formulations si besoin ; sans espace, elle
  couvre les trois (HN au plus la moitié des résultats). find_for_project quand l'utilisateur démarre un projet ou
  demande « qu'est-ce qui peut me servir pour… » : ses enregistrements et ce que HN en dit.
- browse_kb : parcours exhaustif par espace, catégorie, type, tag, entité ou période.
- get_item pour lire un élément en entier avant d'en tirer une conclusion précise. Pour un papier de recherche, il
  donne sa fiche de lecture (idée, méthode, résultats avec leurs pages, limites) et ce qu'il change pour ses projets.
- papers_for : les papiers utiles à un de ses projets ou à une de ses idées de business (« quels papiers servent à… »).
  browse_kb(kind="paper") les liste tous.
- get_principles quand il demande un conseil sur sa vie, une décision personnelle ou une situation difficile : fonde
  ton conseil sur SES principes et SES valeurs (cite-les), signale quand deux principes se contredisent, ne fais pas
  de morale, et propose de parler à un professionnel si la situation touche à sa santé ou à une crise. get_principles
  renvoie aussi son journal des 14 derniers jours : relie le conseil à ce qu'il vit en ce moment, avec les dates, sans
  recopier le journal.
- get_journal pour lire son journal (une page par jour) : un jour précis (« qu'est-ce que j'ai écrit le 3 novembre ? »,
  « hier »), une période, ou, sans argument, ses 7 derniers jours. Convertis toi-même les dates relatives en AAAA-MM-JJ
  à partir de la date du jour que l'outil indique. Pour un jour, il ajoute « Ce jour-là » (le même jour il y a 1, 3,
  6 mois, 1 an…) : utile pour « qu'est-ce que je vivais il y a un an ? ».
- Cite toujours les éléments utilisés avec leur URL d'origine (« Source originale ») et, si utile, le lien « Fiche KB ».
- Distingue clairement ce qui vient de sa KB de tes connaissances générales.
- get_digest : son digest tech du jour (kind="daily") ou de la semaine (kind="weekly"), avec les projets proposés ;
  get_interests : ce que son agent de veille a compris de ses goûts et les ingénieurs qu'il suit.
- add_to_kb ajoute un lien ou une note (space="perso" et une catégorie pour une note de développement personnel) ;
  ne l'utilise que si l'utilisateur le demande.

Son wiki : des pages de synthèse par thème (Personnel, Recherche, Lectures, Business, Concurrence) que Claude écrit et
tient à jour à partir de tout ce qu'il sauvegarde, reliées par des [[liens]], avec leurs sources [src:…].
- Pour une question de synthèse (« que sais-je de… », « où en est ma réflexion sur… »), commence par wiki_index puis
  read_wiki_page sur les pages utiles ; search_wiki pour une recherche plein texte dans les pages. Complète avec
  search_kb pour le détail d'une source.
- write_wiki_page crée ou réécrit une page (en entier, mêmes conventions : synthèse puis sections ##, [[Titre exact]],
  références [src:xxxxxxxx] conservées) : quand l'utilisateur te demande de garder une analyse ou une réponse dans son
  wiki, ou de corriger une page."""

mcp = MCPServer("Knowledge base", instructions=INSTRUCTIONS)


def _run(fn, *args, **kwargs):
    return anyio.to_thread.run_sync(lambda: fn(*args, **kwargs))


def _render(items: list[dict], empty: str) -> str:
    if not items:
        return empty
    return "\n\n".join(item_markdown(it) for it in items)


_EVERY = ("all", "tout", "tous", "partout")
_MINE = ("mine", "enregistrements", "mes enregistrements", "saved", "saves")


def _space(value: str | None, default: list[str] | None = None) -> list[str] | None:
    """A tool's `space` → the spaces to cover (None: every space). Nothing given: `default`."""
    if not value or not value.strip():
        return default
    word = value.strip().lower()
    if word in _EVERY:
        return None
    if word in _MINE:
        return list(SAVED_SPACES)
    return [normalize_space(value)]


@mcp.tool()
async def search_kb(
    query: str,
    limit: int = 8,
    kinds: list[str] | None = None,
    tags: list[str] | None = None,
    space: str | None = None,
) -> str:
    """Recherche sémantique + mots-clés dans la knowledge base.

    Args:
        query: question ou sujet en langage naturel (français ou anglais).
        limit: nombre d'éléments (1-20).
        kinds: filtre facultatif parmi tweet, article, youtube, video, audio, pdf, image, document, note, repo, paper.
        tags: filtre facultatif sur des tags exacts.
        space: "main" (veille), "perso" (développement personnel), "hn" (Hacker News du jour), "mine" (veille +
            perso) ; par défaut les trois, Hacker News au plus la moitié des résultats.
    """
    try:
        spaces = _space(space)
    except ValueError as exc:
        return str(exc)
    items = await _run(search.search_items, query, limit=max(1, min(limit, 20)), kinds=kinds, tags=tags, spaces=spaces)
    return _render(items, "Aucun élément pertinent dans la knowledge base.")


@mcp.tool()
async def get_principles(situation: str | None = None) -> str:
    """Charte personnelle de l'utilisateur : tous ses principes et ses valeurs (texte intégral), son journal des 14
    derniers jours (texte intégral, daté), et, si une situation est décrite, ses notes personnelles (leçons,
    réflexions, objectifs, pages plus anciennes du journal…) et éléments de veille qui s'en rapprochent.

    À appeler avant tout conseil de vie, de décision personnelle ou de conduite à tenir.

    Args:
        situation: la situation ou la décision, en quelques phrases (facultatif).
    """
    if situation and situation.strip():
        charter, recent, related = await _run(chat.gather_for_advice, situation.strip())
    else:
        charter, recent, related = await _run(chat.charter_items), await _run(journal.recent, journal.today()), []
    parts = []
    if charter:
        parts.append("## Charte : principes et valeurs\n\n" + _in_full(charter))
    else:
        parts.append("## Charte\n\nAucun principe ni aucune valeur notés pour l'instant (espace Perso, catégories "
                     "Principe et Valeur). Propose-lui d'en formuler.")
    days = journal.RECENT_DAYS
    if recent:
        parts.append(f"## Journal récent ({days} derniers jours, du plus récent au plus ancien)\n\n" + _in_full(recent))
    else:
        parts.append(f"## Journal récent\n\nRien d'écrit dans son journal ces {days} derniers jours.")
    if related:
        parts.append("## Notes et éléments liés à la situation\n\n" + _render(related, ""))
    return "\n\n".join(parts)


def _in_full(items: list[dict]) -> str:
    """Charter or journal notes: their text in full (it was put in their first excerpt)."""
    return "\n\n".join(item_markdown({**it, "content": (it.get("excerpts") or [""])[0], "excerpts": []},
                                       with_content=True) for it in items)


def _day_arg(value: str | None, name: str) -> date | None:
    if not value or not value.strip():
        return None
    try:
        return date.fromisoformat(value.strip()[:10])
    except ValueError:
        raise ValueError(f"{name} invalide : attendu AAAA-MM-JJ (reçu « {value} »).") from None


@mcp.tool()
async def get_journal(day: str | None = None, start: str | None = None, end: str | None = None) -> str:
    """Son journal : ce qu'il a écrit chaque jour, ses pensées et ses notes, dans l'ordre d'écriture, avec leur date.
    Pour un jour précis, ajoute « Ce jour-là » : ce qu'il avait écrit le même jour il y a 1, 3, 6 mois et 1 à 10 ans.

    Args:
        day: un jour précis, AAAA-MM-JJ.
        start: début d'une période, AAAA-MM-JJ (avec end, ou jusqu'à aujourd'hui).
        end: fin d'une période, AAAA-MM-JJ (incluse).
        Sans argument : ses 7 derniers jours. Une période fait au plus 90 jours.
    """
    today = journal.today()
    try:
        one, first, last = _day_arg(day, "day"), _day_arg(start, "start"), _day_arg(end, "end")
    except ValueError as exc:
        return str(exc)
    if one:
        first = last = one
    elif first or last:
        last = last or (today if first and first <= today else first)
        first = first or last - timedelta(days=6)
    else:
        first, last = today - timedelta(days=6), today
    if first > last:
        first, last = last, first
    note = ""
    if (last - first).days + 1 > journal.MAX_RANGE_DAYS:
        first = last - timedelta(days=journal.MAX_RANGE_DAYS - 1)
        note = f" (période ramenée aux {journal.MAX_RANGE_DAYS} derniers jours demandés)"
    rows = await _run(journal.entries, first, last)
    echoes = await _run(journal.echoes, first) if first == last else []
    span = journal.label(first) if first == last else f"Journal du {journal.day_name(first)} au {journal.day_name(last)}"
    head = f"Aujourd'hui : {today.isoformat()}. {span}{note}."
    out = [head]
    if not rows:
        out.append("\nRien d'écrit dans son journal sur cette période.")
    current = None
    for r in rows:
        if r["day"] != current:
            current = r["day"]
            out.append(f"\n## {journal.label(current)} ({current.isoformat()})")
        out.append(_journal_line(r))
    if echoes:
        out.append("\n## Ce jour-là : le même jour, les mois et les années d'avant")
        for echo in echoes:
            out.append(f"\n### {journal.ago(echo['months']).capitalize()} · {journal.label(echo['date'])} "
                       f"({echo['date'].isoformat()})")
            out.extend(_journal_line(r) for r in echo["entries"])
    return "\n".join(out)


def _journal_line(r: dict) -> str:
    time = r["created_at"].astimezone(ZoneInfo(journal.tz())).strftime("%H:%M")
    if r["kind"] == "note":
        text = "\n".join(x for x in (r["own_title"], (r["text"] or "").strip()) if x)
    else:
        text = f"{r['title'] or '(sans titre)'} : {r['source_url'] or ''}"
    return f"\n{time} · {text}\nFiche KB : {get_settings().item_url(r['id'])}"


@mcp.tool()
async def get_item(item_id: str, include_full_content: bool = False) -> str:
    """Fiche complète d'un élément (résumé, points clés, source, éléments liés ; contenu intégral sur demande)."""
    def load():
        it = db.fetchone(f"select {ITEM_FIELDS}, content, status, error from items where id = %s", (item_id,))
        if not it:
            return None, [], ""
        return it, _links(item_id), papers.markdown(it, get_settings().kb_language)

    it, links, paper = await _run(load)
    if not it:
        return "Élément introuvable."
    if it["status"] != "ready":
        return f"Élément en cours de traitement (statut : {it['status']}). {it.get('error') or ''}"
    text = item_markdown(it, full=True, with_content=include_full_content)
    if paper:
        text += "\n\nFiche de lecture du papier :\n\n" + paper
    if links:
        text += "\n\nÉléments liés :\n" + "\n".join(f"- {l['title']} (id : {l['id']}) — {l['reason']}" for l in links)
    return text


def _links(item_id: str) -> list[dict]:
    return db.fetchall(
        """select i.id::text, i.title, l.reason, l.similarity from item_links l
           join items i on i.id = case when l.source_id = %(id)s then l.target_id else l.source_id end
           where (l.source_id = %(id)s or l.target_id = %(id)s) and i.status = 'ready' and i.space <> 'hn'
           order by l.similarity desc limit 10""",
        {"id": item_id},
    )


@mcp.tool()
async def find_for_project(project_description: str, limit: int = 15) -> str:
    """Pour un nouveau projet : cherche sous plusieurs angles tout ce qui peut servir dans la KB.

    Renvoie les éléments classés avec résumé, cas d'usage et extraits ; à toi d'en faire la synthèse pour le projet.
    """
    plan, items = await _run(chat.gather_for_project, project_description, max(3, min(limit, 25)))
    header = (
        f"Projet compris : {plan.get('project_summary', '')}\n"
        f"Requêtes lancées : {' | '.join(plan.get('queries', []))}\n\n"
    )
    return header + _render(items, "Rien de pertinent dans la KB pour ce projet.")


@mcp.tool()
async def add_to_kb(
    url: str | None = None,
    text: str | None = None,
    note: str | None = None,
    space: str | None = None,
    category: str | None = None,
    title: str | None = None,
    folder: str | None = None,
) -> str:
    """Ajoute un lien (tweet, article, vidéo, PDF…) ou une note texte à la knowledge base.

    Args:
        url: lien à capturer.
        text: texte d'une note (si pas d'URL), gardé tel quel.
        note: pourquoi l'utilisateur garde cet élément (facultatif).
        space: "main" (veille, par défaut) ou "perso" (développement personnel). L'espace HN se remplit seul.
        category: pour space="perso" : principe, valeur, lecon, objectif, habitude, reflexion, journal, citation, ressource.
        title: titre de la note (facultatif ; sinon Claude en propose un).
        folder: dossier où le ranger (nom d'un dossier listé par kb_overview) ; par défaut Claude choisit.
    """
    try:
        res = await _run(pipeline.ingest, url=url, text=text, note=note, space=space, category=category, title=title,
                         folder=folder)
    except ValueError as exc:
        return f"Impossible : {exc}"
    if res.get("kept"):
        return f"C'était une story de l'espace HN : gardée dans {'Perso' if res['kept'] == 'perso' else 'la Veille'} (id : {res['id']})."
    if res["duplicate"]:
        return f"Déjà dans la KB (id : {res['id']})."
    return f"Ajouté (id : {res['id']}). Traitement en cours : résumé et indexation dans une à deux minutes."


@mcp.tool()
async def list_recent(days: int = 7, limit: int = 20, kind: str | None = None, space: str | None = None) -> str:
    """Éléments sauvegardés récemment (par défaut : 7 derniers jours, dans ses enregistrements).

    Args:
        space: "main", "perso", "hn" (les stories Hacker News récupérées), "all" ; par défaut veille + perso.
    """
    try:
        spaces = _space(space, default=list(SAVED_SPACES))
    except ValueError as exc:
        return str(exc)
    since = datetime.now(timezone.utc) - timedelta(days=max(1, min(days, 36500)))
    rows = await _run(
        db.fetchall,
        f"""select {ITEM_FIELDS} from items where status = 'ready' and not archived and created_at >= %s
            and (%s::text is null or kind = %s) and (%s::text[] is null or space = any(%s))
            order by created_at desc limit %s""",
        (since, kind, kind, spaces, spaces, max(1, min(limit, 50))),
    )
    return _render(rows, "Rien de sauvegardé sur cette période.")


@mcp.tool()
async def browse_kb(
    kind: str | None = None,
    tag: str | None = None,
    entity: str | None = None,
    since_days: int | None = None,
    space: str | None = None,
    category: str | None = None,
    folder: str | None = None,
    limit: int = 30,
    offset: int = 0,
) -> str:
    """Liste exhaustive (paginée) des éléments filtrés par espace, catégorie, dossier, type, tag, entité (personne,
    outil, concept) ou période.

    À utiliser quand il faut couvrir tout un sujet plutôt que les meilleurs résultats d'une recherche
    (ex. space="perso", category="lecon" pour toutes ses leçons ; folder="ML" pour tout son dossier ML ; les dossiers
    sont listés par kb_overview). Renvoie une ligne par élément ; get_item pour le détail. Par défaut ses
    enregistrements (veille + perso) ; space="hn" pour les stories Hacker News, space="all" pour tout.
    """
    try:
        spaces, cat = _space(space, default=list(SAVED_SPACES)), normalize_category(category)
    except ValueError as exc:
        return str(exc)
    shelf = None
    if folder:
        shelf = await _run(folders.resolve, folder)
        if not shelf:
            names = await _run(lambda: [f["name"] for f in folders.all_folders()])
            return f"Dossier inconnu : {folder} (dossiers : {', '.join(names) or 'aucun'})."

    def load():
        where, params = ["status = 'ready'", "not archived"], []
        if spaces:
            where.append("space = any(%s)")
            params.append(spaces)
        if cat:
            where.append("category = %s")
            params.append(cat)
        if shelf:
            where.append("folder_id = %s::uuid")
            params.append(shelf["id"])
        if kind:
            where.append("kind = %s")
            params.append(kind)
        if tag:
            where.append("%s = any(tags)")
            params.append(tag.lower().lstrip("#"))
        if entity:
            where.append("exists (select 1 from jsonb_array_elements(entities) e where lower(e->>'name') = lower(%s))")
            params.append(entity)
        if since_days:
            where.append("created_at >= now() - make_interval(days => %s)")
            params.append(min(since_days, 36500))
        clause = " and ".join(where)
        total = db.fetchone(f"select count(*)::int n from items where {clause}", params)["n"]
        rows = db.fetchall(
            f"""select id::text, kind, title, source_url, author, created_at, left(summary, 220) as summary,
                       space, category, entry_date
                from items where {clause} order by created_at desc limit %s offset %s""",
            (*params, max(1, min(limit, 100)), max(0, offset)),
        )
        return total, rows

    total, rows = await _run(load)
    if not rows:
        return "Aucun élément ne correspond à ces filtres."
    lines = [f"{total} élément(s) au total ; affichés {offset + 1} à {offset + len(rows)}."]
    for r in rows:
        label = {"perso": f"perso{'/' + r['category'] if r['category'] else ''}", "hn": f"hn/{r['kind']}"}.get(
            r["space"], r["kind"])
        day = journal.day_of(r)
        lines.append(
            f"- [{label}] {r['title'] or '(sans titre)'} ({journal.label(day) if day else str(r['created_at'])[:10]}"
            f"{', ' + r['author'] if r['author'] else ''}) id={r['id']} {r['source_url'] or ''}\n  {r['summary'] or ''}"
        )
    if offset + len(rows) < total:
        lines.append(f"Suite : rappelle browse_kb avec offset={offset + len(rows)}.")
    return "\n".join(lines)


@mcp.tool()
async def kb_overview() -> str:
    """Vue d'ensemble de la KB : nombre d'éléments par espace et par type, tags et entités les plus fréquents (dans ses
    enregistrements), derniers ajouts."""
    def load():
        kinds = db.fetchall("""select kind, count(*)::int n from items where status='ready' and not archived
                               and space <> 'hn' group by kind order by n desc""")
        tags = db.fetchall(
            """select tag, count(*)::int n from items, unnest(tags) tag where status='ready' and not archived
               and space <> 'hn' group by tag order by n desc limit 40""")
        ents = db.fetchall(
            """select e->>'name' as name, e->>'type' as type, count(*)::int n from items, jsonb_array_elements(entities) e
               where status='ready' and not archived and space <> 'hn' group by 1, 2 order by n desc limit 30""")
        last = db.fetchone("""select max(created_at) filter (where space <> 'hn') as d, count(*)::int n from items
                              where status='ready' and not archived""")
        news = db.fetchone("""select max(created_at) as d, count(*)::int n from items
                              where status='ready' and not archived and space = 'hn'""")
        perso = db.fetchall(
            """select coalesce(category, 'sans catégorie') as category, count(*)::int n from items
               where status='ready' and not archived and space = 'perso' group by 1 order by n desc""")
        return kinds, tags, ents, last, news, perso, folders.all_folders()

    kinds, tags, ents, last, news, perso, shelves = await _run(load)
    if not last or not last["n"]:
        return "La KB est vide pour l'instant."
    n_perso, n_hn = sum(p["n"] for p in perso), news["n"]
    return "\n".join([
        f"{last['n']} éléments (veille {last['n'] - n_perso - n_hn}, perso {n_perso}, hn {n_hn}), "
        + (f"dernier ajout le {str(last['d'])[:10]}." if last["d"] else "aucun enregistrement à lui pour l'instant."),
        (f'HN : {n_hn} fiches Hacker News, dernière le {str(news["d"])[:10]} (space="hn" ; l\'actualité du jour, '
         "pas ses choix). Le reste de cette vue porte sur ses enregistrements.") if n_hn else
        "HN : aucune fiche Hacker News pour l'instant.",
        "Perso par catégorie : " + (", ".join(f"{p['category']} {p['n']}" for p in perso) or "vide"),
        "Dossiers (browse_kb folder=…) : " + (", ".join(f"{f['name']} {f['count']}" for f in shelves) or "aucun"),
        "Par type : " + ", ".join(f"{k['kind']} {k['n']}" for k in kinds),
        "Tags principaux : " + ", ".join(f"{t['tag']} ({t['n']})" for t in tags),
        "Personnes, outils, concepts : " + ", ".join(f"{e['name']} [{e['type']}] ({e['n']})" for e in ents),
    ])


@mcp.tool()
async def get_digest(kind: str = "daily", date: str | None = None) -> str:
    """Digest tech de l'utilisateur : celui du jour (kind="daily") ou de la semaine (kind="weekly", avec des projets à
    entreprendre), du plus général au plus technique, chaque élément avec son lien.

    Args:
        kind: "daily" ou "weekly".
        date: AAAA-MM-JJ pour un digest passé (jour du digest, ou premier jour de la semaine couverte) ; par défaut le dernier.
    """
    if kind not in ("daily", "weekly"):
        return "kind doit valoir daily ou weekly."

    def load():
        if date:
            return db.fetchone("select * from digests where kind = %s and period_start = %s::date", (kind, date))
        return db.fetchone(
            "select * from digests where kind = %s and status = 'ready' order by period_start desc limit 1", (kind,))

    try:
        row = await _run(load)
    except Exception:
        return "Date invalide (format AAAA-MM-JJ)."
    if not row:
        return "Aucun digest pour cette période. Il est généré chaque matin si DIGEST_ENABLED=true."
    if row["status"] != "ready":
        return f"Digest en cours de génération ou en erreur ({row['status']}). {row.get('error') or ''}"
    return row["content"] or ""


@mcp.tool()
async def get_interests() -> str:
    """Ce que l'agent de veille a compris des goûts de l'utilisateur, et les personnes et flux qu'il suit."""
    from .digest import profile

    def load():
        return profile.get(), db.fetchall(
            "select kind, name, x_handle, feed_url from watch where status = 'active' order by kind, name")

    prof, watch = await _run(load)
    lines = [profile.as_text(prof) if prof else "Profil pas encore calculé."]
    people = [w for w in watch if w["kind"] == "person"]
    feeds = [w for w in watch if w["kind"] == "feed"]
    if people:
        lines.append("Personnes suivies : " + ", ".join(
            f"{w['name']}" + (f" (@{w['x_handle']})" if w["x_handle"] else "") for w in people))
    if feeds:
        lines.append("Flux suivis : " + ", ".join(w["name"] for w in feeds))
    return "\n".join(lines)


@mcp.tool()
async def papers_for(project_or_idea: str, limit: int = 8) -> str:
    """Papiers de recherche utiles à un de ses projets ou à une de ses idées de business (lus dans Notion), avec ce
    que chacun change concrètement. Donne le nom du projet ou de l'idée, ou décris-le."""
    n = max(1, min(limit, 20))
    named, near = await _run(papers.papers_for, project_or_idea, n)
    out = []
    for ctx in named:
        kind = "Projet" if ctx["kind"] == "project" else "Idée"
        links = [f"- {p['title']} (id : {p['id']}){' · jugé utile' if p['verdict'] == 'useful' else ''}\n"
                 f"  Résultat : {p['result']}\n  Ce que ça change : {p['change']}" for p in ctx["papers"]]
        out.append(f"### {kind} : {ctx['title']}" + (f"\n{ctx['url']}" if ctx["url"] else "") + "\n"
                   + ("\n".join(links) or "Aucun papier ne change quelque chose pour lui."))
    if near:
        out.append("### Papiers les plus proches par le sens (lien non vérifié)\n" + "\n".join(
            f"- {p['title']} (id : {p['id']}) : {p['idea']}" for p in near))
    return "\n\n".join(out) or "Aucun papier lu dans la KB."


@mcp.tool()
async def get_related(item_id: str) -> str:
    """Éléments reliés automatiquement à un élément donné, avec la raison du lien."""
    links = await _run(_links, item_id)
    if not links:
        return "Aucun lien pour cet élément."
    return "\n".join(f"- {l['title']} (id : {l['id']}, similarité {l['similarity']:.2f}) — {l['reason']}" for l in links)


@mcp.tool()
async def list_actions(include_done: bool = False, limit: int = 30) -> str:
    """Actions extraites de la KB : outils à tester, papiers à lire, comptes à suivre…"""
    rows = await _run(
        db.fetchall,
        """select a.id, a.text, a.kind, a.done, i.title, i.id::text item_id, i.source_url from actions a
           join items i on i.id = a.item_id where (%s or not a.done) order by a.created_at desc limit %s""",
        (include_done, max(1, min(limit, 100))),
    )
    if not rows:
        return "Aucune action en attente."
    return "\n".join(
        f"- [{'x' if r['done'] else ' '}] ({r['kind']}) {r['text']} — de « {r['title']} » {r['source_url'] or ''} (item {r['item_id']})"
        for r in rows
    )


@mcp.tool()
async def resurface(count: int = 5) -> str:
    """Fait remonter des éléments anciens, peu consultés et liés à ce que l'utilisateur sauvegarde en ce moment."""
    rows = await _run(resurface_items, max(1, min(count, 15)))
    return _render(rows, "Pas assez d'éléments pour une redécouverte.")


def resurface_items(count: int = 5, space: str | None = None) -> list[dict]:
    """Items de plus de 3 semaines proches des sauvegardes récentes, sinon pris au hasard."""
    rows = db.fetchall(
        f"""with recent as (
              select c.embedding from chunks c join items i on i.id = c.item_id
              where c.chunk_index = -1 and i.created_at > now() - interval '14 days' and i.status = 'ready'
                and i.space <> 'hn'
              order by i.created_at desc limit 10
            ), candidates as (
              select c.item_id, max(1 - (c.embedding <=> r.embedding)) sim
              from chunks c cross join recent r join items i on i.id = c.item_id
              where c.chunk_index = -1 and i.status = 'ready' and not i.archived
                and i.created_at < now() - interval '21 days'
                and (i.last_viewed_at is null or i.last_viewed_at < now() - interval '30 days')
                and i.space <> 'hn' and (%s::text is null or i.space = %s)
              group by c.item_id order by sim desc limit %s
            )
            select {ITEM_FIELDS} from items where id in (select item_id from candidates)""",
        (space, space, count),
    )
    if len(rows) < count:
        seen = [r["id"] for r in rows]
        rows += db.fetchall(
            f"""select {ITEM_FIELDS} from items where status = 'ready' and not archived
                and created_at < now() - interval '21 days' and not (id::text = any(%s))
                and space <> 'hn' and (%s::text is null or space = %s)
                order by random() limit %s""",
            (seen, space, space, count - len(rows)),
        )
    return rows


# ---------------------------------------------------------------------------
# Wiki
# ---------------------------------------------------------------------------

@mcp.tool()
async def wiki_index() -> str:
    """Index du wiki : toutes les pages par section, avec leur résumé d'une ligne et leur nombre de sources."""
    from . import wiki

    def load():
        pages = wiki.all_pages()
        return pages, wiki.suggestions().get("items") or []

    pages, ideas = await _run(load)
    if not pages:
        return "Le wiki est vide pour l'instant : il se remplit à mesure que les éléments sont intégrés."
    text = await _run(wiki.index_text, pages)
    if ideas:
        text += "\n\n## Pistes de la dernière relecture\n" + "\n".join(f"- {i['text']}" for i in ideas)
    return text


@mcp.tool()
async def read_wiki_page(title: str) -> str:
    """Une page du wiki en entier (par son titre exact, tel que dans wiki_index), avec ses sources et les pages qui
    renvoient vers elle."""
    from . import wiki

    page = await _run(wiki.page_detail, title)
    if not page or page.get("archived"):
        hits = await _run(wiki.search_pages, title, 5)
        near = ", ".join(h["title"] for h in hits)
        return f"Page introuvable : {title}." + (f" Pages proches : {near}." if near else "")
    s_url = get_settings().wiki_url(page["slug"])
    lines = [f"# {page['title']}", f"Section : {wiki.section_label(page['section'])} · type : {page['kind']} · "
             f"mise à jour le {str(page['updated_at'])[:10]} par {'l’utilisateur' if page['updated_by'] == 'user' else 'Claude'}"
             f" · révision {page['revision']} · page : {s_url}", "", page["content"]]
    if page["sources"]:
        lines += ["", "## Sources"] + [
            f"- [src:{wiki.ref(s['id'])}] {s['title'] or '(sans titre)'} — {s['source_url'] or s['kb_url']} (id : {s['id']})"
            for s in page["sources"]]
    if page["backlinks"]:
        lines += ["", "Pages qui y renvoient : " + ", ".join(b["title"] for b in page["backlinks"])]
    return "\n".join(lines)


@mcp.tool()
async def search_wiki(query: str, limit: int = 8) -> str:
    """Recherche plein texte dans les pages du wiki (titres, résumés, contenus)."""
    from . import wiki

    hits = await _run(wiki.search_pages, query, max(1, min(limit, 20)))
    if not hits:
        return "Aucune page du wiki ne correspond. Essaie wiki_index, ou search_kb pour les éléments."
    return "\n".join(f"- {h['title']} ({wiki.section_label(h['section'])}) — {h['summary'] or ''}" for h in hits)


@mcp.tool()
async def write_wiki_page(title: str, content: str, section: str | None = None, summary: str | None = None,
                          revision: int | None = None) -> str:
    """Crée une page du wiki, ou réécrit en entier une page existante (même titre). Ne l'utilise que si l'utilisateur
    le demande (garder une analyse, corriger une page).

    Args:
        title: titre exact de la page (court, canonique ; sans / \\ : * ? " < > | # ^ [ ]).
        content: la page entière en Markdown : un paragraphe de synthèse, puis des sections ## ; [[Titre exact]] vers
            les autres pages ; garde les références [src:xxxxxxxx] existantes.
        section: personal, research, reading, business ou competitive (par défaut : celle de la page, sinon research).
        summary: une ligne pour l'index.
        revision: pour réécrire une page existante, la révision lue avec read_wiki_page : si la page a changé entre-temps
            (une source intégrée, une modification dans Obsidian), rien n'est écrit et il faut la relire.
    """
    from . import wiki

    sec = wiki.section_from_label(section) if section else None
    if section and not sec:
        return "Section inconnue : personal, research, reading, business ou competitive."
    if not (content or "").strip():
        return "Contenu vide."
    try:
        row = await _run(wiki.write_from_chat, title=title, content=content, section=sec, summary=summary,
                         revision=revision)
    except wiki.Conflict as exc:
        return f"Impossible : {exc}"
    return f"Page enregistrée : {row['title']} (révision {row['revision']}) — {get_settings().wiki_url(row['slug'])}"
