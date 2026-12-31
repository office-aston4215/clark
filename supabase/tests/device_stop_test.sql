begin;
create extension if not exists pgtap with schema extensions;
select plan(17);

update system_state set device_stop_at = null, stop_set_at = null where id = 1;
select is(device_stop(true, '2020-01-02T00:00:00Z'), true, 'the first device stop applies');
select is((select emergency_stop from system_state where id = 1), true, 'the stop is on');
select is(device_stop(false, '2020-01-01T00:00:00Z'), false, 'an older device tap is refused');
select is((select emergency_stop from system_state where id = 1), true, 'the stop stays on');
select is(device_stop(false, '2020-01-03T00:00:00Z'), true, 'a newer device tap applies');

-- a stop set elsewhere (CLI, computer-use) after the device tapped Clear is newer than that tap
update system_state set emergency_stop = true, stop_set_at = '2020-01-10T00:00:00Z' where id = 1;
select is(device_stop(false, '2020-01-05T00:00:00Z'), false, 'a clear older than the last stop set is dropped');
select is((select emergency_stop from system_state where id = 1), true, 'the stop stays on');
select is(device_stop(false, '2020-01-11T00:00:00Z'), true, 'a clear newer than every stop applies');
select is((select emergency_stop from system_state where id = 1), false, 'the stop is off');
-- a device stop records its own time
select is(device_stop(true, '2020-01-12T00:00:00Z'), true, 'a device stop applies');
select is((select stop_set_at from system_state where id = 1), '2020-01-12T00:00:00Z'::timestamptz, 'it records its time');

-- a set is never stale, even when an earlier device tap carries a later time
select is(device_stop(false, '2020-02-01T00:00:00Z'), true, 'a clear from a clock far ahead applies');
select is(device_stop(true, '2020-01-20T00:00:00Z'), true, 'a stop set older than the last tap still applies');
select is((select emergency_stop from system_state where id = 1), true, 'the stop is on');
select is((select device_stop_at from system_state where id = 1), '2020-02-01T00:00:00Z'::timestamptz,
  'the last tap time never moves back');

-- "Since" is when the stop came on: pressing it again changes nothing the owner reads
update system_state set emergency_stop = true, changed_at = '2020-01-01T00:00:00Z' where id = 1;
select device_stop(true, '2020-03-01T00:00:00Z');
select is((select changed_at from system_state where id = 1), '2020-01-01T00:00:00Z'::timestamptz, 'a second stop keeps Since');
select device_stop(false, '2020-03-02T00:00:00Z');
select is((select changed_at from system_state where id = 1), now(), 'a clear moves it');

select * from finish();
rollback;
