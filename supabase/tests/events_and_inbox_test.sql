begin;
create extension if not exists pgtap with schema extensions;
select plan(8);

insert into agents (id, slug, name) values
  ('00000000-0000-0000-0000-00000000000a', 'a', 'A'),
  ('00000000-0000-0000-0000-00000000000b', 'b', 'B');

select has_column('tasks', 'origin_event_id', 'tasks.origin_event_id exists');

select lives_ok(
  $$insert into messages (from_agent, to_agent, body, kind) values
    ('00000000-0000-0000-0000-00000000000a', (select id from agents where human_channel), 'fyi', 'notice')$$,
  'a notice from an agent to core needs no route');
select throws_ok(
  $$insert into messages (from_agent, to_agent, body, kind) values
    ('00000000-0000-0000-0000-00000000000a', '00000000-0000-0000-0000-00000000000b', 'fyi', 'notice')$$,
  'P0001', 'notices go only from an agent to a superior', 'a notice to another agent is refused');

insert into messages (id, from_agent, to_agent, body) values
  ('00000000-0000-0000-0000-0000000000a1', null, '00000000-0000-0000-0000-00000000000b', 'ask');
insert into events (id, agent_id, source, body, dedup_key) values
  ('00000000-0000-0000-0000-0000000000e1', '00000000-0000-0000-0000-00000000000b', 'timer', 'tick', 'e1');

select is((select array_agg(kind order by kind) from agent_inbox('00000000-0000-0000-0000-00000000000b')),
  array['event', 'message'], 'inbox lists the message and the event');

insert into tasks (agent_id, title, origin_message_id) values
  ('00000000-0000-0000-0000-00000000000b', 't1', '00000000-0000-0000-0000-0000000000a1');
insert into tasks (agent_id, title, origin_event_id) values
  ('00000000-0000-0000-0000-00000000000b', 't2', '00000000-0000-0000-0000-0000000000e1');
select is((select count(*)::int from agent_inbox('00000000-0000-0000-0000-00000000000b')), 0,
  'inbox is empty once tasks reference them');

select throws_ok(
  $$insert into tasks (agent_id, title, origin_event_id) values
    ('00000000-0000-0000-0000-00000000000b', 't3', '00000000-0000-0000-0000-0000000000e1')$$,
  '23505', null, 'an event starts at most one task');

insert into sessions (id, agent_id, provider, model, state) values
  ('00000000-0000-0000-0000-0000000000f1', '00000000-0000-0000-0000-00000000000b', 'p', 'm', 'running');
select lives_ok(
  $$insert into transcript_items (session_id, role, content) values
    ('00000000-0000-0000-0000-0000000000f1', 'thinking', '{}')$$,
  'role thinking inserts');
select is((select proconfig from pg_proc where proname = 'agent_inbox'),
  array['search_path=public, pg_temp'], 'agent_inbox has a fixed search_path');

select * from finish();
rollback;
