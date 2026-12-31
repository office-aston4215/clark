-- The Agent tree (D-GH): who is above whom, what may pass between them, where an error goes, how deep a split may go.
begin;
create extension if not exists pgtap with schema extensions;
select plan(21);

insert into agents (id, slug, name, parent_id) values
  ('00000000-0000-0000-0000-0000000000d1', 'tr-dir', 'D', (select id from agents where human_channel));
insert into agents (id, slug, name, parent_id) values
  ('00000000-0000-0000-0000-0000000000d2', 'tr-mgr', 'M', '00000000-0000-0000-0000-0000000000d1');
insert into agents (id, slug, name, parent_id) values
  ('00000000-0000-0000-0000-0000000000d3', 'tr-leaf', 'L', '00000000-0000-0000-0000-0000000000d2');
insert into agents (id, slug, name) values ('00000000-0000-0000-0000-0000000000d4', 'tr-loner', 'O');

select throws_ok($$update agents set parent_id = '00000000-0000-0000-0000-0000000000d3' where slug = 'tr-dir'$$,
  'P0001', 'agent tr-dir cannot be below itself', 'a cycle is refused');
select throws_ok($$update agents set parent_id = id where slug = 'tr-loner'$$,
  'P0001', 'agent tr-loner cannot be below itself', 'so is an Agent under itself');
select throws_ok($$update agents set parent_id = '00000000-0000-0000-0000-0000000000d1' where human_channel$$,
  'P0001', 'Core has no superior', 'Core stays at the top');

select is(agent_superior('00000000-0000-0000-0000-0000000000d3'), '00000000-0000-0000-0000-0000000000d2'::uuid,
  'the superior is the parent');
select is(agent_superior('00000000-0000-0000-0000-0000000000d4'), (select id from agents where human_channel),
  'without a parent it is Core');
update agents set enabled = false where slug = 'tr-mgr';
select is(agent_superior('00000000-0000-0000-0000-0000000000d3'), '00000000-0000-0000-0000-0000000000d1'::uuid,
  'one that is off is passed over');
update agents set enabled = true where slug = 'tr-mgr';

select ok(agent_reaches('00000000-0000-0000-0000-0000000000d2', '00000000-0000-0000-0000-0000000000d3'), 'parent to child');
select ok(agent_reaches('00000000-0000-0000-0000-0000000000d3', '00000000-0000-0000-0000-0000000000d2'), 'child to parent');
select ok(not agent_reaches('00000000-0000-0000-0000-0000000000d1', '00000000-0000-0000-0000-0000000000d3'), 'not two levels down');
select ok(not agent_reaches('00000000-0000-0000-0000-0000000000d4', (select id from agents where human_channel)),
  'an Agent without a parent does not reach Core without a route');

select lives_ok($$insert into messages (from_agent, to_agent, body) values
  ('00000000-0000-0000-0000-0000000000d2', '00000000-0000-0000-0000-0000000000d3', 'go')$$, 'a message needs no route in the tree');
select throws_ok($$insert into messages (from_agent, to_agent, body) values
  ('00000000-0000-0000-0000-0000000000d4', '00000000-0000-0000-0000-0000000000d3', 'go')$$,
  'P0001', 'no route from tr-loner to tr-leaf', 'a stranger still needs one');
select lives_ok($$insert into messages (from_agent, to_agent, body, kind) values
  ('00000000-0000-0000-0000-0000000000d3', '00000000-0000-0000-0000-0000000000d1', 'boom', 'error')$$, 'an error goes to any superior');
select throws_ok($$insert into messages (from_agent, to_agent, body, kind) values
  ('00000000-0000-0000-0000-0000000000d1', '00000000-0000-0000-0000-0000000000d3', 'boom', 'error')$$,
  'P0001', 'error reports go only from an agent to a superior', 'and never downwards');
select throws_ok($$insert into messages (from_agent, to_agent, body, kind) values
  ('00000000-0000-0000-0000-0000000000d4', '00000000-0000-0000-0000-0000000000d1', 'n', 'notice')$$,
  'P0001', 'notices go only from an agent to a superior', 'a notice follows the same rule');

update message_content set created_at = now() - interval '1 hour' where body = 'boom';
select is((select count(*)::int from errors_waiting(120) where body = 'boom'), 1, 'an unread error waits');
insert into tasks (agent_id, title, origin_message_id)
  select '00000000-0000-0000-0000-0000000000d1', 'x', id from messages where body = 'boom';
select is((select count(*)::int from errors_waiting(120) where body = 'boom'), 0, 'one a task took in does not');

-- twelve levels are the most: the task itself counts as the first
insert into tasks (id, agent_id, title) values
  ('00000000-0000-0000-0000-00000000f001', '00000000-0000-0000-0000-0000000000d3', 'level 1');
do $$
declare v uuid := '00000000-0000-0000-0000-00000000f001';
begin
  for i in 2..12 loop
    v := task_split(v, '00000000-0000-0000-0000-0000000000d3', 'level ' || i, 'b');
  end loop;
end $$;
select is((select count(*)::int from tasks where title like 'level %'), 12, 'twelve levels are made');
select throws_ok($$select task_split((select id from tasks where title = 'level 12'),
  '00000000-0000-0000-0000-0000000000d3', 'level 13', 'b')$$,
  'P0001', 'a subtask may be at most 12 levels deep', 'the thirteenth is refused');
select lives_ok($$select task_split('00000000-0000-0000-0000-00000000f001',
  '00000000-0000-0000-0000-0000000000d2', 'up', 'b')$$, 'a split to the parent needs no route');

delete from agents where slug = 'tr-mgr';
select is(agent_superior('00000000-0000-0000-0000-0000000000d3'), (select id from agents where human_channel),
  'when the parent is removed, Core is the superior');

select * from finish();
rollback;
