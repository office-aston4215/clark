begin;
create extension if not exists pgtap with schema extensions;
select plan(13);

insert into agents (id, slug, name) values ('00000000-0000-0000-0000-0000000000d1', 'oc', 'OC');
insert into messages (id, from_agent, to_agent, body, thread_id) values
  ('00000000-0000-0000-0000-0000000000b1', null,
   '00000000-0000-0000-0000-0000000000d1', 'hi', '00000000-0000-0000-0000-0000000000c1');
insert into events (id, agent_id, source, body, dedup_key) values
  ('00000000-0000-0000-0000-0000000000a1', '00000000-0000-0000-0000-0000000000d1', 'src', 'b', 'k');
-- an older task of the agent, and a closed one that the result must not list
insert into tasks (id, agent_id, title, created_at) values
  ('00000000-0000-0000-0000-0000000000e1', '00000000-0000-0000-0000-0000000000d1', 'old', now() - interval '1 hour');
insert into tasks (id, agent_id, title, state, result, closed_at) values
  ('00000000-0000-0000-0000-0000000000e2', '00000000-0000-0000-0000-0000000000d1', 'done', 'done', '{"a": 1}', now());

select is(jsonb_array_length(tasks_open('00000000-0000-0000-0000-0000000000d1',
  '[{"title": "m", "origin_message_id": "00000000-0000-0000-0000-0000000000b1"}]')), 2,
  'a message item opens a task and the result lists the old one too');
select is((select count(*)::int from tasks where origin_message_id = '00000000-0000-0000-0000-0000000000b1'), 1,
  'the message has one task');
select is(jsonb_array_length(tasks_open('00000000-0000-0000-0000-0000000000d1',
  '[{"title": "m", "origin_message_id": "00000000-0000-0000-0000-0000000000b1"}]')), 2,
  'the same item again opens none and the result still lists it');
select is((select count(*)::int from tasks where origin_message_id = '00000000-0000-0000-0000-0000000000b1'), 1,
  'still one task for the message');
select is((tasks_open('00000000-0000-0000-0000-0000000000d1',
  '[{"title": "e", "origin_event_id": "00000000-0000-0000-0000-0000000000a1"}]') -> 2 ->> 'origin_event_id')::uuid,
  '00000000-0000-0000-0000-0000000000a1', 'an event item opens a task, listed last');
select is((select count(*)::int from tasks where origin_event_id = '00000000-0000-0000-0000-0000000000a1'), 1,
  'the event has one task');
select is(tasks_open('00000000-0000-0000-0000-0000000000d1', '[]') #>> '{0,title}', 'old',
  'the result is oldest first and leaves out closed tasks');
select is(tasks_open('00000000-0000-0000-0000-0000000000d2', '[]'), '[]'::jsonb, 'no tasks is an empty array');

select is(tasks_claim(array['00000000-0000-0000-0000-0000000000e1']::uuid[], '00000000-0000-0000-0000-00000000000a'),
  true, 'a run claims an open task');
select is(tasks_claim(array[
    '00000000-0000-0000-0000-0000000000e1', (select id from tasks where title = 'm')]::uuid[],
  '00000000-0000-0000-0000-00000000000b'), true, 'another run takes over a running task and claims an open one');
select is((select run_id from tasks where id = '00000000-0000-0000-0000-0000000000e1'),
  '00000000-0000-0000-0000-00000000000b', 'the taken-over task belongs to the new run');
select is(tasks_claim(array[(select id from tasks where title = 'e'), '00000000-0000-0000-0000-0000000000e2']::uuid[],
  '00000000-0000-0000-0000-00000000000c'), false, 'a closed id refuses the claim');
select is((select state from tasks where title = 'e'), 'open', 'the other task stays open');

select * from finish();
rollback;
