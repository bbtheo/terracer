-- Happy hours: when a venue has one, what its drinks cost then, and visitors'
-- reports that a venue has closed for good.

-- A drink's happy hour price is a price of its own, under the drink's name with `_hh`.
alter table public.price_reports drop constraint if exists price_reports_item_check;
alter table public.price_reports add constraint price_reports_item_check
  check (item in ('beer', 'long_drink', 'cider', 'wine', 'coffee',
    'beer_hh', 'long_drink_hh', 'cider_hh', 'wine_hh', 'coffee_hh'));

-- A venue's happy hour: the weekdays as bits with Monday the lowest, and its
-- start and end in minutes from midnight. All zero says the venue has none.
create table if not exists public.happy_hours (
  id bigint generated always as identity primary key,
  venue_id text not null,
  days integer not null check (days between 0 and 127),
  start_min integer not null check (start_min between 0 and 1440),
  end_min integer not null check (end_min between 0 and 1440),
  kind text not null check (kind in ('report', 'vouch', 'pending')),
  visit text not null,
  created_at timestamptz not null default now(),
  -- Set to true to take a wrong report out; the happy hour before it shows again.
  hidden boolean not null default false
);
create index if not exists happy_hours_venue on public.happy_hours (venue_id, id);

-- A visitor said a venue has closed for good (`closed`), or took that back.
-- Nothing follows from a row by itself: check the venue, then leave it out in
-- data/venue_overrides.json.
create table if not exists public.closure_reports (
  id bigint generated always as identity primary key,
  venue_id text not null,
  closed boolean not null,
  visit text not null,
  created_at timestamptz not null default now()
);
create index if not exists closure_reports_venue on public.closure_reports (venue_id);

alter table public.happy_hours enable row level security;
alter table public.closure_reports enable row level security;

-- The happy hour shown for a venue is its newest `report` row that is not
-- hidden, counted and dated the way a price is.
-- Keep the query in step with CURRENT_HAPPY_HOURS_SQL in src/app/store.py.
create or replace view public.current_happy_hours with (security_invoker = true) as
select r.venue_id, r.days, r.start_min, r.end_min,
  (select count(*) from happy_hours v
    where not v.hidden and v.venue_id = r.venue_id and v.days = r.days and v.start_min = r.start_min and v.end_min = r.end_min
      and ((v.kind = 'vouch' and v.id > r.id)
        or (v.kind = 'pending' and v.id < r.id and v.id > coalesce((select max(p.id) from happy_hours p
          where p.kind = 'report' and not p.hidden and p.venue_id = r.venue_id and p.id < r.id), 0)))) as vouches,
  coalesce((select max(v.created_at) from happy_hours v
    where v.kind = 'vouch' and not v.hidden and v.venue_id = r.venue_id
      and v.days = r.days and v.start_min = r.start_min and v.end_min = r.end_min and v.id > r.id), r.created_at) as confirmed_at
from happy_hours r
where r.kind = 'report' and not r.hidden
  and r.id = (select max(n.id) from happy_hours n
    where n.kind = 'report' and not n.hidden and n.venue_id = r.venue_id);

-- A changed happy hour waits as a `pending` row until someone else reports the same.
-- Keep the query in step with WAITING_HAPPY_HOURS_SQL in src/app/store.py.
create or replace view public.waiting_happy_hours with (security_invoker = true) as
select w.venue_id, w.days, w.start_min, w.end_min, w.visit
from happy_hours w
where w.kind = 'pending' and not w.hidden
  and w.id > coalesce((select max(n.id) from happy_hours n
    where n.kind = 'report' and not n.hidden and n.venue_id = w.venue_id), 0);

-- The venues visitors have called closed, the most often named first.
create or replace view public.reported_closed with (security_invoker = true) as
select venue_id,
  count(*) filter (where closed) as said_closed,
  count(*) filter (where not closed) as taken_back,
  max(created_at) filter (where closed) as last_said
from public.closure_reports
group by venue_id
order by said_closed desc, last_said desc;

-- Visits and what happened in them, per day (Helsinki time), now with the
-- price cards checked in one go, happy hours and closures.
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
  round(avg((detail ->> 'seconds')::numeric) filter (where name = 'end')) as average_seconds,
  count(*) filter (where name = 'check') as cards_checked,
  count(*) filter (where name = 'happy_hour') as happy_hours_reported,
  count(*) filter (where name = 'closed' and detail ->> 'closed' = 'true') as closures_reported
from public.events
group by 1
order by 1 desc;

revoke all on public.happy_hours, public.closure_reports, public.current_happy_hours, public.waiting_happy_hours, public.reported_closed from anon, authenticated;
grant select, insert, update on public.happy_hours, public.closure_reports to service_role;
grant select on public.current_happy_hours, public.waiting_happy_hours, public.reported_closed to service_role;
