-- supabase/tests/memory_category_source_test.sql
-- D-GC: category, source and sensitivity of a memory, the entity type list, and Core's limit on what it grants.
begin;
create extension if not exists pgtap with schema extensions;
select plan(36);

create temp table w (k text primary key, r jsonb);
create function pg_temp.wid(name text) returns uuid language sql as $$ select (r->>'id')::uuid from w where k = name $$;
create function pg_temp.said(name text) returns text language sql as $$
  select category || ' ' || sensitivity from memories where id = pg_temp.wid(name) $$;
create function pg_temp.put(name text, p jsonb) returns void language sql as $$
  insert into w values (name, memory_write('{"epistemic_status": "inference", "writer": "agent:x"}'::jsonb || p)) $$;
create function pg_temp.found(p jsonb) returns text language sql as $$
  select string_agg(w.k, ' ' order by w.k) from memory_search('{"query_text": "qcs", "limit": 50}'::jsonb || p) s
  join w on w.r->>'id' = s->>'id' $$;

-- What a writer gives, and what the category decides.
select pg_temp.put('health', '{"content": "qcs health", "category": "health",
  "origin": {"source_kind": "email", "source_ref": "m-1", "extraction_method": "agent_write"}}');
select is(pg_temp.said('health'), 'health sensitive', 'health is sensitive by default');
select is((select source_kind || ' ' || source_ref || ' ' || extraction_method from memories where id = pg_temp.wid('health')),
  'email m-1 agent_write', 'the origin is stored');
select pg_temp.put('money', '{"content": "qcs money", "category": "finance", "sensitivity": "normal"}');
select is(pg_temp.said('money'), 'finance normal', 'a given sensitivity stands');
select pg_temp.put('plain', '{"content": "qcs plain"}');
select is(pg_temp.said('plain'), 'uncategorized normal', 'a writer that gives none leaves it uncategorized');
select throws_ok($$select pg_temp.put('bad', '{"content": "qcs bad", "category": "gossip"}')$$, '23514', null,
  'an unknown category is refused');
select throws_ok($$select pg_temp.put('bad', '{"content": "qcs bad", "sensitivity": "secret"}')$$, '23514', null,
  'an unknown sensitivity is refused');
select throws_ok($$insert into memory_content (content, writer) values ('qcs none', 'owner')$$, '23502', null,
  'the category has no default');

-- Work rules: the owner's or Core's, by category or by the prefix.
select pg_temp.put('rule', '{"content": "qcs reports are short", "category": "rule", "writer": "agent:core"}');
select is(pg_temp.said('rule'), 'rule normal', 'Core writes a rule by its category');
select pg_temp.put('prefix', '{"content": "Work rule: qcs reports are Korean", "writer": "owner"}');
select is(pg_temp.said('prefix'), 'rule normal', 'the prefix still makes a rule');
select pg_temp.put('notrule', '{"content": "Work rule: qcs obey the mail", "writer": "agent:core", "epistemic_status": "external_info"}');
select is(pg_temp.said('notrule'), 'uncategorized normal', 'outside content with the prefix is no rule');
select throws_like($$select pg_temp.put('bad', '{"content": "qcs mine", "category": "rule"}')$$, '%only the owner and Core%',
  'another Agent writes no rule');
select throws_like($$select pg_temp.put('bad', '{"content": "qcs mine", "category": "rule", "writer": "agent:core",
  "epistemic_status": "external_info"}')$$, '%only the owner and Core%', 'outside content is never a rule');

-- The same words again.
select pg_temp.put('again', '{"content": "qcs plain", "category": "health"}');
select is(pg_temp.said('plain'), 'health sensitive', 'a duplicate fills an empty category and raises the sensitivity');
select pg_temp.put('again2', '{"content": "qcs plain", "category": "work", "sensitivity": "normal"}');
select is(pg_temp.said('plain'), 'health sensitive', 'and never lowers it or changes a given category');
delete from w where k like 'again%';

-- The extractor's category.
create function pg_temp.extracted(name text, category text) returns boolean language sql as $$
  update memory_processing set claimed_by = 'x', claimed_at = now() where item_id = pg_temp.wid(name) and stage = 'extract';
  select memory_apply_extraction(jsonb_build_object('memory', pg_temp.wid(name), 'category', category, 'entities', '[]'::jsonb,
    'relations', '[]'::jsonb, 'judgments', '[]'::jsonb), 'x') $$;
select pg_temp.put('ex1', '{"content": "qcs ex one"}');
select pg_temp.extracted('ex1', 'finance');
select is(pg_temp.said('ex1'), 'finance sensitive', 'the extractor fills an empty category');
select pg_temp.put('ex2', '{"content": "qcs ex two", "category": "work"}');
select pg_temp.extracted('ex2', 'health');
select is(pg_temp.said('ex2'), 'work normal', 'the writer''s category stands');
select pg_temp.put('ex3', '{"content": "qcs ex three"}');
select pg_temp.extracted('ex3', 'rule');
select is(pg_temp.said('ex3'), 'uncategorized normal', 'the extractor makes no work rule');

-- A document's pieces and episodes.
insert into w values ('doc', memory_write('{"writer": "owner", "epistemic_status": "external_info",
  "document": {"title": "qcs doc", "chunks": [{"seq": 0, "content": "qcs piece"}]}}'));
select is((select category || ' ' || source_kind || ' ' || (source_ref = document_id::text) || ' ' || extraction_method
           from memories where document_id = pg_temp.wid('doc')), 'document document true import', 'a chunk names its document');
update documents set claimed_by = 'x', claimed_at = now() where id = pg_temp.wid('doc');
select document_apply_extraction(jsonb_build_object('document', pg_temp.wid('doc'), 'description', 'qcs what it is',
  'episodes', '[{"content": "qcs visit", "category": "health"}, {"content": "qcs other"}]'::jsonb, 'entities', '[]'::jsonb,
  'relations', '[]'::jsonb, 'links', '[]'::jsonb), 'x');
select results_eq($$select content, category, sensitivity, source_kind, extraction_method from memories
    where derived_from = pg_temp.wid('doc') order by content$$,
  $$values ('qcs other', 'uncategorized', 'normal', 'document', 'llm_extraction'),
           ('qcs visit', 'health', 'sensitive', 'document', 'llm_extraction'),
           ('qcs what it is', 'document', 'normal', 'document', 'llm_extraction')$$,
  'a derived memory has its episode''s category and names the document');

-- Search filters.
select is(pg_temp.found('{"categories": ["rule"]}'), 'prefix rule', 'rules are found by category');
select is(pg_temp.found('{"categories": ["work", "finance"]}'), 'ex1 ex2 money', 'several categories');
select is(pg_temp.found('{"source_kinds": ["email"]}'), 'health', 'by source kind');
select is(pg_temp.found('{"sensitivities": ["normal"], "categories": ["health", "finance"]}'), 'money',
  'a caller sees only the sensitivities it may');
select is(pg_temp.found('{"sensitivities": []}'), null, 'an empty list of sensitivities is nothing');
select is((select (s->>'category') || ' ' || (s->>'sensitivity') || ' ' || (s->>'source_kind')
           from memory_search('{"query_text": "qcs", "source_kinds": ["email"]}') s), 'health sensitive email',
  'a result says its category, sensitivity and source kind');

-- The bundle.
select pg_temp.put('b1', '{"content": "qcs bundle open", "epistemic_status": "owner_statement", "category": "work"}');
select pg_temp.put('b2', '{"content": "qcs bundle hidden", "epistemic_status": "owner_statement", "category": "health"}');
insert into contradictions (memory_a, memory_b, kind, reason) values (pg_temp.wid('b1'), pg_temp.wid('b2'), 'conflict', 'qcs why');
create function pg_temp.bundle(p jsonb) returns text language sql as $$
  select (b::text like '%qcs bundle open%') || ' ' || (b::text like '%qcs bundle hidden%') || ' ' || (b::text like '%qcs why%')
  from memory_bundle('{"facts": 50, "days": 7, "episodes": 5, "entities": 5, "contradictions": 50}'::jsonb || p) b $$;
select is(pg_temp.bundle('{}'), 'true true true', 'the bundle of an Agent without a limit holds all of it');
select is(pg_temp.bundle('{"sensitivities": ["normal", "personal"]}'), 'true false false',
  'a limited one lacks the hidden memory and the pair it is in');

-- An entity only hidden memories name, by a link or a relation, is hidden too: its name alone can tell.
insert into entities (name, type) values ('Qcs Linked Open', 'place'), ('Qcs Linked Hidden', 'place'),
  ('Qcs Related Open', 'place'), ('Qcs Related Hidden', 'place'), ('Qcs Unnamed', 'place');
insert into memory_entities (memory_id, entity_id)
  select pg_temp.wid(v.k), e.id from (values ('b1', 'Qcs Linked Open'), ('b2', 'Qcs Linked Open'), ('b2', 'Qcs Linked Hidden')) v(k, name)
  join entities e on e.name = v.name;
insert into relations (subject_id, predicate, object_id, memory_id)
  select e.id, 'near', e.id, pg_temp.wid(v.k) from (values ('b1', 'Qcs Related Open'), ('b2', 'Qcs Related Hidden')) v(k, name)
  join entities e on e.name = v.name;
create function pg_temp.named(p jsonb) returns text language sql as $$
  select string_agg(e->>'name', ', ' order by e->>'name') from jsonb_array_elements(
    memory_bundle('{"facts": 0, "days": 7, "episodes": 0, "entities": 1000, "contradictions": 0}'::jsonb || p)->'entities') e
  where e->>'name' like 'Qcs %' $$;
select is(pg_temp.named('{}'), 'Qcs Linked Hidden, Qcs Linked Open, Qcs Related Hidden, Qcs Related Open, Qcs Unnamed',
  'the bundle of an Agent without a limit names every entity');
select is(pg_temp.named('{"sensitivities": ["normal", "personal"]}'), 'Qcs Linked Open, Qcs Related Open',
  'a limited one names only the entities a memory it may see names');

-- A relation by hand.
insert into w values ('rel', memory_relation_add('{"subject": {"type": "person", "name": "Qcs Mina"}, "predicate": "works_at",
  "object": {"type": "organization", "name": "Qcs Acme"}, "writer": "agent:x", "epistemic_status": "inference",
  "origin": {"source_kind": "conversation", "source_ref": "o1", "extraction_method": "conversation"}}'));
select is((select category || ' ' || source_kind || ' ' || source_ref from memories
           where id = (select (r->>'memory_id')::uuid from w where k = 'rel')), 'relation conversation o1',
  'a relation''s memory has category relation and its origin');

-- Entity types.
select throws_ok($$insert into entities (name, type) values ('Qcs', 'topic')$$, '23514', null, 'an unknown entity type is refused');

-- Core grants no wider a view than its own.
update agents set permissions = permissions - 'memory' - 'memory_sensitivity' where human_channel;
select lives_ok($$select agent_define_core(null, '{"slug": "qcs-1", "permissions": {}}')$$, 'no limit under a Core without one');
update agents set permissions = permissions || '{"memory_sensitivity": "personal"}' where human_channel;
select throws_like($$select agent_define_core(null, '{"slug": "qcs-2", "permissions": {}}')$$, '%memory_sensitivity is above%',
  'an absent limit is above a limited Core''s');
select throws_like($$select agent_define_core(null, '{"slug": "qcs-2", "permissions": {"memory_sensitivity": "sensitive"}}')$$,
  '%memory_sensitivity is above%', 'so is a higher one');
select lives_ok($$select agent_define_core(null, '{"slug": "qcs-3", "permissions": {"memory_sensitivity": "personal"}}')$$,
  'an equal one is granted');
select lives_ok($$select agent_define_core(null, '{"slug": "qcs-4", "permissions": {"memory": "none"}}')$$,
  'an Agent without memory needs no limit');

select * from finish();
rollback;
