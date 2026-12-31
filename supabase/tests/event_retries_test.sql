begin;
create extension if not exists pgtap with schema extensions;
select plan(24);

insert into agents (id, slug, name) values ('00000000-0000-0000-0000-0000000000f1', 'evr', 'Evr');
insert into events (id, agent_id, source, body, dedup_key) values
  ('00000000-0000-0000-0000-0000000000f2', '00000000-0000-0000-0000-0000000000f1', 't', 'b', 'evr-1'),
  ('00000000-0000-0000-0000-0000000000f3', '00000000-0000-0000-0000-0000000000f1', 't', 'b', 'evr-2'),
  ('00000000-0000-0000-0000-0000000000f4', '00000000-0000-0000-0000-0000000000f1', 't', 'b', 'evr-3');

select is((select state from events where id = '00000000-0000-0000-0000-0000000000f2'), 'new', 'an event without a task is new');
insert into tasks (id, agent_id, title, origin_event_id) values
  ('00000000-0000-0000-0000-0000000000a2', '00000000-0000-0000-0000-0000000000f1', 'e1', '00000000-0000-0000-0000-0000000000f2');
select is((select state from events where id = '00000000-0000-0000-0000-0000000000f2'), 'taken', 'its task takes it');

select tasks_claim(array['00000000-0000-0000-0000-0000000000a2']::uuid[], '00000000-0000-0000-0000-00000000000a');
select is((event_fail('00000000-0000-0000-0000-0000000000a2', '00000000-0000-0000-0000-00000000000b', 'X')).id, null,
  'a stale run gets nothing back');
select is((select state from tasks where id = '00000000-0000-0000-0000-0000000000a2'), 'running', 'and releases nothing');

select is((event_fail('00000000-0000-0000-0000-0000000000a2', '00000000-0000-0000-0000-00000000000a', 'Boom')).attempts, 1,
  'the first failure counts one attempt');
select is((select state from tasks where id = '00000000-0000-0000-0000-0000000000a2'), 'open', 'the task is open again');
select is((select run_id from tasks where id = '00000000-0000-0000-0000-0000000000a2'), null, 'with no run');
select is((select state from events where id = '00000000-0000-0000-0000-0000000000f2'), 'taken', 'one failure is not failing yet');
select is((select retry_at - now() from events where id = '00000000-0000-0000-0000-0000000000f2'), interval '30 seconds', 'retry after 30 s');
select is((select last_error from events where id = '00000000-0000-0000-0000-0000000000f2'), 'Boom', 'the error is kept');
select is((agent_wake('00000000-0000-0000-0000-0000000000f1') -> 'held') ? '00000000-0000-0000-0000-0000000000a2', true,
  'the open task is held');
select is((agent_wake('00000000-0000-0000-0000-0000000000f1') ->> 'next_retry')::timestamptz,
  (select retry_at from events where id = '00000000-0000-0000-0000-0000000000f2'), 'next_retry is its retry_at');

select tasks_claim(array['00000000-0000-0000-0000-0000000000a2']::uuid[], '00000000-0000-0000-0000-00000000000a');
select event_fail('00000000-0000-0000-0000-0000000000a2', '00000000-0000-0000-0000-00000000000a', 'Boom');
select is((select state from events where id = '00000000-0000-0000-0000-0000000000f2'), 'failing', 'the second failure is failing');
select is((select retry_at - now() from events where id = '00000000-0000-0000-0000-0000000000f2'), interval '60 seconds', 'retry after 60 s');

update events set attempts = 7 where id = '00000000-0000-0000-0000-0000000000f2';
select tasks_claim(array['00000000-0000-0000-0000-0000000000a2']::uuid[], '00000000-0000-0000-0000-00000000000a');
select event_fail('00000000-0000-0000-0000-0000000000a2', '00000000-0000-0000-0000-00000000000a', 'Boom');
select is((select retry_at - now() from events where id = '00000000-0000-0000-0000-0000000000f2'), interval '3600 seconds',
  'the eighth failure is capped at an hour');

select event_retry('00000000-0000-0000-0000-0000000000f2');
select is((select retry_at <= now() from events where id = '00000000-0000-0000-0000-0000000000f2'), true, 'retry offers it at once');
select throws_ok($$select event_retry('00000000-0000-0000-0000-0000000000f3')$$, 'P0001',
  'event 00000000-0000-0000-0000-0000000000f3 has no task waiting to retry', 'an event without a task has nothing to retry');

select tasks_claim(array['00000000-0000-0000-0000-0000000000a2']::uuid[], '00000000-0000-0000-0000-00000000000a');
select task_close('00000000-0000-0000-0000-0000000000a2', 'done', '{"result": "ok"}', '00000000-0000-0000-0000-00000000000a');
select is((select (state, retry_at is null)::text from events where id = '00000000-0000-0000-0000-0000000000f2'),
  '(taken,t)', 'closing the task settles the event');

-- drop: an open task closes failed, an event without a task gets one, a running or waiting task refuses
select event_drop('00000000-0000-0000-0000-0000000000f3');
select is((select (state, result ->> 'reason')::text from tasks where origin_event_id = '00000000-0000-0000-0000-0000000000f3'),
  '(failed,"Dropped by the owner")', 'dropping an event without a task closes a new one failed');
select is((select count(*)::int from audit_log where action = 'event.drop' and target = '00000000-0000-0000-0000-0000000000f3'), 1,
  'the drop is audited');

insert into tasks (id, agent_id, title, origin_event_id) values
  ('00000000-0000-0000-0000-0000000000a4', '00000000-0000-0000-0000-0000000000f1', 'e3', '00000000-0000-0000-0000-0000000000f4');
select tasks_claim(array['00000000-0000-0000-0000-0000000000a4']::uuid[], '00000000-0000-0000-0000-00000000000a');
select throws_ok($$select event_drop('00000000-0000-0000-0000-0000000000f4')$$, 'P0001',
  'event 00000000-0000-0000-0000-0000000000f4 is running; drop it after the run', 'a running task is not dropped');
update tasks set state = 'waiting', run_id = null where id = '00000000-0000-0000-0000-0000000000a4';
select throws_ok($$select event_drop('00000000-0000-0000-0000-0000000000f4')$$, 'P0001',
  'event 00000000-0000-0000-0000-0000000000f4 is waiting for an approval or a subtask; settle that first', 'nor a waiting one');

-- backlog: three new events over a limit of two report once
insert into agents (id, slug, name) values ('00000000-0000-0000-0000-0000000000f5', 'evr2', 'Evr2');
insert into events (agent_id, source, body, dedup_key)
  select '00000000-0000-0000-0000-0000000000f5', 't', 'b', 'evr2-' || g from generate_series(1, 3) g;
select is((select untaken from event_backlogs(2) where agent_id = '00000000-0000-0000-0000-0000000000f5'), 3, 'the backlog reports its count');
select is((select count(*)::int from event_backlogs(2) where agent_id = '00000000-0000-0000-0000-0000000000f5'), 0, 'and only once');

select * from finish();
rollback;
