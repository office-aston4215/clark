begin;
create extension if not exists pgtap with schema extensions;
select plan(14);

insert into agents (id, slug, name) values
  ('00000000-0000-0000-0000-00000000000a', 'a', 'A'),
  ('00000000-0000-0000-0000-00000000000b', 'b', 'B');

select throws_ok(
  $$insert into messages (from_agent, to_agent, body) values
    ('00000000-0000-0000-0000-00000000000a', '00000000-0000-0000-0000-00000000000b', 'hi')$$,
  'P0001', 'no route from a to b', 'agent to agent without a route is refused');

insert into agent_routes values
  ('00000000-0000-0000-0000-00000000000a', '00000000-0000-0000-0000-00000000000b');
select lives_ok(
  $$insert into messages (from_agent, to_agent, body) values
    ('00000000-0000-0000-0000-00000000000a', '00000000-0000-0000-0000-00000000000b', 'hi')$$,
  'agent to agent with a route is accepted');

delete from agent_routes;
select lives_ok(
  $$update message_delivery set read_at = now() where message_id in
    (select id from message_content where from_agent = '00000000-0000-0000-0000-00000000000a')$$,
  'marking read works after the route is removed');

select throws_ok(
  $$insert into messages (from_agent, to_agent, body, label) values
    ('00000000-0000-0000-0000-00000000000a', null, 'x', 'report')$$,
  'P0001', 'label is only allowed on core to owner messages', 'label on a non-core message is refused');
select lives_ok(
  $$insert into messages (from_agent, to_agent, body, label)
    select id, null, 'x', 'report' from agents where slug = 'core'$$,
  'label on core to owner is accepted');

insert into tasks (id, agent_id, title, state, run_id) values
  ('00000000-0000-0000-0000-0000000000c1', '00000000-0000-0000-0000-00000000000a', 't', 'running',
   '00000000-0000-0000-0000-0000000000aa');
select throws_ok(
  $$insert into tasks (agent_id, title, state) values
    ('00000000-0000-0000-0000-00000000000a', 't', 'done')$$,
  '23514', null, 'done task without a result is refused');
select throws_ok(
  $$select task_close('00000000-0000-0000-0000-0000000000c1', 'done', null, '00000000-0000-0000-0000-0000000000aa')$$,
  '23514', null, 'task_close without a result is refused');

select throws_ok(
  $$select task_close('00000000-0000-0000-0000-0000000000ff', 'done', '{}', '00000000-0000-0000-0000-0000000000aa')$$,
  'P0001', 'task 00000000-0000-0000-0000-0000000000ff not found or already closed',
  'task_close on an unknown task is refused');

insert into audit_log (actor, action) values ('t', 'x');
select throws_ok($$delete from audit_log$$, 'P0001', 'audit_log is append-only', 'audit_log refuses delete');
select throws_ok($$update audit_log set actor = 'y'$$, 'P0001', 'audit_log is append-only', 'audit_log refuses update');
select throws_ok($$truncate audit_log$$, 'P0001', 'audit_log is append-only', 'audit_log refuses truncate');

select throws_ok(
  $$insert into agents (slug, name, human_channel) values ('c', 'C', true)$$,
  '23505', null, 'a second human_channel agent is refused');

update tasks set heartbeat_at = now() - interval '10 minutes'
  where id = '00000000-0000-0000-0000-0000000000c1';
select results_eq(
  $$select id, state, restarts from task_claim_stalled(interval '1 minute')
    where id = '00000000-0000-0000-0000-0000000000c1'$$,
  $$values ('00000000-0000-0000-0000-0000000000c1'::uuid, 'open'::text, 1)$$,
  'task_claim_stalled returns the stalled task, reopened with restarts bumped');

select is((select count(*)::int from system_state where id = 1 and not emergency_stop), 1, 'system_state seeded');

select * from finish();
rollback;
