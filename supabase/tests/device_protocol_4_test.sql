begin;
create extension if not exists pgtap with schema extensions;
select plan(8);

select has_column('devices', 'hardware_hash', 'devices keeps the hardware hash');
select col_default_is('devices', 'capabilities', '{}', 'capabilities default to none');
select has_index('devices', 'devices_hardware_idx', 'hardware lookup index');

insert into devices (id, name, platform) values ('00000000-0000-0000-0000-0000000000d1', 'p4', 'android');
select lives_ok(
  $$update devices set network = 'wifi', battery = 100, foreground_app = 'x', last_input_at = now(),
      capabilities = array['voice', 'control'] where id = '00000000-0000-0000-0000-0000000000d1'$$,
  'the liveness columns take values');
select throws_ok(
  $$update devices set network = 'satellite' where id = '00000000-0000-0000-0000-0000000000d1'$$,
  '23514', null, 'an unknown network is refused');
select throws_ok(
  $$update devices set battery = 101 where id = '00000000-0000-0000-0000-0000000000d1'$$,
  '23514', null, 'a battery above 100 is refused');

insert into device_queues (device_id, queue_id, last_seq)
values ('00000000-0000-0000-0000-0000000000d1', '00000000-0000-0000-0000-0000000000e1', 5);
select is((select count(*)::int from pg_publication_tables where pubname = 'supabase_realtime' and tablename = 'device_queues'),
  0, 'device_queues is not published');
delete from devices where id = '00000000-0000-0000-0000-0000000000d1';
select is((select count(*)::int from device_queues where device_id = '00000000-0000-0000-0000-0000000000d1'), 0,
  'the queue goes with its device');

select * from finish();
rollback;
