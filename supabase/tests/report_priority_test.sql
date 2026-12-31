begin;
create extension if not exists pgtap with schema extensions;
select plan(10);

select lives_ok(
  $$insert into messages (from_agent, to_agent, body, label, priority) values
    ((select id from agents where human_channel), null, 'x', 'report', 'high')$$,
  'a high report inserts');
select throws_ok(
  $$insert into messages (from_agent, to_agent, body, label, priority) values
    ((select id from agents where human_channel), null, 'x', 'conversation', 'high')$$,
  '23514', null, 'priority on a conversation is refused');
select throws_ok(
  $$insert into messages (from_agent, to_agent, body, label, priority) values
    ((select id from agents where human_channel), null, 'x', 'report', 'urgent')$$,
  '23514', null, 'an unknown priority is refused');
select is((select value from settings where key = 'notify.ladder_seconds'), '300'::jsonb, 'ladder_seconds is 300');

-- ladder_speak: one call inserts the event and marks the rows still waiting.
insert into messages (id, from_agent, to_agent, body, label, priority) values
  ('00000000-0000-0000-0000-0000000000e1', (select id from agents where human_channel), null, 'a', 'report', 'high');
select isnt(
  ladder_speak((select id from agents where human_channel), array['00000000-0000-0000-0000-0000000000e1']::uuid[],
               'tell it', 'ladder-test-key'), null, 'ladder_speak returns the event');
select is((select ladder_state from messages where id = '00000000-0000-0000-0000-0000000000e1'), 'speaking',
  'the row is speaking');
select is((select count(*)::int from events where dedup_key = 'ladder-test-key' and source = 'report_ladder'), 1,
  'one report_ladder event');

-- The same key again takes the fallback branch (the event exists): the same event, no second one.
select is(
  ladder_speak((select id from agents where human_channel), array['00000000-0000-0000-0000-0000000000e1']::uuid[],
               'tell it', 'ladder-test-key'),
  (select id from events where dedup_key = 'ladder-test-key'), 'the same key returns the first event');
select is((select count(*)::int from events where dedup_key = 'ladder-test-key'), 1, 'no second event');
-- A pass that crashed after the event, before its rows were marked: the rows join the existing event.
update message_delivery set ladder_state = null, ladder_event = null where message_id = '00000000-0000-0000-0000-0000000000e1';
select ladder_speak((select id from agents where human_channel), array['00000000-0000-0000-0000-0000000000e1']::uuid[],
                    'tell it', 'ladder-test-key');
select is((select ladder_event from messages where id = '00000000-0000-0000-0000-0000000000e1'),
  (select id from events where dedup_key = 'ladder-test-key'), 'a retry joins the existing event');

select * from finish();
rollback;
