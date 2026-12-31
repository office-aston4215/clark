begin;
create extension if not exists pgtap with schema extensions;
select plan(9);

select throws_ok($$insert into ingest_sources (kind, location) values ('drive', 'folder-1')$$, '23514', null,
  'drive needs account');
select throws_ok($$insert into ingest_sources (kind, location, account) values ('local', 'C:/t-ingest', 'a@b.c')$$,
  '23514', null, 'local takes no account');
insert into ingest_sources (id, kind, location) values ('00000000-0000-0000-0000-0000000000a1', 'local', 'C:/t-ingest');
select throws_ok($$insert into ingest_sources (kind, location) values ('local', 'C:/t-ingest')$$, '23505', null,
  'a local folder is added once');
select is((select count(*)::int from audit_log where action = 'ingest.add' and target = 'C:/t-ingest'), 1,
  'ingest.add is audited');

-- A source with two files, each with a document.
insert into documents (id, title, uri, writer) values
  ('00000000-0000-0000-0000-0000000000d1', 't-d1', 'file:///t-ingest/a.txt', 'owner'),
  ('00000000-0000-0000-0000-0000000000d2', 't-d2', 'file:///t-ingest/b.txt', 'owner');
insert into ingest_files (source_id, key, version, document_id) values
  ('00000000-0000-0000-0000-0000000000a1', 'C:/t-ingest/a.txt', '1:1', '00000000-0000-0000-0000-0000000000d1'),
  ('00000000-0000-0000-0000-0000000000a1', 'C:/t-ingest/b.txt', '1:1', '00000000-0000-0000-0000-0000000000d2');
insert into ingest_files (source_id, key, version, problem) values
  ('00000000-0000-0000-0000-0000000000a1', 'C:/t-ingest/c.pdf', '1:1', 'broken');

select is(ingest_rescan('00000000-0000-0000-0000-0000000000a1'), 1, 'rescan touches the source');
select is((select version from ingest_files where key = 'C:/t-ingest/c.pdf'), '', 'rescan clears a problem file version');
select is((select version from ingest_files where key = 'C:/t-ingest/a.txt'), '1:1', 'a good file keeps its version');

select is(ingest_source_rm('00000000-0000-0000-0000-0000000000a1'), true, 'rm answers true');
select is((select count(*)::int from documents where id in ('00000000-0000-0000-0000-0000000000d1',
  '00000000-0000-0000-0000-0000000000d2')), 0, 'rm removes documents');

select * from finish();
rollback;
