begin;
create extension if not exists pgtap with schema extensions;
select plan(9);

insert into agents (id, slug, name) values ('00000000-0000-0000-0000-0000000000c1', 'evx', 'Evx');
insert into events (id, agent_id, source, body, dedup_key) values
  ('00000000-0000-0000-0000-0000000000c2', '00000000-0000-0000-0000-0000000000c1', 't', 'b', 'evx-1'),
  ('00000000-0000-0000-0000-0000000000c3', '00000000-0000-0000-0000-0000000000c1', 't', 'b', 'evx-2');
insert into tasks (id, agent_id, title, origin_event_id) values
  ('00000000-0000-0000-0000-0000000000d2', '00000000-0000-0000-0000-0000000000c1', 'e1', '00000000-0000-0000-0000-0000000000c2'),
  ('00000000-0000-0000-0000-0000000000d3', '00000000-0000-0000-0000-0000000000c1', 'e2', '00000000-0000-0000-0000-0000000000c3');

-- not released: the attempt counts, the task stays running with its run, no retry_at
select tasks_claim(array['00000000-0000-0000-0000-0000000000d2']::uuid[], '00000000-0000-0000-0000-00000000000a');
select is((event_fail('00000000-0000-0000-0000-0000000000d2', '00000000-0000-0000-0000-00000000000a', 'Boom', false)).attempts, 1,
  'an unreleased failure counts the attempt');
select is((select (state, run_id is not null)::text from tasks where id = '00000000-0000-0000-0000-0000000000d2'),
  '(running,t)', 'and keeps the task running');
select is((select retry_at from events where id = '00000000-0000-0000-0000-0000000000c2'), null, 'with no retry_at');
select is((event_fail('00000000-0000-0000-0000-0000000000d2', '00000000-0000-0000-0000-00000000000b', 'Boom', false)).id, null,
  'a stale run still gets nothing');

-- drop: an open task with a pending or approved approval, or an open child, is not dropped
select task_release('00000000-0000-0000-0000-0000000000d3', '00000000-0000-0000-0000-00000000000a');
insert into approvals (id, agent_id, task_id, tool, args, summary) values
  ('00000000-0000-0000-0000-0000000000b1', '00000000-0000-0000-0000-0000000000c1',
   '00000000-0000-0000-0000-0000000000d3', 'bash', '{}', 'bash: x');
select throws_ok($$select event_drop('00000000-0000-0000-0000-0000000000c3')$$, 'P0001',
  'event 00000000-0000-0000-0000-0000000000c3 is waiting for an approval or a subtask; settle that first',
  'a pending approval blocks the drop');
update approvals set state = 'approved' where id = '00000000-0000-0000-0000-0000000000b1';
select throws_ok($$select event_drop('00000000-0000-0000-0000-0000000000c3')$$, 'P0001',
  'event 00000000-0000-0000-0000-0000000000c3 is waiting for an approval or a subtask; settle that first',
  'so does an approved one');
update approvals set state = 'denied' where id = '00000000-0000-0000-0000-0000000000b1';
insert into tasks (id, agent_id, parent_id, title) values
  ('00000000-0000-0000-0000-0000000000d4', '00000000-0000-0000-0000-0000000000c1', '00000000-0000-0000-0000-0000000000d3', 'child');
select throws_ok($$select event_drop('00000000-0000-0000-0000-0000000000c3')$$, 'P0001',
  'event 00000000-0000-0000-0000-0000000000c3 is waiting for an approval or a subtask; settle that first',
  'and an open child');
update tasks set state = 'failed', result = '{"reason": "x"}' where id = '00000000-0000-0000-0000-0000000000d4';
select event_drop('00000000-0000-0000-0000-0000000000c3');
select is((select state from tasks where id = '00000000-0000-0000-0000-0000000000d3'), 'failed', 'once settled the drop closes the task');

select task_release('00000000-0000-0000-0000-0000000000d2', '00000000-0000-0000-0000-00000000000a');
select event_retry('00000000-0000-0000-0000-0000000000c2');
select is((select count(*)::int from audit_log where action = 'event.retry'
  and target = '00000000-0000-0000-0000-0000000000c2'), 1, 'a retry is audited');
select * from finish();
rollback;
