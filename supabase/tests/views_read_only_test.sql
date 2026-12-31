begin;
create extension if not exists pgtap with schema extensions;
select plan(14);
\ir memory_fixture.psql

create function pg_temp.vec() returns extensions.vector language sql as $$
  select ('[' || array_to_string(array_fill(0.1::float8, array[1024]), ',') || ']')::extensions.vector $$;

-- memories is a read projection: no write goes through it.
select throws_ok($$insert into memories (content, epistemic_status, writer) values ('vr x', 'inference', 'owner')$$,
  null, 'cannot insert into view "memories"', 'an insert through memories is refused');
select pg_temp.memory_put('{"id": "00000000-0000-0000-0000-00000000ee01", "content": "vr probe",
  "epistemic_status": "inference", "writer": "owner"}');
select throws_ok($$update memories set status = 'contested' where id = '00000000-0000-0000-0000-00000000ee01'$$,
  null, 'cannot update view "memories"', 'an update through memories is refused');
select throws_ok($$delete from memories where id = '00000000-0000-0000-0000-00000000ee01'$$,
  null, 'cannot delete from view "memories"', 'a delete through memories is refused');

-- messages takes inserts only (its rules stay in messages_write).
insert into messages (id, from_agent, label, body)
select '00000000-0000-0000-0000-00000000ee11', id, 'conversation', 'vr spoken' from agents where slug = 'core';
insert into messages (id, from_agent, label, body)
select '00000000-0000-0000-0000-00000000ee12', id, 'report', 'vr report' from agents where slug = 'core';
select is((select count(*)::int from message_delivery where message_id in
  ('00000000-0000-0000-0000-00000000ee11', '00000000-0000-0000-0000-00000000ee12')), 2,
  'an insert through messages writes content and delivery');
select throws_ok($$update messages set read_at = now() where id = '00000000-0000-0000-0000-00000000ee12'$$,
  null, 'cannot update view "messages"', 'an update through messages is refused');
select throws_ok($$delete from messages where id = '00000000-0000-0000-0000-00000000ee12'$$,
  null, 'cannot delete from view "messages"', 'a delete through messages is refused');

-- cut and unheard stay on Core's conversation messages to the owner.
select lives_ok($$update message_delivery set cut = true, unheard = true
  where message_id = '00000000-0000-0000-0000-00000000ee11'$$, 'a conversation message can be cut and unheard');
select throws_ok($$update message_delivery set unheard = true where message_id = '00000000-0000-0000-0000-00000000ee12'$$,
  'P0001', 'cut and unheard are only allowed on core conversation messages', 'a report is never unheard');

-- memory_fact_add: a fact with its embed job open and its extract job as given.
create temp table f as select memory_fact_add('vr fact', 'inference', null, null, null, 'owner', '{}', null, null,
  '{"category": "uncategorized"}') as id;
select is((select array_agg(stage || ':' || (finished_at is null)::text order by stage) from memory_processing
           where item_id = (select id from f)), array['embed:true', 'extract:true'], 'a new fact has two open jobs');

-- memory_embedded is fenced by the embed claim and opens extraction.
update memory_processing set claimed_by = 'vr', claimed_at = now() where item_id = (select id from f) and stage = 'embed';
select is(memory_embedded((select id from f), pg_temp.vec(), 'other'), false, 'a stale embedding is refused');
select is(memory_embedded((select id from f), pg_temp.vec(), 'vr'), true, 'the holder stores the embedding');
select is((select stage from pg_temp.memory_job((select id from f))), 'extract', 'the open job is now extraction');

-- memory_failed puts the problem on the open job, which the view shows.
update memory_processing set claimed_by = 'vr', claimed_at = now() where item_id = (select id from f) and stage = 'extract';
select is(memory_failed((select id from f), 'vr boom', 'vr'), true, 'the holder reports a failure');
select is((select extract_problem || ' ' || (claimed_by is null)::text from memories where id = (select id from f)),
  'vr boom true', 'the view shows the problem of the open job, unclaimed');

select * from finish();
rollback;
