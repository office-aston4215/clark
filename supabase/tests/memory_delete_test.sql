begin;
create extension if not exists pgtap with schema extensions;
select plan(6);

create temp table d as select document_store(
  '{"writer": "owner", "epistemic_status": "external_info", "document": {"title": "t", "uri": "pgtap://delete",
    "chunks": [{"seq": 0, "content": "chunk zero"}, {"seq": 1, "content": "chunk one"}]}}') as r;
create function pg_temp.chunk(n int) returns uuid language sql as $$ select (r->'memories'->>n)::uuid from d $$;
create temp table f as select
  (memory_write('{"content": "newer fact", "epistemic_status": "owner_statement", "writer": "owner"}')->>'id')::uuid as newer,
  (memory_write('{"content": "rival fact", "epistemic_status": "owner_statement", "writer": "owner"}')->>'id')::uuid as rival;

-- Both chunks are superseded by the newer fact; chunk 1 also has an open conflict with a fact that stays.
update document_chunks set status = 'superseded', superseded_by = (select newer from f)
  where id in (pg_temp.chunk(0), pg_temp.chunk(1));
insert into contradictions (memory_a, memory_b, kind) select rival, pg_temp.chunk(1), 'conflict' from f;

select is(memory_delete((select newer from f)), true, 'a memory is deleted');
select is((select status from document_chunks where id = pg_temp.chunk(0)), 'active',
  'a chunk it superseded is restored');
select is((select status from document_chunks where id = pg_temp.chunk(1)), 'contested',
  'a restored chunk with an open conflict is contested');

select is(memory_delete(pg_temp.chunk(0)), true, 'one chunk is deleted');
select is(memory_delete(pg_temp.chunk(1)), true, 'the last chunk is deleted');
select is((select count(*)::int from documents where uri = 'pgtap://delete'), 0,
  'the document goes with its last chunk');

select * from finish();
rollback;
