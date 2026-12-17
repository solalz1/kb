import { useState } from "react";
import { api, type Crossing, type ItemDetail, type PaperCard, type PaperDetail } from "../api";
import { cache } from "../cache";
import { t } from "../i18n";
import { IconCheck, IconClose, IconSpinner } from "../icons";
import { Link } from "../nav";
import { keys } from "../queries";

/** [3, 4, 5, 9] → « 3 à 5, 9 ». */
function pageList(pages: number[]): string {
  const runs: [number, number][] = [];
  for (const n of pages) {
    const last = runs[runs.length - 1];
    if (last && n === last[1] + 1) last[1] = n;
    else runs.push([n, n]);
  }
  return runs.map(([a, b]) => (a === b ? String(a) : t("{a} à {b}", { a, b }))).join(", ");
}

const Page = ({ n }: { n: number | null }) => (n ? <span className="page-ref">{t("p. {n}", { n })}</span> : null);

/** What was left out of the reading, said at the top of the card. */
function NotRead({ card }: { card: PaperCard }) {
  const text = card.abstract_only
    ? t("Seul le résumé des auteurs a été lu : le PDF n'était pas accessible. « Retraiter » réessaie.")
    : card.cut ? t("La fin du texte n'a pas été lue : il est trop long.")
      : card.unread.length ? t("Pages non lues : {pages}.", { pages: pageList(card.unread) }) : "";
  return text ? <div className="warn">{text}</div> : null;
}

/** A research paper's reading card. Its idea is the page's summary, right under the title. */
export function PaperCardView({ paper, card, onRetry }: { paper: PaperDetail; card: PaperCard | null; onRetry: () => void }) {
  return (
    <div className="paper-card">
      {paper.status === "pending" && (
        <div className="status-line"><IconSpinner /> {card ? t("Nouvelle lecture du papier en cours…") : t("Lecture du papier en cours…")}</div>
      )}
      {paper.status === "error" && (
        <div className="error-box">{t("Le papier n'a pas pu être lu : {error}", { error: paper.error ?? "" })}
          <div style={{ marginTop: 8 }}><button className="btn xs" onClick={onRetry}>{t("Réessayer")}</button></div>
        </div>
      )}
      {card && <>
        <NotRead card={card} />
        {card.problem && <section className="sec"><h2>{t("Le problème")}</h2><p>{card.problem}</p></section>}
        <section className="sec"><h2>{t("La méthode")}</h2><ol className="points">{card.method.map((x, i) => <li key={i}>{x}</li>)}</ol></section>
        {card.results.length > 0 && (
          <section className="sec"><h2>{t("Les résultats")}</h2>
            <ul className="points">{card.results.map((r, i) => (
              <li key={i}>{r.text} <Page n={r.page} />{r.to_check && <span className="to-check">{t("à vérifier dans le PDF")}</span>}</li>
            ))}</ul>
          </section>
        )}
        {card.limits.length > 0 && (
          <section className="sec"><h2>{t("Les limites")}</h2><ul className="points">{card.limits.map((x, i) => <li key={i}>{x}</li>)}</ul></section>
        )}
        {card.concepts.length > 0 && (
          <section className="sec"><h2>{t("À connaître")}</h2>
            <dl className="concepts">{card.concepts.map((c, i) => <div key={i}><dt>{c.name}</dt><dd>{c.explanation}</dd></div>)}</dl>
          </section>
        )}
        {card.sections.length > 0 && (
          <section className="sec"><h2>{t("À lire toi-même")}</h2>
            <ul className="points">{card.sections.map((s, i) => <li key={i}><b>{s.title}</b> <Page n={s.page} /><br />{s.why}</li>)}</ul>
          </section>
        )}
      </>}
    </div>
  );
}

/** What the paper changes for the user's projects and ideas, each to be judged. */
export function Crossings({ itemId, paper }: { itemId: string; paper: PaperDetail }) {
  const [dismissed, setDismissed] = useState<Crossing[]>([]);      // judged useless on this page: can be taken back
  const [failed, setFailed] = useState("");

  const judge = async (x: Crossing, verdict: "useful" | "useless" | null) => {
    const before = { list: paper.crossings, dismissed };
    const show = (crossings: Crossing[]) =>
      cache.update<ItemDetail>(keys.item(itemId), (it) => (it.paper ? { ...it, paper: { ...it.paper, crossings } } : it));
    setFailed("");
    setDismissed((l) => (verdict === "useless" ? [...l, x] : l.filter((d) => d.id !== x.id)));
    show(verdict === "useless" ? paper.crossings.filter((c) => c.id !== x.id)
      : paper.crossings.some((c) => c.id === x.id) ? paper.crossings.map((c) => (c.id === x.id ? { ...c, verdict } : c))
        : [...paper.crossings, { ...x, verdict }]);
    try { await api.judgeCrossing(x.id, verdict); } catch (e) {
      show(before.list);
      setDismissed(before.dismissed);
      setFailed((e as Error).message);
    }
  };

  // a link taken back from the server's list (the page was left and opened again) isn't shown twice
  const gone = dismissed.filter((d) => !paper.crossings.some((c) => c.id === d.id));
  return (
    <section className="aside-sec" aria-label={t("Croisements")}>
      <h2 className="mini-h">{t("Croisements")}</h2>
      {failed && <div className="error-box">{failed}</div>}
      {paper.crossings.map((x) => (
        <article key={x.id} className="crossing">
          <span className="k">{x.kind === "project" ? t("Projet") : t("Idée")}</span>
          {x.url ? <a className="t" href={x.url} target="_blank" rel="noreferrer">{x.title}</a> : <span className="t">{x.title}</span>}
          <p className="r">{x.result}</p>
          <p className="c">{x.change}</p>
          <div className="verdict" role="group" aria-label={t("Ton avis sur le lien avec {title}", { title: x.title })}>
            <button type="button" className="btn xs" aria-pressed={x.verdict === "useful"}
                    onClick={() => judge(x, x.verdict === "useful" ? null : "useful")}><IconCheck size={14} /> {t("Utile")}</button>
            <button type="button" className="btn xs" onClick={() => judge(x, "useless")}><IconClose size={14} /> {t("Pas utile")}</button>
          </div>
        </article>
      ))}
      {gone.map((x) => (
        <p key={x.id} className="hint">{t("« {title} » écarté.", { title: x.title })}{" "}
          <button type="button" className="linkish" onClick={() => judge(x, null)}>{t("Annuler|undo")}</button></p>
      ))}
      {paper.crossings.length === 0 && gone.length === 0 && (
        <p className="hint">
          {paper.crossing_state === "done" ? t("Aucun croisement utile.")
            : paper.crossing_state === "waiting" ? t("Comparaison avec tes projets et tes idées à venir.")
              : <>{t("Tes projets et tes idées ne sont pas encore lus dans Notion.")} <Link to="/papers">{t("Voir pourquoi")}</Link></>}
        </p>
      )}
    </section>
  );
}
