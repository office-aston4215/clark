begin;
create extension if not exists pgtap with schema extensions;
select plan(9);

insert into agents (id, slug, name) values
  ('00000000-0000-0000-0000-00000000000a', 'a', 'A');
insert into triggers (id, agent_id, kind, spec) values
  ('00000000-0000-0000-0000-0000000000b1', '00000000-0000-0000-0000-00000000000a', 'webhook', '{"auth": "token"}');

select throws_ok(
  $$insert into triggers (agent_id, kind, spec) values
    ('00000000-0000-0000-0000-00000000000a', 'poll', '{}')$$,
  '23514', null, 'kind poll is refused');

insert into events (id, agent_id, trigger_id, source, body, dedup_key) values
  ('00000000-0000-0000-0000-0000000000e1', '00000000-0000-0000-0000-00000000000a',
   '00000000-0000-0000-0000-0000000000b1', 'webhook', 'hi', 'k1');
select throws_ok(
  $$insert into events (agent_id, source, body, dedup_key) values
    ('00000000-0000-0000-0000-00000000000a', 'webhook', 'again', 'k1')$$,
  '23505', null, 'a second event with the same dedup_key fails');

delete from triggers where id = '00000000-0000-0000-0000-0000000000b1';
select is((select trigger_id from events where id = '00000000-0000-0000-0000-0000000000e1'), null,
  'deleting a trigger keeps its events with trigger_id null');
select is((select count(*)::int from events where id = '00000000-0000-0000-0000-0000000000e1'), 1,
  'the event row is still there');

insert into triggers (agent_id, kind, spec) values
  ('00000000-0000-0000-0000-00000000000a', 'schedule', '{"cron": "* * * * *"}');
delete from agents where id = '00000000-0000-0000-0000-00000000000a';
select is((select count(*)::int from triggers where agent_id = '00000000-0000-0000-0000-00000000000a'), 0,
  'deleting the agent deletes its triggers');  -- the real Clark's own triggers share the table

select ok((select value ? 'subscription' from settings where key = 'google.pubsub'), 'google.pubsub exists');
select is((select value from settings where key = 'hooks.public_url'),
  '"https://clark-api.aston4215.com/hooks"'::jsonb, 'hooks.public_url exists');
select is((select value from settings where key = 'schedules.default_timezone'),
  '"Asia/Seoul"'::jsonb, 'schedules.default_timezone exists');

select has_index('public', 'events', 'events_trigger_id_idx', 'events.trigger_id is indexed');

select * from finish();
rollback;
