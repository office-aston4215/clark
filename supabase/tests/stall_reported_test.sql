begin;
create extension if not exists pgtap with schema extensions;
select plan(3);

select col_not_null('tasks', 'stall_reported', 'tasks.stall_reported is not null');
select col_default_is('tasks', 'stall_reported', 'false', 'a task starts unreported');

insert into agents (id, slug, name) values ('00000000-0000-0000-0000-00000000005a', 's', 'S');
insert into tasks (agent_id, title, state, heartbeat_at, restarts, stall_reported) values
  ('00000000-0000-0000-0000-00000000005a', 'stuck', 'running', now() - interval '1 hour', 4, true);
select is(
  (select stall_reported from task_claim_stalled(interval '1 minute') where title = 'stuck'),
  true, 'a claim keeps stall_reported');

select * from finish();
rollback;
