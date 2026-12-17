-- Research papers (app/papers.py): a reading card per paper, and what it changes for the user's projects and ideas,
-- which live in Notion (app/contexts.py reads them). Idempotent and safe to re-run at every start.

-- -----------------------------------------------------------------------------
-- A paper's reading: one row per item of kind 'paper' the user saved. The row is also its place in the queue.
-- -----------------------------------------------------------------------------
create table if not exists public.papers (
  item_id         uuid primary key references public.items (id) on delete cascade,
  status          text not null default 'pending' check (status in ('pending', 'ready', 'error')),
  attempts        int  not null default 0,
  next_attempt_at timestamptz,
  error           text,
  requested_at    timestamptz not null default clock_timestamp(),  -- a reading started before a newer request is dropped
  card            jsonb,                                   -- in the main language
  translations    jsonb not null default '{}'::jsonb,      -- {"en": {...}}: the same card, same order
  read_at         timestamptz,
  crossed_at      timestamptz,                             -- null: not compared with the projects and ideas yet
  cross_failures  int  not null default 0,
  created_at      timestamptz not null default now()
);
create index if not exists papers_queue_idx on public.papers (status, next_attempt_at);

-- -----------------------------------------------------------------------------
-- What papers are compared with: the user's projects and business ideas, as read in Notion (never written there)
-- -----------------------------------------------------------------------------
create table if not exists public.contexts (
  id             uuid primary key default gen_random_uuid(),
  page_id        text not null unique,                     -- the Notion page
  kind           text not null check (kind in ('project', 'idea')),
  title          text not null,
  url            text,
  label          text,                                     -- its selects ("En cours · Recherche"), for Claude
  content        text not null default '',
  thin           boolean not null default false,           -- hardly more than a title: not compared
  fingerprint    text not null,
  embedding      extensions.vector(1024),
  gone           boolean not null default false,           -- no longer in its Notion database: hidden, verdicts kept
  changed_at     timestamptz not null default clock_timestamp(),
  crossed_at     timestamptz,
  cross_failures int  not null default 0,
  created_at     timestamptz not null default now()
);

create table if not exists public.crossings (
  id         bigserial primary key,
  item_id    uuid not null references public.items (id) on delete cascade,
  context_id uuid not null references public.contexts (id) on delete cascade,
  result     text not null,                                -- what the paper found that matters here
  change     text not null,                                -- what it changes, concretely
  position   int  not null default 0,
  verdict    text check (verdict in ('useful', 'useless')),
  judged_at  timestamptz,
  created_at timestamptz not null default now(),
  unique (item_id, context_id)
);
create index if not exists crossings_context_idx on public.crossings (context_id);

-- -----------------------------------------------------------------------------
-- Supabase: nothing exposed through the public REST API (the backend connects directly)
-- -----------------------------------------------------------------------------
alter table public.papers    enable row level security;
alter table public.contexts  enable row level security;
alter table public.crossings enable row level security;

do $$
declare r text;
begin
  foreach r in array array['anon', 'authenticated'] loop
    if exists (select 1 from pg_roles where rolname = r) then
      execute format('revoke all on public.papers, public.contexts, public.crossings from %I', r);
      execute format('revoke all on all sequences in schema public from %I', r);
    end if;
  end loop;
end $$;
