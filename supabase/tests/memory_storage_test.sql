begin;
create extension if not exists pgtap with schema extensions;
select plan(4);
create temp table written as select memory_write('{"writer":"owner","epistemic_status":"external_info","document":{"title":"storage","chunks":[{"seq":0,"content":"chunk"}]}}') as value;
select is((select count(*) from document_chunks where document_id=(select (value->>'id')::uuid from written)),
          1::bigint, 'raw chunks have their own subtype');
select ok(not exists(select 1 from memory_facts where id in (select id from document_chunks)),
          'raw chunks are not facts');
select ok(not exists(select 1 from memory_processing where stage='extract' and item_id in (select id from document_chunks)),
          'raw chunks have no fake extraction job');
select is((select count(*) from memories where document_id=(select (value->>'id')::uuid from written)),
          1::bigint, 'the public read projection preserves chunk identity');
select * from finish();
rollback;
