begin;
create extension if not exists pgtap with schema extensions;
select plan(3);

select throws_ok($$select setting_set('no.such.setting', '1')$$,
  'P0001', 'unknown setting no.such.setting', 'setting_set refuses a key no migration seeded');
select lives_ok($$select setting_set('backup.keep', '5')$$, 'setting_set sets a seeded key');
select is((select value from settings where key = 'backup.keep'), '5'::jsonb, 'the value is stored');

select * from finish();
rollback;
