begin;
create extension if not exists pgtap with schema extensions;
select plan(5);
\ir memory_fixture.psql

select pg_temp.memory_put(jsonb_build_object('id', '00000000-0000-0000-0000-00000000bb0' || n, 'content', 'sj ' || n,
  'epistemic_status', 'inference', 'writer', 'agent:x')) from generate_series(1, 4) n;

-- 1 replaces 2; the later extraction of 2 says the opposite.
select pg_temp.memory_extract('{"memory": "00000000-0000-0000-0000-00000000bb01", "judgments": [
  {"memory": "00000000-0000-0000-0000-00000000bb02", "kind": "supersedes", "reason": "newer"}]}');
select is(pg_temp.memory_extract('{"memory": "00000000-0000-0000-0000-00000000bb02", "judgments": [
  {"memory": "00000000-0000-0000-0000-00000000bb01", "kind": "supersedes", "reason": "newer"}]}'), true,
  'the extraction of a superseded memory still finishes');
select is((select array_agg(status order by id) from memories where id in
  ('00000000-0000-0000-0000-00000000bb01', '00000000-0000-0000-0000-00000000bb02')), array['active', 'superseded'],
  'two memories that supersede each other never both leave the search');

-- 3 was replaced while the model answered: no pair waits for the owner, and 4 is not contested.
select memory_supersede('00000000-0000-0000-0000-00000000bb03', '00000000-0000-0000-0000-00000000bb01');
select pg_temp.memory_extract('{"memory": "00000000-0000-0000-0000-00000000bb03", "judgments": [
  {"memory": "00000000-0000-0000-0000-00000000bb04", "kind": "contradicts", "reason": "other"}]}');
select pg_temp.memory_extract('{"memory": "00000000-0000-0000-0000-00000000bb04", "judgments": [
  {"memory": "00000000-0000-0000-0000-00000000bb03", "kind": "duplicate", "reason": "same"}]}');
select is((select count(*)::int from contradictions
           where '00000000-0000-0000-0000-00000000bb03' in (memory_a, memory_b) and resolved_at is null), 0,
  'a superseded memory opens no pair, on either side');
select is((select status from memories where id = '00000000-0000-0000-0000-00000000bb04'), 'active',
  'and contests no current memory');
select is((select superseded_by::text from memories where id = '00000000-0000-0000-0000-00000000bb02'),
  '00000000-0000-0000-0000-00000000bb01', 'the first replacement stands');

select * from finish();
rollback;
