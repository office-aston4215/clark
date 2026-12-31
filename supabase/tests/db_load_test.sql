begin;
create extension if not exists pgtap with schema extensions;
select plan(10);

insert into agents (id, slug, name, human_channel) values
  ('00000000-0000-0000-0000-0000000000b1', 'wakeagent', 'Wake', false);
insert into messages (id, from_agent, to_agent, body) values
  ('00000000-0000-0000-0000-0000000000b2', null, '00000000-0000-0000-0000-0000000000b1', 'hello');
insert into tasks (id, agent_id, title, state, result) values
  ('00000000-0000-0000-0000-0000000000b3', '00000000-0000-0000-0000-0000000000b1', 'old', 'running', null),
  ('00000000-0000-0000-0000-0000000000b4', '00000000-0000-0000-0000-0000000000b1', 'done', 'done', '{}');

create temp table w as select agent_wake('00000000-0000-0000-0000-0000000000b1') as r;
select is((select r->'agent'->>'slug' from w), 'wakeagent', 'the wake carries the agent row');
select is((select r->'emergency_stop' from w), (select to_jsonb(emergency_stop) from system_state where id = 1),
  'and the emergency stop');
select is((select r->'inbox'->0->>'kind' from w) || (select r->'inbox'->0->'row'->>'body' from w), 'messagehello',
  'an unhandled message is in the inbox, whole');
select is((select jsonb_array_length(r->'tasks') from w), 1, 'only open and running tasks');

-- A message a task has taken in leaves the inbox.
insert into tasks (agent_id, title, origin_message_id) values
  ('00000000-0000-0000-0000-0000000000b1', 'taken', '00000000-0000-0000-0000-0000000000b2');
select is(jsonb_array_length(agent_wake('00000000-0000-0000-0000-0000000000b1')->'inbox'), 0,
  'a handled message is not in the inbox');

-- A span: the deltas join the body in seq order, and are gone.
insert into messages (id, from_agent, to_agent, body, label, streaming) values
  ('00000000-0000-0000-0000-0000000000c1', (select id from agents where human_channel limit 1), null,
   'ab', 'conversation', true);
insert into message_spans (message_id, seq, text) values
  ('00000000-0000-0000-0000-0000000000c1', 2, 'ef'), ('00000000-0000-0000-0000-0000000000c1', 1, 'cd');
select span_finish('00000000-0000-0000-0000-0000000000c1', true);
select is((select body from messages where id = '00000000-0000-0000-0000-0000000000c1'), 'abcdef',
  'span_finish joins the deltas in seq order');
select is((select streaming from messages where id = '00000000-0000-0000-0000-0000000000c1'), false, 'and ends streaming');
select is((select unheard from messages where id = '00000000-0000-0000-0000-0000000000c1'), true, 'and sets unheard when asked');
select is((select count(*)::int from message_spans where message_id = '00000000-0000-0000-0000-0000000000c1'), 0,
  'and deletes the deltas');

-- The link to the item lets go when the item goes.
insert into sessions (id, agent_id, provider, model, state) values
  ('00000000-0000-0000-0000-0000000000d1', '00000000-0000-0000-0000-0000000000b1', 'p', 'm', 'open');
with item as (
  insert into transcript_items (session_id, role, content) values
    ('00000000-0000-0000-0000-0000000000d1', 'assistant', '{"text": "x"}') returning id)
update message_content set item_id = (select id from item) where id = '00000000-0000-0000-0000-0000000000c1';
delete from transcript_items where session_id = '00000000-0000-0000-0000-0000000000d1';
select is((select item_id from messages where id = '00000000-0000-0000-0000-0000000000c1'), null,
  'deleting the item clears item_id');

select * from finish();
rollback;
