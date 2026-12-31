begin;
create extension if not exists pgtap with schema extensions;
select plan(7);

insert into devices (id, name, platform) values ('00000000-0000-0000-0000-0000000000d1', 'accept', 'windows');
insert into device_queues (device_id, queue_id, last_seq)
values ('00000000-0000-0000-0000-0000000000d1', '00000000-0000-0000-0000-0000000000e1', 0);

select is(device_accept('00000000-0000-0000-0000-0000000000d1', '00000000-0000-0000-0000-0000000000e1',
                        '{"seq": 1, "type": "location"}'),
  '{"outcome": "applied", "code": null, "duplicate": false}'::jsonb, 'a queued message is applied');
select is((select last_seq from device_queues where device_id = '00000000-0000-0000-0000-0000000000d1'), 1::bigint,
  'the queue cursor moves to it');
select is(device_accept('00000000-0000-0000-0000-0000000000d1', '00000000-0000-0000-0000-0000000000e1',
                        '{"seq": 1, "type": "location"}'),
  '{"duplicate": true}'::jsonb, 'a message at or below the cursor is a duplicate');
select is(device_accept('00000000-0000-0000-0000-0000000000d1', '00000000-0000-0000-0000-0000000000e1',
                        '{"seq": 2, "type": "nonsense"}'),
  '{"outcome": "rejected", "code": "22023", "duplicate": false}'::jsonb, 'an unknown message is rejected');
select is((select last_seq from device_queues where device_id = '00000000-0000-0000-0000-0000000000d1'), 2::bigint,
  'a rejected message moves the cursor too');
select throws_ok(
  $$select device_accept('00000000-0000-0000-0000-0000000000d1', '00000000-0000-0000-0000-0000000000e2',
                         '{"seq": 3, "type": "location"}')$$,
  '40001', 'device queue changed', 'a message of another queue is refused');

select is(device_accept('00000000-0000-0000-0000-0000000000d1', '00000000-0000-0000-0000-0000000000e1',
                        '{"seq": 3, "type": "read", "through": "2000-01-02T00:00:00Z"}'),
  '{"outcome": "rejected", "code": "22023", "duplicate": false}'::jsonb, 'reports are read in the conversation, not by a device message');

select * from finish();
rollback;
