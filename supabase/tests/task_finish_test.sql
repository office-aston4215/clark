begin;
create extension if not exists pgtap with schema extensions;
select plan(7);

insert into agents (id, slug, name) values
  ('00000000-0000-0000-0000-00000000000a', 'a', 'A'),
  ('00000000-0000-0000-0000-00000000000b', 'b', 'B');
insert into messages (id, from_agent, to_agent, body) values
  ('00000000-0000-0000-0000-0000000000a1', null, '00000000-0000-0000-0000-00000000000b', 'ask');
insert into tasks (id, agent_id, title, origin_message_id, state, run_id) values
  ('00000000-0000-0000-0000-0000000000c1', '00000000-0000-0000-0000-00000000000b', 't',
   '00000000-0000-0000-0000-0000000000a1', 'running', '00000000-0000-0000-0000-0000000000aa');

select throws_ok(
  $$select task_finish('00000000-0000-0000-0000-0000000000c1', 'done', '{"answer": "42"}',
    '{"from_agent": "00000000-0000-0000-0000-00000000000b",
      "to_agent": "00000000-0000-0000-0000-00000000000a", "body": "42", "kind": "result"}',
    '00000000-0000-0000-0000-0000000000aa')$$,
  'P0001', 'no route from b to a', 'a refused result message is refused');
select is((select state from tasks where id = '00000000-0000-0000-0000-0000000000c1'), 'running',
  'a refused result leaves the task open');

insert into agent_routes values
  ('00000000-0000-0000-0000-00000000000b', '00000000-0000-0000-0000-00000000000a');
select lives_ok(
  $$select task_finish('00000000-0000-0000-0000-0000000000c1', 'done', '{"answer": "42"}',
    '{"from_agent": "00000000-0000-0000-0000-00000000000b",
      "to_agent": "00000000-0000-0000-0000-00000000000a", "body": "42", "kind": "result"}',
    '00000000-0000-0000-0000-0000000000aa')$$,
  'a routed result finishes the task');
select is((select state from tasks where id = '00000000-0000-0000-0000-0000000000c1'), 'done',
  'the task is closed');
select is((select count(*)::int from messages where kind = 'result' and body = '42'), 1,
  'the result message is written');

select throws_ok(
  $$insert into tasks (agent_id, title, origin_message_id) values
    ('00000000-0000-0000-0000-00000000000b', 't2', '00000000-0000-0000-0000-0000000000a1')$$,
  '23505', null, 'a message starts at most one task');
select lives_ok(
  $$insert into tasks (agent_id, title) values ('00000000-0000-0000-0000-00000000000b', 't3'),
    ('00000000-0000-0000-0000-00000000000b', 't4')$$,
  'tasks without an origin message are not limited by the index');

select * from finish();
rollback;
