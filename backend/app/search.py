"""Search by words and by meaning, ranked item by item."""

from __future__ import annotations

import math
from collections import defaultdict

from . import db, embeddings
from .taxonomy import SPACES

ITEM_FIELDS = """id::text, kind, title, source_url, author, author_url, site_name, published_at, created_at,
                 summary, key_points, tags, entities, use_cases, user_note, thumbnail_url, metadata, genre, file_path,
                 space, category, pinned, translations, entry_date"""


# What a query's word is worth, by the best place an item has it. All above MEANING / WORDS: for a query of one word, an
# item that has it always comes before one that doesn't.
IN_HEAD, IN_CARD, IN_BODY = 1.0, 0.85, 0.7
WORDS, MEANING = 0.6, 0.4
# The meaning's scale goes from the best item (1) down to this rank (0): a similarity says little by itself.
MEANING_DEPTH = 50
PREFIX_MIN = 4      # a word this long also matches the words it starts (typed halfway, or in the plural)


def _terms(query: str) -> list[str]:
    """The query's words as tsqueries, without the stop words."""
    row = db.fetchone("select tsvector_to_array(to_tsvector('public.kb', %s)) as words", (query,))
    out = []
    for word in row["words"]:
        if len(word) > PREFIX_MIN and word.endswith("s"):
            word = word[:-1]
        quoted = word.replace("\\", "\\\\").replace("'", "''")
        out.append(f"'{quoted}'" + (":*" if len(word) >= PREFIX_MIN else ""))
    return list(dict.fromkeys(out))


def search_items(
    query: str,
    *,
    limit: int = 10,
    kinds: list[str] | None = None,
    tags: list[str] | None = None,
    spaces: list[str] | None = None,
    chunks_per_item: int = 3,
    where: str = "not archived",
    params: tuple | list = (),
) -> list[dict]:
    """The most relevant items, each with its best passages. `spaces=None`: every space, HN keeping at most half of the
    places (`cap_hn`). `where`/`params`: more conditions on `items`, applied before ranking.

    Every item gets one score on one scale, whatever its space and its length: the share of the query's words it has
    (a rare word counts more than a common one, a title more than a passing mention) and its closest passage in
    meaning."""
    vector = db.vec(embeddings.embed_query(query))
    terms = _terms(query)
    conditions, values = ["status = 'ready'", f"({where})"], list(params)
    for condition, value in (("kind = any(%s)", kinds), ("tags && %s::text[]", tags), ("space = any(%s)", spaces)):
        if value:
            conditions.append(condition)
            values.append(value)
    eligible = f"select id, space from items where {' and '.join(conditions)}"
    candidates = db.fetchall(
        f"""select e.id::text, e.space, max(1 - (c.embedding <=> %s::vector)) as similarity
              from ({eligible}) e left join chunks c on c.item_id = e.id group by e.id, e.space""", (vector, *values))
    if not candidates:
        return []
    meaning = {r["id"]: r["similarity"] or 0.0 for r in candidates}
    places, rarity = _word_matches(terms, eligible, values, len(meaning))
    closest = sorted(meaning.values(), reverse=True)
    top, floor = closest[0], closest[:MEANING_DEPTH][-1]
    total = sum(rarity) or 1.0
    scores = {
        iid: WORDS * sum(rarity[n] * worth for n, worth in places.get(iid, {}).items()) / total
        + MEANING * (max(0.0, similarity - floor) / (top - floor) if top > floor else 0.0)
        for iid, similarity in meaning.items()
    }
    ranked = sorted(scores, key=lambda iid: (scores[iid], meaning[iid]), reverse=True)
    if mixes_hn(spaces):
        space = {r["id"]: r["space"] for r in candidates}
        ranked = [r["id"] for r in cap_hn([{"id": iid, "space": space[iid]} for iid in ranked], limit)]
    ranked = ranked[:limit]
    excerpts = _excerpts(ranked, vector, terms, [r / total for r in rarity], chunks_per_item)
    rows = {r["id"]: r for r in db.fetchall(f"select {ITEM_FIELDS} from items where id = any(%s::uuid[])", (ranked,))}
    return [{**rows[iid], "excerpts": excerpts.get(iid, []), "score": round(scores[iid], 5), "similarity": meaning[iid]}
            for iid in ranked if iid in rows]


def _word_matches(terms: list[str], eligible: str, values: list, count: int) -> tuple[dict[str, dict[int, float]], list[float]]:
    """Which words of the query each item has: {item id: {word's index: what its best place is worth}}, and how rare
    each word is among the `count` items searched."""
    places: dict[str, dict[int, float]] = defaultdict(dict)
    if terms:
        # the head: what names the item (its titles, its author, its tags, the people and tools it is about)
        for r in db.fetchall(
            f"""with hits as (
                  select c.item_id, t.q, t.n, bool_or(c.chunk_index = -1) as in_card
                    from ({eligible}) e
                    join chunks c on c.item_id = e.id
                    join unnest(%s::tsquery[]) with ordinality as t(q, n) on c.fts @@ t.q
                   group by c.item_id, t.q, t.n)
                select h.item_id::text as id, h.n::int - 1 as n, h.in_card,
                       to_tsvector('public.kb', concat_ws(' ', i.title, i.author, i.site_name,
                         array_to_string(i.tags, ' '),
                         jsonb_path_query_array(i.entities, '$[*].name')::text,
                         jsonb_path_query_array(i.translations, '$.*.title')::text)) @@ h.q as in_head
                  from hits h join items i on i.id = h.item_id""", (*values, terms)):
            places[r["id"]][r["n"]] = IN_HEAD if r["in_head"] else IN_CARD if r["in_card"] else IN_BODY
    found = [sum(n in words for words in places.values()) for n in range(len(terms))]
    return places, [math.log(1 + count / (f or 0.5)) for f in found]


def _excerpts(ids: list[str], vector: str, terms: list[str], weights: list[float], per_item: int) -> dict[str, list[str]]:
    """Each item's passages closest to the query, those with its words first among near ones."""
    out: dict[str, list[str]] = defaultdict(list)
    for r in db.fetchall(
        """select item_id::text as id, content from (
             select c.item_id, c.content, row_number() over (partition by c.item_id order by
                      1 - (c.embedding <=> %s::vector) + 0.3 * coalesce(
                        (select sum(t.w) from unnest(%s::tsquery[], %s::float[]) as t(q, w) where c.fts @@ t.q), 0)
                      desc nulls last, c.chunk_index) as place
               from chunks c where c.item_id = any(%s::uuid[]) and c.chunk_index >= 0) p
           where place <= %s order by item_id, place""", (vector, terms, weights, ids, per_item)):
        out[r["id"]].append(r["content"])
    return out


def mixes_hn(spaces: list[str] | None) -> bool:
    """Whether a search over `spaces` (None: every space) puts HN stories next to what the user saved."""
    wanted = set(spaces or SPACES)
    return "hn" in wanted and len(wanted) > 1


def merge_rankings(rankings: list[list[dict]], limit: int, k: int = 30, cap: bool = True) -> list[dict]:
    """Fusion RRF de plusieurs listes d'items (mode projet : une liste par requête).
    `cap`: HN keeps at most half of the places (`cap_hn`), for rankings that mix it with the user's saves."""
    score: dict[str, float] = defaultdict(float)
    best: dict[str, dict] = {}
    hits: dict[str, int] = defaultdict(int)
    for ranking in rankings:
        for rank, item in enumerate(ranking):
            score[item["id"]] += 1.0 / (k + rank + 1)
            hits[item["id"]] += 1
            if item["id"] not in best:
                best[item["id"]] = item
            else:
                seen = set(best[item["id"]]["excerpts"])
                best[item["id"]]["excerpts"] += [e for e in item["excerpts"] if e not in seen]
    out = []
    for iid in sorted(score, key=score.get, reverse=True):
        it = best[iid]
        it["score"] = round(score[iid], 5)
        it["matched_queries"] = hits[iid]
        it["excerpts"] = it["excerpts"][:4]
        out.append(it)
    return cap_hn(out, limit) if cap else out[:limit]


def cap_hn(ranked: list[dict], limit: int) -> list[dict]:
    """Keeps the order, with at most half of the places (`limit // 2`, one in a search of one) for the Hacker News
    space: ~30 stories a day would otherwise crowd out what the user saved."""
    out, hn = [], 0
    for item in ranked:
        if item.get("space") == "hn":
            if hn >= max(1, limit // 2):
                continue
            hn += 1
        out.append(item)
    return out[:limit]
