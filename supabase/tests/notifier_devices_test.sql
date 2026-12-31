begin;
create extension if not exists pgtap with schema extensions;
select plan(12);

insert into agents (id, slug, name, enabled) values
  ('00000000-0000-0000-0000-00000000000a', 'a', 'A', false);

select lives_ok(
  $$insert into messages (from_agent, to_agent, body, label) values
    ((select id from agents where human_channel), null, 'urgent', 'critical')$$,
  'a core to owner critical row inserts');
select throws_ok(
  $$insert into messages (from_agent, to_agent, body, label) values
    ('00000000-0000-0000-0000-00000000000a', null, 'urgent', 'critical')$$,
  'P0001', 'label is only allowed on core to owner messages', 'a critical row from another agent is refused');
select is((select streaming from messages where body = 'urgent'), false, 'streaming defaults to false');
select throws_ok(
  $$insert into devices (id, name, platform) values (gen_random_uuid(), 'phone', 'ios')$$,
  '23514', null, 'devices.platform refuses ios');
select is((select count(*)::int from notify_state where id = 1), 1, 'notify_state has row 1');
select lives_ok(
  $$insert into triggers (agent_id, kind, spec, enabled) values
    ('00000000-0000-0000-0000-00000000000a', 'device', '{}', false)$$,
  'a device trigger inserts');
select is((select count(*)::int from settings
           where key in ('devices.auth', 'fcm', 'notify.busy_calendars', 'notify.home')), 4,
  'the four settings exist');
select is((select count(*)::int from pg_publication_tables
           where pubname = 'supabase_realtime' and tablename in ('devices', 'notify_state')), 2,
  'devices and notify_state are published to realtime');

select lives_ok($$select setting_set('notify.home', null)$$, 'setting_set stores a JSON null');
select is((select value from settings where key = 'notify.home'), 'null'::jsonb, 'notify.home is the JSON null');

select is((select proconfig from pg_proc where proname = 'setting_set'),
  array['search_path=public, pg_temp'], 'setting_set has a fixed search_path');

select has_index('message_delivery', 'message_delivery_unread_idx', 'unread owner messages are indexed');

select * from finish();
rollback;
