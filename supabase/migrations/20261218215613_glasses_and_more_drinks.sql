-- Glasses and more drinks. Each glass a drink comes in is a price of its own.
-- The drink's own name is the glass a card offers first: beer 0,5 l, long
-- drink and cider 0,33 l, wine 12 cl. Until now the card named no size for a
-- long drink or a cider, so the prices already kept under those names are
-- taken as 0,33 l. The other glasses add their size in centilitres, and a wine
-- bottle is `wine_bottle`. More drinks can be added to a card by name: four
-- beers by brand in a beer's glasses, and the rest in one measure.
alter table public.price_reports drop constraint if exists price_reports_item_check;
alter table public.price_reports add constraint price_reports_item_check
  check (item in (
    'beer', 'beer_33cl', 'beer_40cl', 'long_drink', 'long_drink_40cl', 'long_drink_50cl',
    'cider', 'cider_40cl', 'cider_50cl', 'wine', 'wine_16cl', 'wine_24cl', 'wine_bottle',
    'coffee', 'guinness', 'guinness_33cl', 'guinness_40cl', 'spaten', 'spaten_33cl',
    'spaten_40cl', 'pilsner_urquell', 'pilsner_urquell_33cl', 'pilsner_urquell_40cl',
    'paulaner', 'paulaner_33cl', 'paulaner_40cl', 'na_beer', 'seltzer', 'gin_tonic', 'spritz',
    'sparkling_wine', 'shot', 'soft_drink', 'beer_hh', 'beer_33cl_hh', 'beer_40cl_hh',
    'long_drink_hh', 'long_drink_40cl_hh', 'long_drink_50cl_hh', 'cider_hh', 'cider_40cl_hh',
    'cider_50cl_hh', 'wine_hh', 'wine_16cl_hh', 'wine_24cl_hh', 'wine_bottle_hh', 'coffee_hh',
    'guinness_hh', 'guinness_33cl_hh', 'guinness_40cl_hh', 'spaten_hh', 'spaten_33cl_hh',
    'spaten_40cl_hh', 'pilsner_urquell_hh', 'pilsner_urquell_33cl_hh',
    'pilsner_urquell_40cl_hh', 'paulaner_hh', 'paulaner_33cl_hh', 'paulaner_40cl_hh',
    'na_beer_hh', 'seltzer_hh', 'gin_tonic_hh', 'spritz_hh', 'sparkling_wine_hh', 'shot_hh',
    'soft_drink_hh'));

-- A bottle of wine costs more than the 50 euros a price could be until now.
-- The app keeps each drink's own limits (`ITEMS` in src/app/prices.py).
alter table public.price_reports drop constraint if exists price_reports_cents_check;
alter table public.price_reports add constraint price_reports_cents_check
  check (cents between 50 and 15000);

-- A drink a visitor named that the card does not list, with what it costs at
-- the venue if they said. Nothing shows on the page from it, and the drink can
-- only be priced once it is added to the list by hand: read `suggested_drinks`
-- to decide. `name` is what a visitor typed, so escape it wherever it is
-- shown. A suggestion dealt with is deleted by hand; the app deletes those
-- nobody dealt with after 90 days.
create table if not exists public.drink_suggestions (
  id bigint generated always as identity primary key,
  venue_id text not null,
  name text not null check (char_length(name) between 1 and 60),
  cents integer check (cents between 50 and 15000),
  visit text not null,
  created_at timestamptz not null default now()
);
alter table public.drink_suggestions enable row level security;

-- The drinks visitors named, the most often named first: by how many visits,
-- at how many venues, and how many of them said what it costs.
create or replace view public.suggested_drinks with (security_invoker = true) as
select lower(name) as name,
  count(distinct visit) as times,
  count(distinct venue_id) as venues,
  count(cents) as priced,
  max(created_at) as last_named
from public.drink_suggestions
group by 1
order by times desc, last_named desc;

-- Visits and what happened in them, per day (Helsinki time), now with the
-- drinks visitors named.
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
  count(*) filter (where name = 'closed' and detail ->> 'closed' = 'true') as closures_reported,
  count(*) filter (where name = 'suggest') as drinks_suggested
from public.events
group by 1
order by 1 desc;

revoke all on public.drink_suggestions, public.suggested_drinks from anon, authenticated;
grant select, insert, delete on public.drink_suggestions to service_role;
grant select on public.suggested_drinks to service_role;
