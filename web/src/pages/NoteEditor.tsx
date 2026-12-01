import { useEffect, useRef, useState } from "react";
import { useParams, useSearchParams } from "react-router-dom";
import { api, type ItemDetail, type ItemPatch, type Space } from "../api";
import { cache, useQuery } from "../cache";
import { PageSkeleton } from "../components/Skeleton";
import { localized, t } from "../i18n";
import { IconBack, IconLock, IconSpinner } from "../icons";
import { useNavigate } from "../nav";
import { CATEGORIES, categoryOf, isEditableNote, spaceHome } from "../perso";
import { dropItem, keys, patchItem } from "../queries";
import { canGoBack } from "../motion";
import { dayLabel, isDayKey, keyOf, parseKey } from "../days";

const DRAFT_KEY = "kb_note_draft";

/** `day`: the journal day a journal note belongs to (YYYY-MM-DD; today if not set). The rest is only for editing a
 * card: `why` (« Pourquoi tu gardes ça ? »), its summary, key points and « Utile pour » (one per line), its folder. */
interface Draft {
  title: string; content: string; space: Space; category: string; tags: string; day?: string;
  why?: string; summary?: string; keyPoints?: string; useCases?: string; folder?: string;
}

function readDraft(): Draft | null {
  try { return JSON.parse(localStorage.getItem(DRAFT_KEY) || "null"); } catch { return null; }
}
function writeDraft(d: Draft | null) {
  try { d ? localStorage.setItem(DRAFT_KEY, JSON.stringify(d)) : localStorage.removeItem(DRAFT_KEY); } catch { /* storage unavailable */ }
}

/** One entry per line, without the bullet a pasted list may carry. */
const lines = (text = "") => text.split("\n").map((x) => x.trim().replace(/^[-•*]\s+/, "")).filter(Boolean);
const tagList = (text = "") => text.split(",").map((x) => x.trim().replace(/^#/, "")).filter(Boolean);
const same = (a: string[], b: string[]) => a.join("\n") === b.join("\n");

/** The card's text written by hand is the same in every language: its translated version goes. */
type Untranslated = "title" | "summary" | "key_points" | "use_cases";
const withoutTranslation = (tr: ItemDetail["translations"], fields: Untranslated[]) =>
  tr && Object.fromEntries(Object.entries(tr).map(([code, x]) => [code, {
    ...x, ...Object.fromEntries(fields.map((f) => [f, f === "key_points" || f === "use_cases" ? [] : null])),
  }]));

/** Write (or rewrite) a note: a principle, a value, a lesson, the journal… or a plain note in Veille. Also edits any
 * other card (/item/:id/edit): a link's, a tweet's, a file's whole card (all but the text read at its source). */
export default function NoteEditor() {
  const { id } = useParams();
  const [params] = useSearchParams();
  const nav = useNavigate();
  const editing = Boolean(id);

  const draft = editing ? null : readDraft();
  const hasDraft = Boolean(draft && draft.content.trim());
  // computed once: a page left open past midnight keeps the day it showed
  const [todayKey] = useState(() => keyOf(new Date()));
  const fresh = (): Draft => {
    const cat = params.get("category");
    const space = (params.get("space") === "main" ? "main" : "perso") as Space;
    const day = params.get("day");
    return { title: "", content: "", space: cat ? "perso" : space, category: cat && categoryOf(cat) ? cat : "", tags: "",
             day: isDayKey(day) ? day : undefined };
  };
  const [form, setForm] = useState<Draft>(() => (hasDraft ? draft! : fresh()));
  const [restored, setRestored] = useState(hasDraft);
  const [original, setOriginal] = useState<ItemDetail | null>(null);
  // a note written by hand (or a new one); otherwise a card read at its source, whose text isn't the user's
  const written = !original || isEditableNote(original);
  const folders = useQuery(editing ? keys.folders : null, api.folders).data?.folders ?? [];
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const box = useRef<HTMLTextAreaElement>(null);

  // the card as its page just had it, or else as the server has it now (without counting a visit), in the interface's
  // language
  useEffect(() => {
    if (!id) return;
    const cached = cache.fresh(keys.item(id), 10_000) ? cache.peek<ItemDetail>(keys.item(id)) : undefined;
    (cached ? Promise.resolve(cached) : api.item(id, false)).then((it) => {
      const shown = localized(it);
      setOriginal(it);
      setForm({ title: shown.title ?? "", content: isEditableNote(it) ? it.content ?? it.input_text ?? "" : "",
                space: it.space, category: it.category ?? "", tags: it.tags.join(", "), why: it.user_note ?? "",
                summary: shown.summary ?? "", keyPoints: (shown.key_points ?? []).join("\n"),
                useCases: (shown.use_cases ?? []).join("\n"), folder: it.folder_id ?? "",
                // a note filed in the journal now belongs to the day it was written, unless another is picked
                day: it.entry_date ?? keyOf(new Date(it.created_at)) });
    }).catch((e) => setError(e.message));
  }, [id]);

  // the draft stays on the device until the new note is saved
  useEffect(() => { if (!editing) writeDraft(form); }, [form, editing]);

  useEffect(() => {
    const el = box.current;
    if (el) { el.style.height = "auto"; el.style.height = `${Math.max(240, el.scrollHeight)}px`; }
  }, [form.content]);

  const set = <K extends keyof Draft>(key: K, value: Draft[K]) => { setForm((f) => ({ ...f, [key]: value })); setError(""); };
  const cat = categoryOf(form.category);
  const perso = form.space === "perso";
  const journal = perso && form.category === "journal";
  const day = form.day ?? todayKey;

  /** What the form changed on the card, as the API takes it. */
  const changes = (it: ItemDetail): Partial<ItemPatch> => {
    const shown = localized(it);
    const body: Partial<ItemPatch> = {};
    if (form.title.trim() !== (shown.title ?? "").trim()) body.title = form.title.trim();
    if ((form.why ?? "").trim() !== (it.user_note ?? "").trim()) body.user_note = (form.why ?? "").trim();
    if ((form.summary ?? "").trim() !== (shown.summary ?? "").trim()) body.summary = (form.summary ?? "").trim();
    if (!same(lines(form.keyPoints), shown.key_points ?? [])) body.key_points = lines(form.keyPoints);
    if (!same(lines(form.useCases), shown.use_cases ?? [])) body.use_cases = lines(form.useCases);
    if (!same(tagList(form.tags), it.tags)) body.tags = tagList(form.tags);
    if ((form.folder || null) !== (it.folder_id || null)) body.folder_id = form.folder || null;
    if (form.space !== it.space) body.space = form.space;
    if (form.space === "perso" && (form.category || null) !== (it.category || null)) body.category = form.category || null;
    if (written) {
      if (form.content.trim() !== (it.content ?? it.input_text ?? "").trim()) body.content = form.content.trim();
      // a journal note moved to another day (or just filed in the journal: the day picked, if one was)
      if (journal && form.day && form.day !== (it.entry_date ?? undefined)) body.entry_date = form.day;
    }
    return body;
  };

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    if (written && !form.content.trim()) { setError(t("Écris quelque chose avant d'enregistrer.")); return; }
    // a link or a file keeps a title: left empty, its card would say « Sans titre »
    if (!written && !form.title.trim()) { setError(t("Donne-lui un titre : un lien ou un fichier ne reste pas sans titre.")); return; }
    setBusy(true);
    try {
      if (editing && original) {
        const body = changes(original);
        if (Object.keys(body).length) {
          await api.patch(original.id, body);
          // its page and the lists show the new card at once (moved to another space: the lists reload)
          if (body.space) dropItem(original.id);
          const untranslated = (["title", "summary", "key_points", "use_cases"] as const).filter((f) => body[f] !== undefined);
          patchItem(original.id, {
            ...(body.title !== undefined ? { title: body.title || null } : {}),
            ...(body.user_note !== undefined ? { user_note: body.user_note || null } : {}),
            ...(body.summary !== undefined ? { summary: body.summary || null } : {}),
            ...(body.key_points ? { key_points: body.key_points } : {}),
            ...(body.use_cases ? { use_cases: body.use_cases } : {}),
            ...(body.tags ? { tags: body.tags } : {}),
            ...(body.folder_id !== undefined ? { folder_id: body.folder_id } : {}),
            ...(body.space ? { space: body.space, category: body.space === "main" ? null : body.category ?? original.category } : {}),
            ...(body.category !== undefined && !body.space ? { category: body.category } : {}),
            ...(untranslated.length ? { translations: withoutTranslation(original.translations, [...untranslated]) } : {}),
          });
        }
        nav(`/item/${original.id}`, { replace: true });
      } else {
        const tags = form.tags.split(",").map((x) => x.trim()).filter(Boolean);
        const res = await api.createNote({ content: form.content.trim(), title: form.title.trim() || undefined,
                                           space: form.space, category: perso ? form.category || null : null, tags,
                                           ...(journal ? { entry_date: day } : {}) });
        writeDraft(null);
        nav(`/item/${res.id}`, { replace: true });
      }
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  };

  const leave = () => { if (canGoBack()) nav(-1); else nav(spaceHome(form.space)); };
  // going back keeps the draft on the device; "Abandonner" erases it (after asking)
  const discard = () => {
    if (!editing && form.content.trim() && !window.confirm(t("Effacer ce brouillon ?"))) return;
    if (!editing) writeDraft(null);
    leave();
  };

  if (editing && !original && !error) {
    return <div className="page"><PageSkeleton /></div>;
  }

  const actions = (
    <div className="editor-actions">
      <button className="btn primary" type="submit" disabled={busy}>{busy && <IconSpinner size={15} />} {t("Enregistrer")}</button>
      <button className="btn ghost" type="button" onClick={discard}>{editing ? t("Annuler") : t("Abandonner")}</button>
      <span className="hint right">
        {editing ? t("Ce que tu écris ici reste, même après « Retraiter ».") : t("Ton texte est gardé tel quel ; Claude ajoute résumé, tags et liens.")}
      </span>
    </div>
  );

  /** The rest of the card, when editing: « Pourquoi », what Claude wrote, tags, and where it is filed. */
  const card = editing && original && (
    <>
      {/* the journal shows a note's text: no « Pourquoi » there, unless the note already had one */}
      {(!journal || original.user_note) && (
        <label className="stack">
          <span className="label">{t("Pourquoi tu gardes ça ?")} <span className="opt">{t("facultatif")}</span></span>
          <textarea className="field serif" rows={2} value={form.why ?? ""} onChange={(e) => set("why", e.target.value)}
                    placeholder={t("Une phrase suffit.")} style={{ resize: "none" }} />
        </label>
      )}
      <label className="stack">
        <span className="label">{t("Résumé")}</span>
        <textarea className="field" rows={4} value={form.summary ?? ""} onChange={(e) => set("summary", e.target.value)} />
      </label>
      <label className="stack">
        <span className="label">{t("Points clés")} <span className="opt">{t("un par ligne")}</span></span>
        <textarea className="field" rows={4} value={form.keyPoints ?? ""} onChange={(e) => set("keyPoints", e.target.value)} />
      </label>
      <div className="stack">
        <label className="stack">
          <span className="label">{t("Utile pour")} <span className="opt">{t("un par ligne")}</span></span>
          <textarea className="field" rows={2} value={form.useCases ?? ""} onChange={(e) => set("useCases", e.target.value)} />
        </label>
        <span className="hint">{t("Vide le résumé, les points clés ou « Utile pour » : « Retraiter » les fera réécrire par Claude.")}</span>
      </div>
      <label className="stack">
        <span className="label">{t("Tags")} <span className="opt">{t("séparés par des virgules")}</span></span>
        <input className="field" value={form.tags} onChange={(e) => set("tags", e.target.value)} placeholder={t("famille, travail, santé")} />
      </label>
      <div className="stack">
        <span className="label">{t("Rangement")}</span>
        <select className="field" value={form.folder ?? ""} onChange={(e) => set("folder", e.target.value)} aria-label={t("Dossier")}>
          <option value="">{t("Aucun dossier")}</option>
          {folders.map((f) => <option key={f.id} value={f.id}>{f.name}</option>)}
        </select>
        {/* a written note chooses its space and category at the top of the page */}
        {!written && (
          <>
            <div className="seg" role="group" aria-label={t("Espace")}>
              <button type="button" aria-pressed={!perso} onClick={() => set("space", "main")}>{t("Veille")}</button>
              <button type="button" aria-pressed={perso} onClick={() => set("space", "perso")}>{t("Perso")}</button>
            </div>
            {perso && (
              <select className="field" value={form.category} onChange={(e) => set("category", e.target.value)} aria-label={t("Catégorie")}>
                <option value="">{t("Sans catégorie")}</option>
                {CATEGORIES.map((c) => <option key={c.id} value={c.id}>{c.label}</option>)}
              </select>
            )}
          </>
        )}
      </div>
    </>
  );

  return (
    <div className="page tight">
      <button className="back" onClick={editing ? discard : leave}><IconBack size={18} /> {perso ? t("Perso") : t("Veille")}</button>
      <h1 className="title">{!editing ? t("Nouvelle note") : written ? t("Modifier la note") : t("Modifier")}</h1>

      {error && <div className="error-box">{error}</div>}
      {restored && (
        <div className="warn">
          {t("Brouillon restauré.")}{" "}
          <button type="button" className="linkish" onClick={() => { setForm(fresh()); setRestored(false); }}>{t("Repartir d'une page blanche")}</button>
        </div>
      )}
      {editing && original && !written && (
        <form onSubmit={save} className="column" style={{ gap: 16 }}>
          <label className="stack">
            <span className="label">{t("Titre")}</span>
            <input className="field" value={form.title} onChange={(e) => set("title", e.target.value)} maxLength={300}
                   style={{ height: 50, borderRadius: 14, padding: "0 16px", fontSize: 17 }} />
          </label>
          {card}
          {actions}
        </form>
      )}
      {(!editing || (original && written)) && (
        <form onSubmit={save} className="column" style={{ gap: 16 }}>
          <div className="inline-row">
            <div className="seg" role="group" aria-label={t("Espace")}>
              <button type="button" aria-pressed={perso} onClick={() => set("space", "perso")}>{t("Perso")}</button>
              <button type="button" aria-pressed={!perso} onClick={() => set("space", "main")}>{t("Veille")}</button>
            </div>
            <span style={{ flex: 1 }} />
            <span className="privacy"><IconLock size={14} /> {t("privée")}</span>
          </div>

          {perso && (
            <div className="chips" role="group" aria-label={t("Catégorie")}>
              {CATEGORIES.map((c) => (
                <button type="button" key={c.id} className="chip sm" aria-pressed={form.category === c.id}
                        onClick={() => set("category", form.category === c.id ? "" : c.id)}>{c.label}</button>
              ))}
            </div>
          )}

          {journal && (
            <div className="journal-day">
              <label className="label" htmlFor="note-day">{t("Jour du journal")}</label>
              <input id="note-day" className="field" type="date" value={day} required
                     onChange={(e) => { if (isDayKey(e.target.value)) set("day", e.target.value); }} />
              <span className="hint">
                {day === todayKey ? t("Aujourd'hui · {day}", { day: dayLabel(parseKey(day), false) }) : dayLabel(parseKey(day))}
              </span>
            </div>
          )}

          <div className={`editor-sheet${perso ? "" : " main-space"}`}>
            <label className="sr-only" htmlFor="note-title">{t("Titre")}</label>
            <input id="note-title" className="title-input" value={form.title} onChange={(e) => set("title", e.target.value)}
                   placeholder={editing ? t("Titre") : t("Titre (facultatif, sinon Claude en propose un)")} maxLength={300} />
            <label className="sr-only" htmlFor="note-body">{t("Texte")}</label>
            <textarea id="note-body" ref={box} className="note-body" rows={9} value={form.content} onChange={(e) => set("content", e.target.value)}
                      placeholder={perso ? (cat?.placeholder ?? t("Écris librement : une idée, une leçon, un objectif, une réflexion…"))
                                         : t("Une idée, un compte rendu, une citation…")} autoFocus={!editing} />
            {cat?.charter && (
              <p className="hint">{t("Tes {category} font partie de ta charte : le mode Conseil les relit en entier à chaque question. Écris-les comme tu te les dirais.", { category: cat.plural.toLowerCase() })}</p>
            )}
            {perso && !form.category && <p className="hint">{t("Sans catégorie, Claude en choisit une à l'enregistrement.")}</p>}
          </div>

          {card}

          {!editing && (
            <label className="stack">
              <span className="label">{t("Tags")} <span className="opt">{t("facultatif, séparés par des virgules")}</span></span>
              <input className="field" value={form.tags} onChange={(e) => set("tags", e.target.value)} placeholder={t("famille, travail, santé")} />
            </label>
          )}

          {actions}
        </form>
      )}
    </div>
  );
}
