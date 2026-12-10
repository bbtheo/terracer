-- Terracer's tables in Supabase: prices reported by visitors, and the usage log.
-- Run this once in the project's SQL editor. It can be run again safely.
--
-- Only the app's server reads and writes here, with the project's secret key.
-- Row level security is on with no policies, so the public keys reach nothing.

create table if not exists public.price_reports (
  id bigint generated always as identity primary key,
  venue_id text not null,
  item text not null check (item in ('beer', 'long_drink', 'wine', 'coffee')),
  cents integer not null check (cents between 50 and 5000),
  kind text not null check (kind in ('report', 'vouch', 'pending')),
  visit text not null,
  created_at timestamptz not null default now(),
  -- Set to true to take a wrong report out; the price before it shows again.
  hidden boolean not null default false
);
create index if not exists price_reports_venue on public.price_reports (venue_id, item, id);
-- A table made before `pending` rows existed allows two kinds only.
alter table public.price_reports drop constraint if exists price_reports_kind_check;
alter table public.price_reports add constraint price_reports_kind_check check (kind in ('report', 'vouch', 'pending'));

create table if not exists public.events (
  id bigint generated always as identity primary key,
  visit text not null,
  name text not null,
  detail jsonb not null default '{}',
  created_at timestamptz not null default now()
);
create index if not exists events_created on public.events (created_at);
create index if not exists events_visit on public.events (visit);

alter table public.price_reports enable row level security;
alter table public.events enable row level security;

-- The price shown for a venue's item is its newest `report` row that is not
-- hidden. `vouches` counts everyone else who saw that price: the vouches made
-- since, and the `pending` rows that waited for it.
-- Keep the query in step with CURRENT_PRICES_SQL in src/app/store.py.
create or replace view public.current_prices with (security_invoker = true) as
select r.venue_id, r.item, r.cents,
  (select count(*) from price_reports v
    where not v.hidden and v.venue_id = r.venue_id and v.item = r.item and v.cents = r.cents
      and ((v.kind = 'vouch' and v.id > r.id)
        or (v.kind = 'pending' and v.id < r.id and v.id > coalesce((select max(p.id) from price_reports p
          where p.kind = 'report' and not p.hidden and p.venue_id = r.venue_id and p.item = r.item and p.id < r.id), 0)))) as vouches,
  coalesce((select max(v.created_at) from price_reports v
    where v.kind = 'vouch' and not v.hidden and v.venue_id = r.venue_id
      and v.item = r.item and v.cents = r.cents and v.id > r.id), r.created_at) as confirmed_at
from price_reports r
where r.kind = 'report' and not r.hidden
  and r.id = (select max(n.id) from price_reports n
    where n.kind = 'report' and not n.hidden and n.venue_id = r.venue_id and n.item = r.item);

-- A changed price waits as a `pending` row until someone else reports the same.
-- These are the ones still waiting: newer than the price that shows.
-- Keep the query in step with WAITING_PRICES_SQL in src/app/store.py.
create or replace view public.waiting_prices with (security_invoker = true) as
select w.venue_id, w.item, w.cents, w.visit
from price_reports w
where w.kind = 'pending' and not w.hidden
  and w.id > coalesce((select max(n.id) from price_reports n
    where n.kind = 'report' and not n.hidden and n.venue_id = w.venue_id and n.item = w.item), 0);

-- Visits and what happened in them, per day (Helsinki time).
create or replace view public.usage_daily with (security_invoker = true) as
select (created_at at time zone 'Europe/Helsinki')::date as day,
  count(distinct visit) as visits,
  count(distinct visit) filter (where name = 'open' and detail ->> 'wide' = 'true') as desktop_visits,
  count(*) filter (where name = 'select') as venues_selected,
  count(*) filter (where name = 'time') as time_changes,
  count(*) filter (where name = 'date') as date_changes,
  count(*) filter (where name = 'board') as leaderboard_views,
  count(*) filter (where name = 'locate') as locate_uses,
  count(*) filter (where name = 'prices') as price_panels_opened,
  count(*) filter (where name = 'drink') as drink_changes,
  count(*) filter (where name = 'price' and detail ->> 'kind' = 'report') as prices_reported,
  count(*) filter (where name = 'price' and detail ->> 'kind' = 'vouch') as prices_vouched,
  count(*) filter (where name = 'price' and detail ->> 'kind' = 'pending') as price_changes_waiting,
  round(avg((detail ->> 'seconds')::numeric) filter (where name = 'end')) as average_seconds
from public.events
group by 1
order by 1 desc;

-- The venues people look at most, over the last 30 days.
create or replace view public.usage_venues with (security_invoker = true) as
select detail ->> 'venue' as venue_id, max(detail ->> 'name') as name,
  count(*) filter (where name = 'select') as selected,
  count(*) filter (where name = 'prices') as price_panels_opened
from public.events
where name in ('select', 'prices') and created_at > now() - interval '30 days'
group by 1
order by selected desc;

revoke all on public.price_reports, public.events, public.current_prices, public.waiting_prices, public.usage_daily, public.usage_venues from anon, authenticated;
grant select, insert, update on public.price_reports, public.events to service_role;
grant select on public.current_prices, public.waiting_prices, public.usage_daily, public.usage_venues to service_role;
