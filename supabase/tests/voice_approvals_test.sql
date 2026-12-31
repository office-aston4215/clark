-- supabase/tests/voice_approvals_test.sql
begin;
create extension if not exists pgtap with schema extensions;
select plan(15);

insert into agents (id, slug, name) values ('00000000-0000-0000-0000-0000000005d1', 'vappr', 'VAppr');
insert into tasks (id, agent_id, title) values
  ('00000000-0000-0000-0000-0000000005e1', '00000000-0000-0000-0000-0000000005d1', 't');
insert into approvals (id, agent_id, task_id, tool, summary, created_at) values
  ('00000000-0000-0000-0000-0000000005a1', '00000000-0000-0000-0000-0000000005d1',
   '00000000-0000-0000-0000-0000000005e1', 'bash', 'bash: x', now() - interval '60 seconds'),
  ('00000000-0000-0000-0000-0000000005a2', '00000000-0000-0000-0000-0000000005d1',
   '00000000-0000-0000-0000-0000000005e1', 'bash', 'bash: y', now() - interval '300 seconds'),
  ('00000000-0000-0000-0000-0000000005a3', '00000000-0000-0000-0000-0000000005d1',
   '00000000-0000-0000-0000-0000000005e1', 'bash', 'bash: z', now() - interval '60 seconds');
-- f1 typed by the owner; f2 an Agent's notice; f3 spoken before a1 was asked; f4 spoken after a2 but 130 s ago;
-- f5 spoken after a1, 5 s ago.
insert into messages (id, from_agent, to_agent, body, spoken, created_at) values
  ('00000000-0000-0000-0000-0000000005f1', null, (select id from agents where human_channel), 'yes', false,
   now() - interval '5 seconds'),
  ('00000000-0000-0000-0000-0000000005f3', null, (select id from agents where human_channel), 'yes', true,
   now() - interval '90 seconds'),
  ('00000000-0000-0000-0000-0000000005f4', null, (select id from agents where human_channel), 'yes', true,
   now() - interval '130 seconds'),
  ('00000000-0000-0000-0000-0000000005f5', null, (select id from agents where human_channel), 'yes', true,
   now() - interval '5 seconds');
insert into messages (id, from_agent, to_agent, body, kind, created_at) values
  ('00000000-0000-0000-0000-0000000005f2', '00000000-0000-0000-0000-0000000005d1',
   (select id from agents where human_channel), 'yes', 'notice', now() - interval '5 seconds');

select throws_ok($$select approval_decide_voice('00000000-0000-0000-0000-0000000005a1', true,
  '00000000-0000-0000-0000-0000000005f1')$$,
  'P0001', 'message 00000000-0000-0000-0000-0000000005f1 is not a spoken owner message', 'a typed answer is refused');
select throws_ok($$select approval_decide_voice('00000000-0000-0000-0000-0000000005a1', true,
  '00000000-0000-0000-0000-0000000005f2')$$,
  'P0001', 'message 00000000-0000-0000-0000-0000000005f2 is not a spoken owner message', 'an Agent''s words are refused');
select throws_ok($$select approval_decide_voice('00000000-0000-0000-0000-0000000005a1', true,
  '00000000-0000-0000-0000-0000000005f3')$$,
  'P0001', 'the spoken answer is older than approval 00000000-0000-0000-0000-0000000005a1',
  'an answer older than the request is refused');
select throws_ok($$select approval_decide_voice('00000000-0000-0000-0000-0000000005a2', true,
  '00000000-0000-0000-0000-0000000005f4')$$,
  'P0001', 'the spoken answer is more than 120 seconds old', 'an answer older than 120 s is refused');

select is(approval_decide_voice('00000000-0000-0000-0000-0000000005a1', true, '00000000-0000-0000-0000-0000000005f5'),
  'approved', 'a fresh spoken owner answer decides');
select is((select decided_via || ':' || evidence_message_id from approvals where id = '00000000-0000-0000-0000-0000000005a1'),
  'voice:00000000-0000-0000-0000-0000000005f5', 'decided by voice, with its evidence');
select is((select details->>'via' from audit_log
           where target = '00000000-0000-0000-0000-0000000005a1' and action = 'approval.approved'),
  'voice', 'the audit row says voice');

select throws_ok($$select approval_decide_voice('00000000-0000-0000-0000-0000000005a3', true,
  '00000000-0000-0000-0000-0000000005f5')$$,
  '23505', null, 'one spoken answer cannot decide a second approval');
select throws_ok($$select approval_decide_voice('00000000-0000-0000-0000-0000000005a3', true,
  '00000000-0000-0000-0000-0000000005ff')$$,
  'P0001', 'message 00000000-0000-0000-0000-0000000005ff is not a spoken owner message', 'an unknown message is refused');

-- A Core high report that announces an approval: written through the view, once per approval.
select lives_ok(
  $$insert into messages (id, from_agent, to_agent, body, label, priority, approval_id) values
    ('00000000-0000-0000-0000-0000000005b1', (select id from agents where human_channel), null, 'Approval waiting',
     'report', 'high', '00000000-0000-0000-0000-0000000005a2')$$,
  'a report carrying an approval inserts through the view');
select is((select approval_id from messages where id = '00000000-0000-0000-0000-0000000005b1'),
  '00000000-0000-0000-0000-0000000005a2'::uuid, 'the view shows approval_id');
select throws_ok(
  $$insert into messages (from_agent, to_agent, body, label, priority, approval_id) values
    ((select id from agents where human_channel), null, 'again', 'report', 'high', '00000000-0000-0000-0000-0000000005a2')$$,
  '23505', null, 'one report per approval');
select throws_ok(
  $$insert into messages (from_agent, to_agent, body, kind, approval_id) values
    ('00000000-0000-0000-0000-0000000005d1', (select id from agents where human_channel), 'x', 'notice', '00000000-0000-0000-0000-0000000005a3')$$,
  'P0001', 'approval_id is only allowed on Core''s high reports', 'an Agent message cannot take an approval');
delete from approvals where id = '00000000-0000-0000-0000-0000000005a2';
select is((select count(*)::int from messages where id = '00000000-0000-0000-0000-0000000005b1'), 0,
  'a deleted approval removes its report');

-- Lock order (a concurrent pair cannot be run in one session): the voice path takes the task before it updates the approval,
-- as approval_decide does, so the two cannot wait on each other.
select ok(strpos(d, 'from tasks') > 0 and strpos(d, 'from tasks') < strpos(d, 'update approvals'),
  'approval_decide_voice locks the task before the approval')
from pg_get_functiondef('approval_decide_voice(uuid, boolean, uuid)'::regprocedure) d;

select * from finish();
rollback;
