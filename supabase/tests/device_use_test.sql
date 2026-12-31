begin;
create extension if not exists pgtap with schema extensions;
select plan(7);

insert into devices (id, name, platform) values ('00000000-0000-0000-0000-0000000000d2', 'Phone', 'android');
insert into device_sessions (device_id, agent_id, goal)
  values ('00000000-0000-0000-0000-0000000000d2', (select id from agents where slug = 'core'), 'open settings');

select throws_ok(
  $$insert into device_sessions (device_id, agent_id, goal)
    values ('00000000-0000-0000-0000-0000000000d2', (select id from agents where slug = 'core'), 'again')$$,
  '23505', null, 'second open session on a device is refused');

update device_sessions set ended_at = now(), outcome = 'done';
select lives_ok(
  $$insert into device_sessions (device_id, agent_id, goal)
    values ('00000000-0000-0000-0000-0000000000d2', (select id from agents where slug = 'core'), 'again')$$,
  'a closed session frees the device');

select throws_ok(
  $$insert into credentials (name, sites, parts) values ('bank', array['Bank.com'], array['user'])$$,
  '23514', null, 'credential site check refuses "Bank.com"');

select throws_ok(
  $$insert into credentials (name, parts) values ('bank', '{}')$$,
  '23514', null, 'credential needs a part');

select is((select (control, unlock)::text from devices where id = '00000000-0000-0000-0000-0000000000d2'),
          '(f,none)', 'a new device row carries the defaults');
select throws_ok(
  $$update devices set unlock = 'open' where id = '00000000-0000-0000-0000-0000000000d2'$$,
  '23514', null, 'an unknown unlock value is refused');

set local role authenticated;
select throws_ok($$select * from credentials$$, '42501', null, 'authenticated cannot read credentials');

select * from finish();
rollback;
