begin;
create extension if not exists pgtap with schema extensions;
select plan(15);

insert into agents (id, slug, name) values ('00000000-0000-4000-8000-0000000017b1', 'dc-test', 'Dc');
insert into devices (id, name, platform, screen_on, locked) values
  ('00000000-0000-4000-8000-0000000017a1', 'hold-on', 'windows', true, false),
  ('00000000-0000-4000-8000-0000000017a2', 'hold-locked', 'windows', true, true),
  ('00000000-0000-4000-8000-0000000017a3', 'hold-off', 'windows', false, false),
  ('00000000-0000-4000-8000-0000000017a4', 'hold-dark-watch', 'wear', false, false),
  ('00000000-0000-4000-8000-0000000017a5', 'hold-locked-watch', 'wear', false, true);

select has_column('device_recipes', 'final', 'device_recipes has final');

select is(device_hold('00000000-0000-4000-8000-0000000017a1', 180), true, 'the hold is set on an unlocked device');
select ok((select owner_until from devices where id = '00000000-0000-4000-8000-0000000017a1')
          between now() + interval '179 seconds' and now() + interval '181 seconds', 'it lasts 180 s');
select is((select owner_since from devices where id = '00000000-0000-4000-8000-0000000017a1'), now(), 'and tells when it began');
select is(device_hold('00000000-0000-4000-8000-0000000017b9', 180), false, 'no device, no hold');
select is((select owner_until from devices where id = '00000000-0000-4000-8000-0000000017a2'), null, 'another device is not held');
select is(device_hold('00000000-0000-4000-8000-0000000017a3', 180), true, 'the side key turned the screen off: held all the same');
select is(device_hold('00000000-0000-4000-8000-0000000017a4', 180), true, 'a dark watch is held: it darkens seconds after a touch');
select is(device_hold('00000000-0000-4000-8000-0000000017a5', 180), true, 'and a locked one');

insert into device_sessions (device_id, agent_id, goal, outcome, ended_at)
  values ('00000000-0000-4000-8000-0000000017a1', '00000000-0000-4000-8000-0000000017b1', 'g', 'idle', now());
select is((select count(*)::int from device_sessions where goal = 'g' and outcome = 'idle'), 1, 'outcome idle accepted');
select lives_ok($$insert into device_sessions (device_id, agent_id, goal, outcome, ended_at)
  values ('00000000-0000-4000-8000-0000000017a1', '00000000-0000-4000-8000-0000000017b1', 'g', 'not_worn', now())$$,
  'outcome not_worn accepted: a watch taken off as the session started');
select lives_ok($$insert into device_sessions (device_id, agent_id, goal, outcome, ended_at)
  values ('00000000-0000-4000-8000-0000000017a1', '00000000-0000-4000-8000-0000000017b1', 'g', 'busy', now())$$,
  'outcome busy accepted: a call or an alarm was on the watch');
select throws_ok($$insert into device_sessions (device_id, agent_id, goal, outcome, ended_at)
  values ('00000000-0000-4000-8000-0000000017a1', '00000000-0000-4000-8000-0000000017b1', 'g', 'bogus', now())$$,
  '23514', null, 'an unknown outcome is still refused');

-- the claim is refused in its own statement while the hold runs (device a1 was held above)
select throws_ok($$insert into device_sessions (device_id, agent_id, goal)
  values ('00000000-0000-4000-8000-0000000017a1', '00000000-0000-4000-8000-0000000017b1', 'claim')$$,
  '55000', 'owner_in_use', 'a held device cannot be claimed');
select lives_ok($$insert into device_sessions (device_id, agent_id, goal)
  values ('00000000-0000-4000-8000-0000000017a2', '00000000-0000-4000-8000-0000000017b1', 'claim')$$,
  'a device without a hold can be claimed');

select * from finish();
rollback;
