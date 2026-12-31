begin;
create extension if not exists pgtap with schema extensions;
select plan(2);

insert into devices (id, name, platform) values ('00000000-0000-0000-0000-0000000000f1', 'files', 'windows');
insert into device_queues (device_id, queue_id, last_seq)
values ('00000000-0000-0000-0000-0000000000f1', '00000000-0000-0000-0000-0000000000f2', 0);

select is(device_accept('00000000-0000-0000-0000-0000000000f1', '00000000-0000-0000-0000-0000000000f2',
                        '{"seq": 1, "type": "file_result", "request": "00000000-0000-4000-8000-000000000001", "ok": true, "code": null}'),
  '{"outcome": "applied", "code": null, "duplicate": false}'::jsonb, 'a file result is applied, storing nothing');
select is((select last_seq from device_queues where device_id = '00000000-0000-0000-0000-0000000000f1'), 1::bigint,
  'the queue cursor moves to it');

select * from finish();
rollback;
