// Client de l'API KB. Le jeton est saisi une fois (Réglages) et gardé sur l'appareil.
import { cache } from "./cache";
import { lang, t } from "./i18n";

export type Kind =
  | "tweet" | "article" | "youtube" | "video" | "audio" | "pdf"
  | "image" | "document" | "note" | "repo" | "paper";

// "main" = la veille ; "perso" = développement personnel
export type Space = "main" | "perso" | "hn";

/** A story of the HN space: its score and its discussion on Hacker News (metadata.hn). */
export interface HnMeta {
  id: string;
  points: number;
  comments: number;
  discussion_url: string;
  article_unreadable?: boolean;
}

export interface ItemSummary {
  id: string;
  kind: Kind | null;
  status: "pending" | "processing" | "ready" | "error";
  error: string | null;
  title: string | null;
  source_url: string | null;
  author: string | null;
  site_name: string | null;
  published_at: string | null;
  created_at: string;
  summary: string | null;
  tags: string[];
  thumbnail: string | null;
  user_note: string | null;
  pinned: boolean;
  archived: boolean;
  space: Space;
  category: string | null;
  excerpt?: string | null;
  file_mime?: string | null;
  /** Same card in another language, e.g. { en: { title, summary, key_points, use_cases } }: see i18n.localized */
  translations?: Record<string, ItemTranslation>;
  entry_date?: string | null;   // journal notes: the day they belong to
  folder_id?: string | null;    // the folder it's filed in (by Claude, or by hand)
  duration?: number | null;     // seconds, for a video or a podcast
  hn?: HnMeta | null;           // a story of the HN space
}

/** One of the user's folders (backend/app/folders.py). */
export interface Folder {
  id: string;
  name: string;
  description: string | null;
  position: number;
  count: number;
}

export interface JournalEntry {
  id: string;
  kind: Kind | null;
  status: ItemSummary["status"];
  title: string | null;
  own_title: string | null;     // the title the user gave it (null: the one in `title` is Claude's)
  text: string | null;          // the user's own words (or the title of a link filed in the journal)
  source_url: string | null;
  created_at: string;
  updated_at: string;
  day: string;
}

/** « Ce jour-là »: what was written on the same day some months or years before. */
export interface JournalEcho {
  months: number;               // 1, 3, 6, then 12, 24… (years)
  date: string;
  entries: JournalEntry[];
}

export interface ItemTranslation { title?: string | null; summary?: string | null; key_points?: string[]; use_cases?: string[] }

export interface Entity { name: string; type: string }
export interface Action { id: number; text: string; kind: string | null; done: boolean }
export interface Link { id: string; title: string; kind: Kind; source_url: string | null; reason: string; similarity: number }

export interface ItemDetail extends ItemSummary {
  content: string | null;
  key_points: string[];
  entities: Entity[];
  use_cases: string[];
  genre: string | null;
  metadata: Record<string, any>;
  author_url: string | null;
  file_url: string | null;
  file_name: string | null;
  input_url: string | null;
  input_text?: string | null;
  links: Link[];
  actions: Action[];
  language: string | null;
  paper?: PaperDetail | null;   // a research paper's reading card and crossings
}

/** A paper's reading card, written by Claude from its whole text (backend/app/papers.py). */
export interface PaperCard {
  idea: string;
  problem: string;
  method: string[];
  results: { text: string; page: number | null; to_check: boolean }[];   // to_check: a number not found on its page
  limits: string[];
  concepts: { name: string; explanation: string }[];
  sections: { title: string; page: number | null; why: string }[];
  unread: number[];             // the paper's pages Claude didn't read
  abstract_only: boolean;
  cut: boolean;
}

/** What a paper changes for one of the user's projects or ideas, which live in Notion. */
export interface Crossing {
  id: number;
  title: string;
  url: string | null;
  kind: "project" | "idea";
  result: string;
  change: string;
  verdict: "useful" | null;     // a useless one is never sent back
}

export interface PaperDetail {
  status: "pending" | "ready" | "error";
  error: string | null;
  card: PaperCard | null;
  translations: Record<string, PaperCard>;
  crossings: Crossing[];
  crossing_state: "off" | "waiting" | "done";
}

export interface PaperSummary {
  id: string;
  title: string | null;
  author: string | null;
  published_at: string | null;
  created_at: string;
  item_status: ItemSummary["status"];
  status: PaperDetail["status"] | null;
  idea: string | null;
  ideas: Record<string, string> | null;      // the idea in the other language
  crossings: number;
}

interface NotionBase { configured: boolean; ok?: boolean; count?: number; error?: "access" | "token" | "other"; detail?: string }

export interface PapersOverview {
  items: PaperSummary[];
  judged: number;
  useful: number;
  cost_per_paper: number | null;             // US dollars
  contexts: { project: NotionBase; idea: NotionBase; at: string | null;
              thin: { title: string; url: string | null; kind: "project" | "idea" }[] };
  cross_error: string | null;
}

export interface SourceCard {
  n: number;
  id: string;
  title: string | null;
  kind: Kind | "wiki" | null;
  /** a page of the wiki (kind "wiki"): where it opens, its section */
  slug?: string;
  section?: WikiSection;
  author: string | null;
  source_url: string | null;
  kb_url: string;
  published_at: string | null;
  thumbnail_url: string | null;
  summary: string;
  space?: Space;
  category?: string | null;
  translations?: Record<string, ItemTranslation>;
}

export interface ModelOption {
  id: string;
  label: string;
  note: string;
  default: boolean;
}

export interface NotionStatus {
  configured: boolean;
  spaces: Space[];
  missing?: string[];
  synced?: number;
  pending?: number;
  url?: string | null;
  journal_url?: string | null;  // the Journal database: one page per day written
  journal_days?: number;
  last_sync_at?: string | null;
  last_error?: string | null;
  last_error_at?: string | null;
  language?: string;           // language of the copy (cards, headings, columns)
  languages?: string[];        // languages the cards exist in
}

export type ChatMode = "ask" | "project" | "advice";
/** Where a question's answer comes from: the wiki's pages, or the items search finds (RAG). */
export type AskSource = "wiki" | "rag";
/** Where a question looks: the user's saves (Veille + Perso), the HN space, or both. */
export type AskScope = "mine" | "hn" | "both";

export type WikiSection = "personal" | "research" | "reading" | "business" | "competitive";
export type WikiKind = "theme" | "entity" | "book" | "synthesis" | "answer";

export interface WikiPageSummary {
  id: string;
  title: string;
  slug: string;
  section: WikiSection;
  kind: WikiKind;
  summary: string | null;
  updated_at: string;
  updated_by: "claude" | "user";
  n_sources: number;
}

export interface WikiLogEntry {
  id: number;
  at: string;
  kind: "ingest" | "lint" | "answer" | "edit" | "sync";
  title: string;
  detail: { pages?: string[]; created?: string[]; takeaways?: string[]; fixed?: { title: string; reason: string }[];
            merged?: { from: string; into: string }[]; question?: string; deleted?: boolean | string[]; source?: string;
            nothing?: boolean; replaced_claude_update?: boolean };
}

export interface WikiSuggestion { text: string; kind: "question" | "source" | "action" | "link" }

export interface ObsidianStatus {
  configured: boolean;
  missing?: string[];
  repo?: string;
  branch?: string;
  url?: string;
  last_sync_at?: string | null;
  last_error?: string | null;
  last_error_at?: string | null;
  /** notes the sync couldn't take (a title clash…): left as they are in the repository */
  skipped?: { path: string; reason: string }[];
}

export interface WikiOverview {
  enabled: boolean;
  sections: { key: WikiSection; label: string; label_en: string; count: number }[];
  pages: WikiPageSummary[];
  queue: { pending: number; running: number; errors: number; current: { kind: string; title: string | null } | null };
  last_lint: { at: string; title: string; detail: WikiLogEntry["detail"] } | null;
  suggestions: { at: string | null; items: WikiSuggestion[] };
  obsidian: ObsidianStatus;
}

export interface WikiPageDetail extends WikiPageSummary {
  content: string;
  links: string[];
  revision: number;
  archived: boolean;
  created_at: string;
  sources: SourceCard[];
  refs: Record<string, { id: string; title: string | null }>;
  links_resolved: Record<string, string>;
  backlinks: { id: string; title: string; slug: string; section: WikiSection; summary: string | null }[];
  history: { revision: number; author: "claude" | "user"; reason: string | null; created_at: string }[];
  merged_into: { slug: string; title: string } | null;
  /** its note's path in the Obsidian vault, without .md */
  vault_path: string;
}

export interface WikiJob { id: number; kind: string; status: "pending" | "running" | "done" | "error"; error: string | null;
                           result: { slug?: string; title?: string } }

// --- Agent de veille (digests) ---
export type DigestKind = "daily" | "weekly";

export interface DigestEntry {
  key: string;
  section: string;
  title: string;
  summary: string;
  why: string;
  url: string;
  source: string;
  author: string | null;
  person: string | null;
  kind: string;
  published_at: string | null;
  in_kb: boolean;
  hidden?: boolean;
  links?: { discussion?: string; arxiv?: string };
}

export interface DigestProject {
  key: string;
  title: string;
  pitch: string;
  why_now: string;
  refs: string[];
  learn: string;
  plan: string[];
  deliverable: string;
  effort: string;
  difficulty: 1 | 2 | 3;
  kind: string;
}

export interface Digest {
  id: number;
  kind: DigestKind;
  title: string;
  period_start: string;
  period_end: string;
  status: "generating" | "ready" | "error";
  headline: string | null;
  error: string | null;
  created_at: string;
  updated_at: string;
  content?: string | null;
  data: { entries?: DigestEntry[]; trends?: { text: string; refs: string[] }[]; projects?: DigestProject[];
          projects_pending?: boolean };
  feedback: { target: "entry" | "project"; entry_key: string; vote: number; item_id: string | null }[];
}

export interface DigestSummary {
  id: number;
  kind: DigestKind;
  title: string;
  period_start: string;
  status: Digest["status"];
  headline: string | null;
  n_entries: number;
  n_projects: number;
}

export interface Watch {
  id: number;
  kind: "person" | "feed";
  name: string;
  x_handle: string | null;
  url: string | null;
  feed_url: string | null;
  origin: "manual" | "auto" | "default" | "suggested" | "x_follow";
  status: "active" | "suggested" | "muted";
  note: string | null;
  last_ok_at: string | null;
  last_error: string | null;
}

export interface Interests {
  profile: { summary?: string; topics?: { name: string; weight: number }[]; avoid?: string[]; level?: string;
             computed_at?: string };
  text: string;
  people: Watch[];
  feeds: Watch[];
  schedule: { enabled: boolean; hour: number; timezone: string; email: boolean; x: boolean };
  x_follow: XFollow;
}

/** The user's X account, whose follows join the digest's people (backend/app/digest/following.py). */
export interface XFollow {
  configured: boolean;
  available: boolean;          // X_BEARER_TOKEN is set
  username: string | null;
  following_count: number | null;
  import_cost: number;         // USD, to import every account followed so far
  imported_at: string | null;
  last_sync_at: string | null;
  last_added: string[];
  added_total: number;
  last_error: string | null;
}

/** What the KB costs, by service (backend/app/costs.py). Amounts in USD. */
export interface CostService {
  id: string;
  name: string;
  kind: "metered" | "plan";
  url: string;
  prepaid: boolean;
  free_tokens: number | null;
  in_use: boolean;
  month: number;
  total: number;
  monthly: number | null;
  /** month and total come from the service itself (the Claude Console), not from the KB's measure */
  synced: boolean;
  sync_error: string | null;
  kb_month: number;
  kb_total: number;
  tokens: number | null;
  before: number | null;
  balance: number | null;
  balance_at: string | null;
  remaining: number | null;
  /** the balance comes from the service (X credits), not from one noted by hand */
  remaining_synced: boolean;
  limit: number | null;
  left_this_month: number | null;
}

export interface Costs {
  month: number;
  total: number;
  measured_since: string | null;
  started: string;
  anthropic_admin: boolean;
  services: CostService[];
}

export interface TodoAction extends Action {
  item_id: string;
  item_title: string | null;
  item_kind: Kind | null;
  source_url: string | null;
  created_at: string;
}

const TOKEN_KEY = "kb_token";
const BASE_KEY = "kb_api_base";

function read(key: string): string {
  try { return localStorage.getItem(key) ?? ""; } catch { return ""; }
}
function write(key: string, value: string) {
  try { value ? localStorage.setItem(key, value) : localStorage.removeItem(key); } catch { /* stockage indisponible */ }
}

/** Shared sign-in (SSO_URL on the server, read from /api/health by App): no token on this device, the session cookie
 *  of the sign-in service opens the app. Empty when it's off. */
export const sso = { login: "" };

/** Off to the shared sign-in page, which brings you back to this exact page. */
export function goSignIn() {
  try { const u = new URL(sso.login); u.searchParams.set("next", window.location.href); window.location.replace(u.href); }
  catch { window.location.replace(sso.login); }
}

/** The token when this device has one; otherwise the session cookie, with a header other sites can't add. */
function authHeaders(headers: Headers = new Headers()): Headers {
  if (auth.token) headers.set("Authorization", `Bearer ${auth.token}`);
  else headers.set("X-KB-Client", "web");
  return headers;
}

/** Forget the token on this device (and end the shared session): the app goes back to its sign-in page (App listens). */
export const signOut = async () => {
  auth.token = "";
  if (sso.login) {
    try { await fetch(`${auth.base}/api/logout`, { method: "POST", headers: { "X-KB-Client": "web" } }); } catch { /* offline */ }
  }
  window.dispatchEvent(new Event("kb:unauthorized"));
};

export const auth = {
  get token() { return read(TOKEN_KEY); },
  set token(v: string) { write(TOKEN_KEY, v.trim()); },
  get base() { return read(BASE_KEY) || (import.meta.env.VITE_API_URL as string | undefined) || ""; },
  set base(v: string) { write(BASE_KEY, v.trim().replace(/\/$/, "")); },
};

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

/** Every call but a GET changes something: the cache is checked again once it's done (cache.ts). */
async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const change = init.method && init.method !== "GET" ? cache.changeStarted() : 0;
  try {
    const headers = authHeaders(new Headers(init.headers));
    if (init.body && !(init.body instanceof FormData)) headers.set("Content-Type", "application/json");
    const res = await fetch(`${auth.base}${path}`, { ...init, headers });
    if (!res.ok) {
      let detail = res.statusText;
      try { detail = (await res.json()).detail ?? detail; } catch { /* corps non JSON */ }
      if (res.status === 401) window.dispatchEvent(new Event("kb:unauthorized"));
      throw new ApiError(res.status, t(String(detail)));
    }
    return await (res.json() as Promise<T>);
  } finally {
    if (change) cache.changeDone(change);
  }
}

export type IngestResult = { ok: boolean; message: string; id: string; items: { id: string; duplicate: boolean }[] };

/** Files go through XMLHttpRequest, the only way to follow the upload: a 25 MB PDF can take a minute. */
function upload(form: FormData, onProgress: (fraction: number) => void): Promise<IngestResult> {
  const change = cache.changeStarted();
  return new Promise<IngestResult>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${auth.base}/api/ingest`);
    authHeaders().forEach((value, name) => xhr.setRequestHeader(name, value));
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) onProgress(e.loaded / e.total); };
    xhr.onload = () => {
      let body: { detail?: string } & Partial<IngestResult> = {};
      try { body = JSON.parse(xhr.responseText); } catch { /* corps non JSON */ }
      if (xhr.status >= 200 && xhr.status < 300) return resolve(body as IngestResult);
      if (xhr.status === 401) window.dispatchEvent(new Event("kb:unauthorized"));
      reject(new ApiError(xhr.status, t(body.detail ?? (xhr.statusText || `Erreur ${xhr.status}`))));
    };
    xhr.onerror = () => reject(new ApiError(0, t("Envoi interrompu : vérifie ta connexion et garde l'app ouverte pendant l'envoi.")));
    xhr.ontimeout = xhr.onerror;
    xhr.onabort = xhr.onerror;
    xhr.send(form);
  }).finally(() => cache.changeDone(change));
}

const qs = (params: Record<string, string | number | boolean | undefined | null>) => {
  const p = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => v !== undefined && v !== null && v !== "" && p.set(k, String(v)));
  const s = p.toString();
  return s ? `?${s}` : "";
};

export interface ItemPatch {
  title: string;
  user_note: string;
  summary: string;          // the card's text written by hand (empty: Claude writes it again at « Retraiter »)
  key_points: string[];
  use_cases: string[];
  tags: string[];
  pinned: boolean;
  archived: boolean;
  space: Space;
  category: string | null;
  content: string;
  entry_date: string;
  folder_id: string | null;
}

/** A list of strings as the API sends it. Older cards may hold a list as one text (JSON, "<item>…</item>…", or one
 * entry per line), and a page must never crash on that. */
export function textList(v: unknown): string[] {
  if (Array.isArray(v)) return v.filter((x) => typeof x === "string" || typeof x === "number").map(String).filter((x) => x.trim());
  if (typeof v !== "string") return [];
  if (v.trimStart().startsWith("[")) {
    try { const parsed = JSON.parse(v); if (Array.isArray(parsed)) return textList(parsed); } catch { /* not JSON: read it as text */ }
  }
  const tagged = [...v.matchAll(/<item>([\s\S]*?)<\/item>/g)].map((m) => m[1].trim()).filter(Boolean);
  if (tagged.length) return tagged;
  return v.split("\n").map((l) => l.replace(/^\s*[-*•]\s*/, "").trim()).filter((l) => l && !/^<\/?\w+>$/.test(l));
}

const objects = <T,>(v: unknown, key: string): T[] =>
  Array.isArray(v) ? v.filter((x) => x && typeof x === "object" && typeof (x as Record<string, unknown>)[key] === "string") as T[] : [];

function cleanTranslations(v: unknown): Record<string, ItemTranslation> | undefined {
  if (!v || typeof v !== "object") return undefined;
  const out: Record<string, ItemTranslation> = {};
  for (const [lang, tr] of Object.entries(v as Record<string, ItemTranslation>)) {
    if (!tr || typeof tr !== "object") continue;
    out[lang] = { ...tr, key_points: textList(tr.key_points), use_cases: textList(tr.use_cases) };
  }
  return out;
}

/** Lists in the shape the pages expect, whatever an old or malformed card holds. */
export function cleanSummary<T extends ItemSummary>(item: T): T {
  return { ...item, tags: textList(item.tags), translations: cleanTranslations(item.translations) };
}

export function cleanDetail(item: ItemDetail): ItemDetail {
  return {
    ...cleanSummary(item),
    key_points: textList(item.key_points),
    use_cases: textList(item.use_cases),
    entities: objects<Entity>(item.entities, "name"),
    links: objects<Link>(item.links, "id"),
    actions: objects<Action>(item.actions, "text"),
    metadata: item.metadata && typeof item.metadata === "object" ? item.metadata : {},
  };
}

export const api = {
  health: () => request<{ ok: boolean; sso_login?: string | null; real_url?: string | null }>("/api/health"),
  /** `in`: where a search looks (all, mine, main, perso, hn, folder:<id>), over `space` and `folder`. */
  items: (params: { q?: string; kind?: string; tag?: string; entity?: string; space?: Space; category?: string;
                    folder?: string; limit?: number; offset?: number; archived?: boolean; in?: string }) =>
    request<{ items: ItemSummary[]; total: number; search: boolean }>(`/api/items${qs(params)}`)
      .then((r) => ({ ...r, items: r.items.map(cleanSummary) })),
  /** `view`: counts as the user opening it (once per visit; a refresh in the background doesn't). */
  item: (id: string, view = true) => request<ItemDetail>(`/api/items/${id}${view ? "" : "?view=false"}`).then(cleanDetail),
  patch: (id: string, body: Partial<ItemPatch>) =>
    request<{ ok: boolean; requeued?: boolean }>(`/api/items/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  createNote: (body: { content: string; title?: string; space: Space; category?: string | null; tags?: string[];
                        entry_date?: string; folder?: string }) =>
    request<{ ok: boolean; id: string }>("/api/notes", { method: "POST", body: JSON.stringify(body) }),
  remove: (id: string) => request<{ ok: boolean }>(`/api/items/${id}`, { method: "DELETE" }),
  /** « Récupérer maintenant »: today's best Hacker News stories now (at most 30 a day). */
  runHn: () => request<{ added?: number; skipped?: number; busy?: boolean }>("/api/hn/run", { method: "POST" }),
  journalMonth: (month: string) =>
    request<{ month: string; today: string; days: Record<string, number> }>(`/api/journal${qs({ month })}`),
  journalDay: (day: string) => request<{ date: string; entries: JournalEntry[]; echoes?: JournalEcho[] }>(`/api/journal/${day}`),
  papers: () => request<PapersOverview>("/api/papers"),
  /** « C'est un papier » on a PDF, or not one after all; on a paper, reads its card again. */
  setPaper: (id: string, isPaper = true) =>
    request<{ ok: boolean }>(`/api/items/${id}/paper`, { method: "POST", body: JSON.stringify({ is_paper: isPaper }) }),
  judgeCrossing: (id: number, verdict: "useful" | "useless" | null) =>
    request<{ ok: boolean }>(`/api/crossings/${id}`, { method: "PUT", body: JSON.stringify({ verdict }) }),
  reprocess: (id: string) => request<{ ok: boolean }>(`/api/items/${id}/reprocess`, { method: "POST" }),
  ingest: (body: { url?: string; text?: string; note?: string; space?: Space; category?: string; folder?: string;
                   entry_date?: string; title?: string }) =>
    request<IngestResult>("/api/ingest", { method: "POST", body: JSON.stringify(body) }),
  uploadFiles: upload,
  tags: (space?: Space) => request<{ tag: string; count: number }[]>(`/api/tags${qs({ space })}`),
  entities: (space?: Space) =>
    request<{ name: string; type: string; count: number }[]>(`/api/entities${qs({ limit: 60, space })}`),
  categories: () => request<{ id: string; label: string; plural: string; count: number }[]>("/api/categories"),
  actions: (includeDone = false) => request<TodoAction[]>(`/api/actions${qs({ include_done: includeDone })}`),
  setAction: (id: number, done: boolean) =>
    request<{ ok: boolean }>(`/api/actions/${id}`, { method: "PATCH", body: JSON.stringify({ done }) }),
  resurface: (space?: Space) => request<ItemSummary[]>(`/api/resurface${qs({ count: 4, space })}`),
  models: () => request<ModelOption[]>("/api/models"),
  thinking: () => request<{ enabled: boolean }>("/api/settings/thinking"),
  setThinking: (enabled: boolean) =>
    request<{ enabled: boolean }>("/api/settings/thinking", { method: "PUT", body: JSON.stringify({ enabled }) }),
  stats: () => request<{ total: number; this_week: number; open_actions: number; by_kind: { kind: Kind; n: number }[];
                         by_status: Record<string, number>; by_space: Partial<Record<Space, number>> }>("/api/stats"),
  notion: () => request<NotionStatus>("/api/notion"),
  digests: (kind?: DigestKind) => request<DigestSummary[]>(`/api/digests${qs({ kind, limit: 40 })}`),
  digest: (id: number) => request<Digest>(`/api/digests/${id}`),
  latestDigest: (kind: DigestKind) => request<Digest | null>(`/api/digests/latest${qs({ kind })}`),
  generateDigest: (kind: DigestKind) =>
    request<{ ok: boolean; id: number }>("/api/digests/generate", { method: "POST", body: JSON.stringify({ kind }) }),
  moreProjects: (id: number) => request<{ ok: boolean }>(`/api/digests/${id}/projects`, { method: "POST" }),
  regenerateDigest: (id: number) => request<{ ok: boolean; id: number }>(`/api/digests/${id}/regenerate`, { method: "POST" }),
  digestFeedback: (id: number, body: { target: "entry" | "project"; key: string; vote: number }) =>
    request<{ ok: boolean; item_id?: string | null }>(`/api/digests/${id}/feedback`, { method: "POST", body: JSON.stringify(body) }),
  interests: () => request<Interests>("/api/interests"),
  setInterests: (text: string) => request<{ ok: boolean }>("/api/interests", { method: "PUT", body: JSON.stringify({ text }) }),
  refreshInterests: () => request<Interests["profile"]>("/api/interests/refresh", { method: "POST" }),
  addWatch: (body: { name?: string; x_handle?: string; url?: string; note?: string }) =>
    request<Watch>("/api/watch", { method: "POST", body: JSON.stringify(body) }),
  patchWatch: (id: number, body: { status?: Watch["status"]; name?: string }) =>
    request<Watch>(`/api/watch/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  removeWatch: (id: number) => request<{ ok: boolean }>(`/api/watch/${id}`, { method: "DELETE" }),
  costs: () => request<Costs>("/api/costs"),
  setCosts: (service: string, body: { balance?: number; clear_balance?: boolean; before?: number; monthly?: number; limit?: number }) =>
    request<Costs>(`/api/costs/${service}`, { method: "PUT", body: JSON.stringify(body) }),
  linkX: (username: string) => request<XFollow>("/api/x-follow", { method: "PUT", body: JSON.stringify({ username }) }),
  syncX: () => request<XFollow>("/api/x-follow/sync", { method: "POST" }),
  importX: () => request<XFollow>("/api/x-follow/import", { method: "POST" }),
  notionSync: () => request<{ ok: boolean }>("/api/notion/sync", { method: "POST" }),
  notionLanguage: (language: string) =>
    request<NotionStatus>("/api/notion/language", { method: "PUT", body: JSON.stringify({ language }) }),
  folders: () => request<{ folders: Folder[]; unfiled: number }>("/api/folders"),
  createFolder: (body: { name: string; description?: string }) =>
    request<Folder>("/api/folders", { method: "POST", body: JSON.stringify(body) }),
  updateFolder: (id: string, body: { name?: string; description?: string; position?: number }) =>
    request<Folder>(`/api/folders/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  deleteFolder: (id: string) => request<{ ok: boolean }>(`/api/folders/${id}`, { method: "DELETE" }),
  sortFolders: () =>
    request<{ sorted: number; filed: number; folders: Folder[]; unfiled: number }>("/api/folders/sort", { method: "POST" }),
  wiki: () => request<WikiOverview>("/api/wiki"),
  wikiPage: (key: string) => request<WikiPageDetail>(`/api/wiki/pages/${encodeURIComponent(key)}`),
  wikiLog: () => request<WikiLogEntry[]>("/api/wiki/log"),
  wikiLint: () => request<{ job_id: number }>("/api/wiki/lint", { method: "POST" }),
  wikiJob: (id: number) => request<WikiJob>(`/api/wiki/jobs/${id}`),
  keepAnswer: (body: { question: string; answer: string; sources: SourceCard[] }) =>
    request<{ job_id: number }>("/api/wiki/answers", { method: "POST", body: JSON.stringify(body) }),
  wikiSchema: () => request<{ text: string }>("/api/wiki/schema"),
  setWikiSchema: (text: string) =>
    request<{ text: string }>("/api/wiki/schema", { method: "PUT", body: JSON.stringify({ text }) }),
  wikiSync: () => request<{ ok: boolean }>("/api/wiki/sync", { method: "POST" }),
  wikiZip: async () => {
    const res = await fetch(`${auth.base}/api/wiki/export`, { headers: authHeaders() });
    if (!res.ok) throw new ApiError(res.status, t("Export impossible"));
    return res.blob();
  },
  exportZip: async (files = false, language: string = lang) => {
    const res = await fetch(`${auth.base}/api/export${qs({ files: files || undefined, lang: language })}`,
                            { headers: authHeaders() });
    if (!res.ok) throw new ApiError(res.status, t("Export impossible"));
    return res.blob();
  },
};

export type ChatEvent =
  | { type: "status"; text: string }
  | { type: "plan"; summary: string; queries: string[] }
  | { type: "sources"; sources: SourceCard[]; query?: string }
  | { type: "delta"; text: string }
  | { type: "error"; text: string }
  | { type: "fallback"; source: AskSource }
  | { type: "done" };

export async function streamChat(
  body: { messages: { role: "user" | "assistant"; content: string }[]; mode: ChatMode; kinds?: string[]; model?: string;
          source?: AskSource; scope?: AskScope },
  onEvent: (e: ChatEvent) => void,
  signal?: AbortSignal,
) {
  const res = await fetch(`${auth.base}/api/chat`, {
    method: "POST",
    headers: authHeaders(new Headers({ "Content-Type": "application/json" })),
    body: JSON.stringify({ ...body, lang }),   // Claude answers in the interface language
    signal,
  });
  if (!res.ok || !res.body) throw new ApiError(res.status, t("Le chat ne répond pas"));
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let idx;
    while ((idx = buffer.indexOf("\n\n")) !== -1) {
      const block = buffer.slice(0, idx);
      buffer = buffer.slice(idx + 2);
      for (const line of block.split("\n")) {
        if (line.startsWith("data: ")) onEvent(JSON.parse(line.slice(6)));
      }
    }
  }
}
