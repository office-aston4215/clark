begin;
create extension if not exists pgtap with schema extensions;
select plan(21);

insert into agents (id, slug, name) values ('00000000-0000-0000-0000-0000000000d8', 'appr', 'Appr');
insert into tasks (id, agent_id, title) values
  ('00000000-0000-0000-0000-0000000000e8', '00000000-0000-0000-0000-0000000000d8', 't');
insert into approvals (id, agent_id, task_id, tool, args, summary) values
  ('00000000-0000-0000-0000-0000000000a1', '00000000-0000-0000-0000-0000000000d8',
   '00000000-0000-0000-0000-0000000000e8', 'bash', '{"command": "secret-arg"}', 'bash: x'),
  ('00000000-0000-0000-0000-0000000000a2', '00000000-0000-0000-0000-0000000000d8',
   '00000000-0000-0000-0000-0000000000e8', 'bash', '{}', 'bash: y');

-- decide before wait (F1): nothing pending means the run ends normally
select tasks_claim(array['00000000-0000-0000-0000-0000000000e8']::uuid[], '00000000-0000-0000-0000-00000000000a');
select is(task_wait('00000000-0000-0000-0000-0000000000e8', '00000000-0000-0000-0000-00000000000b'), false,
  'a run that does not hold the lease cannot wait the task');
select is(task_wait('00000000-0000-0000-0000-0000000000e8', '00000000-0000-0000-0000-00000000000a'), true,
  'the holder waits while an approval is pending');
select is((select state from tasks where id = '00000000-0000-0000-0000-0000000000e8'), 'waiting', 'the task waits');
select is((select run_id from tasks where id = '00000000-0000-0000-0000-0000000000e8'), null, 'waiting clears the run');
select is((select count(*)::int from task_claim_stalled(interval '-1 second')
  where id = '00000000-0000-0000-0000-0000000000e8'), 0, 'the stall sweep never takes a waiting task');

select is(approval_decide('00000000-0000-0000-0000-0000000000a1', true, 'cli'), 'approved', 'a pending approval is decided');
select is((select state from tasks where id = '00000000-0000-0000-0000-0000000000e8'), 'waiting',
  'task_unwait leaves the task waiting while another approval is pending');
select throws_ok($$select approval_decide('00000000-0000-0000-0000-0000000000a1', false, 'cli')$$,
  'P0001', 'approval 00000000-0000-0000-0000-0000000000a1 is not pending', 'a second decide throws');

select is(approval_decide('00000000-0000-0000-0000-0000000000a2', false, 'cli'), 'denied', 'the last approval is denied');
select is((select state from tasks where id = '00000000-0000-0000-0000-0000000000e8'), 'open',
  'the last decision opens the task');

select is(tasks_claim(array['00000000-0000-0000-0000-0000000000e8']::uuid[], '00000000-0000-0000-0000-00000000000c'), true, 'a new run claims it');
select is((select count(*)::int from approval_take('00000000-0000-0000-0000-0000000000a1', '00000000-0000-0000-0000-00000000000b')), 0,
  'a run that does not hold the task cannot take');
select is((select count(*)::int from approval_take('00000000-0000-0000-0000-0000000000a1', '00000000-0000-0000-0000-00000000000c')), 1,
  'the holder takes an approved row');
select is((select count(*)::int from approval_take('00000000-0000-0000-0000-0000000000a1', '00000000-0000-0000-0000-00000000000c')), 0,
  'a second take is empty');
select is(task_wait('00000000-0000-0000-0000-0000000000e8', '00000000-0000-0000-0000-00000000000c'), false,
  'nothing pending and no open child: the run does not wait');

-- an open child task holds the parent waiting (Task 9 closes children and calls task_unwait)
insert into tasks (id, agent_id, parent_id, title) values
  ('00000000-0000-0000-0000-0000000000e9', '00000000-0000-0000-0000-0000000000d8',
   '00000000-0000-0000-0000-0000000000e8', 'child');
select is(task_wait('00000000-0000-0000-0000-0000000000e8', '00000000-0000-0000-0000-00000000000c'), true,
  'an open child makes the run wait');
select task_unwait('00000000-0000-0000-0000-0000000000e8');
select is((select state from tasks where id = '00000000-0000-0000-0000-0000000000e8'), 'waiting',
  'task_unwait leaves the task waiting while a child is open');
update tasks set state = 'failed', result = '{"reason": "x"}' where id = '00000000-0000-0000-0000-0000000000e9';
select task_unwait('00000000-0000-0000-0000-0000000000e8');
select is((select state from tasks where id = '00000000-0000-0000-0000-0000000000e8'), 'open',
  'task_unwait opens the task once the child is closed');

select results_eq(
  $$select action from audit_log where target = '00000000-0000-0000-0000-0000000000a1' order by id$$,
  $$values ('approval.request'), ('approval.approved'), ('approval.executing')$$,
  'the audit actions follow the states');
select is((select count(*)::int from audit_log where target = '00000000-0000-0000-0000-0000000000a1'
  and details::text like '%secret-arg%'), 0, 'arguments never reach the audit row');

-- a decision on a closed task would do nothing: refused
insert into tasks (id, agent_id, title, state, result) values
  ('00000000-0000-0000-0000-0000000000ea', '00000000-0000-0000-0000-0000000000d8', 'closed', 'done', '{"result": "x"}');
insert into approvals (id, agent_id, task_id, tool, summary) values
  ('00000000-0000-0000-0000-0000000000a3', '00000000-0000-0000-0000-0000000000d8',
   '00000000-0000-0000-0000-0000000000ea', 'bash', 's');
select throws_ok($$select approval_decide('00000000-0000-0000-0000-0000000000a3', true, 'cli')$$,
  'P0001', 'task of approval 00000000-0000-0000-0000-0000000000a3 is closed', 'a decision on a closed task is refused');

select * from finish();
rollback;
