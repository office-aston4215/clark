begin;
create extension if not exists pgtap with schema extensions;
select plan(9);

create temp table w (k text primary key, r jsonb);
create function pg_temp.wid(name text) returns uuid language sql as $$ select (r->>'id')::uuid from w where k = name $$;

-- Only an active memory can be superseded.
insert into w values ('a', memory_write('{"content": "wc probe old", "epistemic_status": "inference", "writer": "owner"}'));
insert into w select 'b', memory_write(jsonb_build_object('content', 'wc probe newer', 'epistemic_status', 'inference',
  'writer', 'owner', 'supersedes', pg_temp.wid('a')));
select throws_ok(
  format($$select memory_write('{"content": "wc probe third", "epistemic_status": "inference", "writer": "owner",
    "supersedes": "%s"}')$$, pg_temp.wid('a')),
  format('memory %s is already superseded by %s', pg_temp.wid('a'), pg_temp.wid('b')),
  'superseding a superseded memory raises');
select is((select status from memories where id = pg_temp.wid('b')), 'active', 'the active superseder is untouched');

-- Same uri, same writer: the earlier document and its chunks go.
insert into w values ('d1', memory_write(
  '{"writer": "owner", "epistemic_status": "external_info",
    "document": {"title": "wc doc", "uri": "file:///wc-probe.txt", "chunks": [{"seq": 0, "content": "wc chunk one"}]}}'));
insert into w values ('d2', memory_write(
  '{"writer": "owner", "epistemic_status": "external_info",
    "document": {"title": "wc doc", "uri": "file:///wc-probe.txt", "chunks": [{"seq": 0, "content": "wc chunk two"}]}}'));
select is((select count(*)::int from documents where uri = 'file:///wc-probe.txt'), 1, 'same uri replaces the document');
select is((select array_agg(content) from memories
           where document_id in (select id from documents where uri = 'file:///wc-probe.txt')),
  array['wc chunk two'], 'same uri replaces its chunks');

-- Another writer's document with that uri stays (F10).
insert into w values ('d3', memory_write(
  '{"writer": "client:wc", "epistemic_status": "external_info",
    "document": {"title": "wc doc", "uri": "file:///wc-probe.txt", "chunks": [{"seq": 0, "content": "wc chunk three"}]}}'));
select is((select count(*)::int from documents where uri = 'file:///wc-probe.txt'), 2, 'same uri other writer adds');
select ok(exists (select 1 from documents where id = pg_temp.wid('d2')), 'the owner document is still there');

-- A null uri always adds.
insert into w values ('n1', memory_write('{"writer": "owner", "epistemic_status": "external_info",
  "document": {"title": "wc null", "chunks": [{"seq": 0, "content": "wc null one"}]}}'));
insert into w values ('n2', memory_write('{"writer": "owner", "epistemic_status": "external_info",
  "document": {"title": "wc null", "chunks": [{"seq": 0, "content": "wc null two"}]}}'));
select is((select count(*)::int from documents where title = 'wc null'), 2, 'null uri adds');

-- A memory an old chunk superseded is active again after the same-uri replace.
insert into w values ('m', memory_write('{"content": "wc probe superseded by a chunk", "epistemic_status": "inference", "writer": "owner"}'));
insert into w values ('r1', memory_write(
  '{"writer": "owner", "epistemic_status": "external_info",
    "document": {"title": "wc r", "uri": "file:///wc-restore.txt", "chunks": [{"seq": 0, "content": "wc restore chunk"}]}}'));
update memory_facts set status = 'superseded', superseded_by = (r1.r->'memories'->>0)::uuid
  from w r1 where r1.k = 'r1' and memory_facts.id = pg_temp.wid('m');
insert into w values ('r2', memory_write(
  '{"writer": "owner", "epistemic_status": "external_info",
    "document": {"title": "wc r", "uri": "file:///wc-restore.txt", "chunks": [{"seq": 0, "content": "wc restore chunk 2"}]}}'));
select is((select status from memories where id = pg_temp.wid('m')), 'active',
  'a memory superseded by an old chunk is active again after the same-uri replace');

-- A contested memory can still be superseded (that is how a conflict is resolved).
insert into w values ('c', memory_write('{"content": "wc probe contested", "epistemic_status": "inference", "writer": "owner"}'));
update memory_facts set status = 'contested' where id = pg_temp.wid('c');
select lives_ok(
  format($$select memory_write('{"content": "wc probe resolves", "epistemic_status": "inference", "writer": "owner",
    "supersedes": "%s"}')$$, pg_temp.wid('c')),
  'a contested memory can be superseded');

select * from finish();
rollback;
