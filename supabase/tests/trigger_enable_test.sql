begin;
create extension if not exists pgtap with schema extensions;
select plan(9);

insert into agents (id, slug, name, enabled) values
  ('00000000-0000-0000-0000-00000000000a', 'a', 'A', false);
insert into triggers (id, agent_id, kind, spec, cursor, enabled, problem) values
  ('00000000-0000-0000-0000-0000000000c1', '00000000-0000-0000-0000-00000000000a', 'gmail',
   '{"account": "a@example.com", "label": "INBOX"}',
   '{"history_id": "5", "last_message_ms": 1, "watch_renewed_at": "2026-12-01T00:00:00+00:00"}', false, 'old'),
  ('00000000-0000-0000-0000-0000000000c2', '00000000-0000-0000-0000-00000000000a', 'calendar',
   '{"account": "a@example.com", "calendar": "primary"}',
   '{"channel_id": "ch", "resource_id": "r", "token_sha256": "h", "expires_at": "2026-12-20T00:00:00+00:00",
     "sync_token": "s", "synced_at": "2026-12-01T00:00:00+00:00"}', false, null),
  ('00000000-0000-0000-0000-0000000000c3', '00000000-0000-0000-0000-00000000000a', 'schedule',
   '{"cron": "* * * * *", "timezone": "Asia/Seoul"}', '{"last_slot": "2026-12-01T00:00:00+00:00"}', false, null),
  ('00000000-0000-0000-0000-0000000000c4', '00000000-0000-0000-0000-00000000000a', 'schedule',
   '{"at": "2026-01-01T09:00:00+09:00", "timezone": "Asia/Seoul"}', '{}', false, null),
  ('00000000-0000-0000-0000-0000000000c5', '00000000-0000-0000-0000-00000000000a', 'schedule',
   '{"at": "2999-01-01T09:00:00+09:00", "timezone": "Asia/Seoul"}', '{}', false, null),
  ('00000000-0000-0000-0000-0000000000c6', '00000000-0000-0000-0000-00000000000a', 'gmail',
   '{"account": "a@example.com", "label": "INBOX"}', '{"history_id": "7"}', true, 'kept');

update triggers set enabled = true where agent_id = '00000000-0000-0000-0000-00000000000a';

select is((select cursor from triggers where id = '00000000-0000-0000-0000-0000000000c1'), '{}'::jsonb,
  'an enabled gmail trigger starts at the current history');
select is((select problem from triggers where id = '00000000-0000-0000-0000-0000000000c1'), null,
  'enabling clears the problem');
select is((select cursor from triggers where id = '00000000-0000-0000-0000-0000000000c2'),
  '{"channel_id": "ch", "resource_id": "r", "token_sha256": "h", "expires_at": "2026-12-20T00:00:00+00:00"}'::jsonb,
  'an enabled calendar trigger loses its sync token and keeps its channel (to stop it)');
select is((select (cursor->>'last_slot')::timestamptz from triggers where id = '00000000-0000-0000-0000-0000000000c3'),
  now(), 'an enabled cron starts at now');
select is((select cursor from triggers where id = '00000000-0000-0000-0000-0000000000c4'), '{"done": true}'::jsonb,
  'an at that passed is done');
select is((select cursor from triggers where id = '00000000-0000-0000-0000-0000000000c5'), '{}'::jsonb,
  'an at still ahead waits');
select is((select cursor from triggers where id = '00000000-0000-0000-0000-0000000000c6'), '{"history_id": "7"}'::jsonb,
  'an update of an enabled trigger keeps its cursor');
select is((select problem from triggers where id = '00000000-0000-0000-0000-0000000000c6'), 'kept',
  'and its problem');

update triggers set enabled = false, cursor = '{"history_id": "9"}'
  where id = '00000000-0000-0000-0000-0000000000c6';
select is((select cursor from triggers where id = '00000000-0000-0000-0000-0000000000c6'), '{"history_id": "9"}'::jsonb,
  'disabling leaves the cursor as written');

select * from finish();
rollback;
