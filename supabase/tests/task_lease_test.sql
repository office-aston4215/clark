begin;
create extension if not exists pgtap with schema extensions;
select plan(12);

insert into agents (id, slug, name) values ('00000000-0000-0000-0000-0000000000d1', 'lease', 'Lease');
insert into tasks (id, agent_id, title) values
  ('00000000-0000-0000-0000-0000000000e1', '00000000-0000-0000-0000-0000000000d1', 't');
insert into sessions (id, agent_id, task_id, provider, model, state) values
  ('00000000-0000-0000-0000-0000000000f1', '00000000-0000-0000-0000-0000000000d1',
   '00000000-0000-0000-0000-0000000000e1', 'p', 'm', 'open');

select is(tasks_claim(array['00000000-0000-0000-0000-0000000000e1']::uuid[], '00000000-0000-0000-0000-00000000000a'), true,
  'a run claims an open task');
select is(task_beat('00000000-0000-0000-0000-0000000000e1', '00000000-0000-0000-0000-00000000000a'), true,
  'the run that holds the lease beats');
select lives_ok(
  $$insert into tool_calls (session_id, task_id, tool, effect, run_id) values
    ('00000000-0000-0000-0000-0000000000f1', '00000000-0000-0000-0000-0000000000e1', 'x', true,
     '00000000-0000-0000-0000-00000000000a')$$,
  'the holder records a call');

-- now() is frozen inside this transaction: a negative age makes the fresh beat count as stalled
select is((select count(*)::int from task_claim_stalled(interval '-1 second')
  where id = '00000000-0000-0000-0000-0000000000e1'), 1, 'the sweep takes the stalled task');
select is((select run_id from tasks where id = '00000000-0000-0000-0000-0000000000e1'), null,
  'the sweep clears the lease');

select is(tasks_claim(array['00000000-0000-0000-0000-0000000000e1']::uuid[], '00000000-0000-0000-0000-00000000000b'), true,
  'a new run claims the swept task');
select is(task_beat('00000000-0000-0000-0000-0000000000e1', '00000000-0000-0000-0000-00000000000a'), false,
  'the old run cannot beat');
select throws_ok(
  $$select task_close('00000000-0000-0000-0000-0000000000e1', 'done', '{"a": 1}',
    '00000000-0000-0000-0000-00000000000a')$$,
  'P0001', 'task 00000000-0000-0000-0000-0000000000e1 lost its lease', 'the old run cannot close');
select throws_ok(
  $$insert into tool_calls (session_id, task_id, tool, effect, run_id) values
    ('00000000-0000-0000-0000-0000000000f1', '00000000-0000-0000-0000-0000000000e1', 'x', true,
     '00000000-0000-0000-0000-00000000000a')$$,
  'P0001', 'task 00000000-0000-0000-0000-0000000000e1 lost its lease', 'the old run cannot begin a call');
select throws_ok(
  $$update tool_calls set finished_at = now(), run_id = '00000000-0000-0000-0000-00000000000a'
    where tool = 'x'$$,
  'P0001', 'task 00000000-0000-0000-0000-0000000000e1 lost its lease', 'the old run cannot end a call');
select lives_ok(
  $$update tool_calls set finished_at = now(), run_id = '00000000-0000-0000-0000-00000000000b'
    where tool = 'x'$$,
  'the new run ends the call');
select lives_ok(
  $$select task_close('00000000-0000-0000-0000-0000000000e1', 'done', '{"a": 1}',
    '00000000-0000-0000-0000-00000000000b')$$,
  'the new run closes');

select * from finish();
rollback;
