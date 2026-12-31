-- supabase/tests/task_cancel_test.sql
begin;
create extension if not exists pgtap with schema extensions;
select plan(12);

insert into agents (id, slug, name) values ('00000000-0000-0000-0000-0000000003a1', 'tc', 'Tc');
insert into tasks (id, agent_id, parent_id, title, state) values
  ('00000000-0000-0000-0000-0000000003b0', '00000000-0000-0000-0000-0000000003a1', null, 'above', 'waiting'),
  ('00000000-0000-0000-0000-0000000003b1', '00000000-0000-0000-0000-0000000003a1',
   '00000000-0000-0000-0000-0000000003b0', 'root', 'waiting');
insert into tasks (id, agent_id, parent_id, title, state, run_id) values
  ('00000000-0000-0000-0000-0000000003c1', '00000000-0000-0000-0000-0000000003a1',
   '00000000-0000-0000-0000-0000000003b1', 'running child', 'running', '00000000-0000-0000-0000-00000000000a');
insert into tasks (id, agent_id, parent_id, title, state, result) values
  ('00000000-0000-0000-0000-0000000003c2', '00000000-0000-0000-0000-0000000003a1',
   '00000000-0000-0000-0000-0000000003b1', 'done child', 'done', '{"result": "ok"}');
insert into tasks (id, agent_id, parent_id, title) values
  ('00000000-0000-0000-0000-0000000003d1', '00000000-0000-0000-0000-0000000003a1',
   '00000000-0000-0000-0000-0000000003c1', 'grandchild');
insert into approvals (id, agent_id, task_id, tool, summary) values
  ('00000000-0000-0000-0000-0000000003e1', '00000000-0000-0000-0000-0000000003a1',
   '00000000-0000-0000-0000-0000000003c1', 'bash', 'bash: ls');

select is(task_cancel('00000000-0000-0000-0000-0000000003b1', 'not needed'), '{"cancelled": 3}'::jsonb,
  'the task and its two open descendants are cancelled');
select is((select count(*)::int from tasks where state = 'failed'
             and result = '{"reason": "Cancelled by the owner: not needed"}'
             and closed_at is not null and run_id is null),
  3, 'each closes failed with the reason, closed_at set and run_id cleared');
select is((select state from tasks where id = '00000000-0000-0000-0000-0000000003c2'), 'done',
  'a closed child keeps its result');
select is((select state || '/' || decided_via from approvals where id = '00000000-0000-0000-0000-0000000003e1'),
  'denied/cli', 'a pending approval of a cancelled task is denied');
select is((select state from tasks where id = '00000000-0000-0000-0000-0000000003b0'), 'open',
  'the parent of the cancelled task wakes');
select ok(exists(select 1 from audit_log where action = 'task.cancel' and target = '00000000-0000-0000-0000-0000000003b1'
                 and details = '{"reason": "not needed", "descendants": 2}'), 'the cancel is audited');
select throws_ok($$select task_cancel('00000000-0000-0000-0000-0000000003b1', 'again')$$, 'P0001',
  'task 00000000-0000-0000-0000-0000000003b1 is closed', 'a closed task is refused');
select throws_ok($$select task_cancel('00000000-0000-0000-0000-0000000003ff', 'x')$$, 'P0001',
  'task 00000000-0000-0000-0000-0000000003ff not found', 'an unknown task is refused');
select throws_ok($$select task_split('00000000-0000-0000-0000-0000000003b1',
  '00000000-0000-0000-0000-0000000003a1', 'late', 'x')$$, 'P0001',
  'task 00000000-0000-0000-0000-0000000003b1 is closed', 'a split under a closed task is refused');
select throws_ok($$select task_cancel('00000000-0000-0000-0000-0000000003b0', '  ')$$, 'P0001',
  'a cancel reason is required', 'a blank reason is refused');
select is(has_function_privilege('anon', 'task_cancel(uuid, text)', 'execute'), false, 'not for anon');
select is(has_function_privilege('service_role', 'task_cancel(uuid, text)', 'execute'), true, 'for the service role');

select * from finish();
rollback;
