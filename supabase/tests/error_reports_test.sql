begin;
create extension if not exists pgtap with schema extensions;
select plan(7);

insert into agents (id, slug, name) values
  ('00000000-0000-0000-0000-00000000000a', 'a', 'A'),
  ('00000000-0000-0000-0000-00000000000b', 'b', 'B');

select lives_ok(
  $$insert into messages (from_agent, to_agent, body, kind)
    select '00000000-0000-0000-0000-00000000000a', id, 'boom', 'error' from agents where slug = 'core'$$,
  'an error report to core needs no route');
select throws_ok(
  $$insert into messages (from_agent, to_agent, body)
    select '00000000-0000-0000-0000-00000000000a', id, 'hi' from agents where slug = 'core'$$,
  'P0001', 'no route from a to core', 'an ordinary message to core still needs a route');

insert into agent_routes values
  ('00000000-0000-0000-0000-00000000000a', '00000000-0000-0000-0000-00000000000b');
select throws_ok(
  $$insert into messages (from_agent, to_agent, body, kind) values
    ('00000000-0000-0000-0000-00000000000a', '00000000-0000-0000-0000-00000000000b', 'boom', 'error')$$,
  'P0001', 'error reports go only from an agent to a superior', 'an error report to a non-core agent is refused');
select throws_ok(
  $$insert into messages (from_agent, to_agent, body, kind)
    select null, id, 'boom', 'error' from agents where slug = 'core'$$,
  'P0001', 'error reports go only from an agent to a superior', 'an error report from the owner is refused');
select throws_ok(
  $$insert into messages (from_agent, to_agent, body, kind, label)
    select '00000000-0000-0000-0000-00000000000a', id, 'boom', 'error', 'report' from agents where slug = 'core'$$,
  'P0001', 'label is only allowed on core to owner messages', 'an error report cannot carry a label');

select lives_ok(
  $$insert into messages (from_agent, to_agent, body, kind) values
    ('00000000-0000-0000-0000-00000000000a', '00000000-0000-0000-0000-00000000000b', '42', 'result')$$,
  'a result with a route is accepted');
select throws_ok(
  $$insert into messages (from_agent, to_agent, body, kind) values
    ('00000000-0000-0000-0000-00000000000b', '00000000-0000-0000-0000-00000000000a', '42', 'result')$$,
  'P0001', 'no route from b to a', 'a result without a route is refused');

select * from finish();
rollback;
