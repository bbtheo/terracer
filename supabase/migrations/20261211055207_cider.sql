-- Cider gets its own price. Until now one item covered "long drink or cider";
-- the prices reported under it stay as long drink prices.
alter table public.price_reports drop constraint if exists price_reports_item_check;
alter table public.price_reports add constraint price_reports_item_check
  check (item in ('beer', 'long_drink', 'cider', 'wine', 'coffee'));
