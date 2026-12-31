begin;
create extension if not exists pgtap with schema extensions;
select plan(16);

insert into agents (id, slug, name) values ('00000000-0000-0000-0000-0000000000a1', 'prune', 'Prune');
insert into devices (id, name, platform) values ('00000000-0000-0000-0000-0000000000d1', 'prune phone', 'android');

-- Events: c1 finished and old, c2 old but its task still runs, c3 old and never taken, c4 old and failing,
-- c5 finished but recent.
insert into events (id, agent_id, source, body, dedup_key, created_at) values
  ('00000000-0000-0000-0000-0000000000c1', '00000000-0000-0000-0000-0000000000a1', 's', 'b', 'prune:c1', now() - interval '31 days'),
  ('00000000-0000-0000-0000-0000000000c2', '00000000-0000-0000-0000-0000000000a1', 's', 'b', 'prune:c2', now() - interval '31 days'),
  ('00000000-0000-0000-0000-0000000000c3', '00000000-0000-0000-0000-0000000000a1', 's', 'b', 'prune:c3', now() - interval '31 days'),
  ('00000000-0000-0000-0000-0000000000c4', '00000000-0000-0000-0000-0000000000a1', 's', 'b', 'prune:c4', now() - interval '31 days'),
  ('00000000-0000-0000-0000-0000000000c5', '00000000-0000-0000-0000-0000000000a1', 's', 'b', 'prune:c5', now() - interval '29 days');
update events set state = 'failing' where id = '00000000-0000-0000-0000-0000000000c4';
insert into tasks (agent_id, title, origin_event_id, state, result) values
  ('00000000-0000-0000-0000-0000000000a1', 't1', '00000000-0000-0000-0000-0000000000c1', 'done', '{}'),
  ('00000000-0000-0000-0000-0000000000a1', 't2', '00000000-0000-0000-0000-0000000000c2', 'open', null),
  ('00000000-0000-0000-0000-0000000000a1', 't5', '00000000-0000-0000-0000-0000000000c5', 'done', '{}');

-- Voice turns: conversation e1 closed 31 days ago, e2 closed 29 days ago (its turn is old itself).
insert into conversations (id, device_id, opened_at, closed_at) values
  ('00000000-0000-0000-0000-0000000000e1', '00000000-0000-0000-0000-0000000000d1', now() - interval '40 days', now() - interval '31 days'),
  ('00000000-0000-0000-0000-0000000000e2', '00000000-0000-0000-0000-0000000000d1', now() - interval '40 days', now() - interval '29 days');
insert into voice_turns (conversation_id, created_at) values
  ('00000000-0000-0000-0000-0000000000e1', now() - interval '40 days'),
  ('00000000-0000-0000-0000-0000000000e2', now() - interval '40 days');

-- Sessions: f1 ended 91 days ago, f2 ended 89 days ago, f3 still open.
insert into sessions (id, agent_id, provider, model, state, started_at, ended_at) values
  ('00000000-0000-0000-0000-0000000000f1', '00000000-0000-0000-0000-0000000000a1', 'p', 'm', 'ended', now() - interval '100 days', now() - interval '91 days'),
  ('00000000-0000-0000-0000-0000000000f2', '00000000-0000-0000-0000-0000000000a1', 'p', 'm', 'ended', now() - interval '100 days', now() - interval '89 days'),
  ('00000000-0000-0000-0000-0000000000f3', '00000000-0000-0000-0000-0000000000a1', 'p', 'm', 'open', now() - interval '100 days', null);
insert into transcript_items (session_id, role, content, created_at)
  select s, 'user', '{"text": "x"}', now() - interval '100 days'
  from unnest(array['00000000-0000-0000-0000-0000000000f1', '00000000-0000-0000-0000-0000000000f2',
                    '00000000-0000-0000-0000-0000000000f3']::uuid[]) s;
insert into tool_calls (session_id, tool, effect, started_at)
  select s, 'x', false, now() - interval '100 days'
  from unnest(array['00000000-0000-0000-0000-0000000000f1', '00000000-0000-0000-0000-0000000000f2',
                    '00000000-0000-0000-0000-0000000000f3']::uuid[]) s;
insert into usage (agent_id, session_id, provider, model, at)
  select '00000000-0000-0000-0000-0000000000a1', s, 'anthropic', 'm', now() - interval '100 days'
  from unnest(array['00000000-0000-0000-0000-0000000000f1', '00000000-0000-0000-0000-0000000000f2',
                    '00000000-0000-0000-0000-0000000000f3']::uuid[]) s;
insert into audit_log (actor, action, target, at) values ('owner', 'prune.test', 'x', now() - interval '400 days');

create temp table audit_before as select count(*) as n from audit_log;
create temp table pruned as select history_prune() as counts;

select is((select array_agg(id::text order by id) from events where agent_id = '00000000-0000-0000-0000-0000000000a1'),
  array['00000000-0000-0000-0000-0000000000c2', '00000000-0000-0000-0000-0000000000c3',
        '00000000-0000-0000-0000-0000000000c4', '00000000-0000-0000-0000-0000000000c5'],
  'only the old event whose task is closed is deleted');
select is((select origin_event_id from tasks where title = 't1' and agent_id = '00000000-0000-0000-0000-0000000000a1'), null,
  'the closed task stays with its event reference cleared');
select is((select count(*)::int from voice_turns where conversation_id = '00000000-0000-0000-0000-0000000000e1'), 0,
  'turns of a conversation closed more than 30 days ago are deleted');
select is((select count(*)::int from voice_turns where conversation_id = '00000000-0000-0000-0000-0000000000e2'), 1,
  'turns of a conversation closed less than 30 days ago stay');
select is((select count(*)::int from transcript_items where session_id = '00000000-0000-0000-0000-0000000000f1'), 0,
  'transcript items of a session closed more than 90 days ago are deleted');
select is((select count(*)::int from tool_calls where session_id = '00000000-0000-0000-0000-0000000000f1'), 0,
  'its tool calls are deleted');
select is((select count(*)::int from usage where session_id = '00000000-0000-0000-0000-0000000000f1'), 0,
  'its usage rows are deleted');
select is((select count(*)::int from sessions where id = '00000000-0000-0000-0000-0000000000f1'), 1,
  'the session row itself stays');
select is((select count(*)::int from transcript_items
           where session_id in ('00000000-0000-0000-0000-0000000000f2', '00000000-0000-0000-0000-0000000000f3')), 2,
  'items of a recently closed and of an open session stay');
select is((select count(*)::int from tool_calls
           where session_id in ('00000000-0000-0000-0000-0000000000f2', '00000000-0000-0000-0000-0000000000f3')), 2,
  'their tool calls stay');
select is((select count(*)::int from usage
           where session_id in ('00000000-0000-0000-0000-0000000000f2', '00000000-0000-0000-0000-0000000000f3')), 2,
  'their usage rows stay');
select is((select count(*) from audit_log), (select n from audit_before), 'audit_log is not touched');
select is((select count(*)::int from audit_log where action = 'prune.test'), 1, 'an old audit row stays');
select ok((select (counts->>'events')::int >= 1 and (counts->>'voice_turns')::int >= 1
                  and (counts->>'transcript_items')::int >= 1 and (counts->>'tool_calls')::int >= 1
                  and (counts->>'usage')::int >= 1 from pruned),
  'the counts are returned per table');
select is(history_prune(), '{"events": 0, "voice_turns": 0, "transcript_items": 0, "tool_calls": 0, "usage": 0, "key_usage": 0}'::jsonb,
  'a second prune deletes nothing');
select is(has_function_privilege('authenticated', 'history_prune()', 'execute'), false,
  'only the service role may prune');

select * from finish();
rollback;
