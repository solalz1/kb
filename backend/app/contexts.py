"""What papers are compared with: the user's projects and business ideas, read in their Notion databases.

The KB only reads them, once a night (and right after the databases are set or become readable again). Each page
becomes a `contexts` row: its title, its text, and for an idea the text of its direct subpages. A page whose text
changed gets a new `changed_at`, which papers.py takes as "compare it again"; one that left its database is hidden
(`gone`) with the verdicts given on it. A database Notion refuses keeps what was read before, and the Papers page says
which one can't be read.
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import db, embeddings, notion
from .config import get_settings

log = logging.getLogger(__name__)

STATE_KEY = "contexts"       # kb_settings: {"project": {"ok", "count", "error", "detail"}, "idea": …, "day", "at", "config"}
KINDS = ("project", "idea")
THIN = 80                    # characters of text (title aside) under which a page says too little to be compared
MAX_TEXT = 8_000             # characters kept per page, subpages included
MAX_SUBPAGES = 10
RETRY = timedelta(hours=1)   # when a database couldn't be read
_NOISE = re.compile(r"<[^>\n]*>|https?://[^\s)\]]+")     # the tags and links Notion puts in its Markdown


def databases() -> dict[str, str]:
    """The databases set, by kind: the link pasted in the variable (or the bare ID)."""
    s = get_settings()
    raw = {"project": s.notion_projects_db, "idea": s.notion_ideas_db}
    return {k: v.strip() for k, v in raw.items() if v.strip()} if s.notion_token else {}


def configured() -> bool:
    return bool(databases())


# ---------------------------------------------------------------------------
# Reading Notion
# ---------------------------------------------------------------------------

def _source_id(link: str) -> str:
    """The data source behind a database's link. A data source's own ID works too."""
    page_id = notion.page_id_of(link)
    if not page_id:
        raise notion.NotionError(400, "no_id", "lien de base Notion illisible")
    try:
        sources = notion._request("GET", f"/databases/{page_id}").get("data_sources") or []
    except notion.NotionError as exc:
        if exc.status != 404:
            raise
        return page_id
    if not sources:
        raise notion.NotionError(404, "no_data_source", "base sans source de données lisible")
    return sources[0]["id"]


def _rows(source_id: str) -> list[dict]:
    rows, cursor = [], None
    while True:
        page = notion._request("POST", f"/data_sources/{source_id}/query",
                               {"page_size": 100, **({"start_cursor": cursor} if cursor else {})})
        rows += [r for r in page.get("results") or []
                 if r.get("object", "page") == "page" and not r.get("in_trash") and not r.get("archived")]
        cursor = page.get("next_cursor")
        if not page.get("has_more") or not cursor:
            return rows


def _plain(rich_text) -> str:
    return "".join(str(x.get("plain_text") or "") for x in rich_text or [] if isinstance(x, dict)).strip()


def _properties(row: dict) -> tuple[str, str, list[str]]:
    """(title, selects, text properties): the selects are only told to Claude, a status moving changes nothing else."""
    title, label, lines = "", [], []
    for name, p in (row.get("properties") or {}).items():
        kind = p.get("type")
        value = p.get(kind) if kind else None
        if kind == "title":
            title = _plain(value)
        elif kind == "rich_text" and _plain(value):
            lines.append(f"{name} : {_NOISE.sub('', _plain(value)).strip()}")
        elif kind in ("select", "status") and value:
            label.append(str(value.get("name") or ""))
        elif kind == "multi_select" and value:
            label.append(", ".join(str(v.get("name") or "") for v in value))
    return title, " · ".join(x for x in label if x), lines


def _markdown(page_id: str) -> str:
    """A page's words. Not its links: a file's is signed anew at every reading, and the page would look changed every
    night (and be compared again, which is paid for)."""
    return _NOISE.sub("", str(notion._request("GET", f"/pages/{page_id}/markdown").get("markdown") or "")).strip()


def _subpages(page_id: str) -> list[tuple[str, str]]:
    blocks = notion._request("GET", f"/blocks/{page_id}/children?page_size=100").get("results") or []
    return [(b["id"], str((b.get("child_page") or {}).get("title") or "")) for b in blocks
            if b.get("type") == "child_page"][:MAX_SUBPAGES]


def _read(row: dict, kind: str) -> dict:
    title, label, lines = _properties(row)
    parts = ["\n".join(lines), _markdown(row["id"])]
    if kind == "idea":
        for sub_id, sub_title in _subpages(row["id"]):
            try:
                body = _markdown(sub_id)
            except notion.NotionError as exc:
                if exc.status not in (400, 403, 404):
                    raise
                continue            # a subpage the connection can't read: the idea is compared on the rest
            if body:
                parts.append(f"## {sub_title}\n{body}")
    content = "\n\n".join(p for p in parts if p)[:MAX_TEXT]
    title = title or "(sans titre)"
    return {"page_id": row["id"], "kind": kind, "title": title[:300], "url": row.get("url"), "label": label[:300] or None,
            "content": content, "thin": len(" ".join(content.split())) < THIN,
            "fingerprint": hashlib.sha256(f"{title}\n{content}".encode()).hexdigest()}


# ---------------------------------------------------------------------------
# Keeping them
# ---------------------------------------------------------------------------

def _save(ctx: dict) -> None:
    old = db.fetchone("select fingerprint from contexts where page_id = %s", (ctx["page_id"],))
    if old and old["fingerprint"] == ctx["fingerprint"]:
        db.execute("""update contexts set kind = %s, url = %s, label = %s, thin = %s, gone = false
                      where page_id = %s""", (ctx["kind"], ctx["url"], ctx["label"], ctx["thin"], ctx["page_id"]))
        return
    vector = None if ctx["thin"] else db.vec(
        embeddings.embed([f"{ctx['title']}\n{ctx['content']}"], input_type="document")[0])
    db.execute(
        """insert into contexts (page_id, kind, title, url, label, content, thin, fingerprint, embedding)
           values (%(page_id)s, %(kind)s, %(title)s, %(url)s, %(label)s, %(content)s, %(thin)s, %(fingerprint)s,
                   %(vector)s::vector)
           on conflict (page_id) do update set kind = excluded.kind, title = excluded.title, url = excluded.url,
             label = excluded.label, content = excluded.content, thin = excluded.thin,
             fingerprint = excluded.fingerprint, embedding = excluded.embedding, gone = false,
             changed_at = clock_timestamp(), cross_failures = 0""",
        {**ctx, "vector": vector})


def _sync_kind(kind: str, link: str) -> dict:
    """Reads one database. Only a complete listing says that a page is gone."""
    try:
        rows = _rows(_source_id(link))
    except notion.NotionError as exc:
        log.warning("Notion refuse la base des %s : %s", kind, exc)
        reason = "token" if exc.status == 401 else "access" if exc.status in (403, 404) else "other"
        return {"ok": False, "error": reason, "detail": str(exc)[:300]}
    failed = None
    for row in rows:
        try:
            _save(_read(row, kind))
        except Exception as exc:  # noqa: BLE001 — this page only: it keeps what was read before
            failed = str(exc)[:300]
            log.warning("Page Notion %s illisible : %s", row.get("id"), exc)
    db.execute("update contexts set gone = true where kind = %s and not (page_id = any(%s))",
               (kind, [r["id"] for r in rows]))
    return {"ok": not failed, "count": len(rows), **({"error": "other", "detail": failed} if failed else {})}


def sync() -> dict:
    """Reads both databases. A kind no longer set is hidden."""
    links = databases()
    state: dict = {}
    for kind in KINDS:
        if kind in links:
            state[kind] = _sync_kind(kind, links[kind])
        else:
            db.execute("update contexts set gone = true where kind = %s", (kind,))
    now = _local_now()
    state |= {"at": now.isoformat(timespec="seconds"), "day": now.date().isoformat(), "config": _config()}
    db.execute("""insert into kb_settings (key, value) values (%s, %s)
                  on conflict (key) do update set value = excluded.value, updated_at = now()""",
               (STATE_KEY, db.jsonb(state)))
    return state


def _config() -> str:
    return hashlib.sha256(repr(sorted(databases().items())).encode()).hexdigest()[:16]


def _local_now() -> datetime:
    return datetime.now(ZoneInfo(get_settings().digest_timezone))


def get_state() -> dict:
    row = db.fetchone("select value from kb_settings where key = %s", (STATE_KEY,))
    return dict(row["value"]) if row else {}


def due(now: datetime | None = None) -> bool:
    """Every night after PAPERS_HOUR; at once when the databases were just set; hourly while one can't be read."""
    state = get_state()
    if state.get("config") != _config():
        return configured() or bool(state)
    if not configured():
        return False
    now = now or _local_now()
    last = datetime.fromisoformat(state["at"])
    if any(not (state.get(k) or {}).get("ok", True) for k in KINDS) and now - last >= RETRY:
        return True
    return now.hour >= get_settings().papers_hour and state.get("day") != now.date().isoformat()


def status() -> dict:
    """For the Papers page: which database is read, refused or not set, and what says too little to be compared."""
    links, state = databases(), get_state()
    fresh = state.get("config") == _config()
    out = {kind: {"configured": kind in links, **((state.get(kind) or {}) if fresh and kind in links else {})}
           for kind in KINDS}
    return {**out, "at": state.get("at") if fresh else None,
            "thin": db.fetchall("select title, url, kind from contexts where thin and not gone order by kind, title")}
