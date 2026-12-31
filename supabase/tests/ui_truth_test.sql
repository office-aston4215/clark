begin;
create extension if not exists pgtap with schema extensions;
select plan(8);

select has_column('public', 'device_sessions', 'stop_at', 'a device session can be asked to stop');
select has_column('public', 'talk_requests', 'about', 'a talk can be about something');
select lives_ok($$insert into talk_requests (action, result) values ('start', 'offline')$$, 'a talk request has a result');
select throws_ok($$insert into talk_requests (action, result) values ('start', 'nope')$$, '23514', null, 'of three kinds');
select is((select count(*)::int from pg_publication_tables where pubname = 'supabase_realtime'
           and tablename in ('device_sessions', 'mcp_servers')), 2, 'both tables are in Realtime');
select is(notify_summary((select id from agents where human_channel)) ? 'core_waiting', false,
  'the summary no longer counts errors that wait for Core');
select matches((select pg_get_constraintdef(oid) from pg_constraint where conname = 'devices_network_check'), 'ethernet',
  'ethernet is a network');
select ok('010000' = any (applied_migrations()), 'the applied versions can be read');

select * from finish();
rollback;
