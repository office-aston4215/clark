begin;
create extension if not exists pgtap with schema extensions;
create extension if not exists dblink with schema extensions;
select plan(22);
\ir memory_fixture.psql

-- Results of memory_write by name.
create temp table w (k text primary key, r jsonb);
create function pg_temp.wid(name text) returns uuid language sql as $$ select (r->>'id')::uuid from w where k = name $$;

insert into w values ('a', memory_write(
  '{"content": "Mina  moved to Busan.", "epistemic_status": "owner_statement", "writer": "owner",
    "occurred_at": "2026-01-05T00:00:00Z"}'));
select ok((select (r->>'id') is not null and not r ? 'merged' from w where k = 'a'), 'a write returns an id');

insert into w values ('a2', memory_write(
  '{"content": " mina moved to busan. ", "epistemic_status": "owner_statement", "writer": "agent:core",
    "occurred_at": "2026-01-05T00:00:00Z"}'));
select is((select r from w where k = 'a2'), jsonb_build_object('id', pg_temp.wid('a'), 'merged', true),
  'the same write (case and spaces aside, same dates) returns the old id with merged');

insert into w select 'b', memory_write(jsonb_build_object(
  'content', 'Mina moved to Daegu.', 'epistemic_status', 'owner_statement', 'writer', 'owner',
  'supersedes', pg_temp.wid('a')));
select is((select status || ' by ' || (superseded_by = pg_temp.wid('b'))::text from memories where id = pg_temp.wid('a')),
  'superseded by true', 'a write with supersedes marks the old memory superseded by the new one');

insert into w values ('f', memory_write(
  '{"content": "The office is on floor 7.", "epistemic_status": "confirmed_fact", "writer": "owner"}'));
select throws_ok(
  format($$select memory_write('{"content": "The office is on floor 9.", "epistemic_status": "inference",
    "writer": "agent:core", "supersedes": "%s"}')$$, pg_temp.wid('f')),
  'P0001', 'only the owner can supersede a confirmed fact', 'an agent cannot supersede a confirmed fact');

insert into w values ('d', memory_write(
  '{"writer": "owner", "epistemic_status": "external_info", "document": {"title": "Lease", "uri": null,
    "chunks": [{"seq": 0, "content": "Lease part one"}, {"seq": 1, "content": "Lease part two"},
               {"seq": 2, "content": "Lease part three"}]}}'));
create temp table doc_before as
  select count(*)::int as n from memories where document_id = pg_temp.wid('d');
do $$ begin perform memory_delete((select (r->'memories'->>1)::uuid from w where k = 'd')); end $$;
select is(
  (select array[(select n from doc_before), (select count(*)::int from memories where document_id = pg_temp.wid('d'))]),
  array[3, 2], 'a document write makes one memory per chunk; deleting one chunk keeps the others');

select ok(exists (select 1 from memory_search('{"query_text": "Daegu"}') s where (s->>'id')::uuid = pg_temp.wid('b')),
  'memory_search finds a memory by query_text alone, before any embedding');

select is(
  array[exists (select 1 from memory_search('{"query_text": "Mina moved to Busan"}') s
                where (s->>'id')::uuid = pg_temp.wid('a')),
        exists (select 1 from memory_search('{"query_text": "Mina moved to Busan", "include_superseded": true}') s
                where (s->>'id')::uuid = pg_temp.wid('a'))],
  array[false, true], 'a superseded memory is found only with include_superseded');

-- 60 memories found by full text and trigram alone, all with the same rank: legs of 50 would return 50.
select pg_temp.memory_put(to_jsonb(v)) from (select 'zqlegprobe note ' || i, 'inference', 'owner' from generate_series(1, 60) i) v(content, epistemic_status, writer);
select is((select count(*)::int from memory_search('{"query_text": "zqlegprobe", "limit": 55}')), 55,
  'memory_search returns `limit` rows when more match, past the 50 candidates of a leg');

-- PPR: Orion -r1- Vega -r2- Lyra; the target is linked to Lyra (two relations from the query's entity), the
-- unrelated memory to an entity outside that graph. Neither memory's text matches the query.
insert into entities (id, name, type) values
  ('00000000-0000-0000-0000-0000000000e1', 'Orion', 'project'),
  ('00000000-0000-0000-0000-0000000000e2', 'Vega', 'person'),
  ('00000000-0000-0000-0000-0000000000e3', 'Lyra', 'place'),
  ('00000000-0000-0000-0000-0000000000e4', 'Draco', 'place'),
  ('00000000-0000-0000-0000-0000000000e5', 'Cygnus', 'person');
select pg_temp.memory_put(to_jsonb(v)) from (values
  ('00000000-0000-0000-0000-0000000000c1', 'first relation note', 'inference', 'owner'),
  ('00000000-0000-0000-0000-0000000000c2', 'second relation note', 'inference', 'owner'),
  ('00000000-0000-0000-0000-0000000000c3', 'the lighthouse keeper writes a log', 'inference', 'owner'),
  ('00000000-0000-0000-0000-0000000000c4', 'the bakery opens early', 'inference', 'owner')) v(id, content, epistemic_status, writer);
insert into relations (subject_id, predicate, object_id, memory_id) values
  ('00000000-0000-0000-0000-0000000000e1', 'works_with', '00000000-0000-0000-0000-0000000000e2',
   '00000000-0000-0000-0000-0000000000c1'),
  ('00000000-0000-0000-0000-0000000000e3', 'home_of', '00000000-0000-0000-0000-0000000000e2',
   '00000000-0000-0000-0000-0000000000c2'),
  ('00000000-0000-0000-0000-0000000000e4', 'near', '00000000-0000-0000-0000-0000000000e5',
   '00000000-0000-0000-0000-0000000000c2');
insert into memory_entities (memory_id, entity_id) values
  ('00000000-0000-0000-0000-0000000000c3', '00000000-0000-0000-0000-0000000000e3'),
  ('00000000-0000-0000-0000-0000000000c4', '00000000-0000-0000-0000-0000000000e4');
create temp table ppr_hits as select s from memory_search('{"query_text": "Orion"}') s;
select ok(
  (select (s->'ranks'->>'ppr') is not null from ppr_hits where s->>'id' = '00000000-0000-0000-0000-0000000000c3')
  and coalesce((select (s->>'score')::float8 from ppr_hits where s->>'id' = '00000000-0000-0000-0000-0000000000c4'), 0)
      < (select (s->>'score')::float8 from ppr_hits where s->>'id' = '00000000-0000-0000-0000-0000000000c3'),
  'PPR ranks a memory two relations from the query''s entity above an unrelated one');

-- contradicts: two owner statements both become contested; against a confirmed fact only the claim does.
select pg_temp.memory_put(to_jsonb(v)) from (values
  ('00000000-0000-0000-0000-0000000000d1', 'Claim one', 'owner_statement', 'owner'),
  ('00000000-0000-0000-0000-0000000000d2', 'Claim two', 'owner_statement', 'owner'),
  ('00000000-0000-0000-0000-0000000000d3', 'Claim three', 'confirmed_fact', 'owner'),
  ('00000000-0000-0000-0000-0000000000d4', 'Claim four', 'inference', 'agent:core')) v(id, content, epistemic_status, writer);
do $$
begin
  perform pg_temp.memory_extract('{"memory": "00000000-0000-0000-0000-0000000000d2", "judgments":
    [{"memory": "00000000-0000-0000-0000-0000000000d1", "kind": "contradicts", "reason": "differs"}]}');
  perform pg_temp.memory_extract('{"memory": "00000000-0000-0000-0000-0000000000d4", "judgments":
    [{"memory": "00000000-0000-0000-0000-0000000000d3", "kind": "contradicts", "reason": "differs"}]}');
end $$;
select is(
  (select jsonb_build_object(
     'status', (select jsonb_agg(status order by id) from memories where content like 'Claim %'),
     'conflicts', (select count(*)::int from contradictions where kind = 'conflict'
                   and memory_a in ('00000000-0000-0000-0000-0000000000d2', '00000000-0000-0000-0000-0000000000d4')),
     'extracted', (select count(*)::int from memories where content like 'Claim %' and extracted_at is not null))),
  '{"status": ["contested", "contested", "active", "contested"], "conflicts": 2, "extracted": 2}'::jsonb,
  'contradicts makes a conflict row and both memories contested unless one is a confirmed fact');

insert into entities (id, name, type, aliases) values
  ('00000000-0000-0000-0000-0000000000a1', 'Kim', 'person', '{}'),
  ('00000000-0000-0000-0000-0000000000a2', 'Kim Minsu', 'person', '{Minsu}');
insert into relations (subject_id, predicate, object_id, memory_id) values
  ('00000000-0000-0000-0000-0000000000a2', 'merge_probe', '00000000-0000-0000-0000-0000000000e1',
   '00000000-0000-0000-0000-0000000000c1');
do $$ begin perform entity_merge('00000000-0000-0000-0000-0000000000a2', '00000000-0000-0000-0000-0000000000a1'); end $$;
select is(
  (select jsonb_build_object(
     'subject', (select subject_id from relations where predicate = 'merge_probe'),
     'aliases', e.aliases,
     'merged_into', (select merged_into from entities where id = '00000000-0000-0000-0000-0000000000a2'))
   from entities e where e.id = '00000000-0000-0000-0000-0000000000a1'),
  '{"subject": "00000000-0000-0000-0000-0000000000a1", "aliases": ["Kim Minsu", "Minsu"],
    "merged_into": "00000000-0000-0000-0000-0000000000a1"}'::jsonb,
  'entity_merge moves relations and aliases');

select is((select value from settings where key = 'memory.model'), 'null'::jsonb, 'setting memory.model exists');

-- Fix round 1.
insert into w select 'n', memory_write(jsonb_build_object(
  'content', 'Claim one, corrected.', 'epistemic_status', 'owner_statement', 'writer', 'owner',
  'supersedes', '00000000-0000-0000-0000-0000000000d1'));
do $$
begin
  perform memory_delete(pg_temp.wid('n'));
  perform memory_delete(pg_temp.wid('b'));
end $$;
select is(
  array[(select status from memories where id = '00000000-0000-0000-0000-0000000000d1'),
        (select status from memories where id = pg_temp.wid('a'))],
  array['contested', 'active'],
  'deleting the newer memory restores the older one contested when an open conflict marks it, else active');

insert into w values ('e', memory_write(
  '{"writer": "owner", "epistemic_status": "external_info", "document": {"title": "Second",
    "chunks": [{"seq": 0, "content": "Second part one"}, {"seq": 1, "content": "Second part two"}]}}'));
do $$
begin
  perform memory_delete((select (r->'memories'->>0)::uuid from w where k = 'd'));
  perform memory_delete((select (r->'memories'->>2)::uuid from w where k = 'd'));
  perform memory_delete(pg_temp.wid('e'));
end $$;
select is(
  array[(select count(*)::int from documents where id in (pg_temp.wid('d'), pg_temp.wid('e'))),
        (select count(*)::int from memories where document_id = pg_temp.wid('e'))],
  array[0, 0], 'deleting a document deletes its chunks; deleting its last chunk deletes the document');

select throws_ok(
  $$select memory_write('{"writer": "owner", "epistemic_status": "external_info", "document": {"title": "Twice",
    "chunks": [{"seq": 0, "content": "x"}, {"seq": 0, "content": "y"}]}}')$$,
  '23505', null, 'a chunk number is unique within its document');

select pg_temp.memory_put(to_jsonb(v)) from (values
  ('00000000-0000-0000-0000-0000000000b1', 'rerun probe', 'inference', 'owner')) v(id, content, epistemic_status, writer);
do $$
begin
  perform pg_temp.memory_extract('{"memory": "00000000-0000-0000-0000-0000000000b1",
    "entities": [{"ref": "new:1", "name": "Rerun Probe Entity", "type": "other", "aliases": []}],
    "judgments": [{"memory": "00000000-0000-0000-0000-0000000000d3", "kind": "contradicts", "reason": "x"}]}');
  perform pg_temp.memory_extract('{"memory": "00000000-0000-0000-0000-0000000000b1",
    "judgments": [{"memory": "00000000-0000-0000-0000-0000000000d3", "kind": "contradicts", "reason": "x"}]}');
end $$;
select is(
  array[(select count(*)::int from entities where name = 'Rerun Probe Entity'),
        (select count(*)::int from contradictions where memory_a = '00000000-0000-0000-0000-0000000000b1')],
  array[0, 1], 'an extraction rerun leaves no orphan entity and no duplicate pair');

select throws_ok(
  $$select pg_temp.memory_extract('{"memory": "00000000-0000-0000-0000-0000000000b1",
    "judgments": [{"memory": "00000000-0000-0000-0000-0000000000b1", "kind": "supersedes"}]}')$$,
  'P0001', 'a judgment names the memory itself', 'a memory is never judged against itself');

insert into entities (id, name, type) values
  ('00000000-0000-0000-0000-0000000000a3', 'Lee', 'person'),
  ('00000000-0000-0000-0000-0000000000a4', 'Lee Jiwoo', 'person');
insert into relations (subject_id, predicate, object_id, memory_id) values
  ('00000000-0000-0000-0000-0000000000a4', 'same_as', '00000000-0000-0000-0000-0000000000a3',
   '00000000-0000-0000-0000-0000000000c1');
do $$ begin perform entity_merge('00000000-0000-0000-0000-0000000000a4', '00000000-0000-0000-0000-0000000000a3'); end $$;
select is((select count(*)::int from relations where predicate = 'same_as'), 0,
  'merging two related entities leaves no self-relation');

-- The memory process. A rerun keeps a pair the owner resolved and does not make it again.
select pg_temp.memory_put(to_jsonb(v)) from (values
  ('00000000-0000-0000-0000-000000000101', 'Rerun X', 'owner_statement', 'owner'),
  ('00000000-0000-0000-0000-000000000102', 'Rerun Y', 'owner_statement', 'owner'),
  ('00000000-0000-0000-0000-000000000103', 'Rerun W', 'owner_statement', 'owner'),
  ('00000000-0000-0000-0000-000000000104', 'Rerun Z', 'owner_statement', 'owner'),
  ('00000000-0000-0000-0000-000000000105', 'Rerun V', 'owner_statement', 'owner')) v(id, content, epistemic_status, writer);
do $$
begin
  perform pg_temp.memory_extract('{"memory": "00000000-0000-0000-0000-000000000105", "judgments":
    [{"memory": "00000000-0000-0000-0000-000000000104", "kind": "contradicts", "reason": "x"}]}');
  update contradictions set resolved_at = now() where memory_a = '00000000-0000-0000-0000-000000000105';
  perform pg_temp.memory_extract('{"memory": "00000000-0000-0000-0000-000000000105"}');
  perform pg_temp.memory_extract('{"memory": "00000000-0000-0000-0000-000000000105", "judgments":
    [{"memory": "00000000-0000-0000-0000-000000000104", "kind": "contradicts", "reason": "x"}]}');
end $$;
select is(
  (select array_agg(resolved_at is not null) from contradictions where memory_a = '00000000-0000-0000-0000-000000000105'),
  array[true], 'a rerun keeps a pair the owner resolved and does not make it again');

-- X contradicts Y and W; Z contradicts W. A rerun of X without judgments leaves X and Y active, W contested by Z.
do $$
begin
  perform pg_temp.memory_extract('{"memory": "00000000-0000-0000-0000-000000000101", "judgments":
    [{"memory": "00000000-0000-0000-0000-000000000102", "kind": "contradicts", "reason": "x"},
     {"memory": "00000000-0000-0000-0000-000000000103", "kind": "contradicts", "reason": "x"}]}');
  perform pg_temp.memory_extract('{"memory": "00000000-0000-0000-0000-000000000104", "judgments":
    [{"memory": "00000000-0000-0000-0000-000000000103", "kind": "contradicts", "reason": "x"}]}');
end $$;
create temp table rerun_before as
  select array_agg(status order by id) as s from memories where content in ('Rerun X', 'Rerun Y', 'Rerun W');
do $$ begin perform pg_temp.memory_extract('{"memory": "00000000-0000-0000-0000-000000000101"}'); end $$;
select is(
  array[(select s from rerun_before),
        (select array_agg(status order by id) from memories where content in ('Rerun X', 'Rerun Y', 'Rerun W'))],
  array[array['contested', 'contested', 'contested'], array['active', 'active', 'contested']],
  'a rerun puts back the status of the memories its earlier run marked contested');

-- memory_context: the five nearest active memories (itself and a superseded one left out), and the entities named
-- in the content or near its vector. Vectors along component 1000, far from any real bge-m3 vector.
create function pg_temp.v(main float8, side int, w float8) returns extensions.vector language sql as $$
  select (array(select case when i = 1000 then main when i = side then w else 0 end
                from generate_series(1, 1024) i))::real[]::extensions.vector $$;
select pg_temp.memory_put(to_jsonb(v)) from (values
  ('00000000-0000-0000-0000-000000000c00', 'Zorblax Quintara met Vellum Tor.', 'owner_statement', 'owner',
   pg_temp.v(1, 1, 0), 'active'),
  ('00000000-0000-0000-0000-000000000c01', 'ctx near 1', 'owner_statement', 'owner', pg_temp.v(1, 1, 0.01), 'active'),
  ('00000000-0000-0000-0000-000000000c02', 'ctx near 2', 'owner_statement', 'owner', pg_temp.v(1, 2, 0.02), 'active'),
  ('00000000-0000-0000-0000-000000000c03', 'ctx near 3', 'owner_statement', 'owner', pg_temp.v(1, 3, 0.03), 'active'),
  ('00000000-0000-0000-0000-000000000c04', 'ctx near 4', 'owner_statement', 'owner', pg_temp.v(1, 4, 0.04), 'active'),
  ('00000000-0000-0000-0000-000000000c05', 'ctx near 5', 'owner_statement', 'owner', pg_temp.v(1, 5, 0.05), 'active'),
  ('00000000-0000-0000-0000-000000000c06', 'ctx near 6', 'owner_statement', 'owner', pg_temp.v(1, 6, 0.3), 'active'),
  ('00000000-0000-0000-0000-000000000c07', 'ctx gone', 'owner_statement', 'owner', pg_temp.v(1, 7, 0), 'superseded')) v(id, content, epistemic_status, writer, embedding, status);
insert into entities (id, name, type, aliases, embedding, merged_into) values
  ('00000000-0000-0000-0000-000000000ce1', 'Zorblax Quintara', 'person', '{}', null, null),
  ('00000000-0000-0000-0000-000000000ce2', 'Someone', 'person', '{"Vellum Tor"}', null, null),
  ('00000000-0000-0000-0000-000000000ce3', 'Nearby', 'other', '{}', pg_temp.v(1, 9, 0.2), null),
  ('00000000-0000-0000-0000-000000000ce4', 'Far', 'other', '{}', pg_temp.v(0, 9, 1), null),
  ('00000000-0000-0000-0000-000000000ce5', 'Zorblax Quintara', 'person', '{}', null,
   '00000000-0000-0000-0000-000000000ce1');
select is(
  (select jsonb_build_object(
     'neighbours', (select jsonb_agg(n->>'id') from jsonb_array_elements(c->'neighbours') n),
     'entities', (select jsonb_agg(x->>'id' order by x->>'id') from jsonb_array_elements(c->'entities') x
                  where x->>'id' like '00000000-0000-0000-0000-000000000ce%'))
   from memory_context('00000000-0000-0000-0000-000000000c00') c),
  '{"neighbours": ["00000000-0000-0000-0000-000000000c01", "00000000-0000-0000-0000-000000000c02",
                   "00000000-0000-0000-0000-000000000c03", "00000000-0000-0000-0000-000000000c04",
                   "00000000-0000-0000-0000-000000000c05"],
    "entities": ["00000000-0000-0000-0000-000000000ce1", "00000000-0000-0000-0000-000000000ce2",
                 "00000000-0000-0000-0000-000000000ce3"]}'::jsonb,
  'memory_context gives the five nearest active memories and the entities by name, alias and vector');
select is(memory_context('00000000-0000-0000-0000-000000000101'), '{"neighbours": [], "entities": []}'::jsonb,
  'memory_context of a memory not yet embedded has no neighbours');

select * from finish();
rollback;
