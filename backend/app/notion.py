"""Copie automatique de la KB dans une base Notion : une sauvegarde lisible hors de Supabase, et un export prêt à l'emploi.

L'app reste la source de vérité : chaque élément a une page dans la base Notion, réécrite quand l'élément change
(une retouche faite directement dans Notion est écrasée à la modification suivante). Facultatif : sans NOTION_TOKEN
ni NOTION_PARENT_PAGE_ID, rien ne se passe.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import httpx

from . import db, journal, locales, papers
from .config import get_settings

log = logging.getLogger(__name__)

API = "https://api.notion.com/v1"
VERSION = "2026-03-11"
MIN_INTERVAL = 0.35        # Notion accepte ~3 requêtes/s en moyenne par intégration
BATCH = 100                # éléments copiés par passe
SWEEP_EVERY = 600          # secondes entre deux passes quand rien ne réveille la synchro
MAX_BODY = 60_000          # caractères de contenu copiés pour un élément capturé (une note est copiée en entier)
SHORT_BODY = 8_000         # repli si Notion refuse un contenu trop long ou trop complexe
STATE_KEY = "notion"
JOURNAL_KEY = "notion_journal"    # kb_settings: {"days": {"2026-11-21": {"page": <page id>, "hash": <its notes>}}}
LIVE = "(status = 'ready' or (status = 'error' and kind = 'note' and input_text is not null))"
IS_JOURNAL = "(space = 'perso' and category = 'journal')"   # copied as days in the Journal database, not as cards

wake_event = threading.Event()
_pass_lock = threading.Lock()
_syncer: Syncer | None = None


class NotionError(Exception):
    def __init__(self, status: int, code: str | None, message: str):
        super().__init__(f"Notion {status} {code or ''} : {message}".replace("  ", " "))
        self.status, self.code = status, code


class DataSourceGone(NotionError):
    """La base Notion a été supprimée, ou l'intégration n'y a plus accès."""


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

_PAGE_ID = re.compile(r"(?<![0-9a-f])([0-9a-f]{32}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(?![0-9a-f])", re.I)


def parent_page_id() -> str | None:
    return page_id_of(get_settings().notion_parent_page_id)


def page_id_of(link: str | None) -> str | None:
    """Accepte l'ID de la page (ou de la base) ou son URL (https://www.notion.so/Ma-page-1a2b…?pvs=4)."""
    raw = (link or "").strip().split("?")[0].split("#")[0]
    found = _PAGE_ID.findall(raw)
    if not found:
        return None
    h = found[-1].replace("-", "").lower()
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"


def enabled() -> bool:
    return bool(get_settings().notion_token and parent_page_id())


def wake() -> None:
    if enabled():
        wake_event.set()


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

_client: httpx.Client | None = None
_throttle = threading.Lock()
_last_call = 0.0
_sleep = time.sleep   # remplacé dans les tests


def _http() -> httpx.Client:
    global _client
    if _client is None:
        _client = httpx.Client(base_url=API, timeout=60)
    return _client


def _request(method: str, path: str, body: dict | None = None) -> dict:
    global _last_call
    headers = {"Authorization": f"Bearer {get_settings().notion_token}", "Notion-Version": VERSION}
    status, message = 0, "Notion ne répond pas"
    for attempt in range(6):
        with _throttle:
            delay = _last_call + MIN_INTERVAL - time.monotonic()
            if delay > 0:
                _sleep(delay)
            _last_call = time.monotonic()
        try:
            r = _http().request(method, path, json=body, headers=headers)
        except httpx.TransportError as exc:
            status, message = 0, str(exc)
            _sleep(min(30, 2 ** attempt))
            continue
        if r.status_code in (409, 429) or r.status_code >= 500:
            status, message = r.status_code, r.text[:300]
            try:
                wait = float(r.headers.get("retry-after") or 2 ** attempt)
            except ValueError:
                wait = 2 ** attempt
            _sleep(min(60, wait))
            continue
        if r.status_code >= 400:
            try:
                data = r.json()
            except ValueError:
                data = {}
            raise NotionError(r.status_code, data.get("code"), data.get("message") or r.text[:300])
        return r.json() if r.content else {}
    raise NotionError(status, "unavailable", message)


# ---------------------------------------------------------------------------
# État (identifiants de la base créée, dernière synchro) dans la table kb_settings
# ---------------------------------------------------------------------------

def get_state() -> dict:
    row = db.fetchone("select value from kb_settings where key = %s", (STATE_KEY,))
    return dict(row["value"]) if row else {}


def _save_state(**changes) -> dict:
    row = db.fetchone(
        """insert into kb_settings (key, value) values (%s, %s)
           on conflict (key) do update set value = kb_settings.value || excluded.value, updated_at = now()
           returning value""",
        (STATE_KEY, db.jsonb(changes)),
    )
    return dict(row["value"])


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _forget_pages() -> None:
    """Nouvelle base Notion : toutes les pages seront recréées."""
    db.execute("update items set notion_page_id = null, notion_synced_at = null "
               "where notion_page_id is not null or notion_synced_at is not null")
    db.execute("delete from notion_trash")


def _journal_state() -> dict:
    row = db.fetchone("select value from kb_settings where key = %s", (JOURNAL_KEY,))
    return dict(row["value"]) if row else {"days": {}}


def _save_journal_state(value: dict) -> None:
    db.execute("""insert into kb_settings (key, value) values (%s, %s)
                  on conflict (key) do update set value = excluded.value, updated_at = now()""",
               (JOURNAL_KEY, db.jsonb(value)))


# ---------------------------------------------------------------------------
# Base et pages
# ---------------------------------------------------------------------------

def language() -> str:
    """Language of the copy, chosen in the app's Settings (default: KB_LANGUAGE)."""
    return locales.normalize(get_state().get("language"))


def set_language(lang: str) -> dict:
    """A new language means a new database, with its columns in that language: everything is copied again there
    (the old database stays in Notion, untouched)."""
    if lang not in locales.available():
        raise ValueError(f"Langue non disponible : {lang} (au choix : {', '.join(locales.available())})")
    _save_state(language=lang)
    if lang != (get_state().get("db_language") or "fr"):
        db.execute("update items set notion_synced_at = null where notion_synced_at is not null")
    wake_event.set()
    return status()


def _schema(lang: str = "fr") -> dict:
    def select(names) -> dict:
        return {"type": "select", "select": {"options": [{"name": n} for n in names]}}

    p = locales.notion_props(lang)
    return {
        p["name"]: {"type": "title", "title": {}},
        p["space"]: select(locales.space_labels(lang).values()),
        p["category"]: select(locales.category_labels(lang).values()),
        p["kind"]: select(locales.kind_labels(lang).values()),
        p["tags"]: {"type": "multi_select", "multi_select": {"options": []}},
        p["summary"]: {"type": "rich_text", "rich_text": {}},
        p["source"]: {"type": "url", "url": {}},
        p["author"]: {"type": "rich_text", "rich_text": {}},
        p["published"]: {"type": "date", "date": {}},
        p["added"]: {"type": "date", "date": {}},
        p["archived"]: {"type": "checkbox", "checkbox": {}},
        p["kb_url"]: {"type": "url", "url": {}},
        p["kb_id"]: {"type": "rich_text", "rich_text": {}},
    }


def ensure_database(lang: str | None = None) -> dict:
    state = get_state()
    parent = parent_page_id()
    lang = lang or language()
    db_lang = state.get("db_language") or "fr"        # databases made before the language choice are in French
    if state.get("data_source_id") and state.get("parent_page_id") == parent and db_lang == lang:
        return state
    if state.get("data_source_id") or state.get("parent_page_id"):
        _forget_pages()
    try:
        created = _request("POST", "/databases", {
            "parent": {"type": "page_id", "page_id": parent},
            "title": [{"type": "text", "text": {"content": "Knowledge base"}}],
            "icon": {"type": "emoji", "emoji": "🗂️"},
            "initial_data_source": {"properties": _schema(lang)},
        })
    except NotionError as exc:
        if exc.status in (403, 404):
            raise NotionError(exc.status, exc.code, "page parente introuvable : donne-la à ta connexion Notion "
                                                    "(menu ··· de la page > Connexions > Ajouter une connexion)") from exc
        raise
    sources = created.get("data_sources") or []
    if not sources:
        raise NotionError(500, "no_data_source", "Notion n'a pas renvoyé de source de données pour la base créée")
    log.info("Base Notion créée : %s", created.get("url"))
    return _save_state(parent_page_id=parent, database_id=created["id"], data_source_id=sources[0]["id"],
                       url=created.get("url"), created_at=_now(), db_language=lang)


def _text(value, limit: int = 2000) -> list[dict]:
    value = str(value or "").strip()
    return [{"type": "text", "text": {"content": value[:limit]}}] if value else []


def _url(value: str | None) -> str | None:
    return value if value and len(value) <= 2000 and value.startswith(("http://", "https://")) else None


def page_properties(it: dict, lang: str = "fr") -> dict:
    """`it` already localized (see upsert_page): only the labels depend on `lang` here."""
    p, kinds, spaces = locales.notion_props(lang), locales.kind_labels(lang), locales.space_labels(lang)
    cat = locales.category_labels(lang).get(it.get("category") or "")
    created = it.get("created_at")
    return {
        p["name"]: {"title": _text(it.get("title") or f"({locales.text(lang)['untitled']})")},
        p["space"]: {"select": {"name": spaces[it.get("space") or "main"]}},
        p["category"]: {"select": {"name": cat} if cat else None},
        p["kind"]: {"select": {"name": kinds[it["kind"]]} if it.get("kind") in kinds else None},
        p["tags"]: {"multi_select": [{"name": str(t).replace(",", " ")[:100]} for t in (it.get("tags") or [])[:30]]},
        p["summary"]: {"rich_text": _text(it.get("summary"))},
        p["source"]: {"url": _url(it.get("source_url"))},
        p["author"]: {"rich_text": _text(it.get("author"), 500)},
        p["published"]: {"date": {"start": str(it["published_at"])[:10]} if it.get("published_at") else None},
        p["added"]: {"date": {"start": created.isoformat() if isinstance(created, datetime) else str(created)}
                     if created else None},
        p["archived"]: {"checkbox": bool(it.get("archived"))},
        p["kb_url"]: {"url": _url(get_settings().item_url(str(it["id"])))},
        p["kb_id"]: {"rich_text": _text(it["id"])},
    }


# Le Markdown de Notion interprète des balises (<page>, <callout>, <mention-…>) : on neutralise les chevrons
_TAG_LIKE = re.compile(r"<(?=[A-Za-z/!])")


def _md(text: str | None) -> str:
    return _TAG_LIKE.sub(r"\\<", (text or "").strip())


def page_markdown(it: dict, max_body: int = MAX_BODY, lang: str = "fr") -> str:
    tx = locales.text(lang)
    colon = " :" if lang == "fr" else ":"
    is_note = it.get("kind") == "note"
    body = (it.get("content") or it.get("input_text") or "").strip()
    fiche: list[str] = []
    if it.get("user_note"):
        fiche.append(f"> **{tx['why']}{colon}** " + _md(it["user_note"]).replace("\n", "\n> "))
    paper = papers.markdown(it, lang) if it.get("kind") == "paper" else ""
    if paper:       # a paper's reading card says more than its summary and key points: it takes their place
        fiche.append(_md(paper))
        by_hand = db.loads(it.get("metadata")) or {}
        it = {**it, **{k: None for k in ("summary", "key_points") if not by_hand.get(f"manual_{k}")}}
    if it.get("summary"):
        fiche += [f"## {tx['summary']}", _md(it["summary"])]
    if it.get("key_points"):
        fiche += [f"## {tx['key_points']}", "\n".join(f"- {_md(p)}" for p in it["key_points"])]
    if it.get("use_cases"):
        fiche += [f"## {tx['use_cases']}", "\n".join(f"- {_md(u)}" for u in it["use_cases"])]
    if it.get("entities"):
        fiche += [f"## {tx['people']}", _md(", ".join(e["name"] for e in it["entities"] if e.get("name")))]
    if is_note:
        # la note de l'utilisateur d'abord, en entier ; la fiche générée ensuite
        parts = [_md(body)] + (["---"] + fiche if fiche else [])
    else:
        parts = fiche
        if body:
            cut = body[:max_body]
            parts += [f"## {tx['content']}", _md(cut)]
            if len(body) > max_body:
                parts.append("*[" + tx["truncated"].format(n=len(body) - max_body) + "]*")
    if it.get("status") == "error":
        parts.append(f"*{tx['not_ready']}*")
    return "\n\n".join(p for p in parts if p) or "*(vide)*"


def _markdown_variants(it: dict, lang: str = "fr") -> list[str]:
    """Contenu complet, puis une version courte si Notion refuse la première (trop longue ou trop complexe)."""
    full = page_markdown(it, lang=lang)
    if it.get("kind") == "note":
        note = (it.get("content") or it.get("input_text") or "").strip()
        short = (_md(note[:SHORT_BODY]) + f"\n\n*[{locales.text(lang)['note_truncated']}]*") if len(note) > SHORT_BODY \
            else page_markdown({**it, "key_points": [], "entities": []}, lang=lang)
    else:
        short = page_markdown(it, max_body=SHORT_BODY, lang=lang)
    return [full] if short == full else [full, short]


def _create_page(state: dict, it: dict, lang: str = "fr") -> str:
    base = {"parent": {"type": "data_source_id", "data_source_id": state["data_source_id"]},
            "properties": page_properties(it, lang)}
    attempts = _markdown_variants(it, lang) + [""]
    for i, md in enumerate(attempts):
        try:
            page = _request("POST", "/pages", {**base, "markdown": md} if md else base)
            return page["id"]
        except NotionError as exc:
            if exc.status == 404:
                raise DataSourceGone(exc.status, exc.code, str(exc)) from exc
            if exc.status != 400 or i == len(attempts) - 1:
                raise
            log.info("Notion refuse le contenu de %s (%s), essai plus court", it["id"], exc)
    raise AssertionError("inaccessible")


def _write_markdown(page_id: str, it: dict, lang: str = "fr") -> None:
    attempts = _markdown_variants(it, lang)
    for i, md in enumerate(attempts):
        try:
            _request("PATCH", f"/pages/{page_id}/markdown",
                     {"type": "replace_content", "replace_content": {"new_str": md}})
            return
        except NotionError as exc:
            if exc.status != 400 or i == len(attempts) - 1:
                raise


def upsert_page(state: dict, it: dict, lang: str = "fr") -> str:
    it = locales.localized(it, lang)
    page_id = it.get("notion_page_id")
    if page_id:
        try:
            _request("PATCH", f"/pages/{page_id}", {"properties": page_properties(it, lang), "in_trash": False})
        except NotionError as exc:
            if exc.status != 404:
                raise
            log.info("Page Notion %s supprimée : recréée", page_id)
        else:
            _write_markdown(page_id, it, lang)
            return page_id
    return _create_page(state, it, lang)


def _trash(page_id: str | None) -> None:
    if not page_id:
        return
    try:
        _request("PATCH", f"/pages/{page_id}", {"in_trash": True})
    except NotionError as exc:
        if exc.status != 404:
            raise


# ---------------------------------------------------------------------------
# Synchronisation
# ---------------------------------------------------------------------------

def sync_pending(limit: int = BATCH) -> dict:
    """Une passe : corbeille des éléments supprimés, puis copie des éléments nouveaux ou modifiés."""
    if not enabled():
        return {"enabled": False, "synced": 0, "trashed": 0, "failed": 0, "remaining": 0}
    with _pass_lock:
        lang = language()
        state = ensure_database(lang)
        spaces = get_settings().notion_space_list

        trashed, last_error = 0, None
        for row in db.fetchall("select page_id from notion_trash order by created_at limit %s", (limit,)):
            try:
                _trash(row["page_id"])
            except NotionError as exc:      # on réessaiera à la passe suivante, sans bloquer la copie
                last_error = f"corbeille de la page {row['page_id']} : {exc}"
                log.warning("Page Notion %s non mise à la corbeille : %s", row["page_id"], exc)
                continue
            db.execute("delete from notion_trash where page_id = %s", (row["page_id"],))
            trashed += 1

        rows = db.fetchall(
            f"""select *, id::text as id from items
                where notion_synced_at is null and {LIVE} and (space = any(%s) or notion_page_id is not null)
                order by created_at limit %s""",
            (spaces, limit),
        )
        synced, failed = 0, 0
        for it in rows:
            try:
                if it["space"] in spaces and not _in_journal(it):
                    page_id = upsert_page(state, it, lang)
                else:                       # espace exclu de la copie (NOTION_SPACES), ou une note du journal, copiée
                    _trash(it["notion_page_id"])    # avec son jour dans la base Journal : la page part à la corbeille
                    page_id = None
            except DataSourceGone:
                log.warning("Base Notion introuvable : elle sera recréée")
                _forget_pages()
                _save_state(data_source_id=None, database_id=None, url=None)
                wake_event.set()
                break
            except NotionError as exc:
                failed += 1
                last_error = f"« {it.get('title') or it['id']} » : {exc}"
                log.warning("Copie Notion impossible pour %s : %s", it["id"], exc)
                continue
            saved = db.fetchone(
                """update items set notion_page_id = %s,
                          notion_synced_at = case when updated_at = %s then now() else null end
                   where id = %s returning id""",
                (page_id, it["updated_at"], it["id"]),
            )
            if not saved and page_id:
                # supprimé dans l'app pendant la copie : sa page ne doit pas rester dans Notion
                db.execute("insert into notion_trash (page_id) values (%s) on conflict do nothing", (page_id,))
                wake_event.set()
            synced += 1

        days_left = 0
        if "perso" in spaces:
            try:
                state, written, days_failed, days_left, error = sync_journal(state, lang, limit)
            except DataSourceGone:
                log.warning("Base Notion Journal introuvable : elle sera recréée")
                _save_state(journal_data_source_id=None, journal_database_id=None, journal_url=None)
                _save_journal_state({"days": {}})
                wake_event.set()
                written, days_failed, error = 0, 0, None
            synced, failed = synced + written, failed + days_failed
            last_error = error or last_error

        remaining = db.fetchone(
            f"select count(*)::int n from items where notion_synced_at is null and {LIVE} and space = any(%s)",
            (spaces,),
        )["n"] + days_left
        _save_state(last_sync_at=_now(), last_error=last_error,
                    last_error_at=_now() if last_error else state.get("last_error_at"))
        return {"enabled": True, "synced": synced, "trashed": trashed, "failed": failed, "remaining": remaining}


def _in_journal(it: dict) -> bool:
    return it.get("space") == "perso" and it.get("category") == "journal"


# ---------------------------------------------------------------------------
# The journal: a database of its own, one page per day written
# ---------------------------------------------------------------------------

def _journal_schema(lang: str) -> dict:
    p = locales.journal_props(lang)
    return {p["name"]: {"type": "title", "title": {}}, p["day"]: {"type": "date", "date": {}},
            p["notes"]: {"type": "number", "number": {"format": "number"}}, p["kb_url"]: {"type": "url", "url": {}}}


def ensure_journal_database(state: dict, lang: str) -> dict:
    """The Journal database, next to the Knowledge base one. A new parent page or language: a new database, every day
    written again there (the old one stays in Notion, untouched)."""
    parent = parent_page_id()
    if (state.get("journal_data_source_id") and state.get("journal_parent_page_id") == parent
            and state.get("journal_language") == lang):
        return state
    _save_journal_state({"days": {}})
    created = _request("POST", "/databases", {
        "parent": {"type": "page_id", "page_id": parent},
        "title": [{"type": "text", "text": {"content": locales.journal_props(lang)["title"]}}],
        "icon": {"type": "emoji", "emoji": "📔"},
        "initial_data_source": {"properties": _journal_schema(lang)},
    })
    sources = created.get("data_sources") or []
    if not sources:
        raise NotionError(500, "no_data_source", "Notion n'a pas renvoyé de source de données pour la base Journal")
    log.info("Base Notion Journal créée : %s", created.get("url"))
    return _save_state(journal_parent_page_id=parent, journal_database_id=created["id"],
                       journal_data_source_id=sources[0]["id"], journal_url=created.get("url"), journal_language=lang)


def _journal_days() -> dict[str, dict]:
    """Every day of the journal, with a fingerprint of its notes: a day whose fingerprint changed is written again."""
    day = journal.day_sql()
    rows = db.fetchall(
        f"""select {day} as day, count(*)::int as n,
                   md5(string_agg(id::text || '@' || updated_at::text, ',' order by created_at, id)) as hash
            from items where {journal.WHERE} group by 1""",
        {"tz": journal.tz()},
    )
    return {r["day"].isoformat(): {"hash": r["hash"], "n": r["n"]} for r in rows}


def _day_entries(day: date) -> list[dict]:
    return db.fetchall(
        f"""select id::text, kind, title, {journal.OWN_TITLE}, coalesce(input_text, content) as text, summary,
                   source_url, created_at
            from items where {journal.WHERE} and {journal.day_sql()} = %(day)s order by created_at, id""",
        {"tz": journal.tz(), "day": day},
    )


def day_markdown(entries: list[dict], max_note: int | None = None, lang: str = "fr") -> str:
    """A day of the journal: each note at its time, the user's words as they are; a link with its title, address and
    summary."""
    tz = ZoneInfo(journal.tz())
    parts = []
    for e in entries:
        time = e["created_at"].astimezone(tz).strftime("%H:%M")
        if e["kind"] == "note":
            text = (e["text"] or "").strip()
            if max_note and len(text) > max_note:
                text = text[:max_note] + f"\n\n*[{locales.text(lang)['note_truncated']}]*"
            own = f" · **{_md(e['own_title'])}**" if e.get("own_title") else ""
            parts.append(f"**{time}**{own}\n\n{_md(text)}")
        else:
            title = _md(e["title"] or f"({locales.text(lang)['untitled']})")
            url = _url(e["source_url"])
            head = f"**{time}** · " + (f"[{title}]({url})" if url else title)
            parts.append(head + (f"\n\n{_md(e['summary'])}" if e.get("summary") else ""))
    return "\n\n---\n\n".join(parts) or "*(vide)*"


def _day_properties(day: date, n: int, lang: str) -> dict:
    p = locales.journal_props(lang)
    return {p["name"]: {"title": _text(locales.day_title(day, lang))}, p["day"]: {"date": {"start": day.isoformat()}},
            p["notes"]: {"number": n}, p["kb_url"]: {"url": _url(get_settings().journal_url(day.isoformat()))}}


def _write_day(state: dict, page_id: str | None, day: date, lang: str) -> str:
    entries = _day_entries(day)
    props = _day_properties(day, len(entries), lang)
    variants = [day_markdown(entries, lang=lang), day_markdown(entries, max_note=SHORT_BODY, lang=lang)]
    if page_id:
        try:
            _request("PATCH", f"/pages/{page_id}", {"properties": props, "in_trash": False})
        except NotionError as exc:
            if exc.status != 404:
                raise
            log.info("Page Notion du journal %s supprimée : recréée", day)
        else:
            for i, md in enumerate(variants):
                try:
                    _request("PATCH", f"/pages/{page_id}/markdown",
                             {"type": "replace_content", "replace_content": {"new_str": md}})
                    return page_id
                except NotionError as exc:
                    if exc.status != 400 or i == len(variants) - 1:
                        raise
    base = {"parent": {"type": "data_source_id", "data_source_id": state["journal_data_source_id"]}, "properties": props}
    for i, md in enumerate(variants):
        try:
            return _request("POST", "/pages", {**base, "markdown": md})["id"]
        except NotionError as exc:
            if exc.status == 404:
                raise DataSourceGone(exc.status, exc.code, str(exc)) from exc
            if exc.status != 400 or i == len(variants) - 1:
                raise
    raise AssertionError("inaccessible")


def sync_journal(state: dict, lang: str, limit: int = BATCH) -> tuple[dict, int, int, int, str | None]:
    """Writes the days whose notes changed, sends the days left empty to the trash.
    Returns (state, days written, days failed, days still to write, last error)."""
    current = _journal_days()
    saved = _journal_state()
    known: dict[str, dict] = saved.get("days") or {}
    if not current and not known:
        return state, 0, 0, 0, None
    state = ensure_journal_database(state, lang)
    known = _journal_state().get("days") or {}          # a new database starts with no day
    gone = [d for d in known if d not in current]
    todo = sorted((d for d, v in current.items() if (known.get(d) or {}).get("hash") != v["hash"]), reverse=True)
    written, failed, error = 0, 0, None
    for d in gone[:limit]:
        try:
            _trash(known[d].get("page"))
        except NotionError as exc:
            failed, error = failed + 1, f"journal du {d} : {exc}"
            continue
        known.pop(d)
        _save_journal_state({"days": known})
    for d in todo[:limit]:
        try:
            page = _write_day(state, (known.get(d) or {}).get("page"), date.fromisoformat(d), lang)
        except DataSourceGone:
            raise
        except NotionError as exc:
            failed, error = failed + 1, f"journal du {d} : {exc}"
            log.warning("Copie Notion du journal du %s impossible : %s", d, exc)
            continue
        known[d] = {"page": page, "hash": current[d]["hash"]}
        _save_journal_state({"days": known})
        written += 1
    left = max(0, len(todo) - limit) + max(0, len(gone) - limit) + failed
    return state, written, failed, left, error


def status() -> dict:
    s = get_settings()
    out: dict = {"configured": enabled(), "spaces": s.notion_space_list, "languages": locales.available(),
                 "language": language()}
    if not out["configured"]:
        out["missing"] = [name for name, ok in (("NOTION_TOKEN", s.notion_token),
                                                ("NOTION_PARENT_PAGE_ID", parent_page_id())) if not ok]
        return out
    state = get_state()
    counts = db.fetchone(
        f"""select count(*) filter (where notion_page_id is not null and notion_synced_at is not null)::int as synced,
                   count(*) filter (where notion_synced_at is null and {LIVE} and space = any(%s))::int as pending
            from items""",
        (s.notion_space_list,),
    )
    out.update(counts)
    out.update({k: state.get(k) for k in ("url", "journal_url", "last_sync_at", "last_error", "last_error_at")})
    out["journal_days"] = len(_journal_state().get("days") or {})
    return out


def _record_error(exc: Exception) -> None:
    try:
        _save_state(last_error=str(exc)[:500], last_error_at=_now())
    except Exception:
        log.warning("État Notion non enregistré", exc_info=True)


def request_sync() -> None:
    """« Synchroniser maintenant » : réveille la synchro du worker, ou lance une passe si aucun worker ne tourne ici."""
    if _syncer is not None and _syncer.alive:
        wake_event.set()
        return
    if get_settings().dev_copy:
        return      # the real KB's Syncer copies the changes (within SWEEP_EVERY): two passes at once would double pages

    def run():
        try:
            while sync_pending()["synced"] >= BATCH:
                pass
        except Exception as exc:
            log.warning("Synchro Notion échouée", exc_info=True)
            _record_error(exc)

    threading.Thread(target=run, name="kb-notion-once", daemon=True).start()


class Syncer:
    """Thread de fond : copie les changements dès qu'on le réveille, et toutes les 10 minutes sinon."""

    def __init__(self):
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self) -> None:
        global _syncer
        _syncer = self
        self._thread = threading.Thread(target=self._loop, name="kb-notion", daemon=True)
        self._thread.start()
        log.info("Copie Notion activée")

    def stop(self) -> None:
        self._stop.set()
        wake_event.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            more = False
            try:
                res = sync_pending()
                more = res["synced"] > 0 and res["remaining"] > 0
            except Exception as exc:
                log.warning("Synchro Notion échouée : %s", exc)
                _record_error(exc)
            if not more:
                wake_event.wait(timeout=SWEEP_EVERY)
                wake_event.clear()
                self._stop.wait(2)   # regroupe les modifications rapprochées
