-- supabase/tests/memory_stale_test.sql
begin;
create extension if not exists pgtap with schema extensions;
select plan(13);
\ir memory_fixture.psql

select document_store('{"writer": "owner", "epistemic_status": "external_info", "document": {"title": "Plan",
  "uri": "file:///t-stale/plan.txt", "chunks": [{"seq": 0, "content": "st v1"}]}}');
select pg_temp.memory_put(to_jsonb(v)) from (values
  ('00000000-0000-0000-0000-0000000005a1'::uuid, 'st from plan', 'inference', 'agent:x', 'active',
   '{"uri": "file:///t-stale/plan.txt"}'::jsonb, now()),
  ('00000000-0000-0000-0000-0000000005a2'::uuid, 'st superseded', 'inference', 'agent:x', 'superseded',
   '{"uri": "file:///t-stale/plan.txt"}'::jsonb, now()),
  ('00000000-0000-0000-0000-0000000005a3'::uuid, 'st elsewhere', 'inference', 'agent:x', 'active',
   '{"uri": "file:///t-stale/other.txt"}'::jsonb, now()),
  ('00000000-0000-0000-0000-0000000005a4'::uuid, 'st not extracted', 'inference', 'agent:x', 'active',
   '{"uri": "file:///t-stale/plan.txt"}'::jsonb, null::timestamptz)
) v(id, content, epistemic_status, writer, status, source, extracted_at);
select pg_temp.memory_put(jsonb_build_object('id', '00000000-0000-0000-0000-0000000005a5', 'content', 'st derived',
  'epistemic_status', 'external_info', 'writer', 'owner', 'source', '{"uri": "file:///t-stale/plan.txt"}'::jsonb,
  'derived_from', (select id from documents where uri = 'file:///t-stale/plan.txt'), 'extracted_at', now()));

create function pg_temp.open_stale(p uuid) returns text language sql as $$
  select string_agg(reason, ' | ' order by created_at, id) from contradictions
  where memory_a = p and kind = 'stale' and resolved_at is null $$;

select is(memory_flag_stale('file:///t-stale/plan.txt', 'probe'), 2,
  'the active facts written from the uri are flagged; superseded and derived ones are not');
delete from contradictions where reason = 'probe';

select document_store('{"writer": "owner", "epistemic_status": "external_info", "document": {"title": "Plan",
  "uri": "file:///t-stale/plan.txt", "chunks": [{"seq": 0, "content": "st v1"}]}}');
select is(pg_temp.open_stale('00000000-0000-0000-0000-0000000005a1'), null, 'a store with the same digest flags nothing');

select document_store('{"writer": "owner", "epistemic_status": "external_info", "document": {"title": "Plan",
  "uri": "file:///t-stale/plan.txt", "chunks": [{"seq": 0, "content": "st v2"}]}}');
select is(pg_temp.open_stale('00000000-0000-0000-0000-0000000005a1'), 'source changed: Plan',
  'a changed document flags what was written from it');
select is((select status from memories where id = '00000000-0000-0000-0000-0000000005a1'), 'active',
  'a stale flag does not change the status');

select document_store('{"writer": "owner", "epistemic_status": "external_info", "document": {"title": "Plan 2",
  "uri": "file:///t-stale/plan.txt", "chunks": [{"seq": 0, "content": "st v3"}]}}');
select is(pg_temp.open_stale('00000000-0000-0000-0000-0000000005a1'), 'source changed: Plan 2',
  'one open stale row per memory, with the latest reason');

update memory_processing set claimed_by = 't-stale', claimed_at = now()
where item_id = '00000000-0000-0000-0000-0000000005a4' and stage = 'extract';
select memory_apply_extraction('{"memory": "00000000-0000-0000-0000-0000000005a4"}', 't-stale');
select is(pg_temp.open_stale('00000000-0000-0000-0000-0000000005a4'), 'source changed: Plan 2',
  'the extraction of a memory keeps its stale flag');

insert into ingest_sources (id, kind, location) values ('00000000-0000-0000-0000-0000000005b1', 'local', 'C:/t-stale');
insert into ingest_files (source_id, key, version, document_id, file_identity) values
  ('00000000-0000-0000-0000-0000000005b1', 'plan.txt', 'v1',
   (select id from documents where uri = 'file:///t-stale/plan.txt'), 'fid-1');
select ok(ingest_move('00000000-0000-0000-0000-0000000005b1', 'plan.txt', 'moved.txt', 'fid-1', 'v1',
  'file:///t-stale/moved.txt'), 'the file moves');
select is((select source->>'uri' from memory_content where id = '00000000-0000-0000-0000-0000000005a1'),
  'file:///t-stale/moved.txt', 'a move rewrites the source uri of the memories written from it');
select is((select source->>'uri' from memory_content where id = '00000000-0000-0000-0000-0000000005a3'),
  'file:///t-stale/other.txt', 'other sources are left as they are');

select memory_delete((select id from documents where uri = 'file:///t-stale/moved.txt'));
select is(pg_temp.open_stale('00000000-0000-0000-0000-0000000005a1'), 'source removed: Plan 2',
  'a removed document flags what was written from it');

select memory_delete('00000000-0000-0000-0000-0000000005a1');
select is((select count(*)::int from contradictions where memory_a = '00000000-0000-0000-0000-0000000005a1'), 0,
  'deleting the memory takes its stale rows');

select throws_ok($$insert into contradictions (memory_a, memory_b, kind) values
  ('00000000-0000-0000-0000-0000000005a3', '00000000-0000-0000-0000-0000000005a4', 'stale')$$,
  '23514', null, 'a stale row has no other side');
select throws_ok($$insert into contradictions (memory_a, kind) values ('00000000-0000-0000-0000-0000000005a3', 'conflict')$$,
  '23514', null, 'a conflict has two sides');

select * from finish();
rollback;
