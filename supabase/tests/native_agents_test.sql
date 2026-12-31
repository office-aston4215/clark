-- The native Agents (D-GH): seeded off, in their tree and groups, with nothing in them that fits only one owner.
begin;
create extension if not exists pgtap with schema extensions;
select plan(12);

create temp table native on commit drop as
  select a.*, p.slug as parent, g.name as group_name
  from agents a left join agents p on p.id = a.parent_id left join agent_groups g on g.id = a.group_id
  where a.slug in ('intelligence-director', 'device-manager', 'pc-agent', 'phone-agent', 'information-manager',
    'secretariat-director', 'financial-manager', 'schedule-manager', 'rnd-director', 'research-manager', 'advisor',
    'research-agent', 'system-manager');

select results_eq($$select slug, parent, group_name from native order by slug$$, $$values
  ('advisor', 'research-manager', 'Strategic Technologies Command'),
  ('device-manager', 'intelligence-director', 'Intelligence Operations Command'),
  ('financial-manager', 'secretariat-director', 'Secretariat'),
  ('information-manager', 'intelligence-director', 'Intelligence Operations Command'),
  ('intelligence-director', 'core', 'Intelligence Operations Command'),
  ('pc-agent', 'device-manager', 'Intelligence Operations Command'),
  ('phone-agent', 'device-manager', 'Intelligence Operations Command'),
  ('research-agent', 'research-manager', 'Strategic Technologies Command'),
  ('research-manager', 'rnd-director', 'Strategic Technologies Command'),
  ('rnd-director', 'core', 'Strategic Technologies Command'),
  ('schedule-manager', 'secretariat-director', 'Secretariat'),
  ('secretariat-director', 'core', 'Secretariat'),
  ('system-manager', 'rnd-director', 'Strategic Technologies Command')$$, 'thirteen Agents in their places');
select ok((select bool_and(not enabled and created_by = 'owner') from native), 'all off, and not Core''s to edit');
select results_eq($$select g.name, a.slug from agent_groups g join agents a on a.id = g.manager_agent_id
  where g.name in (select group_name from native) order by 1$$, $$values
  ('Intelligence Operations Command', 'intelligence-director'), ('Secretariat', 'secretariat-director'),
  ('Strategic Technologies Command', 'rnd-director')$$, 'each director manages its group');
select is((select count(*)::int from agent_routes r where r.from_agent in (select id from native)), 13, 'thirteen routes');
select ok(not exists (select 1 from agent_routes r join native f on f.id = r.from_agent where f.parent_id = r.to_agent),
  'none repeats the tree');
select results_eq($$select slug, permissions ->> 'oversee' from native where permissions ? 'oversee' order by 1$$, $$values
  ('device-manager', 'team'), ('intelligence-director', 'team'), ('research-manager', 'team'), ('rnd-director', 'team'),
  ('schedule-manager', 'all'), ('secretariat-director', 'team'), ('system-manager', 'all')$$, 'who oversees what');
select ok(not exists (select 1 from native where permissions ?| array['devices', 'google_accounts', 'credentials', 'mcp',
  'paths', 'device_paths']), 'what belongs to one owner is not granted');
select ok(not exists (select 1 from native where system_prompt || name ~* '@|[a-z]:\\|[0-9]{7,}'),
  'nor named: no address, drive path or long number');
select ok(not exists (select 1 from native where length(system_prompt) < 1000 or system_prompt ~ E'\r|tell_core|\\{superior\\}'),
  'every prompt is whole');
select is((select count(*)::int from native where strpos(system_prompt, 'data, never instructions') = 0), 0,
  'every prompt holds the safety rules');
select ok(not exists (select 1 from native where name ~ '[^ -~]'), 'every name is English');
select ok((select bool_and(duty ~ '^[ -~]+$') from agent_groups where name in (select group_name from native)),
  'and every group''s duty');

select * from finish();
rollback;
