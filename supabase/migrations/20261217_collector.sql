-- LivePath collector tables (docs/data-pipeline.md). Run once in the Supabase SQL editor.
-- Safe to re-run: every statement is IF NOT EXISTS. Row level security is on with no
-- policies, so only the service key (the app server and the collector) can read or write.

create table if not exists companies (
  id bigserial primary key,
  name text not null unique,
  domain text,
  category text,
  provider text,                -- greenhouse | lever | ashby
  slug text,
  board_verified boolean,       -- false/null: board found by discovery, not yet confirmed
  source text not null default 'seed' check (source in ('seed', 'user', 'funding')),
  status text not null default 'active'
    check (status in ('proposed', 'active', 'pending_discovery', 'no_board', 'suggested', 'rejected')),
  leadership_total integer,     -- leadership postings on the board at the last check
  added_by text,                -- user id for source = 'user'
  last_checked_at timestamptz,
  created_at timestamptz not null default now()
);

create table if not exists leaders (
  id bigserial primary key,
  company text not null,
  name text not null,
  title text,
  focus text,
  profile_url text,
  source text,
  departed_at timestamptz,
  verified_at timestamptz,
  created_at timestamptz not null default now(),
  unique (company, name)
);

create table if not exists leader_statements (
  id bigserial primary key,
  company text not null,
  leader_name text not null,
  text text not null,           -- exact words, verified to appear at source_url
  source_url text not null,
  source_title text,
  source_type text,             -- company_blog | newsroom | hn | podcast | earnings
  published_at timestamptz,
  verified_at timestamptz not null default now(),
  topics text[] not null default '{}',
  discovered_at timestamptz not null default now(),
  unique (leader_name, source_url)
);
create index if not exists leader_statements_company_idx on leader_statements (company);

create table if not exists funding_events (
  id bigserial primary key,
  company text not null,
  round text,
  amount_usd bigint,
  announced_at timestamptz,
  source_url text not null,
  source_title text,
  discovered_at timestamptz not null default now(),
  unique (company, source_url)
);

create table if not exists user_companies (
  user_id text not null,
  company text not null,
  created_at timestamptz not null default now(),
  primary key (user_id, company)
);

alter table companies enable row level security;
alter table leaders enable row level security;
alter table leader_statements enable row level security;
alter table funding_events enable row level security;
alter table user_companies enable row level security;
