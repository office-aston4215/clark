begin;
create extension if not exists pgtap with schema extensions;
select plan(11);

insert into agents (id, slug, name, model) values
  ('00000000-0000-0000-0000-0000000004a1', 'tn', 'Tn', '{"provider": "anthropic", "model": "m"}');
insert into tasks (id, agent_id, title) values
  ('00000000-0000-0000-0000-0000000004b1', '00000000-0000-0000-0000-0000000004a1', 'never ran');
insert into tasks (id, agent_id, title, state, run_id) values
  ('00000000-0000-0000-0000-0000000004b2', '00000000-0000-0000-0000-0000000004a1', 'running', 'running',
   '00000000-0000-0000-0000-00000000000a');
insert into sessions (id, agent_id, task_id, provider, model, state) values
  ('00000000-0000-0000-0000-0000000004c2', '00000000-0000-0000-0000-0000000004a1',
   '00000000-0000-0000-0000-0000000004b2', 'anthropic', 'm', 'open');
insert into tasks (id, agent_id, title, state, result) values
  ('00000000-0000-0000-0000-0000000004b3', '00000000-0000-0000-0000-0000000004a1', 'closed', 'done', '{"result": "x"}');
insert into tasks (id, agent_id, title) values
  ('00000000-0000-0000-0000-0000000004b4', (select id from agents where human_channel), 'core''s');

select task_note('00000000-0000-0000-0000-0000000004b1', 'use blue');
select is((select provider || '/' || model from sessions where task_id = '00000000-0000-0000-0000-0000000004b1'),
  'anthropic/m', 'a task that never ran gets a session from its Agent''s model');
select is((select content from transcript_items i join sessions s on s.id = i.session_id
           where s.task_id = '00000000-0000-0000-0000-0000000004b1'),
  jsonb_build_object('text', 'Note from the owner:' || chr(10) || 'use blue', 'note', 'owner'),
  'the note is a user item marked as the owner''s');

select task_note('00000000-0000-0000-0000-0000000004b2', 'stop at two');
select is((select count(*)::int from transcript_items where session_id = '00000000-0000-0000-0000-0000000004c2'), 1,
  'a running task''s note goes into its open session');
select is((select state || '/' || coalesce(run_id::text, 'none') from tasks where id = '00000000-0000-0000-0000-0000000004b2'),
  'open/none', 'and the task is given back, so its run restarts with the note');

select throws_ok($$select task_note('00000000-0000-0000-0000-0000000004b3', 'x')$$, 'P0001',
  'task 00000000-0000-0000-0000-0000000004b3 is closed; retry it instead', 'a closed task is refused');
select throws_ok($$select task_note('00000000-0000-0000-0000-0000000004b4', 'x')$$, 'P0001',
  'task 00000000-0000-0000-0000-0000000004b4 is Core''s; tell Core instead', 'a Core task is refused');
select throws_ok($$select task_note('00000000-0000-0000-0000-0000000004ff', 'x')$$, 'P0001',
  'task 00000000-0000-0000-0000-0000000004ff not found', 'an unknown task is refused');
select throws_ok($$select task_note('00000000-0000-0000-0000-0000000004b1', ' ')$$, 'P0001',
  'the note text is empty', 'a blank note is refused');
select throws_ok($$select task_note('00000000-0000-0000-0000-0000000004b1', null)$$, 'P0001',
  'the note text is empty', 'and so is a null one');
select ok(exists(select 1 from audit_log where action = 'task.note' and target = '00000000-0000-0000-0000-0000000004b1'
                 and details = '{}'), 'the note is audited without its text');
select is(has_function_privilege('anon', 'task_note(uuid, text)', 'execute'), false, 'not for anon');

select * from finish();
rollback;
