begin;
create extension if not exists pgtap with schema extensions;
select plan(32);
\ir memory_fixture.psql

select audit_write('x.test', 't', '{"a":1}', 'owner');
select results_eq(
  $$select actor, action, target, details from audit_log where action = 'x.test'$$,
  $$values ('owner', 'x.test', 't', '{"a":1}'::jsonb)$$,
  'audit_write adds one row with the given values');

set local request.headers = '{"x-clark-actor":"agent:core"}';
select audit_write('x.header');
select is((select actor from audit_log where action = 'x.header'), 'agent:core', 'a null actor comes from the header');

select audit_write('x.given', null, '{}', 'owner');
select is((select actor from audit_log where action = 'x.given'), 'owner', 'a given actor beats the header');

set local request.headers = '';
select audit_write('x.empty');
select is((select actor from audit_log where action = 'x.empty'), 'system', 'an empty header setting gives system');

set local request.headers = '{}';
select audit_write('x.none');
select is((select actor from audit_log where action = 'x.none'), 'system', 'no actor header gives system');

set local request.headers = 'not json';
select lives_ok($$select audit_write('x.bad')$$, 'a header that is not JSON does not block the write');
select is((select actor from audit_log where action = 'x.bad'), 'system', 'and the actor is system');

-- Triggers on the existing tables. The newest audit_log row is checked after each change (the test rolls back).
create function pg_temp.last_audit() returns table (action text, target text, details jsonb)
language sql as $$ select action, target, details from audit_log order by id desc limit 1 $$;

insert into agents (id, slug, name) values
  ('a0000000-0000-4000-8000-000000000001', 'aud-a', 'A'), ('a0000000-0000-4000-8000-000000000002', 'aud-b', 'B');
select results_eq($$select * from pg_temp.last_audit()$$, $$values ('agent.add', 'aud-b', '{}'::jsonb)$$, 'agent.add');
update agents set name = 'B2', enabled = false where slug = 'aud-b';
select results_eq($$select * from pg_temp.last_audit()$$,
  $$values ('agent.edit', 'aud-b', '{"changed": ["enabled", "name"]}'::jsonb)$$, 'agent.edit lists the changed columns');

insert into agent_routes values ('a0000000-0000-4000-8000-000000000001', 'a0000000-0000-4000-8000-000000000002');
select results_eq($$select * from pg_temp.last_audit()$$, $$values ('route.add', 'aud-a->aud-b', '{}'::jsonb)$$, 'route.add');
delete from agent_routes where from_agent = 'a0000000-0000-4000-8000-000000000001';
select results_eq($$select * from pg_temp.last_audit()$$, $$values ('route.rm', 'aud-a->aud-b', '{}'::jsonb)$$, 'route.rm');

insert into settings (key, value) values ('aud.k', '1');
update settings set value = '2' where key = 'aud.k';
select results_eq($$select * from pg_temp.last_audit()$$,
  $$values ('setting.set', 'aud.k', '{"old": 1, "new": 2}'::jsonb)$$, 'setting.set carries old and new values');
select is((select count(*) from audit_log where action = 'setting.set' and target = 'aud.k'), 1::bigint,
  'inserting a setting is not audited');

insert into triggers (id, agent_id, kind, spec) values
  ('b0000000-0000-4000-8000-000000000001', 'a0000000-0000-4000-8000-000000000001', 'schedule', '{"every": "1h"}');
select results_eq($$select * from pg_temp.last_audit()$$, $$values ('trigger.add', 'b0000000-0000-4000-8000-000000000001',
  '{"kind": "schedule", "agent_id": "a0000000-0000-4000-8000-000000000001"}'::jsonb)$$, 'trigger.add');
update triggers set cursor = '{"n": 1}', problem = 'x' where id = 'b0000000-0000-4000-8000-000000000001';
select is((select action from pg_temp.last_audit()), 'trigger.add', 'cursor and problem updates are not audited');
update triggers set enabled = false where id = 'b0000000-0000-4000-8000-000000000001';
select is((select action from pg_temp.last_audit()), 'trigger.edit', 'trigger.edit');
delete from triggers where id = 'b0000000-0000-4000-8000-000000000001';
select is((select action from pg_temp.last_audit()), 'trigger.rm', 'trigger.rm');

insert into credentials (name, parts) values ('aud-cred', '{password}');
select results_eq($$select * from pg_temp.last_audit()$$, $$values ('cred.add', 'aud-cred', '{}'::jsonb)$$, 'cred.add');
update credentials set apps = '{x.exe}' where name = 'aud-cred';
select results_eq($$select * from pg_temp.last_audit()$$,
  $$values ('cred.edit', 'aud-cred', '{"changed": ["apps"]}'::jsonb)$$, 'cred.edit');
delete from credentials where name = 'aud-cred';
select results_eq($$select * from pg_temp.last_audit()$$, $$values ('cred.rm', 'aud-cred', '{}'::jsonb)$$, 'cred.rm');

insert into devices (id, name, platform) values ('c0000000-0000-4000-8000-000000000001', 'aud-dev', 'android');
delete from devices where id = 'c0000000-0000-4000-8000-000000000001';
select results_eq($$select * from pg_temp.last_audit()$$,
  $$values ('device.rm', 'c0000000-0000-4000-8000-000000000001', '{}'::jsonb)$$, 'device.rm');

select pg_temp.memory_put('{"id": "d0000000-0000-4000-8000-000000000001", "content": "m",
  "epistemic_status": "inference", "writer": "owner"}');
delete from memory_content where id = 'd0000000-0000-4000-8000-000000000001';
select results_eq($$select * from pg_temp.last_audit()$$,
  $$values ('memory.rm', 'd0000000-0000-4000-8000-000000000001', '{}'::jsonb)$$, 'memory.rm');
insert into documents (id, title, writer) values ('d0000000-0000-4000-8000-000000000002', 'd', 'owner');
delete from documents where id = 'd0000000-0000-4000-8000-000000000002';
select results_eq($$select * from pg_temp.last_audit()$$,
  $$values ('document.rm', 'd0000000-0000-4000-8000-000000000002', '{}'::jsonb)$$, 'document.rm');
insert into entities (id, name, type) values ('d0000000-0000-4000-8000-000000000003', 'e', 'other');
delete from entities where id = 'd0000000-0000-4000-8000-000000000003';
select results_eq($$select * from pg_temp.last_audit()$$,
  $$values ('entity.rm', 'd0000000-0000-4000-8000-000000000003', '{}'::jsonb)$$, 'entity.rm');

insert into mem_clients (client_id, client_name) values ('aud-client', 'C');
select results_eq($$select * from pg_temp.last_audit()$$, $$values ('mem.grant', 'aud-client', '{}'::jsonb)$$, 'mem.grant');
delete from mem_clients where client_id = 'aud-client';
select results_eq($$select * from pg_temp.last_audit()$$, $$values ('mem.revoke', 'aud-client', '{}'::jsonb)$$, 'mem.revoke');

update system_state set emergency_stop = true;
select results_eq($$select * from pg_temp.last_audit()$$, $$values ('estop.set', null, '{}'::jsonb)$$, 'estop.set');
update system_state set emergency_stop = false;
select results_eq($$select * from pg_temp.last_audit()$$, $$values ('estop.clear', null, '{}'::jsonb)$$, 'estop.clear');

insert into devices (id, name, platform) values ('c0000000-0000-4000-8000-000000000002', 'aud-dev2', 'android');
insert into device_sessions (id, device_id, agent_id, goal) values
  ('e0000000-0000-4000-8000-000000000001', 'c0000000-0000-4000-8000-000000000002', 'a0000000-0000-4000-8000-000000000001', 'g');
select results_eq($$select * from pg_temp.last_audit()$$, $$values ('device.session.start', 'e0000000-0000-4000-8000-000000000001',
  '{"device_id": "c0000000-0000-4000-8000-000000000002", "task_id": null}'::jsonb)$$, 'device.session.start');
update device_sessions set ended_at = now(), outcome = 'taken_back' where id = 'e0000000-0000-4000-8000-000000000001';
select results_eq($$select * from pg_temp.last_audit()$$, $$values ('device.session.end', 'e0000000-0000-4000-8000-000000000001',
  '{"device_id": "c0000000-0000-4000-8000-000000000002", "task_id": null, "outcome": "taken_back"}'::jsonb)$$,
  'device.session.end');

insert into sessions (id, agent_id, provider, model, state) values
  ('f0000000-0000-4000-8000-000000000001', 'a0000000-0000-4000-8000-000000000001', 'p', 'm', 'running');
insert into tool_calls (id, session_id, tool, effect) values
  ('f0000000-0000-4000-8000-000000000002', 'f0000000-0000-4000-8000-000000000001', 'send_mail', true),
  ('f0000000-0000-4000-8000-000000000003', 'f0000000-0000-4000-8000-000000000001', 'read_mail', false);
update tool_calls set finished_at = now() where tool = 'read_mail';
select is((select count(*) from audit_log where action = 'tool.call' and target = 'read_mail'), 0::bigint, 'a call without effect writes nothing');
update tool_calls set finished_at = now() where tool = 'send_mail';
select results_eq($$select * from pg_temp.last_audit()$$, $$values ('tool.call', 'send_mail',
  '{"call_id": "f0000000-0000-4000-8000-000000000002", "task_id": null, "agent": "aud-a"}'::jsonb)$$, 'tool.call');

select * from finish();
rollback;
