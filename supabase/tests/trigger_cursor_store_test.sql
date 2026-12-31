begin;
create extension if not exists pgtap with schema extensions;
select plan(4);

insert into agents (id, slug, name, enabled) values
  ('00000000-0000-0000-0000-00000000000a', 'a', 'A', false);
insert into triggers (id, agent_id, kind, spec, cursor) values
  ('00000000-0000-0000-0000-0000000000c1', '00000000-0000-0000-0000-00000000000a', 'file_watch',
   '{"path": "x"}', '{"seen": {"a": [1, 2]}}');

select is(trigger_cursor_store('00000000-0000-0000-0000-0000000000c1', '{"seen": {"a": [1, 2]}}', '{"seen": {}}'),
  true, 'the cursor it was read with is replaced');
select is((select cursor from triggers where id = '00000000-0000-0000-0000-0000000000c1'), '{"seen": {}}'::jsonb,
  'by the new one');
select is(trigger_cursor_store('00000000-0000-0000-0000-0000000000c1', '{"seen": {"a": [1, 2]}}', '{"late": 1}'),
  false, 'a cursor reset meanwhile is not written over');
select is((select cursor from triggers where id = '00000000-0000-0000-0000-0000000000c1'), '{"seen": {}}'::jsonb,
  'and stays as it is');

select * from finish();
rollback;
