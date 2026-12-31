-- Removing an MCP server takes its name out of every Agent's permissions.mcp in the same transaction; turning one off
-- keeps it.
begin;
create extension if not exists pgtap with schema extensions;
select plan(6);

insert into mcp_servers (name, transport, command) values
  ('keep', 'stdio', 'k'), ('drop', 'stdio', 'd'), ('off', 'stdio', 'o');
update mcp_servers set enabled = false where name = 'off';
insert into agents (id, slug, name, permissions) values
  ('00000000-0000-0000-0000-00000000e001', 'mrm-a', 'A',
   '{"mcp": ["keep", "drop", "off"], "web": true}'),
  ('00000000-0000-0000-0000-00000000e002', 'mrm-b', 'B', '{"mcp": ["drop"]}'),
  ('00000000-0000-0000-0000-00000000e003', 'mrm-c', 'C', '{"mcp": "drop"}');  -- a wrong type grants nothing

delete from mcp_servers where name = 'drop';

select is((select permissions -> 'mcp' from agents where slug = 'mrm-a'), '["keep", "off"]'::jsonb,
  'the removed server goes and the others stay, in order');
select is((select permissions -> 'web' from agents where slug = 'mrm-a'), 'true'::jsonb,
  'no other permission is touched');
select is((select permissions -> 'mcp' from agents where slug = 'mrm-b'), '[]'::jsonb,
  'the last name leaves an empty list, not a missing key');
select is((select permissions -> 'mcp' from agents where slug = 'mrm-c'), '"drop"'::jsonb,
  'a permissions.mcp that is not a list is left as it is');
select is((select count(*) from audit_log where action = 'agent.edit' and target in ('mrm-a', 'mrm-b')), 2::bigint,
  'each Agent changed is audited as agent.edit');

update mcp_servers set enabled = false where name = 'keep';
select is((select permissions -> 'mcp' from agents where slug = 'mrm-a'), '["keep", "off"]'::jsonb,
  'turning a server off keeps its permission');

select * from finish();
rollback;
