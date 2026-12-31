begin;
create extension if not exists pgtap with schema extensions;
select plan(13);

insert into agents (id, slug, name) values
  ('00000000-0000-0000-0000-0000000000a1', 'sa', 'A'),
  ('00000000-0000-0000-0000-0000000000b1', 'sb', 'B');
insert into tasks (id, agent_id, title, state, run_id) values
  ('00000000-0000-0000-0000-0000000000c1', '00000000-0000-0000-0000-0000000000a1', 'parent', 'running',
   '00000000-0000-0000-0000-0000000000aa');

-- a split to another Agent needs a route; a split to the parent's own Agent does not
select throws_ok(
  $$select task_split('00000000-0000-0000-0000-0000000000c1', '00000000-0000-0000-0000-0000000000b1', 't', 'b')$$,
  'P0001', 'no route from sa to sb', 'a split to an Agent with no route is refused');
select lives_ok(
  $$select task_split('00000000-0000-0000-0000-0000000000c1', '00000000-0000-0000-0000-0000000000a1', 'own', 'b')$$,
  'a split to the same Agent needs no route');
insert into agent_routes values ('00000000-0000-0000-0000-0000000000a1', '00000000-0000-0000-0000-0000000000b1');
select lives_ok(
  $$select task_split('00000000-0000-0000-0000-0000000000c1', '00000000-0000-0000-0000-0000000000b1', 'routed', 'body')$$,
  'a split along a route is made');
select is((select count(*)::int from tasks where parent_id = '00000000-0000-0000-0000-0000000000c1' and state = 'open'),
  2, 'both children are open under the parent');
select is((select body from tasks where title = 'routed'), 'body', 'the child keeps its body');

-- a child's close unwaits the parent, through task_close and through task_finish
select is(task_wait('00000000-0000-0000-0000-0000000000c1', '00000000-0000-0000-0000-0000000000aa'), true,
  'the parent waits for its open children');
update tasks set state = 'running', run_id = '00000000-0000-0000-0000-0000000000bb' where title = 'own';
select task_close((select id from tasks where title = 'own'), 'done', '{"result": "x"}', '00000000-0000-0000-0000-0000000000bb');
select is((select state from tasks where id = '00000000-0000-0000-0000-0000000000c1'), 'waiting',
  'one child still open: the parent keeps waiting');
insert into agent_routes values ('00000000-0000-0000-0000-0000000000b1', '00000000-0000-0000-0000-0000000000a1');
update tasks set state = 'running', run_id = '00000000-0000-0000-0000-0000000000bb' where title = 'routed';
select task_finish((select id from tasks where title = 'routed'), 'failed', '{"reason": "y"}',
  '{"from_agent": "00000000-0000-0000-0000-0000000000b1", "to_agent": "00000000-0000-0000-0000-0000000000a1", "body": "m"}',
  '00000000-0000-0000-0000-0000000000bb');
select is((select state from tasks where id = '00000000-0000-0000-0000-0000000000c1'), 'open',
  'the last child closing through task_finish opens the parent');

-- a child closing after its parent closed changes nothing, and keeps its result
insert into tasks (id, agent_id, title, state, result) values
  ('00000000-0000-0000-0000-0000000000c2', '00000000-0000-0000-0000-0000000000a1', 'p2', 'done', '{"result": "p"}');
insert into tasks (id, agent_id, parent_id, title, state, run_id) values
  ('00000000-0000-0000-0000-0000000000c3', '00000000-0000-0000-0000-0000000000a1',
   '00000000-0000-0000-0000-0000000000c2', 'orphan', 'running', '00000000-0000-0000-0000-0000000000bb');
select lives_ok($$select task_close('00000000-0000-0000-0000-0000000000c3', 'done', '{"result": "kept"}',
  '00000000-0000-0000-0000-0000000000bb')$$, 'an orphan closes');
select is((select state from tasks where id = '00000000-0000-0000-0000-0000000000c2'), 'done', 'the closed parent stays closed');
select is((select result->>'result' from tasks where id = '00000000-0000-0000-0000-0000000000c3'), 'kept', 'the orphan keeps its result');

-- groups: audited, and removing one ungroups its members
insert into agent_groups (id, name, duty, manager_agent_id) values
  ('00000000-0000-0000-0000-0000000000d1', 'grp', 'duty', '00000000-0000-0000-0000-0000000000a1');
update agents set group_id = '00000000-0000-0000-0000-0000000000d1' where slug = 'sb';
delete from agent_groups where name = 'grp';
select is((select group_id from agents where slug = 'sb'), null, 'removing a group leaves its members ungrouped');
select is((select target from audit_log where action = 'group.rm' order by id desc limit 1), 'grp', 'group.rm is audited');

select * from finish();
rollback;
