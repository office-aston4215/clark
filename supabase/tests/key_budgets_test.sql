begin;
create extension if not exists pgtap with schema extensions;
select plan(6);
insert into api_keys (id, provider, kind, label, priority) values
  ('00000000-0000-0000-0000-0000000000b1', 'openai', 'api_key', 'budget', 900001);
insert into key_usage (key_id, at, amount, model) values
  ('00000000-0000-0000-0000-0000000000b1', now() - interval '1 hour', 1.5, 'a'),
  ('00000000-0000-0000-0000-0000000000b1', now() - interval '2 hours', null, 'no-price'),
  ('00000000-0000-0000-0000-0000000000b1', now() - interval '3 days', 4, 'a'),
  ('00000000-0000-0000-0000-0000000000b1', now() - interval '41 days', 9, 'a');
create temp table spent as select * from key_spent(jsonb_build_array(
  jsonb_build_object('key_id', '00000000-0000-0000-0000-0000000000b1', 'span', 'five_hour', 'since', now() - interval '5 hours'),
  jsonb_build_object('key_id', '00000000-0000-0000-0000-0000000000b1', 'span', 'week', 'since', now() - interval '7 days'),
  jsonb_build_object('key_id', '00000000-0000-0000-0000-0000000000b1', 'span', 'month', 'since', now() + interval '1 hour')));
select results_eq($$select used, unpriced from spent where span = 'five_hour'$$, $$values (1.5::numeric, '{no-price}'::text[])$$,
  'only what came since the start, and the model without a price');
select is((select used from spent where span = 'week'), 5.5::numeric, 'a longer span holds more');
select results_eq($$select used, unpriced from spent where span = 'month'$$, $$values (0::numeric, '{}'::text[])$$, 'nothing used is 0');
select is((history_prune() ->> 'key_usage')::int, 1, 'use older than the longest span goes');
select throws_ok($$insert into key_budgets values ('00000000-0000-0000-0000-0000000000b1', 'week', 0, now())$$, '23514', null,
  'a budget is more than nothing');
delete from api_keys where id = '00000000-0000-0000-0000-0000000000b1';
select is((select count(*)::int from key_usage where key_id = '00000000-0000-0000-0000-0000000000b1'), 0, 'a removed key takes its use along');
select * from finish();
rollback;
