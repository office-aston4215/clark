begin;
create extension if not exists pgtap with schema extensions;
select plan(26);

update system_state set health_cleared_at = null where id = 1;
insert into devices (id, name, platform, worn) values
  ('00000000-0000-0000-0000-0000000000a1', 'phone', 'android', null),
  ('00000000-0000-0000-0000-0000000000a2', 'watch', 'wear', true);
insert into device_queues (device_id, queue_id, last_seq) values
  ('00000000-0000-0000-0000-0000000000a1', '00000000-0000-0000-0000-0000000000b1', 0),
  ('00000000-0000-0000-0000-0000000000a2', '00000000-0000-0000-0000-0000000000b2', 0);
insert into agents (id, slug, name, permissions) values
  ('00000000-0000-0000-0000-00000000000a', 'both', 'Both',
   '{"devices": ["00000000-0000-0000-0000-0000000000a1", "00000000-0000-0000-0000-0000000000a2"]}'),
  ('00000000-0000-0000-0000-00000000000b', 'watch-only', 'Watch only',
   '{"devices": ["00000000-0000-0000-0000-0000000000a2"]}');
insert into triggers (agent_id, kind, spec) values
  ('00000000-0000-0000-0000-00000000000a', 'notification', '{"app": "*"}'),
  ('00000000-0000-0000-0000-00000000000b', 'notification', '{"app": "*"}');

create function pg_temp.health(seq int, value numeric, removed text) returns jsonb language sql as $$
  select device_accept('00000000-0000-0000-0000-0000000000a2', '00000000-0000-0000-0000-0000000000b2',
    jsonb_build_object('type', 'health', 'seq', seq, 'removed', removed::jsonb, 'samples', jsonb_build_array(
      jsonb_build_object('kind', 'heart_rate', 'start', '2026-12-24T08:30:00Z', 'end', '2026-12-24T08:34:00Z',
        'value', value, 'low', 60, 'high', 90, 'id', 'hr:1')))) $$;
-- The body is fenced with a new random word each time, as device-link writes it.
create function pg_temp.note(device text, queue text, seq int, said text default 'hello', after int default 0)
returns jsonb language sql as $$
  select device_accept(device::uuid, queue::uuid, jsonb_build_object('type', 'phone_notification', 'seq', seq,
    'key', said, 'package', 'com.kakao.talk', 'app', 'KakaoTalk', 'title', 'A', 'text', said,
    'posted_at', now() - interval '1 hour' + make_interval(secs => after), 'can_reply', true),
    gen_random_uuid() || said) $$;
create function pg_temp.phone(seq int, said text, after int) returns jsonb language sql as $$
  select pg_temp.note('00000000-0000-0000-0000-0000000000a1', '00000000-0000-0000-0000-0000000000b1', seq, said, after) $$;
create function pg_temp.watch(seq int, said text, after int) returns jsonb language sql as $$
  select pg_temp.note('00000000-0000-0000-0000-0000000000a2', '00000000-0000-0000-0000-0000000000b2', seq, said, after) $$;
create function pg_temp.woken(agent text, said text) returns int language sql as $$
  select count(*)::int from events where agent_id = ('00000000-0000-0000-0000-00000000000' || agent)::uuid
    and body like '%' || said $$;

select is(pg_temp.health(1, 70, '[]')->>'outcome', 'applied', 'a sample is stored');
select is(pg_temp.health(2, 75, '[]')->>'outcome', 'applied', 'the same bucket again');
select is((select array_agg(value) from health_samples), array[75::double precision], 'changes its row, adds none');
select is((select source from health_samples), 'watch', 'a sample of the watch');
select pg_temp.health(3, 75, '["hr:1"]');
select is((select count(*)::int from health_samples), 1, 'removed first, then the new samples');
select device_accept('00000000-0000-0000-0000-0000000000a2', '00000000-0000-0000-0000-0000000000b2',
  '{"type": "health", "seq": 4, "removed": ["hr:1"], "samples": []}');
select is((select count(*)::int from health_samples), 0, 'a removed id is deleted');
select is(device_accept('00000000-0000-0000-0000-0000000000a2', '00000000-0000-0000-0000-0000000000b2',
  jsonb_build_object('type', 'health', 'seq', 5, 'removed', '[]'::jsonb, 'samples', (select jsonb_agg(
    jsonb_build_object('kind', 'steps', 'start', '2026-12-24T08:30:00Z', 'end', '2026-12-24T08:34:00Z',
      'value', v, 'id', 'steps') order by v) from generate_series(1, 2) v)))->>'outcome', 'applied',
  'one id twice in a batch does not fail it');
select is((select array_agg(value) from health_samples), array[2::double precision], 'the last one is kept');
select is(health_clear(), 1, 'health_clear says how many it deleted');

-- A device sends its last days again after a restart: what was measured up to the delete stays deleted (Ruling X).
update system_state set health_cleared_at = '2026-12-24T08:34:00Z' where id = 1;
select is(pg_temp.health(6, 70, '[]')->>'outcome', 'applied', 'a sample that ended at the delete is accepted');
select is((select count(*)::int from health_samples), 0, 'and not stored');
update system_state set health_cleared_at = '2026-12-24T08:33:59Z' where id = 1;
select pg_temp.health(7, 70, '[]');
select is((select count(*)::int from health_samples), 1, 'one that ended later is');
select health_clear();
select ok((select health_cleared_at > now() - interval '1 minute' from system_state where id = 1), 'health_clear keeps its time');
select ok(not has_function_privilege('authenticated', 'health_clear()', 'execute'), 'only the service may clear');

select pg_temp.note('00000000-0000-0000-0000-0000000000a1', '00000000-0000-0000-0000-0000000000b1', 1);
select pg_temp.note('00000000-0000-0000-0000-0000000000a2', '00000000-0000-0000-0000-0000000000b2', 8);
select is((select count(*)::int from phone_notifications), 2, 'both devices'' rows are kept');
select is((select count(*)::int from events where agent_id = '00000000-0000-0000-0000-00000000000a'), 1,
  'an Agent with both devices is woken once');
select is((select count(*)::int from events where agent_id = '00000000-0000-0000-0000-00000000000b'), 1,
  'an Agent with the watch only is woken too');
select device_accept('00000000-0000-0000-0000-0000000000a2', '00000000-0000-0000-0000-0000000000b2',
  jsonb_build_object('type', 'phone_notification', 'seq', 9, 'key', 'own', 'package', 'com.aston4215.clark',
    'app', 'Clark', 'title', 'own', 'text', 'own', 'posted_at', now(), 'can_reply', false), 'body');
select is((select count(*)::int from events where payload->>'key' = 'own'), 0, 'the watch''s own Clark notification wakes nobody');

-- The same text again a minute later is a second message: each device shows both.
select pg_temp.phone(2, 'ok', 0), pg_temp.watch(10, 'ok', 1), pg_temp.phone(3, 'ok', 60), pg_temp.watch(11, 'ok', 61);
select is(pg_temp.woken('a', 'ok'), 2, 'the same text twice, the phone first, wakes twice');
select is(pg_temp.woken('b', 'ok'), 2, 'and an Agent with the watch only');
select pg_temp.watch(12, 'yes', 0), pg_temp.phone(4, 'yes', 1), pg_temp.watch(13, 'yes', 60), pg_temp.phone(5, 'yes', 61);
select is(pg_temp.woken('a', 'yes'), 2, 'the watch first: the same');
select pg_temp.phone(6, 'hm', 0), pg_temp.watch(14, 'hm', 1), pg_temp.watch(15, 'hm', 61), pg_temp.phone(7, 'hm', 60);
select is(pg_temp.woken('a', 'hm'), 2, 'and when the other device is first the second time');
-- The phone was offline: its queue comes long after the watch's.
select pg_temp.watch(16, 'late', 0), pg_temp.watch(17, 'late', 60);
update events set created_at = now() - interval '1 hour' where body like '%late';
select pg_temp.phone(8, 'late', 1), pg_temp.phone(9, 'late', 61);
select is(pg_temp.woken('a', 'late'), 2, 'a queue delivered late wakes nobody again');

-- What came while nothing listened woke nobody, so it hides nothing.
update triggers set enabled = false;
select pg_temp.phone(10, 'gap', 0);
update triggers set enabled = true;
select pg_temp.watch(18, 'gap', 1);
select is(pg_temp.woken('a', 'gap'), 1, 'a row stored while no trigger listened suppresses nothing');

select lives_ok($$update devices set network = 'bluetooth' where platform = 'wear'$$, 'a watch on the phone''s network');
select lives_ok($$insert into triggers (agent_id, kind, spec) values
  ('00000000-0000-0000-0000-00000000000a', 'health', '{"kind": "heart_rate", "above": 120}')$$, 'the health kind is accepted');

select * from finish();
rollback;
