-- The audit's numbers (D-GH): per Agent, plus samples of what was closed without a word and of what failed.
begin;
create extension if not exists pgtap with schema extensions;
select plan(11);

insert into agents (id, slug, name) values ('00000000-0000-0000-0000-0000000000e1', 'wr-a', 'A');
insert into events (id, agent_id, source, body, dedup_key) values
  ('00000000-0000-0000-0000-0000000000e2', '00000000-0000-0000-0000-0000000000e1', 't', 'b', 'wr-1'),
  ('00000000-0000-0000-0000-0000000000e3', '00000000-0000-0000-0000-0000000000e1', 't', 'b', 'wr-2');
insert into tasks (agent_id, title, state, result, created_at, closed_at, origin_event_id, restarts) values
  ('00000000-0000-0000-0000-0000000000e1', 'quiet', 'done', '{"result": "nothing"}', now() - interval '3 hours',
   now() - interval '3 hours' + interval '10 seconds', '00000000-0000-0000-0000-0000000000e2', 0),
  ('00000000-0000-0000-0000-0000000000e1', 'told', 'done', '{"result": "said"}', now() - interval '2 hours',
   now() - interval '2 hours' + interval '30 seconds', '00000000-0000-0000-0000-0000000000e3', 1),
  ('00000000-0000-0000-0000-0000000000e1', 'broke', 'failed', '{"reason": "locked"}', now() - interval '1 hour',
   now() - interval '1 hour' + interval '20 seconds', null, 0),
  ('00000000-0000-0000-0000-0000000000e1', 'old', 'failed', '{"reason": "x"}', now() - interval '20 days',
   now() - interval '20 days', null, 0);
-- A tool call of a task, in a session of its own.
create function pg_temp.called(p_task uuid, p_tool text, p_outcome jsonb) returns void language sql as $$
  with s as (insert into sessions (agent_id, task_id, provider, model, state)
             select agent_id, id, 'p', 'm', 'closed' from tasks where id = p_task returning id)
  insert into tool_calls (session_id, task_id, tool, effect, outcome) select id, p_task, p_tool, true, p_outcome from s
$$;
select pg_temp.called(id, 'tell_manager', '{"ok": true, "effect_state": "completed"}') from tasks
  where agent_id = '00000000-0000-0000-0000-0000000000e1' and title = 'told';
-- a word said for another task of the same Agent, while the quiet one was open
insert into messages (from_agent, to_agent, body, kind, created_at)
  select '00000000-0000-0000-0000-0000000000e1', id, 'n', 'notice', now() - interval '3 hours' + interval '5 seconds'
  from agents where human_channel;
insert into usage (agent_id, input, output, cache_read) values ('00000000-0000-0000-0000-0000000000e1', 100, 20, 50);

create temp table r on commit drop as select work_report(7) as w;
create temp table a on commit drop as
  select e.x from r, jsonb_array_elements(w -> 'agents') as e(x) where e.x ->> 'agent' = 'wr-a';
select is((select (x ->> 'done') || '/' || (x ->> 'failed') || '/' || (x ->> 'restarts') from a), '2/1/1',
  'only the days asked for are counted');
select is((select x ->> 'median_seconds' from a), '20', 'the middle duration');
select is((select (x ->> 'input') || '/' || (x ->> 'output') || '/' || (x ->> 'cache_read') from a), '100/20/50', 'the tokens');
select is((select x ->> 'quiet' from a), '1', 'an event task that told somebody is not quiet');
select is((select string_agg(e.x ->> 'title', ',') from r, jsonb_array_elements(w -> 'quiet') as e(x)
           where e.x ->> 'agent' = 'wr-a'), 'quiet', 'the quiet one is in the sample, whatever another task of its Agent said meanwhile');
select is((select string_agg(e.x ->> 'result', ',') from r, jsonb_array_elements(w -> 'failed') as e(x)
           where e.x ->> 'agent' = 'wr-a'), 'locked', 'a failure comes with its reason');


-- the reader's context is bounded: at most 10 quiet ones per group, 3 failures per Agent, and short texts
insert into events (agent_id, source, body, dedup_key)
  select '00000000-0000-0000-0000-0000000000e1', 't', 'b', 'wr-many-' || i from generate_series(1, 12) i;
insert into tasks (agent_id, title, state, result, closed_at, origin_event_id)
  select agent_id, repeat('t', 500), 'done', jsonb_build_object('result', repeat('r', 500)), now(), id
  from events where dedup_key like 'wr-many-%';
insert into tasks (agent_id, title, state, result, closed_at)
  select '00000000-0000-0000-0000-0000000000e1', 'again', 'failed', '{"reason": "x"}', now() from generate_series(1, 5);
create temp table m on commit drop as select work_report(7) as w;
select is((select count(*) || '/' || max(length(e.x ->> 'title')) || '/' || max(length(e.x ->> 'result'))
           from m, jsonb_array_elements(w -> 'quiet') as e(x) where e.x ->> 'agent' = 'wr-a'), '10/100/300',
  'a sample of the quiet ones, each cut short');
select is((select count(*)::int from m, jsonb_array_elements(w -> 'failed') as e(x) where e.x ->> 'agent' = 'wr-a'), 3,
  'a sample of the failures');

-- only a call that went through is a word said: not a refused one, one filed for approval, or one of unknown outcome
create function pg_temp.event_task(p_agent uuid, p_title text, p_ago interval default '0') returns uuid language sql as $$
  with e as (insert into events (agent_id, source, body, dedup_key)
             values (p_agent, 't', 'b', 'wr-' || gen_random_uuid()) returning id)
  insert into tasks (agent_id, title, state, result, created_at, closed_at, origin_event_id)
  select p_agent, p_title, 'done', '{"result": "r"}', now() - p_ago, now() - p_ago, id from e returning id
$$;
insert into agents (id, slug, name) values ('00000000-0000-0000-0000-0000000000f1', 'wr-c', 'C');
create temp table c on commit drop as
  select title, pg_temp.event_task('00000000-0000-0000-0000-0000000000f1', title) as id
  from unnest(array['refused', 'filed', 'unknown', 'sent']) as title;
select pg_temp.called(id, 'message_send', case title
    when 'refused' then '{"ok": false, "effect_state": "none"}' when 'filed' then '{"ok": true, "effect_state": "none"}'
    when 'unknown' then '{"state": "outcome_unknown"}' else '{"ok": true, "effect_state": "completed"}' end::jsonb)
  from c;
-- `tell_core` was the tool's name before the tree: a call of the last 30 days may still have it
select pg_temp.called(pg_temp.event_task('00000000-0000-0000-0000-0000000000f1', 'old name'), 'tell_core',
  '{"ok": true, "effect_state": "completed"}');
-- Core has one conversation and speaks without a tool: any message of its in the task's time counts
select pg_temp.event_task(id, 'wr-core-said') from agents where human_channel;
select pg_temp.event_task(id, 'wr-core-silent', '1 hour') from agents where human_channel;
insert into messages (from_agent, body) select id, 'n' from agents where human_channel;
create temp table n on commit drop as select work_report(7) as w;
select is((select string_agg(e.x ->> 'title', ',' order by e.x ->> 'title') from n, jsonb_array_elements(w -> 'quiet') as e(x)
           where e.x ->> 'agent' = 'wr-c'), 'filed,refused,unknown', 'a call that did not go through is not a word');
select is((select string_agg(e.x ->> 'title', ',') from n, jsonb_array_elements(w -> 'quiet') as e(x)
           where e.x ->> 'title' like 'wr-core-%'), 'wr-core-silent', 'Core keeps the message window');

-- one group, one sample of 10
insert into agent_groups (id, name) values ('00000000-0000-0000-0000-0000000000f2', 'wr-group');
insert into agents (id, slug, name, group_id) values
  ('00000000-0000-0000-0000-0000000000f3', 'wr-g1', 'G1', '00000000-0000-0000-0000-0000000000f2'),
  ('00000000-0000-0000-0000-0000000000f4', 'wr-g2', 'G2', '00000000-0000-0000-0000-0000000000f2');
select pg_temp.event_task(id, 'q') from agents, generate_series(1, 8) where slug in ('wr-g1', 'wr-g2');
select is((select count(*)::int from jsonb_array_elements(work_report(7) -> 'quiet') as e(x)
           where e.x ->> 'agent' in ('wr-g1', 'wr-g2')), 10, 'the Agents of a group share its sample');

select * from finish();
rollback;
