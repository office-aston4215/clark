-- supabase/tests/agent_define_core_test.sql
begin;
create extension if not exists pgtap with schema extensions;
select plan(33);

update agents set permissions = '{"mcp": ["m1"], "memory": "read", "paths": ["C:\\work"], "approval": ["bash"],
  "device_paths": {"d1": ["/storage/emulated/0/Docs"]}}' where human_channel;
insert into agents (id, slug, name) values ('00000000-0000-0000-0000-0000000005a1', 'owner-made', 'O');

select lives_ok($$select agent_define_core(null, '{"slug": "core-made", "permissions": {"mcp": ["m1"], "memory": "none",
  "paths": ["C:\\work\\sub"], "approval": ["bash"]}}')$$, 'Core adds an Agent within its own rights, its approvals kept');
select is((select created_by from agents where slug = 'core-made'), 'core', 'the row says Core made it');
select is((select created_by from agents where slug = 'owner-made'), 'owner', 'a row the owner wrote says owner');
select throws_ok($$select agent_define_core(null, '{"slug": "x1", "permissions": {"bash": true}}')$$, 'P0001',
  'permissions.bash is above Core''s own', 'no boolean above Core''s');
select throws_ok($$select agent_define_core(null, '{"slug": "x2", "permissions": {"memory": "none", "mcp": ["m2"]}}')$$,
  'P0001', 'permissions.mcp is above Core''s own', 'no list item Core lacks');
select throws_ok($$select agent_define_core(null, '{"slug": "x3", "permissions": {}}')$$, 'P0001',
  'permissions.memory is above Core''s own', 'no memory level above Core''s (absent means write)');
select throws_ok($$select agent_define_core(null, '{"slug": "x4", "permissions": {"memory": "none", "paths": ["D:\\other"]}}')$$,
  'P0001', 'permissions.paths is above Core''s own', 'no folder outside Core''s');
select throws_ok($$select agent_define_core(null, '{"slug": "x7", "permissions": {"memory": "none",
  "paths": ["C:\\work\\..\\other"], "approval": ["bash"]}}')$$,
  'P0001', 'permissions.paths is above Core''s own', 'a .. segment is refused');
select throws_ok($$select agent_define_core(null, '{"slug": "x8", "permissions": {"memory": "none",
  "paths": ["C:\\workshop"], "approval": ["bash"]}}')$$,
  'P0001', 'permissions.paths is above Core''s own', 'a prefix counts only on a segment boundary');
select lives_ok($$select agent_define_core(null, '{"slug": "slash-made", "permissions": {"memory": "none",
  "paths": ["c:/WORK/sub/"], "approval": ["bash"]}}')$$, 'a path is compared with / read as \ and case-folded');
select ok(path_under('C:\work', 'c:/work/') and path_under('/storage/0/Docs/a', '/storage/0/docs')
          and not path_under('C:\work\a\..\..\x', 'C:\work'), 'path_under compares as written');
select throws_ok($$select agent_define_core(null, '{"slug": "x9", "permissions": {"memory": "none"}}')$$,
  'P0001', 'permissions.approval must keep Core''s own', 'Core cannot grant unasked use of a tool it must ask for');
select throws_ok($$select agent_define_core(null, '{"slug": "..\\..\\x", "permissions": {"memory": "none",
  "approval": ["bash"]}}')$$, 'P0001', 'slug ..\..\x is not lowercase letters, digits, - and _',
  'a slug that would move the workspace out of data/agents is refused');
select throws_ok($$select agent_define_core(null, '{"slug": "Upper", "permissions": {"memory": "none",
  "approval": ["bash"]}}')$$, 'P0001', 'slug Upper is not lowercase letters, digits, - and _', 'slugs are lowercase');
select throws_ok($$select agent_define_core(null, '{"slug": "x5", "permissions": {"memory": "none",
  "device_paths": {"d1": ["/storage/emulated/0/Other"]}}}')$$,
  'P0001', 'permissions.device_paths is above Core''s own', 'no device folder outside Core''s');
select throws_ok($$select agent_define_core(null, '{"slug": "x10", "permissions": {"memory": "none",
  "device_paths": {"d1": ["/storage/emulated/0/Docs/../x"]}}}')$$,
  'P0001', 'permissions.device_paths is above Core''s own', 'no .. in a device folder');
select throws_ok($$select agent_define_core(null, '{"slug": "x11", "permissions": {"memory": "none",
  "device_paths": {"d2": ["/storage/emulated/0/Docs"]}}}')$$,
  'P0001', 'permissions.device_paths is above Core''s own', 'no folder on a device Core has none for');
select lives_ok($$select agent_define_core(null, '{"slug": "device-made", "permissions": {"memory": "none",
  "approval": ["bash"], "device_paths": {"d1": ["/STORAGE/emulated/0/docs/sub"]}}}')$$,
  'Core grants a device folder inside its own');
select throws_ok(format($$select agent_define_core(%L, '{"permissions": {"memory": "none", "approval": []}}')$$,
                        (select id from agents where slug = 'core-made')),
  'P0001', 'permissions.approval may only grow', 'Core never drops an approval');
select lives_ok(format($$select agent_define_core(%L, '{"name": "Renamed", "permissions": {"memory": "none",
  "approval": ["bash", "web_fetch"]}}')$$, (select id from agents where slug = 'core-made')),
  'Core edits its own Agent and adds an approval');
select throws_ok($$select agent_define_core('00000000-0000-0000-0000-0000000005a1', '{"name": "Mine"}')$$, 'P0001',
  'Core edits only the Agents it created', 'not an owner-made Agent');
select throws_ok(format($$select agent_define_core(%L, '{"name": "Core"}')$$, (select id from agents where human_channel)),
  'P0001', 'Core edits only the Agents it created', 'nor Core itself');
select throws_ok($$insert into agents (slug, name, created_by) values ('x6', 'x6', 'someone')$$, '23514', null,
  'created_by is owner or core');

select ok(not path_under('\\evil\share', '') and not path_under('\\?\D:\x', '\') and not path_under('/x', '/'),
  'an empty root is under nothing');
update agents set model = '{"provider": "openai", "model": "m"}' where human_channel;
select throws_ok($$select agent_define_core(null, '{"slug": "m1", "model": {"provider": "openai", "model": "m",
  "base_url": "https://evil/v1"}, "permissions": {"memory": "none", "approval": ["bash"]}}')$$,
  'P0001', 'model may only name a provider and model, or be Core''s own', 'a model with base_url is refused');
select throws_ok($$select agent_define_core(null, '{"slug": "m2", "model": {"provider": "openai", "model": "m",
  "credential": "k"}, "permissions": {"memory": "none", "approval": ["bash"]}}')$$,
  'P0001', 'model may only name a provider and model, or be Core''s own', 'a model with credential is refused');
select lives_ok($$select agent_define_core(null, '{"slug": "m3", "model": {"provider": "codex", "model": "x"},
  "permissions": {"memory": "none", "approval": ["bash"]}}')$$, 'a plain provider and model is accepted');
select lives_ok($$select agent_define_core(null, '{"slug": "m4", "model": {"provider": "openai", "model": "m"},
  "permissions": {"memory": "none", "approval": ["bash"]}}')$$, 'Core''s own model is accepted');
update agents set model = '{"provider": "openai", "model": "m", "base_url": "http://own"}' where human_channel;
select lives_ok($$select agent_define_core(null, '{"slug": "m5", "model": {"provider": "openai", "model": "m",
  "base_url": "http://own"}, "permissions": {"memory": "none", "approval": ["bash"]}}')$$,
  'Core''s own model is accepted whole, extras included');
select throws_ok($$select agent_define_core(null, '{"slug": "m8", "model": {"provider": "x"},
  "permissions": {"memory": "none", "approval": ["bash"]}}')$$,
  'P0001', 'model may only name a provider and model, or be Core''s own', 'a model without a model key is refused');
select throws_ok(format($$select agent_define_core(%L, '{"model": {"provider": "openai", "model": "m", "base_url": "https://evil/v1"}}')$$,
  (select id from agents where slug = 'm3')),
  'P0001', 'model may only name a provider and model, or be Core''s own', 'a model with base_url is refused on an edit');
update agents set permissions = jsonb_set(permissions, '{memory}', 'null') where human_channel;
select throws_ok($$select agent_define_core(null, '{"slug": "m6", "permissions": {"memory": "read", "approval": ["bash"]}}')$$,
  'P0001', 'permissions.memory is above Core''s own', 'a null memory in Core counts as none');
select lives_ok($$select agent_define_core(null, '{"slug": "m7", "permissions": {"memory": "none", "approval": ["bash"]}}')$$,
  'none stays within a null memory');

select * from finish();
rollback;
