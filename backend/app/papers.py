"""Research papers: a reading card that lets the user understand one without reading it all, and what it changes for
their projects and business ideas.

Every saved item of kind 'paper' (arXiv links, and the PDFs the user says are papers) gets a `papers` row when it
becomes ready: its place in the queue, then its card. One thread (`PapersWorker`, one across containers) does, in order:
- read: the whole text goes to Claude (`llm.read_paper`), pages marked; each figure of the results is then looked for
  on the page the card gives for it (`check`), and the card is translated;
- cross: the paper against the projects and ideas contexts.py read in Notion, the 8 closest by embedding, Claude
  keeping at most 5 (often none). A project or an idea added or changed later is compared with the papers read before.
The user's verdict on a crossing is final: a "useless" one never comes back, a "useful" one is never rewritten.
"""

from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from . import contexts, db, embeddings, llm, locales, notion
from .config import get_settings

log = logging.getLogger(__name__)

CANDIDATES = 8               # compared at once, the closest by embedding
MAX_CROSSINGS = 5            # shown per paper
PURPOSES = ("save_paper", "save_paper_translation", "save_crossings")     # usage_log.purpose of what a paper costs
# a reading that failed is tried again after these delays, then left for « Réessayer »
RETRY_AFTER = (timedelta(minutes=10), timedelta(hours=1), timedelta(days=1), timedelta(days=1), timedelta(days=1))
SHOW_ERROR_AFTER = 2         # attempts before the card says that it failed
MAX_CROSS_FAILURES = 6
CROSS_PAUSE = 3600           # seconds without comparing anything after a failure (spending limit, API down)

wake = threading.Event()
_worker: PapersWorker | None = None
_cross_paused_until = 0.0
cross_error: str | None = None       # why the last comparison failed, for the Papers page


# ---------------------------------------------------------------------------
# The text, page by page
# ---------------------------------------------------------------------------

# one per page in the text of a PDF (extractors/pdf.py, llm.transcribe_pdf, which may decorate it)
_PAGE_MARK = re.compile(r"^[#*\s]*\[p\.\s*(\d+)\][*\s]*$", re.M)


@dataclass
class Reading:
    text: str                                                # what Claude reads
    pages: dict[int, str] = field(default_factory=dict)      # the pages in it
    unread: list[int] = field(default_factory=list)          # the paper's pages that aren't
    abstract_only: bool = False                              # arXiv gave its abstract but not its PDF
    cut: bool = False                                        # a text without pages, longer than the limit


def prepare(content: str, *, total_pages: int | None, limit: int, arxiv: bool = False) -> Reading:
    """The text to read: whole pages, in order, up to `limit` characters. Never a hole in the middle, and what is left
    out is known by its page numbers."""
    marks = list(_PAGE_MARK.finditer(content))
    if not marks:
        return Reading(text=content[:limit], abstract_only=arxiv, cut=len(content) > limit)
    out = Reading(text=content[:marks[0].start()].strip())
    size, full = len(out.text), False
    last = 0
    for i, m in enumerate(marks):
        n = int(m.group(1))
        body = content[m.end():marks[i + 1].start() if i + 1 < len(marks) else len(content)].strip()
        last = max(last, n)
        full = full or size + len(body) > limit
        if full or not body:
            continue
        out.pages[n] = f"{out.pages[n]}\n{body}" if n in out.pages else body
        out.text += f"\n\n[p. {n}]\n{body}"
        size += len(body)
    out.text = out.text.strip()
    out.unread = [n for n in range(1, max(last, total_pages or 0) + 1) if n not in out.pages]
    return out


# ---------------------------------------------------------------------------
# Are the figures on the page the card gives?
# ---------------------------------------------------------------------------

_NUMBER = re.compile(r"(?<![\w.,])(?<![A-Za-zÀ-ÿ][-‑])\d+(?:[   ]\d{3}(?!\d))*(?:[.,]\d+)*(?!\d)")
_PAGE_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_GROUPED = re.compile(r"(?<!\d)\d{1,3}(?:[   ]\d{3})+(?!\d)(?:[.,]\d+)?")
_BARE_DECIMAL = re.compile(r"(?<![\d.])\.(\d+)")
# powers of ten lose their exponent's height in a PDF's text ("10^19" becomes "1019"): not looked for
_POWER = re.compile(r"(?:[×x*·⋅]\s*)?\b10\s*(?:\^|\*\*|(?=[⁰¹²³⁴-⁹⁻]))\s*\{?[-−⁻]?[\d⁰¹²³⁴-⁹]+\}?")
_WORDS = {w: str(n) for n, words in enumerate([
    "zero zéro", "one", "two deux", "three trois", "four quatre", "five cinq", "six", "seven sept", "eight huit",
    "nine neuf", "ten dix", "eleven onze", "twelve douze"]) for w in words.split()}


def _values(token: str) -> set[str]:
    """What a number may mean, written the French way or the English one: « 1,234 » is 1.234 or 1234."""
    token = re.sub(r"\s", "", token)
    whole = re.sub(r"[.,]", "", token)
    cut = max(token.rfind("."), token.rfind(","))
    readings = {whole if cut < 0 else re.sub(r"[.,]", "", token[:cut]) + "." + token[cut + 1:]}
    if re.fullmatch(r"\d{1,3}([.,]\d{3})+", token):
        readings.add(whole)
    out = set()
    for r in readings:
        try:
            out.add(format(Decimal(r).normalize(), "f"))
        except InvalidOperation:
            pass
    return out


def _numbers_of_page(text: str) -> set[str]:
    out: set[str] = set()
    for token in _PAGE_NUMBER.findall(text) + _GROUPED.findall(text):
        out |= _values(token)
    for tail in _BARE_DECIMAL.findall(text):
        out |= _values(f"0.{tail}")
    return out | {_WORDS[w] for w in re.findall(r"[a-zé]+", text.lower()) if w in _WORDS}


def to_check(text: str, page: int | None, pages: dict[int, str]) -> bool:
    """True when a result can't be found again: its page wasn't read, or a number of it isn't on that page."""
    if page not in pages:
        return True
    there = _numbers_of_page(pages[page])
    return any(not (_values(n) & there) for n in _NUMBER.findall(_POWER.sub(" ", text)))


# ---------------------------------------------------------------------------
# The card
# ---------------------------------------------------------------------------

def _clean(value) -> str:
    return " ".join(str(value or "").split())


def _page(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def build_card(raw: dict, reading: Reading) -> dict:
    """Claude's answer, cleaned, its results checked. Raises when it isn't a card (the API doesn't enforce schemas)."""
    card = {
        "idea": _clean(raw.get("idea")),
        "problem": _clean(raw.get("problem")),
        "method": [_clean(x) for x in llm._text_list(raw.get("method"))],
        "results": [{"text": _clean(r["text"]), "page": _page(r.get("page")),
                     "to_check": to_check(_clean(r["text"]), _page(r.get("page")), reading.pages)}
                    for r in llm._dict_list(raw.get("results"), "text")],
        "limits": [_clean(x) for x in llm._text_list(raw.get("limits"))],
        "concepts": [{"name": _clean(c["name"]), "explanation": _clean(c.get("explanation"))}
                     for c in llm._dict_list(raw.get("concepts"), "name")],
        "sections": [{"title": _clean(s["title"]), "why": _clean(s.get("why")),
                      "page": p if (p := _page(s.get("page"))) in reading.pages else None}
                     for s in llm._dict_list(raw.get("sections"), "title")],
        "unread": reading.unread,
        "abstract_only": reading.abstract_only,
        "cut": reading.cut,
    }
    if not card["idea"] or not card["method"]:
        raise RuntimeError("Fiche de papier incomplète")
    return card


def _translate(card: dict, lang: str) -> dict | None:
    """The card in `lang`, with our pages and checks. None if it doesn't match item for item (tried twice)."""
    for _ in range(2):
        raw = llm.translate_paper(card, lang)
        results, sections = llm._text_list(raw.get("results")), llm._dict_list(raw.get("sections"), "title")
        out = {
            **card,
            "idea": _clean(raw.get("idea")),
            "problem": _clean(raw.get("problem")),
            "method": [_clean(x) for x in llm._text_list(raw.get("method"))],
            "limits": [_clean(x) for x in llm._text_list(raw.get("limits"))],
            "concepts": [{"name": _clean(c["name"]), "explanation": _clean(c.get("explanation"))}
                         for c in llm._dict_list(raw.get("concepts"), "name")],
            "results": [{**r, "text": _clean(t)} for r, t in zip(card["results"], results)],
            "sections": [{**s, "title": _clean(t["title"]), "why": _clean(t.get("why"))}
                         for s, t in zip(card["sections"], sections)],
        }
        same = all(len(out[k]) == len(card[k]) for k in ("method", "limits", "concepts", "results", "sections"))
        if out["idea"] and same:
            return out
        log.warning("Traduction d'une fiche de papier incomplète")
    return None


# ---------------------------------------------------------------------------
# The queue
# ---------------------------------------------------------------------------

def enqueue(item_id: str) -> None:
    """Reads this paper (again). Its card stays shown meanwhile."""
    db.execute("""insert into papers (item_id) values (%s)
                  on conflict (item_id) do update set status = 'pending', attempts = 0, next_attempt_at = null,
                    error = null, requested_at = clock_timestamp()""", (item_id,))
    wake.set()


def backfill() -> None:
    """The papers saved before this existed."""
    db.execute("""insert into papers (item_id) select id from items
                  where kind = 'paper' and space <> 'hn' and status = 'ready' on conflict do nothing""")


def read_next() -> bool:
    """Reads the next paper, if any. True if there was one."""
    row = db.fetchone(
        """select p.requested_at, p.attempts, i.id::text, i.title, i.author, i.user_note, i.content, i.metadata
             from papers p join items i on i.id = p.item_id
            where p.status <> 'ready' and p.attempts <= %s
              and (p.next_attempt_at is null or p.next_attempt_at <= now())
              and i.status = 'ready' and i.kind = 'paper' and i.space <> 'hn'
            order by p.attempts, p.requested_at limit 1""", (len(RETRY_AFTER),))
    if not row:
        return False
    started = time.monotonic()
    try:
        card, translations = _read(row)
    except Exception as exc:
        attempts = row["attempts"] + 1
        log.warning("Papier %s non lu (essai %d) : %s", row["id"], attempts, exc, exc_info=True)
        delay = RETRY_AFTER[attempts - 1] if attempts <= len(RETRY_AFTER) else None
        db.execute("""update papers set status = %s, attempts = %s, error = %s, next_attempt_at = %s
                      where item_id = %s and requested_at = %s""",
                   ("error" if attempts >= SHOW_ERROR_AFTER else "pending", attempts, str(exc)[:500],
                    datetime.now(timezone.utc) + delay if delay else None, row["id"], row["requested_at"]))
        return True
    saved = db.fetchone(
        """update papers set status = 'ready', error = null, attempts = 0, next_attempt_at = null, card = %s,
                  translations = %s, read_at = now(), crossed_at = null, cross_failures = 0
           where item_id = %s and requested_at = %s returning item_id""",
        (db.jsonb(card), db.jsonb(translations), row["id"], row["requested_at"]))
    if saved:
        _copy_again([row["id"]])
        log.info("Papier %s lu en %.1fs", row["id"], time.monotonic() - started)
    return True


def _read(item: dict) -> tuple[dict, dict]:
    meta = db.loads(item["metadata"]) or {}
    reading = prepare(item["content"] or "", total_pages=meta.get("pages"), limit=get_settings().paper_max_chars,
                      arxiv=bool(meta.get("arxiv_id")))
    if not reading.text.strip():
        raise RuntimeError("Aucun texte lisible dans ce papier")
    card = build_card(llm.read_paper(title=item["title"], author=item["author"], user_note=item["user_note"],
                                     text=reading.text), reading)
    second = get_settings().second_language
    translated = _translate(card, second) if second else None
    return card, {second: translated} if translated else {}


def _copy_again(item_ids: list[str]) -> None:
    """The Notion copy of these items is out of date: it shows the card and its crossings."""
    if item_ids:
        db.execute("update items set notion_synced_at = null where id = any(%s::uuid[])", (item_ids,))
        notion.wake()


# ---------------------------------------------------------------------------
# Crossings
# ---------------------------------------------------------------------------

_COMPARABLE = "not c.gone and not c.thin and c.embedding is not null"
_READ = "p.card is not null and i.kind = 'paper' and i.space <> 'hn' and i.status = 'ready' and not i.archived"


def cross_next() -> bool:
    """Compares the next paper with the projects and ideas, or the next changed project or idea with the papers.
    True if there was something to compare."""
    global _cross_paused_until, cross_error
    if time.monotonic() < _cross_paused_until:
        return False
    paper, only, context = _next_comparison()
    if not paper and not context:
        return False
    try:
        cross_paper(paper, only) if paper else cross_context(context)
        cross_error = None
    except Exception as exc:
        log.warning("Croisement impossible : %s", exc, exc_info=True)
        cross_error = str(exc)[:300]
        _cross_paused_until = time.monotonic() + CROSS_PAUSE
        if paper:
            db.execute("update papers set cross_failures = cross_failures + 1 where item_id = %s", (paper,))
        else:
            db.execute("update contexts set cross_failures = cross_failures + 1 where id = %s", (context,))
    return True


def _next_comparison() -> tuple[str | None, list[str] | None, str | None]:
    """(paper, the contexts to compare it with or None for all, None) or (None, None, context). Whichever side takes
    fewer calls: one per changed context, or one per paper not compared since they changed."""
    if not db.fetchone(f"select 1 from contexts c where {_COMPARABLE} limit 1"):
        return None, None, None
    new = db.fetchone(
        f"""select p.item_id::text id from papers p join items i on i.id = p.item_id
            where {_READ} and p.crossed_at is null and p.cross_failures < %s
            order by p.cross_failures, p.read_at limit 1""", (MAX_CROSS_FAILURES,))
    if new:
        return new["id"], None, None
    changed = db.fetchall(
        f"""select c.id::text, c.changed_at from contexts c
            where {_COMPARABLE} and c.cross_failures < %s and c.changed_at > coalesce(c.crossed_at, '-infinity')
              and exists (select 1 from papers p join items i on i.id = p.item_id
                          where {_READ} and p.crossed_at < c.changed_at)
            order by c.cross_failures, c.changed_at""", (MAX_CROSS_FAILURES,))
    if not changed:
        return None, None, None
    behind = db.fetchall(
        f"""select p.item_id::text id, p.crossed_at from papers p join items i on i.id = p.item_id
            where {_READ} and p.crossed_at < %s and p.cross_failures < %s order by p.cross_failures, p.read_at""",
        (max(c["changed_at"] for c in changed), MAX_CROSS_FAILURES))
    if behind and len(changed) > len(behind):
        return behind[0]["id"], [c["id"] for c in changed if c["changed_at"] > behind[0]["crossed_at"]], None
    return None, None, changed[0]["id"]


def _paper_text(title: str | None, card: dict) -> str:
    return "\n".join([
        f"Titre : {title or '(sans titre)'}", f"Idée : {card['idea']}", f"Problème : {card['problem']}",
        "Méthode :", *(f"- {x}" for x in card["method"]),
        "Résultats :", *(f"- {r['text']}" for r in card["results"]),
        "Limites :", *(f"- {x}" for x in card["limits"]),
    ])


def _context_text(c: dict) -> str:
    kind = "Projet" if c["kind"] == "project" else "Idée de business"
    return f"{kind} : {c['title']}" + (f" ({c['label']})" if c["label"] else "") + f"\n{c['content']}"


def cross_paper(item_id: str, only: list[str] | None = None) -> int:
    """Compares a paper with the closest projects and ideas (among `only`). Returns how many links it kept."""
    started = db.fetchone("select clock_timestamp() t")["t"]
    paper = db.fetchone("""select i.title, p.card, p.read_at from papers p join items i on i.id = p.item_id
                           where p.item_id = %s""", (item_id,))
    judged = db.fetchall("select context_id::text id, verdict from crossings where item_id = %s and verdict is not null",
                         (item_id,))
    room = MAX_CROSSINGS - sum(j["verdict"] == "useful" for j in judged)
    candidates = [] if room <= 0 else db.fetchall(
        f"""select c.id::text, c.kind, c.title, c.label, c.content
              from contexts c, chunks k
             where k.item_id = %(item)s and k.chunk_index = -1 and {_COMPARABLE}
               and not (c.id = any(%(judged)s::uuid[])) and (%(all)s or c.id = any(%(only)s::uuid[]))
             order by c.embedding <=> k.embedding limit %(n)s""",
        {"item": item_id, "judged": [j["id"] for j in judged], "all": only is None, "only": only or [], "n": CANDIDATES})
    links = _links([{"id": "papier", "text": _paper_text(paper["title"], paper["card"])}],
                   [{"id": c["id"], "text": _context_text(c)} for c in candidates], "contexts") if candidates else []
    links = [l for l in links if l["id"] in {c["id"] for c in candidates}][:max(room, 0)]
    with db.conn() as c, c.transaction():
        c.execute("""delete from crossings where item_id = %s and verdict is null
                     and (%s or context_id = any(%s::uuid[]))""", (item_id, only is None, only or []))
        for position, l in enumerate(links):
            _save_link(c, item_id, l["id"], l, position)
        c.execute("""update papers set crossed_at = %s, cross_failures = 0
                     where item_id = %s and read_at = %s""", (started, item_id, paper["read_at"]))
    _copy_again([item_id])
    return len(links)


def cross_context(context_id: str) -> int:
    """Compares a project or an idea that is new or changed with the closest papers read before."""
    started = db.fetchone("select clock_timestamp() t")["t"]
    ctx = db.fetchone("select id::text, kind, title, label, content from contexts where id = %s", (context_id,))
    candidates = db.fetchall(
        f"""select i.id::text, i.title, p.card
              from papers p join items i on i.id = p.item_id
              join chunks k on k.item_id = i.id and k.chunk_index = -1, contexts c
             where c.id = %(ctx)s and {_READ}
               and not exists (select 1 from crossings x where x.item_id = i.id and x.context_id = c.id
                               and x.verdict is not null)
             order by c.embedding <=> k.embedding limit %(n)s""", {"ctx": context_id, "n": CANDIDATES})
    links = _links([{"id": p["id"], "text": _paper_text(p["title"], p["card"])} for p in candidates],
                   [{"id": "projet", "text": _context_text(ctx)}], "papers") if candidates else []
    links = [l for l in links if l["id"] in {p["id"] for p in candidates}]
    before = [r["id"] for r in db.fetchall(
        "select item_id::text id from crossings where context_id = %s and verdict is null", (context_id,))]
    with db.conn() as c, c.transaction():
        c.execute("delete from crossings where context_id = %s and verdict is null", (context_id,))
        for position, l in enumerate(links):
            _save_link(c, l["id"], context_id, l, position)
        c.execute("update contexts set crossed_at = %s, cross_failures = 0 where id = %s", (started, context_id))
    _copy_again(list({*before, *(l["id"] for l in links)}))
    return len(links)


def _links(papers: list[dict], ctxs: list[dict], pick: str) -> list[dict]:
    """Claude's links, once each, the ones that say both what the paper found and what it changes."""
    out: dict[str, dict] = {}
    for l in llm.cross_paper(papers=papers, contexts=ctxs, pick=pick):
        result, change = _clean(l.get("result")), _clean(l.get("change"))
        if result and change:
            out.setdefault(str(l["id"]), {"id": str(l["id"]), "result": result, "change": change})
    return list(out.values())


def _save_link(c, item_id: str, context_id: str, link: dict, position: int) -> None:
    c.execute("""insert into crossings (item_id, context_id, result, change, position) values (%s, %s, %s, %s, %s)
                 on conflict (item_id, context_id) do update set result = excluded.result, change = excluded.change,
                   position = excluded.position where crossings.verdict is null""",
              (item_id, context_id, link["result"], link["change"], position))


def judge(crossing_id: int, verdict: str | None) -> bool:
    row = db.fetchone("""update crossings set verdict = %s, judged_at = case when %s::text is null then null else now() end
                         where id = %s returning item_id::text""", (verdict, verdict, crossing_id))
    if row:
        _copy_again([row["item_id"]])
    return bool(row)


# ---------------------------------------------------------------------------
# What the app, the connector, the Notion copy and the export show
# ---------------------------------------------------------------------------

def crossings_of(item_id: str) -> list[dict]:
    """The links to show: never one judged useless, the ones judged useful first, at most MAX_CROSSINGS."""
    return db.fetchall(
        """select x.id, x.result, x.change, x.verdict, c.title, c.url, c.kind
             from crossings x join contexts c on c.id = x.context_id
            where x.item_id = %s and x.verdict is distinct from 'useless' and not c.gone
            order by x.verdict is null, x.position, x.id limit %s""", (item_id, MAX_CROSSINGS))


def detail(item: dict) -> dict | None:
    """What an item's page shows of its paper. None when it isn't one the user saved."""
    if item.get("kind") != "paper" or item.get("space") == "hn":
        return None
    row = db.fetchone("""select status, error, card, translations, read_at, crossed_at from papers
                         where item_id = %s""", (item["id"],)) or {}
    # nothing to compare with: no database set, or none read yet
    compared = bool(db.fetchone("select 1 from contexts c where not c.gone limit 1"))
    return {
        "status": row.get("status") or "pending",
        "error": row.get("error") if row.get("status") == "error" else None,
        "card": row.get("card"),
        "translations": row.get("translations") or {},
        "crossings": crossings_of(item["id"]) if row.get("card") else [],
        "crossing_state": "off" if not contexts.configured() and not compared
                          else "done" if row.get("crossed_at") else "waiting",
    }


def overview() -> dict:
    """The Papers page: the papers of Veille, the newest first, and how good and how expensive all this is."""
    items = db.fetchall(
        """select i.id::text, i.title, i.author, i.published_at, i.created_at, i.status as item_status, p.status,
                  p.card->>'idea' as idea,
                  (select jsonb_object_agg(t.key, t.value->>'idea') from jsonb_each(p.translations) t) as ideas,
                  (select count(*)::int from crossings x join contexts c on c.id = x.context_id
                    where x.item_id = i.id and x.verdict is distinct from 'useless' and not c.gone) as crossings
             from items i left join papers p on p.item_id = i.id
            where i.kind = 'paper' and i.space = 'main' and not i.archived
            order by i.created_at desc, i.id""")
    for it in items:
        it["crossings"] = min(it["crossings"], MAX_CROSSINGS)
    judged = db.fetchone("""select count(*)::int as judged, count(*) filter (where verdict = 'useful')::int as useful
                            from crossings where verdict is not null""")
    cost = db.fetchone("""select sum(cost)::float as total, count(*) filter (where purpose = 'save_paper')::int as n
                          from usage_log where purpose = any(%s)""", (list(PURPOSES),))
    return {"items": items, **judged, "cost_per_paper": cost["total"] / cost["n"] if cost["n"] else None,
            "contexts": contexts.status(), "cross_error": cross_error}


def papers_for(query: str, limit: int = 8) -> tuple[list[dict], list[dict]]:
    """(the projects or ideas `query` names, with the papers that change something for them; the papers closest to
    `query` by meaning)."""
    words = query.strip()
    q = words.lower()
    named = [c for c in db.fetchall("select id::text, title, kind, url from contexts where not gone order by length(title)")
             if q and (q in c["title"].lower() or (len(c["title"]) > 3 and c["title"].lower() in q))][:5]
    for ctx in named:
        ctx["papers"] = db.fetchall(
            f"""select i.id::text, i.title, x.result, x.change, x.verdict
                  from crossings x join items i on i.id = x.item_id join papers p on p.item_id = i.id
                 where x.context_id = %s and x.verdict is distinct from 'useless' and {_READ}
                 order by x.verdict is null, x.position, x.id limit %s""", (ctx["id"], limit))
    near = db.fetchall(
        f"""select i.id::text, i.title, p.card->>'idea' as idea
              from papers p join items i on i.id = p.item_id join chunks k on k.item_id = i.id and k.chunk_index = -1
             where {_READ} order by k.embedding <=> %s::vector limit %s""",
        (db.vec(embeddings.embed_query(words)), limit)) if words else []
    return named, near


def pages_label(pages: list[int], lang: str = "fr") -> str:
    """[3, 4, 5, 9] → « 3 à 5, 9 »."""
    runs: list[list[int]] = []
    for n in pages:
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    to = "à" if lang == "fr" else "to"
    return ", ".join(str(a) if a == b else f"{a} {to} {b}" for a, b in runs)


def markdown(item: dict, lang: str = "fr") -> str:
    """The card and its crossings, for the connector, the Notion copy and the export. Empty when there is no card."""
    paper = detail(item)
    if not paper or not paper["card"]:
        return ""
    card = paper["translations"].get(lang) or paper["card"]
    tx = locales.paper_text(lang)
    page = lambda n: f" ({tx['page']} {n})" if n else ""  # noqa: E731
    colon = " :" if lang == "fr" else ":"
    out = [f"## {tx['idea']}", card["idea"], f"## {tx['problem']}", card["problem"],
           f"## {tx['method']}", "\n".join(f"{i}. {x}" for i, x in enumerate(card["method"], 1))]
    if card["results"]:
        out += [f"## {tx['results']}", "\n".join(
            f"- {r['text']}{page(r['page'])}" + (f" · *{tx['to_check']}*" if r["to_check"] else "") for r in card["results"])]
    if card["limits"]:
        out += [f"## {tx['limits']}", "\n".join(f"- {x}" for x in card["limits"])]
    if card["concepts"]:
        out += [f"## {tx['concepts']}", "\n".join(f"- **{c['name']}**{colon} {c['explanation']}" for c in card["concepts"])]
    if card["sections"]:
        out += [f"## {tx['sections']}", "\n".join(f"- {s['title']}{page(s['page'])}{colon} {s['why']}" for s in card["sections"])]
    if card["abstract_only"]:
        out.append(f"*{tx['abstract_only']}*")
    elif card["cut"]:
        out.append(f"*{tx['cut']}*")
    elif card["unread"]:
        out.append(f"*{tx['unread'].format(pages=pages_label(card['unread'], lang))}*")
    if paper["crossing_state"] == "done" or paper["crossings"]:
        out += [f"## {tx['crossings']}", "\n".join(
            f"- **{x['title']}** ({tx['project' if x['kind'] == 'project' else 'idea_kind']}){colon} {x['result']} → {x['change']}" for x in paper["crossings"])
            or tx["no_crossing"]]
    return "\n\n".join(x for x in out if x)


# ---------------------------------------------------------------------------
# The worker
# ---------------------------------------------------------------------------

LEASE_KEY = "papers_lease"
LEASE_SECONDS = 30 * 60
_HOLDER = str(uuid.uuid4())


def step() -> bool:
    """One thing to do, the most useful first. True if there was one."""
    if contexts.due():
        contexts.sync()
        return True
    return read_next() or cross_next()


def drain() -> int:
    n = 0
    while step():
        n += 1
    return n


class PapersWorker:
    def __init__(self):
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        global _worker
        _worker = self
        self._thread = threading.Thread(target=self._loop, name="kb-papers", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        wake.set()
        try:
            db.release_lease(LEASE_KEY, _HOLDER)
        except Exception:  # noqa: BLE001 — the lease expires anyway
            pass

    def _loop(self) -> None:
        self._stop.wait(10)         # the API and the item worker first
        try:
            backfill()
        except Exception:  # noqa: BLE001 — tried again at the next start
            log.exception("Papiers déjà enregistrés non mis en file")
        held_until = 0.0
        while not self._stop.is_set():
            did = False
            try:
                if time.monotonic() > held_until - LEASE_SECONDS / 4:
                    held_until = time.monotonic() + LEASE_SECONDS if db.acquire_lease(LEASE_KEY, _HOLDER, LEASE_SECONDS) else 0.0
                did = bool(held_until) and step()
            except Exception:
                log.exception("Papiers : erreur du worker")
            if not did:
                wake.wait(timeout=30)
                wake.clear()
