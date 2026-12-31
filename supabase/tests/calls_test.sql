begin;
create extension if not exists pgtap with schema extensions;
select plan(52);

-- A clean slate inside this transaction: no open conversation, no stop, no live call.
delete from conversations where closed_at is null;
update system_state set emergency_stop = false where id = 1;
delete from calls;

insert into devices (id, name, platform) values
  ('00000000-0000-0000-0000-0000000000d1', 'd1', 'android'),
  ('00000000-0000-0000-0000-0000000000d2', 'd2', 'android');
insert into messages (id, from_agent, to_agent, body, label, priority) values
  ('00000000-0000-0000-0000-0000000000c1', (select id from agents where human_channel), null, 'a', 'report', 'high'),
  ('00000000-0000-0000-0000-0000000000c2', (select id from agents where human_channel), null, 'b', 'report', 'high'),
  ('00000000-0000-0000-0000-0000000000c3', (select id from agents where human_channel), null, 'c', 'report', 'high');

select is((select value from settings where key = 'call.ring_seconds'), '30'::jsonb, 'ring_seconds is 30');
select is((select value from settings where key = 'call.retry_seconds'), '300'::jsonb, 'retry_seconds is 300');
select is((select value from settings where key = 'call.silence_seconds'), '20'::jsonb, 'silence_seconds is 20');
select is((select value from settings where key = 'call.connect_seconds'), '15'::jsonb, 'connect_seconds is 15');

-- ring_joins
create temp table t_call as select call_ring(array['00000000-0000-0000-0000-0000000000c1']::uuid[]) as id;
select is((select state from calls where id = (select id from t_call)), 'ringing', 'call_ring inserts a ringing call');
select is((select origin from calls where id = (select id from t_call)), 'ladder', 'a ring is a ladder call');
select is((select ring_until - created_at from calls where id = (select id from t_call)), interval '30 seconds',
  'ring_until is ring_seconds after creation');
select is(call_ring(array['00000000-0000-0000-0000-0000000000c2']::uuid[]), (select id from t_call),
  'a second call_ring joins the live call');
select is((select count(*)::int from messages where call_id = (select id from t_call) and ladder_state = 'calling'), 2,
  'both reports are marked calling');

-- one_live
select throws_ok(
  $$insert into calls (origin, state) values ('core', 'ringing')$$, '23505', null, 'a second live call is refused');

-- a speaking row is not taken by a ring
update message_delivery set ladder_state = 'speaking' where message_id = '00000000-0000-0000-0000-0000000000c3';
select call_ring(array['00000000-0000-0000-0000-0000000000c3']::uuid[]);
select is((select ladder_state from messages where id = '00000000-0000-0000-0000-0000000000c3'), 'speaking',
  'a speaking report stays speaking');
update message_delivery set ladder_state = null where message_id = '00000000-0000-0000-0000-0000000000c3';

-- answer_race
select is(call_answer((select id from t_call), '00000000-0000-0000-0000-0000000000d1', now()), true,
  'the first answer wins');
select is(call_answer((select id from t_call), '00000000-0000-0000-0000-0000000000d2', now()), false,
  'the second answer loses');
select is((select device_id from calls where id = (select id from t_call)), '00000000-0000-0000-0000-0000000000d1'::uuid,
  'the first device holds the call');
select is((select state from calls where id = (select id from t_call)), 'connected', 'the call is connected');

-- drop_rings_now
select call_drop((select id from t_call));
select is((select state from calls where id = (select id from t_call)), 'waiting', 'a drop goes to waiting');
select ok((select next_at <= now() from calls where id = (select id from t_call)), 'a drop rings again at once');
select is((select tries from calls where id = (select id from t_call)), 2, 'a drop counts a try');
select is((select dropped from calls where id = (select id from t_call)), true, 'a drop is told from a ring nobody answered');
select is((select device_id is null and answered_at is null and conversation_id is null
           from calls where id = (select id from t_call)), true, 'a drop clears the device and the answer');

-- late_answer: the call was made 35 s ago; its ring ended 5 s ago (ring 30 s).
update calls set state = 'ringing', device_id = null, created_at = now() - interval '35 seconds',
  ring_until = now() - interval '5 seconds' where id = (select id from t_call);
select is(call_answer((select id from t_call), '00000000-0000-0000-0000-0000000000d1', now() - interval '6 seconds'),
  true, 'tapped at second 29, answered at second 35: counts');
update calls set state = 'ringing', device_id = null, answered_at = null where id = (select id from t_call);
select is(call_answer((select id from t_call), '00000000-0000-0000-0000-0000000000d1', now() - interval '4 seconds'),
  false, 'tapped after ring_until: does not count');
update calls set ring_until = now() + interval '60 seconds' where id = (select id from t_call);
select is(call_answer((select id from t_call), '00000000-0000-0000-0000-0000000000d1', now() - interval '16 seconds'),
  false, 'link up more than connect_seconds after the tap: does not count');

-- decline_marks_reports
select is(call_decline((select id from t_call)), true, 'decline from ringing');
select is((select state || result || ended_reason from calls where id = (select id from t_call)), 'endeddeclineddeclined',
  'a declined call is ended');
select is((select count(*)::int from messages where call_id = (select id from t_call)
           and ladder_result = 'declined' and ladder_state is null), 2, 'the reports are marked declined');
select is(call_decline((select id from t_call)), false, 'an ended call cannot be declined');

-- decline from waiting follows the answer window
insert into calls (id, origin, state, ring_until) values
  ('00000000-0000-0000-0000-0000000000f1', 'ladder', 'waiting', now() - interval '10 seconds');
select is(call_decline('00000000-0000-0000-0000-0000000000f1'), true, 'a waiting call is declined inside the window');
insert into calls (id, origin, state, ring_until) values
  ('00000000-0000-0000-0000-0000000000f2', 'ladder', 'waiting', now() - interval '20 seconds');
select is(call_decline('00000000-0000-0000-0000-0000000000f2'), false, 'a waiting call is not declined past the window');
delete from calls where id = '00000000-0000-0000-0000-0000000000f2';

-- start_refusals
select lives_ok($$select call_start('hello')$$, 'call_start inserts a core call');
select throws_ok($$select call_start('again')$$, 'P0001', 'call_live', 'a live call refuses call_start');
select call_finish((select id from calls where state <> 'ended'), 'cancelled', 'cancelled');
update system_state set emergency_stop = true where id = 1;
select throws_ok($$select call_start('stop')$$, 'P0001', 'emergency_stop', 'the stop refuses call_start');
update system_state set emergency_stop = false where id = 1;
insert into conversations (device_id) values ('00000000-0000-0000-0000-0000000000d1');
select throws_ok($$select call_start('talk')$$, 'P0001', 'conversation_open', 'an open conversation refuses call_start');
delete from conversations where closed_at is null;

-- finish_releases_unspoken
update message_delivery set ladder_state = null, call_id = null, ladder_result = null
  where message_id = '00000000-0000-0000-0000-0000000000c1';
create temp table t_call2 as select call_ring(array['00000000-0000-0000-0000-0000000000c1']::uuid[]) as id;
select call_finish((select id from t_call2), 'dropped', 'cancelled');
select is((select ladder_state is null and call_id is null from messages where id = '00000000-0000-0000-0000-0000000000c1'),
  true, 'finish releases an unspoken report');

-- end_request_states
create temp table t_call3 as select call_start('x') as id;
select is(call_end_request((select id from t_call3)), 'cancelled', 'end request on a ringing call cancels it');
select is((select ended_reason from calls where id = (select id from t_call3)), 'call_end', 'the reason is call_end');
select is(call_end_request((select id from t_call3)), 'ended', 'end request on an ended call');
create temp table t_call4 as select call_start('y') as id;
select call_answer((select id from t_call4), '00000000-0000-0000-0000-0000000000d1', now());
select is(call_end_request((select id from t_call4)), 'ending', 'end request on a connected call');
select is((select end_requested_at is not null and state = 'connected' from calls where id = (select id from t_call4)),
  true, 'the connected call stays up until the voice side hangs up');


-- call_drop after an end request ends the call instead of ringing again
select call_drop((select id from t_call4));
select is((select state || result || ended_reason from calls where id = (select id from t_call4)), 'endedansweredcall_end',
  'a drop after an end request ends the call');
select is((select count(*)::int from calls where state <> 'ended'), 0, 'nothing rings again');
create temp table t_call5 as select call_start('z') as id;
select call_answer((select id from t_call5), '00000000-0000-0000-0000-0000000000d1', now());
select call_drop((select id from t_call5));
select is((select state from calls where id = (select id from t_call5)), 'waiting', 'a plain drop waits to ring again');
select is((select end_requested_at is null from calls where id = (select id from t_call5)), true,
  'the waiting call has no end request');

-- NULL windows refuse
select is(call_answer((select id from t_call5), '00000000-0000-0000-0000-0000000000d1', null), false,
  'a NULL tap time is refused');
select is((select state from calls where id = (select id from t_call5)), 'waiting', 'the call is not connected');
update calls set ring_until = null where id = (select id from t_call5);
select is(call_answer((select id from t_call5), '00000000-0000-0000-0000-0000000000d1', now()), false,
  'a NULL ring_until refuses an answer');
select is(call_decline((select id from t_call5)), false, 'a NULL ring_until refuses a decline of a waiting call');

-- call_ring refuses while the stop is on: NULL, no call, nothing marked
update message_delivery set ladder_state = null, call_id = null, ladder_result = null
  where message_id = '00000000-0000-0000-0000-0000000000c1';
update system_state set emergency_stop = true where id = 1;
select is(call_ring(array['00000000-0000-0000-0000-0000000000c1']::uuid[]), null::uuid, 'the stop makes call_ring return NULL');
select is((select count(*)::int from calls where state <> 'ended'), 1, 'the stop starts no call');
select is((select ladder_state is null from messages where id = '00000000-0000-0000-0000-0000000000c1'), true,
  'the stop marks nothing calling');
update system_state set emergency_stop = false where id = 1;

-- A tap time ahead of the database clock (a fast device clock) counts as now
select call_finish((select id from t_call5), 'stopped', 'stopped');
create temp table t_call6 as select call_start('w') as id;
select is(call_answer((select id from t_call6), '00000000-0000-0000-0000-0000000000d1', now() + interval '1 hour'), true,
  'a future tap time is clamped to now');
select is((select answered_at = now() from calls where id = (select id from t_call6)), true, 'answered now');
select * from finish();
rollback;
