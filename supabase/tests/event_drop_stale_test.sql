begin;
create extension if not exists pgtap with schema extensions;
select plan(5);

insert into agents (id, slug, name) values ('00000000-0000-0000-0000-0000000000e1', 'evs', 'Evs');
insert into events (id, agent_id, source, body, dedup_key) values
  ('00000000-0000-0000-0000-0000000000e2', '00000000-0000-0000-0000-0000000000e1', 't', 'b', 'evs-1'),
  ('00000000-0000-0000-0000-0000000000e3', '00000000-0000-0000-0000-0000000000e1', 't', 'b', 'evs-2');
insert into tasks (id, agent_id, title, origin_event_id) values
  ('00000000-0000-0000-0000-0000000000f2', '00000000-0000-0000-0000-0000000000e1', 'e1', '00000000-0000-0000-0000-0000000000e2'),
  ('00000000-0000-0000-0000-0000000000f3', '00000000-0000-0000-0000-0000000000e1', 'e2', '00000000-0000-0000-0000-0000000000e3');
select tasks_claim(array['00000000-0000-0000-0000-0000000000f2']::uuid[], '00000000-0000-0000-0000-00000000000a');
select tasks_claim(array['00000000-0000-0000-0000-0000000000f3']::uuid[], '00000000-0000-0000-0000-00000000000a');

select throws_ok($$select event_drop('00000000-0000-0000-0000-0000000000e2')$$, 'P0001',
  'event 00000000-0000-0000-0000-0000000000e2 is running; drop it after the run', 'a run that beats is not dropped');

update tasks set heartbeat_at = now() - interval '1 hour' where id in
  ('00000000-0000-0000-0000-0000000000f2', '00000000-0000-0000-0000-0000000000f3');
select event_drop('00000000-0000-0000-0000-0000000000e2');
select is((select state from tasks where id = '00000000-0000-0000-0000-0000000000f2'), 'failed', 'a stale running task is dropped');
select is((select state from events where id = '00000000-0000-0000-0000-0000000000e2'), 'taken', 'and its event is settled');

insert into approvals (agent_id, task_id, tool, args, summary) values
  ('00000000-0000-0000-0000-0000000000e1', '00000000-0000-0000-0000-0000000000f3', 'bash', '{}', 'bash: x');
select throws_ok($$select event_drop('00000000-0000-0000-0000-0000000000e3')$$, 'P0001',
  'event 00000000-0000-0000-0000-0000000000e3 is waiting for an approval or a subtask; settle that first',
  'a stale task with a pending approval still refuses');
select is((select state from tasks where id = '00000000-0000-0000-0000-0000000000f3'), 'running', 'and stays as it was');

select * from finish();
rollback;
