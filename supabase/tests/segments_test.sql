begin;
create extension if not exists pgtap with schema extensions;
select plan(13);
\ir memory_fixture.psql

-- Test rows are dated in the future of the live data, so they are the newest whatever else the stack holds.

-- 41 facts: a limit of 40 drops the oldest; a document chunk is no fact.
select pg_temp.memory_put(jsonb_build_object('content', 'segtest fact ' || n, 'epistemic_status', 'owner_statement',
  'writer', 'owner', 'created_at', now() + make_interval(secs => n)))
from generate_series(1, 41) n;
insert into documents (id, title, writer) values ('00000000-0000-0000-0000-0000000000c1', 'segtest', 'owner');
select pg_temp.memory_put(jsonb_build_object('content', 'segtest chunk', 'epistemic_status', 'confirmed_fact',
  'writer', 'owner', 'document_id', '00000000-0000-0000-0000-0000000000c1', 'seq', 1, 'created_at', now() + interval '1 day'));

create temp table b as select memory_bundle(
  '{"facts": 40, "episodes": 30, "days": 7, "entities": 20, "contradictions": 10}') as r;

select is(jsonb_array_length((select r->'facts' from b)), 40, '41 facts give 40');
select is((select r->'facts'->0->>'content' from b), 'segtest fact 41', 'newest first');
select ok(not exists (select 1 from b, jsonb_array_elements(r->'facts') f where f->>'content' = 'segtest fact 1'),
  'the oldest of the 41 is cut');
select ok(not exists (select 1 from b, jsonb_array_elements(r->'facts') f where f->>'content' = 'segtest chunk'),
  'a document chunk is no fact');

-- Episodes: one day old is in, eight days old is out, whatever the status.
select pg_temp.memory_put(jsonb_build_object('content', c, 'epistemic_status', 'inference', 'writer', 'owner',
  'occurred_at', at))
from (values ('segtest episode new', now() - interval '1 day'), ('segtest episode old', now() - interval '8 days')) v(c, at);
create temp table b2 as select memory_bundle(
  '{"facts": 1, "episodes": 100000, "days": 7, "entities": 20, "contradictions": 10}') as r;
select ok(exists (select 1 from b2, jsonb_array_elements(r->'episodes') e where e->>'content' = 'segtest episode new'),
  'an episode one day old is in');
select ok(not exists (select 1 from b2, jsonb_array_elements(r->'episodes') e where e->>'content' = 'segtest episode old'),
  'an episode eight days old is out');

-- Contradictions: only an open conflict.
select pg_temp.memory_put('{"id": "00000000-0000-0000-0000-0000000000a1", "content": "segtest A",
  "epistemic_status": "inference", "writer": "owner"}');
select pg_temp.memory_put('{"id": "00000000-0000-0000-0000-0000000000a2", "content": "segtest B",
  "epistemic_status": "inference", "writer": "owner"}');
insert into contradictions (id, memory_a, memory_b, kind, reason, resolved_at, created_at) values
  ('00000000-0000-0000-0000-0000000000b1', '00000000-0000-0000-0000-0000000000a1', '00000000-0000-0000-0000-0000000000a2',
   'conflict', 'resolved one', now(), now() + interval '3 days'),
  ('00000000-0000-0000-0000-0000000000b2', '00000000-0000-0000-0000-0000000000a1', '00000000-0000-0000-0000-0000000000a2',
   'duplicate', 'duplicate one', null, now() + interval '3 days'),
  ('00000000-0000-0000-0000-0000000000b3', '00000000-0000-0000-0000-0000000000a1', '00000000-0000-0000-0000-0000000000a2',
   'conflict', 'open one', null, now() + interval '3 days');
create temp table b3 as select memory_bundle(
  '{"facts": 1, "episodes": 1, "days": 7, "entities": 1, "contradictions": 10}') as r;
select is((select array_agg(c->>'reason') from b3, jsonb_array_elements(r->'contradictions') c
           where c->>'reason' in ('resolved one', 'duplicate one', 'open one')), array['open one'],
  'a resolved conflict and a duplicate are out, an open conflict is in');
select is((select c->>'a' || '/' || (c->>'b') from b3, jsonb_array_elements(r->'contradictions') c
           where c->>'reason' = 'open one'), 'segtest A/segtest B', 'both contents come with it');

-- Entities: not merged, with their newest relation.
insert into entities (id, name, type) values
  ('00000000-0000-0000-0000-0000000000e1', 'segtest Mina', 'person'),
  ('00000000-0000-0000-0000-0000000000e2', 'segtest Busan', 'place');
insert into memory_entities (memory_id, entity_id) values
  ('00000000-0000-0000-0000-0000000000a1', '00000000-0000-0000-0000-0000000000e1'),
  ('00000000-0000-0000-0000-0000000000a2', '00000000-0000-0000-0000-0000000000e1');
insert into relations (subject_id, predicate, object_id, memory_id) values
  ('00000000-0000-0000-0000-0000000000e1', 'lives_in', '00000000-0000-0000-0000-0000000000e2',
   '00000000-0000-0000-0000-0000000000a1');
create temp table b4 as select memory_bundle(
  '{"facts": 1, "episodes": 1, "days": 7, "entities": 100000, "contradictions": 1}') as r;
select is((select e->>'relation' || '/' || (e->>'type') from b4, jsonb_array_elements(r->'entities') e
           where e->>'name' = 'segtest Mina'), 'segtest Mina lives_in segtest Busan/person',
  'an entity comes with its type and newest relation');

-- Segments: an item joins the newest segment; a replacement copies items atomically.
insert into agents (id, slug, name) values ('00000000-0000-0000-0000-0000000000d1', 'segtest', 'Segtest');
insert into sessions (id, agent_id, provider, model, state) values
  ('00000000-0000-0000-0000-0000000000f1', '00000000-0000-0000-0000-0000000000d1', 'p', 'm', 'open');
insert into transcript_items (id, session_id, role, content) values
  (900000001, '00000000-0000-0000-0000-0000000000f1', 'user', '{"text": "before"}');
insert into session_segments (session_id, seq, summary) values ('00000000-0000-0000-0000-0000000000f1', 1, 's');
insert into transcript_items (id, session_id, role, content) values
  (900000002, '00000000-0000-0000-0000-0000000000f1', 'user', '{"text": "after"}');
select is((select array_agg(segment order by id) from transcript_items
           where session_id = '00000000-0000-0000-0000-0000000000f1'), array[0, 1],
  'an item inserted after segment 1 exists gets segment = 1');

select is(segment_replace('00000000-0000-0000-0000-0000000000f1', 'two', 'bundle', array[900000001, 900000002]),
  '{"seq": 2, "summary": "two", "bundle": "bundle"}'::jsonb, 'a replacement makes the next segment');
select is((select array_agg(content->>'text' order by id) from segment_items('00000000-0000-0000-0000-0000000000f1', 2)), array['before', 'after'],
  'it references the items in order in the new segment');
select is((select count(*)::int from transcript_items
           where session_id = '00000000-0000-0000-0000-0000000000f1' and segment < 2), 2,
  'the older items stay where they were');

select * from finish();
rollback;
