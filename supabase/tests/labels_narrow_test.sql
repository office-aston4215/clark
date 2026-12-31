begin;
create extension if not exists pgtap with schema extensions;
select plan(1);

select throws_ok(
  $$insert into messages (from_agent, to_agent, body, label) values
    ((select id from agents where human_channel), null, 'x', 'emergency')$$,
  '23514', null, 'an emergency row is refused');

select * from finish();
rollback;
