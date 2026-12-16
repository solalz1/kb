"""Ingestion (mise en file) et traitement complet d'un item."""

from __future__ import annotations

import logging
import re
import threading
import unicodedata
import uuid
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import db, embeddings, folders, llm, notion, papers, storage, urls, wiki
from .chunking import chunk_text
from .config import get_settings
from .extractors import ExtractionError, Extracted, extract_item
from .extractors.web import blocks_servers as web_blocks_servers
from .titles import looks_like_title
from .taxonomy import (KIND_LABELS, category_from_word, category_label, normalize_category, normalize_space,
                       space_from_word)

log = logging.getLogger(__name__)

__all__ = ["KIND_LABELS", "clean_tags", "ingest", "create_note", "process", "fail", "reembed_card"]

# A shared text this long that comes with a link is the page itself (the Safari share sheet attaches the page's text),
# not a snippet: it's kept aside and read when the server can't read the page (see extractors.extract_item).
PAGE_TEXT_MIN = 2000
# A Reddit page's text from Safari can be short (a post without comments); what the Reddit app shares is a link and
# at most its title (300 characters).
REDDIT_PAGE_MIN = 500
# How long an item waits for the page the phone fetches (POST /api/items/<id>/page) before the server tries itself.
PAGE_WAIT_SECONDS = 60
# Reddit gives anything but a browser a bot check: a post shared from the Reddit app is opened in Safari (`x-safari-`
# opens a link there whatever the default browser, on iOS and macOS), and shared from Safari it comes with its text.
SAFARI_MESSAGE = "Reddit ne laisse lire ses posts qu'à un navigateur : partage-le depuis Safari pour l'ajouter."
# nothing goes into the HN space by hand: only the daily run (app/hn.py) fills it
HN_BY_HAND = "L'espace HN se remplit tout seul chaque matin : partage vers la Veille ou Perso"

INGEST_KIND = {"tweet": "tweet", "youtube": "youtube", "paper": "paper", "repo": "repo", "media": "video", "web": "article"}
# Types dont le titre d'origine est fiable (sinon on prend celui proposé par Claude)
KEEP_SOURCE_TITLE = {"article", "youtube", "video", "audio", "paper", "repo", "pdf"}


# ---------------------------------------------------------------------------
# Mise en file
# ---------------------------------------------------------------------------

def _primary_url(text: str | None) -> str | None:
    """Une URL accompagnée d'un court texte (partage depuis une app) compte comme un lien. Un lien seul sur la
    première ligne suivi d'un long texte aussi : c'est un article collé avec son lien (site qui bloque le serveur)."""
    if not text:
        return None
    found = urls.find_urls(text)
    if len(found) == 1 and len(text.replace(found[0], "").strip()) < 200:
        return found[0]
    first, _, rest = text.strip().partition("\n")
    link = urls.only_url(first)
    return link if link and len(rest.strip()) > PAGE_TEXT_MIN else None


def _page_min(url: str) -> int:
    return REDDIT_PAGE_MIN if urls.is_reddit(url) else PAGE_TEXT_MIN


def safari_link(url: str | None, text: str | None) -> str | None:
    """The address that opens this share in Safari when only a browser can read it: a Reddit post shared without its
    page (from the Reddit app, Messages…), unless it's already in the KB. None for anything else."""
    url = (url or "").strip() or _primary_url(text)
    if not url or not urls.is_reddit(url):
        return None
    text = (text or "").strip()
    if text and text != url and len(text) > _page_min(url):
        return None                         # shared from Safari: the page's text came with it
    clause, params = urls.dedupe_filter(urls.classify(url))
    existing = db.fetchone(f"select status from items where {clause} limit 1", params)
    if existing and existing["status"] != "error":
        return None                         # already in the KB: the share only says so
    return "x-safari-" + (url if re.match(r"^https?://", url, re.I) else f"https://{url}")


def _safe_filename(name: str) -> str:
    # Supabase Storage refuse les clés non ASCII (« Invalid key ») : « Résumé.pdf » → « Resume.pdf »
    name = unicodedata.normalize("NFKD", name or "fichier").encode("ascii", "ignore").decode()
    name = re.sub(r"[^\w.\-]+", "_", name, flags=re.ASCII).strip("._") or "fichier"
    return name[-120:]


_HASHTAG = re.compile(r"(?<![\w#&])#([^\W\d_][\w-]*)")
_SPACE_TAGS = {"perso": "perso", "personnel": "perso", "veille": "main"}


def _route(*texts: str | None, base: str | None = None) -> tuple[str | None, str | None, list[str]]:
    """Hashtags de rangement : #perso (ou #veille), plus une catégorie (#principe, #valeur, #leçon…) en Perso.

    Un espace choisi explicitement (base) l'emporte sur les hashtags. Renvoie l'espace, la catégorie et les hashtags
    effectivement utilisés (les seuls à retirer du texte).
    """
    tag_space, category, space_tags, cat_tags = None, None, [], []
    for text in texts:
        for m in _HASHTAG.finditer(text or ""):
            word = m.group(1).lower()
            if word in _SPACE_TAGS:
                tag_space = _SPACE_TAGS[word]
                space_tags.append((m.group(0), _SPACE_TAGS[word]))
            elif (cat := category_from_word(word)) and not category:
                category = cat
                cat_tags.append(m.group(0))
    space = base or tag_space
    used = [tag for tag, target in space_tags if target == space]
    if space == "perso":
        used += cat_tags
    else:
        # une catégorie seule ne suffit pas (#journal dans un texte partagé n'est pas un rangement)
        category = None
    return space, category, used


def _strip_tags(text: str | None, used: list[str]) -> str | None:
    """Retire les hashtags de rangement (et une espace voisine) sans toucher au reste de la mise en forme."""
    if not text or not used:
        return text
    for tag in used:
        text = re.sub(rf"[ \t]?(?<![\w#&]){re.escape(tag)}(?![\w-])", "", text, count=1)
    return text.strip() or None


def clean_tags(tags: list[str] | None) -> list[str]:
    seen, out = set(), []
    for t in tags or []:
        t = "-".join(str(t).strip().lower().lstrip("#").split())
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out[:20]


def ingest(
    *,
    url: str | None = None,
    text: str | None = None,
    note: str | None = None,
    file: tuple[bytes, str | None, str | None] | None = None,
    space: str | None = None,
    category: str | None = None,
    title: str | None = None,
    page_follows: bool = False,
    folder: str | None = None,
    hn: dict | None = None,
    entry_date: date | str | None = None,
) -> dict:
    """`page_follows`: the client (the Shortcut) can fetch the page from the phone. For a site that refuses the server,
    the answer then says `page_wanted`, and the item waits a little for POST /api/items/<id>/page.
    `folder`: where to file it, as the Shortcut's "Où le ranger ?" list says it (a folder's name, "Automatique",
    "Espace Perso") or a folder id; nothing or "Automatique": Claude chooses.
    `hn`: a story of the daily Hacker News run (app/hn.py), kept as `metadata.hn`; a story already in the KB is left
    as it is.
    `entry_date`: for the journal, the day it belongs to (YYYY-MM-DD; default: today)."""
    url = (url or "").strip() or None
    text = (text or "").strip() or None
    note = (note or "").strip() or None
    title = (title or "").strip()[:300] or None
    explicit = normalize_space(space)
    folder_id, folder_space = folders.parse_choice(folder)
    explicit = explicit or folder_space
    if category and space_from_word(category):
        # the Shortcuts' "Où le ranger ?" list mixes spaces (Veille, Perso) and Perso categories in one field
        explicit, category = explicit or space_from_word(category), None
    category = normalize_category(category)

    # rangement par hashtags : dans la note du partage, ou dans le texte d'une note libre
    space, tag_category, used = _route(note, None if (url or file) else text,
                                       base=explicit or ("perso" if category else None))
    note = _strip_tags(note, used)
    if not (url or file):
        text = _strip_tags(text, used)
    space = space or "main"
    if space == "hn" and not hn:
        raise ValueError(HN_BY_HAND)
    category = (category or tag_category) if space == "perso" else None
    entry_date = _journal_day(entry_date) if category == "journal" else None

    if not url and not file and space != "perso":
        url = _primary_url(text)
    page = None
    if text and url and (text.strip() == url or len(text) > _page_min(url)):
        # the Safari share sheet can attach the whole text of the page: kept aside, used if the site blocks the server
        page = text if len(text) > _page_min(url) else None
        text = None
    metadata = {"manual_title": True} if title else {}
    if folder_id:
        metadata["manual_folder"] = True
    if hn:
        metadata["hn"] = hn

    if file:
        data, filename, mime = file
        if len(data) > get_settings().max_upload_mb * 1024 * 1024:
            raise ValueError(f"Fichier trop volumineux (max {get_settings().max_upload_mb} Mo)")
        item_id = str(uuid.uuid4())
        safe = _safe_filename(filename or "fichier")
        path = storage.upload(f"uploads/{item_id}/{safe}", data, mime)
        row = db.fetchone(
            """insert into items (id, file_path, file_name, file_mime, input_text, user_note, kind, title,
                                  space, category, metadata, folder_id, entry_date)
               values (%s, %s, %s, %s, %s, %s, null, %s, %s, %s, %s, %s::uuid, %s) returning id, status""",
            (item_id, path, filename, mime, text, note, title or filename, space, category, db.jsonb(metadata),
             folder_id, entry_date),
        )
        _wake()
        return {"id": str(row["id"]), "status": row["status"], "duplicate": False}

    if url:
        info = urls.classify(url)
        clause, params = urls.dedupe_filter(info)
        existing = db.fetchone(
            f"select id, status, user_note, space, metadata, input_url from items where {clause} limit 1", params)
        if not existing and (story := urls.hn_story(url)):
            # a story's discussion on Hacker News: the card of that story, whose source is the article
            existing = db.fetchone("""select id, status, user_note, space, metadata, input_url from items
                                       where metadata->'hn'->>'id' = %s limit 1""", (story,))
        retried = False
        if existing and page and existing["status"] == "error":
            # shared again from Safari after the server couldn't read it: this time the phone sends the page
            meta = {**(db.loads(existing["metadata"]) or {}), "page_path": _save_page(str(existing["id"]), page)}
            db.execute("""update items set metadata = %s, status = 'pending', attempts = 0, error = null,
                                next_attempt_at = null, locked_at = null where id = %s""",
                       (db.jsonb(meta), existing["id"]))
            existing["status"], retried = "pending", True
            _wake()
        if existing and hn:     # the daily HN run never touches what is already in the KB
            return {"id": str(existing["id"]), "status": existing["status"], "duplicate": True}
        if existing:
            if title and not (db.loads(existing["metadata"]) or {}).get("manual_title"):
                # shared again with a title: it replaces the one Claude chose (never one written by hand)
                set_manual_title(str(existing["id"]), title)
            if note and note not in (existing["user_note"] or ""):
                merged = f"{existing['user_note']}\n{note}" if existing["user_note"] else note
                db.execute("update items set user_note = %s where id = %s", (merged, existing["id"]))
            if space == "perso" and existing["space"] != "perso":   # repartagé exprès vers Perso : on le déplace
                db.execute("""update items set space = 'perso', category = coalesce(%s, category),
                                     entry_date = case when coalesce(%s, category) = 'journal' then %s end
                               where id = %s""",
                           (category, category, entry_date or today(), existing["id"]))
            elif existing["space"] == "hn":     # a story of the HN space shared by the user: kept in Veille
                db.execute("update items set space = 'main' where id = %s", (existing["id"],))
            if folder_id:       # shared again into a chosen folder: it moves there
                folders.move(str(existing["id"]), folder_id)
            if existing["space"] == "hn":
                _background(promote, str(existing["id"]))
            out = {"id": str(existing["id"]), "status": existing["status"], "duplicate": True}
            if existing["space"] == "hn":
                out["kept"] = "perso" if space == "perso" else "main"
            if retried:
                out["retried"] = True
            elif (page_follows and not page and existing["status"] == "error" and info.kind == "web"
                  and not urls.is_reddit(url)):
                # failed before: the phone fetches the page (at this address) and sends it, which requeues the item
                out.update(page_wanted=True, page_url=existing["input_url"] or url)
            return out
        item_id = str(uuid.uuid4())
        if page:
            metadata["page_path"] = _save_page(item_id, page)
        wanted = (page_follows and not page and info.kind == "web" and not urls.is_reddit(url)
                  and web_blocks_servers(url))
        row = db.fetchone(
            """insert into items (id, input_url, input_text, user_note, source_url, kind, title, space, category,
                                  metadata, next_attempt_at, folder_id, entry_date)
               values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                       case when %s then now() + make_interval(secs => %s) end, %s::uuid, %s) returning id, status""",
            (item_id, url, text, note, info.canonical, INGEST_KIND.get(info.kind), title, space, category,
             db.jsonb(metadata), wanted, PAGE_WAIT_SECONDS, folder_id, entry_date),
        )
        _wake()
        out = {"id": str(row["id"]), "status": row["status"], "duplicate": False}
        return {**out, "page_wanted": True, "page_url": url} if wanted else out

    if text:
        return create_note(content=text, title=title, space=space, category=category, why=note, folder_id=folder_id,
                           entry_date=entry_date)

    raise ValueError("Envoie une URL, un texte ou un fichier")


def set_manual_title(item_id: str, title: str) -> None:
    """A title written by hand: the card's, kept through reprocessing, and the same in every language (the translated
    one is dropped)."""
    db.execute(
        """update items set title = %s,
                  translations = coalesce((select jsonb_object_agg(key, value - 'title') from jsonb_each(translations)),
                                          '{}'::jsonb),
                  metadata = metadata || '{"manual_title": true}'::jsonb
            where id = %s""",
        (title[:300], item_id))


def _journal_day(value: date | str | None) -> date:
    """The journal day a share asks for (YYYY-MM-DD), today when it names none."""
    if isinstance(value, date):
        return value
    value = (value or "").strip()
    if not value:
        return today()
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        raise ValueError("Date du journal invalide : attendu AAAA-MM-JJ") from None


def today() -> date:
    """Today where the user lives (DIGEST_TIMEZONE), not where the server runs."""
    return datetime.now(ZoneInfo(get_settings().digest_timezone)).date()


def create_note(
    *,
    content: str,
    title: str | None = None,
    space: str | None = "perso",
    category: str | None = None,
    tags: list[str] | None = None,
    why: str | None = None,
    entry_date: date | None = None,
    folder_id: str | None = None,
) -> dict:
    """Note écrite à la main (ou dictée) : le texte est gardé tel quel, Claude ajoute résumé, tags et liens.
    `folder_id`: a folder chosen by hand (else Claude files it)."""
    content = (content or "").strip()
    if not content:
        raise ValueError("La note est vide")
    title = (title or "").strip()[:300] or None
    space = normalize_space(space) or "main"
    if space == "hn":
        raise ValueError(HN_BY_HAND)
    category = normalize_category(category) if space == "perso" else None
    tags = clean_tags(tags)
    metadata = {}
    if title:
        metadata["manual_title"] = True
    if tags:
        metadata["user_tags"] = tags
    if folder_id:
        metadata["manual_folder"] = True
    # a journal note belongs to a day: the one chosen in the calendar, today otherwise
    entry_date = (entry_date or today()) if category == "journal" else None
    row = db.fetchone(
        """insert into items (input_text, user_note, kind, title, space, category, tags, metadata, entry_date,
                               folder_id)
           values (%s, %s, 'note', %s, %s, %s, %s, %s, %s, %s::uuid) returning id, status""",
        (content, (why or "").strip() or None, title, space, category, tags, db.jsonb(metadata), entry_date,
         folder_id),
    )
    _wake()
    return {"id": str(row["id"]), "status": row["status"], "duplicate": False}


def _save_page(item_id: str, page: str) -> str:
    return storage.upload(f"pages/{item_id}.txt", page[:500_000].encode("utf-8"), "text/plain; charset=utf-8")


MAX_PAGE_BYTES = 15 * 1024 * 1024


def attach_page(item_id: str, html: bytes) -> dict:
    """The page as the phone fetched it (a site that refuses the server): kept, and the item is read (again) now."""
    try:
        uuid.UUID(item_id)
    except ValueError:
        raise LookupError("Élément introuvable") from None
    if not html:
        raise ValueError("Page vide")
    if len(html) > MAX_PAGE_BYTES:
        raise ValueError("Page trop volumineuse")
    row = db.fetchone("select status, metadata from items where id = %s", (item_id,))
    if not row:
        raise LookupError("Élément introuvable")
    path = storage.upload(f"pages/{item_id}.html", html, "text/html")
    meta = {**(db.loads(row["metadata"]) or {}), "page_html_path": path}
    # pending: start now instead of waiting; processing or failed: start again with the page (a run in progress sees
    # its item changed and drops its result); ready: read again only if the server got next to nothing
    redo = row["status"] in ("pending", "processing", "error") or bool(meta.get("thin_content"))
    if redo:
        db.execute("""update items set metadata = %s, status = 'pending', attempts = 0, error = null,
                            next_attempt_at = null, locked_at = null where id = %s""", (db.jsonb(meta), item_id))
        _wake()
    else:
        db.execute("update items set metadata = %s where id = %s", (db.jsonb(meta), item_id))
    return {"ok": True, "status": "pending" if redo else row["status"]}


def _wake() -> None:
    from .worker import wake

    wake.set()


# ---------------------------------------------------------------------------
# Traitement
# ---------------------------------------------------------------------------

def existing_tags(limit: int = 80) -> list[str]:
    rows = db.fetchall(
        """select tag, count(*) n from items, unnest(tags) tag
           where status = 'ready' and space <> 'hn' group by tag order by n desc, tag limit %s""",
        (limit,),
    )
    return [r["tag"] for r in rows]


def build_card(item: dict) -> str:
    """Fiche résumé indexée (chunk_index = -1) : sert aux recherches larges et aux liens."""
    meta = [KIND_LABELS.get(item.get("kind") or "", item.get("kind") or ""), item.get("author"), item.get("site_name")]
    if item.get("published_at"):
        meta.append(str(item["published_at"])[:10])
    lines = [item.get("title") or "(sans titre)", " · ".join(m for m in meta if m)]
    if item.get("space") == "perso":
        cat = category_label(item.get("category"))
        lines.append("Espace : Perso (développement personnel)" + (f" · Catégorie : {cat}" if cat else ""))
    if item.get("user_note"):
        lines.append(f"Pourquoi je l'ai gardé : {item['user_note']}")
    if item.get("summary"):
        lines.append(f"Résumé : {item['summary']}")
    if item.get("key_points"):
        lines.append("Points clés :\n" + "\n".join(f"- {p}" for p in item["key_points"]))
    if item.get("use_cases"):
        lines.append("Utile pour :\n" + "\n".join(f"- {u}" for u in item["use_cases"]))
    for code, tr in (db.loads(item.get("translations")) or {}).items():
        # the card in the second language too, so a question asked in that language finds it by its words
        if tr.get("title") and tr["title"] != item.get("title"):
            lines.append(f"Title ({code}): {tr['title']}")
        if tr.get("summary"):
            lines.append(f"Summary ({code}): {tr['summary']}")
    if item.get("tags"):
        lines.append("Tags : " + ", ".join(item["tags"]))
    if item.get("entities"):
        lines.append("Entités : " + ", ".join(e["name"] for e in item["entities"]))
    return "\n".join(lines)


def _context_prefix(item: dict) -> str:
    who = item.get("author") or item.get("site_name") or ""
    return f"{item.get('title') or ''} — {who}\n{(item.get('summary') or '')[:300]}\n---\n"


def process(item: dict) -> None:
    item_id = str(item["id"])
    ex: Extracted = extract_item(item)
    if not (ex.content or "").strip() and not ex.title:
        raise ExtractionError("Aucun contenu exploitable")

    metadata = {**(db.loads(item.get("metadata")) or {}), **ex.metadata}
    if ex.thumbnail_bytes:
        try:
            metadata["thumb_path"] = storage.upload(f"thumbs/{item_id}.png", ex.thumbnail_bytes, "image/png")
        except Exception:
            log.warning("Vignette non stockée", exc_info=True)

    space = item.get("space") or "main"
    is_hn = space == "hn"     # news, not a save: no folder, no to-do, no link, no wiki
    manual_folder = bool(metadata.get("manual_folder"))
    enr = llm.enrich(
        kind=ex.kind,
        title=item.get("title") if metadata.get("manual_title") else ex.title,
        author=ex.author,
        source_url=ex.source_url or item.get("source_url"),
        published_at=ex.published_at.isoformat() if ex.published_at else None,
        content=ex.content,
        user_note=item.get("user_note"),
        existing_tags=existing_tags(),
        space=space,
        category=item.get("category"),
        folders=None if manual_folder or is_hn else folders.for_enrich(),
    )
    title = choose_title(ex.kind, ex.title, enr.get("title"))
    if metadata.get("manual_title") and item.get("title"):  # titre écrit ou corrigé à la main
        title = item["title"]
    by_hand = _written_by_hand(metadata, item)
    category = item.get("category")
    if not category and space == "perso":
        try:
            category = normalize_category(enr.get("category"))
        except ValueError:
            category = None

    fields = {
        "kind": metadata.get("manual_kind") or ex.kind,
        "title": (title or "")[:300] or None,
        "source_url": ex.source_url or item.get("source_url"),
        "author": ex.author,
        "author_url": ex.author_url,
        "site_name": ex.site_name,
        "published_at": ex.published_at,
        "language": enr.get("language") or ex.language,
        "thumbnail_url": ex.thumbnail_url,
        "content": ex.content,
        "summary": by_hand.get("summary", enr.get("summary")),
        "key_points": by_hand.get("key_points", enr.get("key_points") or []),
        "tags": clean_tags((metadata.get("user_tags") or []) + (enr.get("tags") or []))[:12],
        "entities": enr.get("entities") or [],
        "use_cases": by_hand.get("use_cases", enr.get("use_cases") or []),
        "genre": enr.get("genre"),
        "metadata": metadata,
        "user_note": item.get("user_note"),
        "space": space,
        "category": category,
        "translations": _translations(enr, title, _manual(metadata, item, title)),
        "folder_id": item.get("folder_id") if manual_folder or is_hn else folders.id_for(enr.get("folder")),
    }

    card = build_card(fields)
    pieces = chunk_text(ex.content)
    prefix = _context_prefix(fields)
    vectors = embeddings.embed([card] + [prefix + p for p in pieces], input_type="document")

    stale = False
    with db.conn() as c, c.transaction():
        # L'utilisateur a pu modifier l'élément pendant le traitement : on relit la ligne, verrouillée
        current = c.execute(
            """select status, locked_at, title, category, tags, user_note, space, metadata, folder_id::text,
                      summary, key_points, use_cases
                 from items where id = %s for update""",
            (item_id,),
        ).fetchone()
        if not current or current["status"] != "processing" or current["locked_at"] != item.get("locked_at"):
            # supprimé, réécrit (note) ou relancé entre-temps : ce résultat est périmé, le worker repassera
            log.info("Traitement de %s abandonné : l'élément a changé pendant le traitement", item_id)
            return
        keys = ("title", "category", "tags", "user_note", "space", "summary", "key_points", "use_cases")
        card_built_with = [fields.get(k) for k in keys]
        meta_now = db.loads(current["metadata"]) or {}
        fields["user_note"], fields["space"] = current["user_note"], current["space"]
        if meta_now.get("manual_title") and current["title"]:
            fields["title"] = current["title"]
        fields.update(_written_by_hand(meta_now, current))       # the card's text, maybe written while this ran
        if meta_now.get("user_tags") is not None:
            fields["tags"] = clean_tags(meta_now["user_tags"] + (enr.get("tags") or []))[:12]
        if current["category"] and current["space"] == "perso":
            fields["category"] = current["category"]
        if current["space"] != "perso":
            fields["category"] = None
        if meta_now.get("manual_folder"):       # filed by hand, maybe while this ran
            fields["folder_id"] = current["folder_id"]
        fields["metadata"] = {**fields["metadata"],
                              **{k: meta_now[k] for k in MANUAL_KEYS if k in meta_now}}
        fields["kind"] = fields["metadata"].get("manual_kind") or ex.kind
        fields["translations"] = _translations(enr, fields["title"], _manual(meta_now, current, fields["title"]))
        stale = card_built_with != [fields.get(k) for k in keys]
        c.execute(
            """update items set kind=%s, title=%s, source_url=%s, author=%s, author_url=%s, site_name=%s,
                      published_at=%s, language=%s, thumbnail_url=%s, content=%s, summary=%s, key_points=%s,
                      tags=%s, entities=%s, use_cases=%s, genre=%s, metadata=%s, category=%s, translations=%s,
                      folder_id=%s::uuid, status='ready', error=null, locked_at=null, next_attempt_at=null
               where id=%s""",
            (
                fields["kind"], fields["title"], fields["source_url"], fields["author"], fields["author_url"],
                fields["site_name"], fields["published_at"], fields["language"], fields["thumbnail_url"],
                fields["content"], fields["summary"], db.jsonb(fields["key_points"]), fields["tags"],
                db.jsonb(fields["entities"]), db.jsonb(fields["use_cases"]), fields["genre"],
                db.jsonb(fields["metadata"]), fields["category"], db.jsonb(fields["translations"]),
                fields["folder_id"], item_id,
            ),
        )
        c.execute("delete from chunks where item_id = %s", (item_id,))
        with c.cursor() as cur:
            cur.executemany(
                "insert into chunks (item_id, chunk_index, content, embedding) values (%s, %s, %s, %s::vector)",
                [(item_id, -1, card, db.vec(vectors[0]))]
                + [(item_id, i, p, db.vec(v)) for i, (p, v) in enumerate(zip(pieces, vectors[1:]))],
            )
        c.execute("delete from actions where item_id = %s and not done", (item_id,))
        actions = [a for a in (enr.get("action_items") or []) if a.get("text")] if current["space"] != "hn" else []
        if actions:
            with c.cursor() as cur:
                cur.executemany(
                    "insert into actions (item_id, text, kind) values (%s, %s, %s)",
                    [(item_id, a["text"], a.get("kind")) for a in actions],
                )

    if stale:
        reembed_card(item_id)      # fiche indexée refaite avec le titre, les tags ou la note modifiés entre-temps
    if fields["space"] == "hn":
        return
    if is_hn:       # kept by the user while it was being read
        promote(item_id)
        return
    try:
        link_item(item_id, fields)
    except Exception:
        log.warning("Calcul des liens impossible pour %s", item_id, exc_info=True)
    if fields["kind"] == "paper":
        papers.enqueue(item_id)         # its reading card and its crossings, in their own queue
    notion.wake()
    try:
        wiki.enqueue_item(item_id)      # the wiki integrates it into its pages, in its own queue
    except Exception:
        log.warning("Wiki : %s non mis en file", item_id, exc_info=True)


def choose_title(kind: str, source_title: str | None, claude_title: str | None) -> str | None:
    """The card's title, for any source. A clean headline (an article's, a video's, a paper's, an X Article's) stays
    word for word; anything else a source calls a title (a LinkedIn post's first words, a file name, a headline with
    the site's name after it) gives way to Claude's, who keeps a real headline and writes one otherwise."""
    if source_title and looks_like_title(source_title) and kind in KEEP_SOURCE_TITLE | {"tweet"}:
        return source_title
    return claude_title or source_title


TITLES_FIXED = "titles_fixed"


def fix_titles() -> int:
    """Once (worker start): the cards saved before titles were checked, whose title is what their source gave and not
    a real one (a LinkedIn post's first words…), get one from Claude, here and in the second language. A title the
    user wrote is never touched. Returns how many were fixed."""
    if db.fetchone("select 1 from kb_settings where key = %s", (TITLES_FIXED,)):
        return 0
    rows = db.fetchall(
        """select id::text, kind, title, summary, author, source_url, translations from items
            where status = 'ready' and title is not null and kind = any(%s)
              and not coalesce((metadata->>'manual_title')::boolean, false)""",
        (sorted(KEEP_SOURCE_TITLE | {"tweet"}),))
    fixed = 0
    for row in rows:
        if looks_like_title(row["title"]):
            continue
        new = llm.retitle(kind=row["kind"], title=row["title"], summary=row["summary"], author=row["author"],
                          source_url=row["source_url"])
        if not new.get("title"):
            continue
        translations = db.loads(row["translations"]) or {}
        second = get_settings().second_language
        if second and second in translations:
            translations[second] = {**translations[second], "title": new.get("translation") or new["title"]}
        db.execute("update items set title = %s, translations = %s where id = %s",
                   (new["title"][:300], db.jsonb(translations), row["id"]))
        fixed += 1
    db.execute("""insert into kb_settings (key, value) values (%s, %s)
                  on conflict (key) do update set value = excluded.value, updated_at = now()""",
               (TITLES_FIXED, db.jsonb({"fixed": fixed})))
    if fixed:
        log.info("%d titres refaits", fixed)
    return fixed


def startup_titles() -> None:
    try:
        fix_titles()
    except Exception:  # noqa: BLE001 — tried again at the next start
        log.warning("Titres non refaits", exc_info=True)


# what the user set by hand on a card, kept through reprocessing
MANUAL_KEYS = ("manual_title", "user_tags", "manual_folder", "manual_summary", "manual_key_points", "manual_use_cases",
               "manual_kind")      # a PDF the user says is a paper (or is not one after all)
CARD_TEXT = ("summary", "key_points", "use_cases")      # the card's text Claude writes, which the user can rewrite


def _written_by_hand(metadata: dict, row: dict) -> dict:
    """The card's text the user wrote (« Modifier »), as `row` has it: kept instead of Claude's."""
    out = {}
    for field in CARD_TEXT:
        value = row.get(field)
        if field != "summary":
            value = db.loads(value) or []
        if metadata.get(f"manual_{field}") and value:
            out[field] = value
    return out


def _manual(metadata: dict, row: dict, title: str | None) -> set[str]:
    """The fields of the card written by hand, which get no translation."""
    out = set(_written_by_hand(metadata, row))
    if metadata.get("manual_title") and title:
        out.add("title")
    return out


def _translations(enr: dict, title: str | None, manual: set[str] = frozenset()) -> dict:
    """Second-language card from the enrichment. Its title only when ours is Claude's: a source title (article,
    video, paper) or one the user wrote stays the same in every language. Nor any field in `manual`, written by
    hand (even a title Claude, given it, wrote back)."""
    out = {}
    for code, tr in (enr.get("translations") or {}).items():
        tr = {k: v for k, v in tr.items() if k not in manual}
        if "title" in manual or title != enr.get("title"):
            tr.pop("title", None)
        if tr:
            out[code] = tr
    return out


def _background(fn, *args) -> None:
    """Runs `fn(*args)` in a daemon thread, so an API call answers at once; a failure only goes to the logs."""
    def run():
        try:
            fn(*args)
        except Exception:  # noqa: BLE001
            log.warning("%s%s a échoué", getattr(fn, "__name__", fn), args, exc_info=True)
    threading.Thread(target=run, daemon=True).start()


def promote(item_id: str) -> None:
    """A story of the HN space the user keeps (moved to Veille or Perso): it gets what a save gets, a folder (unless
    one was chosen by hand), its links, its place in the wiki and an up-to-date card. Nothing if it isn't ready yet:
    `process` then does it when it finishes."""
    item = db.fetchone(
        """select id::text, kind, coalesce(title, left(input_text, 90)) as title, left(summary, 400) as summary,
                  tags, space, status, metadata from items where id = %s""", (item_id,))
    if not item or item["space"] == "hn" or item["status"] != "ready":
        return
    if not (db.loads(item["metadata"]) or {}).get("manual_folder") and (shelves := folders.for_enrich()):
        folder_id = folders.id_for(llm.classify_folders([item], shelves).get(item["id"]))
        if folder_id:
            db.execute("""update items set folder_id = %s::uuid where id = %s
                          and not coalesce((metadata->>'manual_folder')::boolean, false)""", (folder_id, item_id))
    reembed_card(item_id)
    try:
        link_item(item_id, item)
    except Exception:
        log.warning("Calcul des liens impossible pour %s", item_id, exc_info=True)
    if item["kind"] == "paper":
        papers.enqueue(item_id)
    wiki.enqueue_item(item_id)


def set_paper(item_id: str, is_paper: bool) -> None:
    """« C'est un papier » on a PDF, and back. On a paper already: its card is read again."""
    item = db.fetchone("select kind, space, status, metadata from items where id = %s", (item_id,))
    if not item:
        raise LookupError(item_id)
    by_hand = (db.loads(item["metadata"]) or {}).get("manual_kind") == "paper"
    if item["space"] == "hn" or item["kind"] not in ("pdf", "paper") or (item["kind"] == "paper" and not is_paper and not by_hand):
        raise ValueError("Seul un PDF peut devenir un papier, ou cesser de l'être")
    kind = "paper" if is_paper else "pdf"
    if item["kind"] != kind:
        db.execute("update items set kind = %s, metadata = metadata || %s where id = %s",
                   (kind, db.jsonb({"manual_kind": kind}), item_id))
        _background(reembed_card, item_id)
    if not is_paper:
        db.execute("delete from papers where item_id = %s", (item_id,))
    elif item["status"] == "ready":
        papers.enqueue(item_id)
    notion.wake()


def link_item(item_id: str, fields: dict) -> None:
    s = get_settings()
    # similar_items(), minus the HN space: a save never links to the day's news (filtering the function's top 8
    # afterwards would let ~30 HN stories a day push the saved neighbours out)
    sims = db.fetchall(
        """select c2.item_id, 1 - (c2.embedding <=> c1.embedding) as similarity
             from chunks c1
             join chunks c2 on c2.chunk_index = -1 and c2.item_id <> c1.item_id
             join items i on i.id = c2.item_id and i.status = 'ready' and not i.archived and i.space <> 'hn'
            where c1.item_id = %s and c1.chunk_index = -1 and 1 - (c2.embedding <=> c1.embedding) >= %s
            order by c2.embedding <=> c1.embedding
            limit 8""",
        (item_id, s.link_min_similarity))
    if not sims:
        return
    dupes = [str(r["item_id"]) for r in sims if r["similarity"] >= 0.96]
    if dupes:
        db.execute(
            "update items set metadata = metadata || %s where id = %s",
            (db.jsonb({"possible_duplicate_of": dupes}), item_id),
        )
    by_id = {str(r["item_id"]): r["similarity"] for r in sims}
    candidates = db.fetchall(
        "select id::text, title, summary from items where id = any(%s::uuid[])", (list(by_id),)
    )
    related = llm.explain_links({"title": fields["title"], "summary": fields["summary"]}, candidates)
    related = [r for r in related if r["id"] in by_id][: s.max_links_per_item]
    db.execute("delete from item_links where source_id = %s", (item_id,))
    for r in related:
        db.execute(
            """insert into item_links (source_id, target_id, similarity, reason) values (%s, %s, %s, %s)
               on conflict (source_id, target_id) do update set similarity = excluded.similarity, reason = excluded.reason""",
            (item_id, r["id"], by_id[r["id"]], r["reason"]),
        )


def fail(item: dict, exc: Exception) -> None:
    s = get_settings()
    permanent = isinstance(exc, ExtractionError) or item.get("attempts", 0) >= s.max_attempts
    # an ExtractionError is written for the user (what happened, what to do); anything else keeps its type for debugging
    message = (str(exc) if isinstance(exc, ExtractionError) else f"{type(exc).__name__}: {exc}")[:1000]
    # sans effet si l'élément a été réécrit ou relancé pendant le traitement (il est déjà de nouveau en file)
    still_ours = "status = 'processing' and locked_at is not distinct from %s"
    if permanent:
        db.execute(f"update items set status='error', error=%s, locked_at=null where id=%s and {still_ours}",
                   (message, item["id"], item.get("locked_at")))
    else:
        retry_at = datetime.now(timezone.utc) + timedelta(minutes=2 * max(1, item.get("attempts", 1)))
        db.execute(
            f"update items set status='pending', error=%s, locked_at=null, next_attempt_at=%s where id=%s and {still_ours}",
            (message, retry_at, item["id"], item.get("locked_at")),
        )


def reembed_card(item_id: str) -> None:
    """Après modification manuelle (note, tags) : met à jour la fiche indexée."""
    item = db.fetchone("select * from items where id = %s", (item_id,))
    if not item or item["status"] != "ready":
        return
    card = build_card(item)
    vector = embeddings.embed([card])[0]
    with db.conn() as c, c.transaction():
        c.execute("delete from chunks where item_id = %s and chunk_index = -1", (item_id,))
        c.execute(
            "insert into chunks (item_id, chunk_index, content, embedding) values (%s, -1, %s, %s::vector)",
            (item_id, card, db.vec(vector)),
        )
    notion.wake()
