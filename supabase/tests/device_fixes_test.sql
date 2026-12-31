begin;
create extension if not exists pgtap with schema extensions;
select plan(4);

select col_not_null('devices', 'platform', 'a device always has a platform');
select col_default_is('removed_devices', 'removed_at', 'now()', 'removed_at defaults to now()');
select is((select relrowsecurity from pg_class where oid = 'public.removed_devices'::regclass), true,
  'removed_devices has row level security');
select col_is_pk('removed_devices', 'id', 'removed_devices is keyed by the device id');

select * from finish();
rollback;
