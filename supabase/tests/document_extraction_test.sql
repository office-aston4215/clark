begin;
create extension if not exists pgtap with schema extensions;
select plan(17);
\ir memory_fixture.psql

create temp table w (k text primary key, r jsonb);
create function pg_temp.wid(name text) returns uuid language sql as $$ select (r->>'id')::uuid from w where k = name $$;
create function pg_temp.vec() returns extensions.vector language sql as $$
  select ('[' || array_to_string(array_fill(0.1::float8, array[1024]), ',') || ']')::extensions.vector $$;

insert into w values ('d', memory_write(
  '{"writer": "owner", "epistemic_status": "external_info",
    "document": {"title": "de doc", "uri": "file:///de-probe.txt",
                 "chunks": [{"seq": 0, "content": "de chunk one"}, {"seq": 1, "content": "de chunk two"}]}}'));

-- A document waits until every chunk is embedded.
select is((select count(*)::int from document_claim_extract('t', 100) where id = pg_temp.wid('d')), 0,
  'a document with an unembedded chunk is not claimed');
select pg_temp.memory_embed(id, pg_temp.vec()) from memories where document_id = pg_temp.wid('d');
select is((select count(*)::int from document_claim_extract('t', 100) where id = pg_temp.wid('d')), 1,
  'a document with every chunk embedded is claimed');
select is((select claimed_by from documents where id = pg_temp.wid('d')), 't', 'the claim is recorded');
select is((select count(*)::int from document_claim_extract('t2', 100) where id = pg_temp.wid('d')), 0,
  'a claimed document is not claimed again');

-- Failure, wait, wake.
select _document_failed(pg_temp.wid('d'), 'de boom');
select is((select (claimed_by is null and retry_tries = 1 and retry_at > now() and extract_problem = 'de boom')
           from documents where id = pg_temp.wid('d')), true, 'a failed document waits with a problem and no claim');
select is((select count(*)::int from document_claim_extract('t', 100) where id = pg_temp.wid('d')), 0,
  'a document waiting out its backoff is not claimed');
update documents set retry_at = '1999-06-01' where id = pg_temp.wid('d');
select ok((select memory_next_retry() <= '1999-06-01'), 'memory_next_retry covers documents');
select is(document_retry(pg_temp.wid('d')), 1, 'document_retry ends the wait');
select is((select (retry_at is null and retry_tries = 0 and claimed_by is null and extract_problem is not null)
           from documents where id = pg_temp.wid('d')), true,
  'the retried document is due, unclaimed, and keeps its problem for the retry wake');

-- Apply writes the description and the episodes, derived from the document; a re-run replaces them.
select is(document_apply_extraction(jsonb_build_object('document', pg_temp.wid('d'), 'description', 'x',
  'episodes', '[]'::jsonb, 'entities', '[]'::jsonb, 'relations', '[]'::jsonb, 'links', '[]'::jsonb), 'de'), false,
  'apply without the claim is refused');
update documents set claimed_by = 'de', claimed_at = now() where id = pg_temp.wid('d');
select document_apply_extraction(jsonb_build_object('document', pg_temp.wid('d'), 'description', 'de description text',
  'episodes', jsonb_build_array(jsonb_build_object('content', 'de episode one', 'occurred_at', '2026-01-02T00:00:00Z'),
                                jsonb_build_object('content', 'de episode two')),
  'entities', jsonb_build_array(jsonb_build_object('ref', 'a', 'name', 'de Alice', 'type', 'person', 'aliases', '[]'::jsonb),
                                jsonb_build_object('ref', 'b', 'name', 'de Acme', 'type', 'organization', 'aliases', '[]'::jsonb)),
  'relations', jsonb_build_array(jsonb_build_object('subject', 'a', 'predicate', 'works_at', 'object', 'b', 'episode', 0)),
  'links', jsonb_build_array(jsonb_build_object('episode', 0, 'ref', 'a'), jsonb_build_object('episode', 1, 'ref', 'b'))),
  'de');
select is((select array_agg(content order by content) from memories where derived_from = pg_temp.wid('d')),
  array['de description text', 'de episode one', 'de episode two'], 'apply writes the description and the episodes');
select is((select count(*)::int from memories where derived_from = pg_temp.wid('d') and epistemic_status = 'external_info'
             and writer = 'owner' and extracted_at is not null and document_id is null), 3,
  'derived memories are external_info, the writer, extracted and not chunks');
select is((select (extracted_at is not null and description = 'de description text' and extract_problem is null
                   and claimed_by is null) from documents where id = pg_temp.wid('d')), true, 'the document is extracted');
update documents set claimed_by = 'de', claimed_at = now() where id = pg_temp.wid('d');
select document_apply_extraction(jsonb_build_object('document', pg_temp.wid('d'), 'description', 'de second description',
  'episodes', '[]'::jsonb, 'entities', '[]'::jsonb, 'relations', '[]'::jsonb, 'links', '[]'::jsonb), 'de');
select is((select array_agg(content) from memories where derived_from = pg_temp.wid('d')),
  array['de second description'], 'a re-run replaces the earlier derived memories');

select throws_ok(format($$insert into document_chunks (id, document_id, seq, epistemic_status)
  select id, '%1$s', 7, 'external_info' from memories where derived_from = '%1$s'$$, pg_temp.wid('d')), '23514', null,
  'a memory is never both a fact and a chunk');
select ok(exists (select 1 from pg_publication_tables where pubname = 'supabase_realtime' and tablename = 'documents'),
  'documents are in the realtime publication');
select memory_delete(pg_temp.wid('d'));
select is((select count(*)::int from memories where derived_from = pg_temp.wid('d')), 0,
  'deleting the document deletes the derived memories');

select * from finish();
rollback;
