-- supabase/tests/memory_stale_review_test.sql
begin;
create extension if not exists pgtap with schema extensions;
select plan(8);
\ir memory_fixture.psql

select pg_temp.memory_put(to_jsonb(v)) from (values
  ('00000000-0000-0000-0000-0000000006a1'::uuid, 'sr from notes', 'inference', 'agent:x', '{"uri": "file:///t-review/notes.txt"}'::jsonb),
  ('00000000-0000-0000-0000-0000000006a2'::uuid, 'sr other', 'inference', 'agent:x', '{}'::jsonb)
) v(id, content, epistemic_status, writer, source);
select memory_flag_stale('file:///t-review/notes.txt', 'source removed: notes');

select is((select (c->>'kind') || ' / ' || (c->>'reason') || ' / ' || coalesce(c->>'b_id', 'none') || ' / '
                  || coalesce(c->>'b', 'none')
           from jsonb_array_elements(memory_bundle('{"facts": 0, "episodes": 0, "days": 1, "entities": 0,
                                                     "contradictions": 50}')->'contradictions') c
           where c->>'a_id' = '00000000-0000-0000-0000-0000000006a1'),
  'stale / source removed: notes / none / none', 'the bundle carries a stale item with its reason and no other side');
select throws_like($$select memory_resolve((select id from contradictions where memory_a = '00000000-0000-0000-0000-0000000006a1'),
  '00000000-0000-0000-0000-0000000006a2', null, 'agent:x')$$, '%is neither side%', 'only the stale memory can be kept');
select throws_like($$select memory_resolve((select id from contradictions where memory_a = '00000000-0000-0000-0000-0000000006a1'),
  null, null, 'agent:x')$$, '%is neither side%', 'a null keep is refused');
select is((select memory_resolve((select id from contradictions where memory_a = '00000000-0000-0000-0000-0000000006a1'),
  '00000000-0000-0000-0000-0000000006a1', 'still true', 'agent:x')->>'superseded'), null,
  'keeping the stale memory supersedes nothing');
select is((select status from memories where id = '00000000-0000-0000-0000-0000000006a1'), 'active',
  'the kept memory stays active');

-- A stale item whose memory was superseded afterwards: out of the bundle, and closable by keeping it.
select pg_temp.memory_put(to_jsonb(v)) from (values
  ('00000000-0000-0000-0000-0000000006a3'::uuid, 'sr old', 'inference', 'agent:x', '{"uri": "file:///t-review/old.txt"}'::jsonb),
  ('00000000-0000-0000-0000-0000000006a4'::uuid, 'sr new', 'inference', 'agent:x', '{}'::jsonb)
) v(id, content, epistemic_status, writer, source);
select memory_flag_stale('file:///t-review/old.txt', 'source removed: old');
update memory_facts set status = 'superseded', superseded_by = '00000000-0000-0000-0000-0000000006a4'
where id = '00000000-0000-0000-0000-0000000006a3';
select is((select count(*)::int from jsonb_array_elements(memory_bundle('{"facts": 0, "episodes": 0, "days": 1, "entities": 0,
                                                     "contradictions": 50}')->'contradictions') c
           where c->>'a_id' = '00000000-0000-0000-0000-0000000006a3'), 0,
  'a stale item of a superseded memory is not in the bundle');
select is((select memory_resolve((select id from contradictions where memory_a = '00000000-0000-0000-0000-0000000006a3'),
  '00000000-0000-0000-0000-0000000006a3', 'gone anyway', 'agent:x')->>'superseded'), null,
  'keeping the superseded memory closes its stale item');
select is((select resolved_at is not null from contradictions where memory_a = '00000000-0000-0000-0000-0000000006a3'), true,
  'the stale item is resolved');

select * from finish();
rollback;
