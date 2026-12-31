begin;
create extension if not exists pgtap with schema extensions;
select plan(3);

insert into agents (id, slug, name) values
  ('00000000-0000-0000-0000-0000000000a1', 'da', 'A'),
  ('00000000-0000-0000-0000-0000000000b1', 'db', 'B');
insert into tasks (id, agent_id, title, state, run_id) values
  ('00000000-0000-0000-0000-0000000000c1', '00000000-0000-0000-0000-0000000000a1', 'parent', 'running',
   '00000000-0000-0000-0000-0000000000aa');
insert into tasks (id, agent_id, parent_id, title, state) values
  ('00000000-0000-0000-0000-0000000000c2', '00000000-0000-0000-0000-0000000000b1',
   '00000000-0000-0000-0000-0000000000c1', 'kid', 'open');

select is(task_wait('00000000-0000-0000-0000-0000000000c1', '00000000-0000-0000-0000-0000000000aa'), true,
  'the parent waits for its open child');
delete from agents where id = '00000000-0000-0000-0000-0000000000b1';  -- the child goes by cascade
select is((select state from tasks where id = '00000000-0000-0000-0000-0000000000c1'), 'open',
  'the child removed with its Agent opens the parent');

-- a parent that goes in the same cascade makes the trigger a no-op, not an error
insert into tasks (id, agent_id, parent_id, title, state) values
  ('00000000-0000-0000-0000-0000000000c3', '00000000-0000-0000-0000-0000000000a1',
   '00000000-0000-0000-0000-0000000000c1', 'kid2', 'open');
select lives_ok($$delete from agents where id = '00000000-0000-0000-0000-0000000000a1'$$,
  'removing the Agent of a parent and its child works');

select * from finish();
rollback;
