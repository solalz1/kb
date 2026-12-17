import { api, type PaperSummary, type PapersOverview } from "../api";
import { useQuery } from "../cache";
import { Lines } from "../components/Skeleton";
import { lang, locale, t } from "../i18n";
import { IconBack } from "../icons";
import { fullDate, plural } from "../kinds";
import { Link } from "../nav";
import { keys } from "../queries";

const money = (n: number) => n.toLocaleString(locale, { style: "currency", currency: "USD", maximumFractionDigits: n < 0.1 ? 3 : 2 });

/** The research papers of Veille, each with its idea, and how good their crossings with the projects are. */
export default function Papers() {
  const query = useQuery(keys.papers, api.papers, { maxAge: 10_000, poll: 15_000 });
  const data = query.data ?? null;
  return (
    <div className="page papers-page">
      <Link className="back phone-only" to="/"><IconBack size={18} /> {t("Veille")}</Link>
      <div className="title-block">
        <h1 className="title">{t("Papiers")}</h1>
        <p className="lede">{t("Claude lit chaque papier en entier, t'en fait une fiche, et cherche ce qu'il change pour tes projets et tes idées.")}</p>
      </div>
      {query.error && <div className="error-box">{query.error}</div>}
      {data && <>
        {data.items.length > 0 && (
          <div className="stat-tiles">
            <div><b>{data.items.length}</b><span>{t(data.items.length > 1 ? "papiers" : "papier")}</span></div>
            <div><b>{data.judged ? t("{a} sur {b}", { a: data.useful, b: data.judged }) : "0"}</b>
              <span>{data.judged ? t("croisements utiles, parmi ceux que tu as jugés") : t("croisement jugé")}</span></div>
            {data.cost_per_paper !== null && <div><b>{money(data.cost_per_paper)}</b><span>{t("par papier, en moyenne")}</span></div>}
          </div>
        )}
        <Notices data={data} />
      </>}
      {data === null && !query.error ? (
        <div className="wiki-list" aria-busy="true">{[0, 1, 2].map((i) => <div key={i} className="wiki-card"><Lines n={2} widths={["55%", "90%"]} /></div>)}</div>
      ) : data?.items.length === 0 ? (
        <div className="kraft-box">
          {t("Partage un lien arXiv, il arrive ici tout seul. Pour un papier en PDF, ouvre sa fiche et choisis « C'est un papier ».")}
        </div>
      ) : (
        <div className="wiki-list">{data?.items.map((p) => <PaperRow key={p.id} paper={p} />)}</div>
      )}
    </div>
  );
}

function PaperRow({ paper: p }: { paper: PaperSummary }) {
  const idea = p.ideas?.[lang] ?? p.idea;
  const state = p.item_status === "error" || p.status === "error" ? t("lecture en échec")
    : !p.idea ? t("lecture en cours…")
      : p.crossings ? plural(p.crossings, t("croisement"), t("croisements")) : "";
  return (
    <Link to={`/item/${p.id}`} className="wiki-card paper-row">
      <span className="t">{p.title || t("Sans titre")}</span>
      {idea && <span className="d">{idea}</span>}
      <span className="m">{[p.author, p.published_at && fullDate(p.published_at), state].filter(Boolean).join(" · ")}</span>
    </Link>
  );
}

/** What keeps the crossings from being complete: a database not set or refused, pages that say too little. */
function Notices({ data }: { data: PapersOverview }) {
  const { project, idea, thin } = data.contexts;
  const bases = [{ base: project, name: t("Projets"), variable: "NOTION_PROJECTS_DB" }, { base: idea, name: t("Idées"), variable: "NOTION_IDEAS_DB" }];
  const unset = bases.filter((b) => !b.base.configured);
  return <>
    {bases.filter((b) => b.base.ok === false).map((b) => (
      <div key={b.variable} className="warn">
        {b.base.error === "access"
          ? t("Notion refuse l'accès à ta base {name}. Dans Notion, ouvre son menu « … », puis Connexions, et ajoute la connexion de la KB. Nouvel essai dans l'heure.", { name: b.name })
          : b.base.error === "token" ? t("Notion refuse le jeton de la KB : ta base {name} n'est pas lue. Vérifie NOTION_TOKEN.", { name: b.name })
            : t("Ta base {name} n'a pas pu être lue en entier : {detail}", { name: b.name, detail: b.base.detail ?? "" })}
      </div>
    ))}
    {unset.length > 0 && (
      <div className="warn">{t("Pour croiser tes papiers avec Notion, colle le lien de la base dans cette variable du serveur : {vars}.",
        { vars: unset.map((b) => `${b.variable} (${b.name})`).join(", ") })}</div>
    )}
    {data.cross_error && <div className="warn">{t("La dernière comparaison a échoué : {error}. Nouvel essai dans l'heure.", { error: data.cross_error })}</div>}
    {thin.length > 0 && (
      <details className="thin-list">
        <summary>{plural(thin.length, t("projet ou idée trop peu décrit, pas comparé"), t("projets ou idées trop peu décrits, pas comparés"))}</summary>
        <ul className="points">{thin.map((x, i) => <li key={i}>{x.url ? <a href={x.url} target="_blank" rel="noreferrer">{x.title}</a> : x.title}</li>)}</ul>
        <p className="hint">{t("Deux phrases dans leur page Notion suffisent.")}</p>
      </details>
    )}
  </>;
}
