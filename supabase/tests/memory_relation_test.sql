-- supabase/tests/memory_relation_test.sql
begin;
create extension if not exists pgtap with schema extensions;
select plan(21);
\ir memory_fixture.psql

select pg_temp.memory_put(to_jsonb(v)) from (values
  ('00000000-0000-0000-0000-0000000004a1'::uuid, 'rel extracted', 'inference', 'agent:x', now()),
  ('00000000-0000-0000-0000-0000000004a2'::uuid, 'rel pending', 'inference', 'agent:x', null::timestamptz)
) v(id, content, epistemic_status, writer, extracted_at);
insert into entities (id, name, type, aliases) values
  ('00000000-0000-0000-0000-0000000004e1', 'T-Rel Mina', 'person', '{"T-Rel MK"}');

create temp table added as select memory_relation_add('{"subject": {"type": "person", "name": "t-rel mk"},
  "predicate": "works_at", "object": {"type": "organization", "name": "T-Rel Acme"},
  "writer": "agent:x", "epistemic_status": "inference"}') j;

select is((select j->>'subject_id' from added), '00000000-0000-0000-0000-0000000004e1',
  'an entity is found by type and alias, case-insensitive');
select is((select count(*)::int from entities where name = 'T-Rel Acme' and type = 'organization'
           and id = (select (j->>'object_id')::uuid from added)), 1, 'a missing entity is created');
select is((select content || ' / ' || epistemic_status || ' / ' || writer || ' / ' || (extracted_at is not null)
                  || ' / ' || (embedding is null)
           from memories where id = (select (j->>'memory_id')::uuid from added)),
  'T-Rel Mina works_at T-Rel Acme / inference / agent:x / true / true',
  'without memory_id a short memory is written, its extraction finished, its embedding pending');
select is((select count(*)::int from memory_entities where memory_id = (select (j->>'memory_id')::uuid from added)), 2,
  'the memory links both entities');
select is((select memory_relation_add('{"subject": {"type": "person", "name": "T-Rel Mina"}, "predicate": "works_at",
  "object": {"type": "organization", "name": "t-rel acme"}, "writer": "owner", "epistemic_status": "owner_statement"}')->>'id'),
  (select j->>'id' from added), 'an identical relation is not added twice');
select throws_ok($$select memory_relation_add('{"subject": {"type": "person", "name": "T-Rel Mina"}, "predicate": "knows",
  "object": {"type": "person", "name": "T-Rel Jun"}, "memory_id": "00000000-0000-0000-0000-0000000004a2"}')$$,
  'P0001', 'memory 00000000-0000-0000-0000-0000000004a2 is not extracted yet: its extraction would replace the relation; add it later or without memory_id',
  'a memory whose extraction has not finished is refused');

create temp table attached as select memory_relation_add('{"subject": {"type": "person", "name": "T-Rel Mina"},
  "predicate": "knows", "object": {"type": "person", "name": "T-Rel Jun"},
  "memory_id": "00000000-0000-0000-0000-0000000004a1"}') j;
select is((select j->>'memory_id' from attached), '00000000-0000-0000-0000-0000000004a1',
  'with memory_id the relation joins that memory');

insert into memory_entities (memory_id, entity_id) values
  ('00000000-0000-0000-0000-0000000004a2', '00000000-0000-0000-0000-0000000004e1');
update memory_processing set claimed_by = 't-rel', claimed_at = now()
where item_id = '00000000-0000-0000-0000-0000000004a2' and stage = 'extract';
select memory_apply_extraction('{"memory": "00000000-0000-0000-0000-0000000004a2"}', 't-rel');
select is((select count(*)::int from relations where id = (select (j->>'id')::uuid from attached)), 1,
  'another memory''s extraction leaves the relation');
select ok(exists (select 1 from entities where id = '00000000-0000-0000-0000-0000000004e1'),
  'and the entity it reconsidered');
select is((select count(*)::int from audit_log where action = 'relation.add'
           and target in ((select j->>'id' from added), (select j->>'id' from attached))), 2,
  'each added relation is audited once');

select is(memory_relation_rm((select (j->>'id')::uuid from attached)), true, 'relation_rm deletes the relation');
select ok(exists (select 1 from memory_content where id = '00000000-0000-0000-0000-0000000004a1'),
  'its memory stays');
select ok(exists (select 1 from audit_log where action = 'relation.rm' and target = (select j->>'id' from attached)),
  'the removal is audited');
select is(memory_relation_rm((select (j->>'id')::uuid from attached)), false, 'a missing relation answers false');

-- `sensitivities`: the memories the caller may see
select pg_temp.memory_put(to_jsonb(v)) from (values
  ('00000000-0000-0000-0000-0000000004b1'::uuid, 'rel open', 'inference', 'agent:x', now()),
  ('00000000-0000-0000-0000-0000000004b2'::uuid, 'rel hidden', 'inference', 'agent:x', now())
) v(id, content, epistemic_status, writer, extracted_at);
update memory_content set sensitivity = 'sensitive' where id = '00000000-0000-0000-0000-0000000004b2';
insert into entities (id, name, type) values
  ('00000000-0000-0000-0000-0000000004f1', 'T-Rel Open', 'person'),
  ('00000000-0000-0000-0000-0000000004f2', 'T-Rel Other', 'person'),
  ('00000000-0000-0000-0000-0000000004f3', 'T-Rel Secret', 'person');
insert into memory_entities (memory_id, entity_id) values
  ('00000000-0000-0000-0000-0000000004b1', '00000000-0000-0000-0000-0000000004f1'),
  ('00000000-0000-0000-0000-0000000004b1', '00000000-0000-0000-0000-0000000004f2'),
  ('00000000-0000-0000-0000-0000000004b2', '00000000-0000-0000-0000-0000000004f3');
insert into relations (subject_id, predicate, object_id, memory_id) values
  ('00000000-0000-0000-0000-0000000004f1', 'treats', '00000000-0000-0000-0000-0000000004f2',
   '00000000-0000-0000-0000-0000000004b2');
create function pg_temp.rel(subject text, predicate text, object text, extra jsonb) returns jsonb language sql as $$
  select memory_relation_add(jsonb_build_object('subject', jsonb_build_object('type', 'person', 'name', subject),
    'predicate', predicate, 'object', jsonb_build_object('type', 'person', 'name', object),
    'writer', 'agent:x', 'epistemic_status', 'inference') || extra) $$;

select throws_ok($$select pg_temp.rel('T-Rel Open', 'knows', 'T-Rel Secret', '{"sensitivities": ["normal"]}')$$,
  'P0001', 'this relation cannot be added', 'an entity only a hidden memory names is refused, unnamed');
select throws_ok($$select pg_temp.rel('T-Rel Open', 'knows', 'T-Rel Other', '{"sensitivities": []}')$$,
  'P0001', 'this relation cannot be added', 'an empty list sees nothing');
select is(pg_temp.rel('T-Rel Mine', 'knows', 'T-Rel Open', '{"sensitivities": ["normal"]}')->>'added', 'true',
  'a new entity and a seen one are related');
select is(pg_temp.rel('T-Rel Mine', 'likes', 'T-Rel Other', '{"sensitivities": ["normal"]}')->>'added', 'true',
  'the entity just made is seen through the memory that made it');
select is(pg_temp.rel('T-Rel Open', 'treats', 'T-Rel Other', '{}')->>'memory_id',
  '00000000-0000-0000-0000-0000000004b2', 'without the list the relation is found');
select is(pg_temp.rel('T-Rel Open', 'knows', 'T-Rel Secret', '{}')->>'object_id',
  '00000000-0000-0000-0000-0000000004f3', 'and so is the entity');
select is(pg_temp.rel('T-Rel Open', 'treats', 'T-Rel Other', '{"sensitivities": ["normal"]}')->>'added', 'true',
  'a relation only a hidden memory holds is added anew, as if there were none');

select * from finish();
rollback;
