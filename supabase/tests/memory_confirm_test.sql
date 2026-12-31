begin;
create extension if not exists pgtap with schema extensions;
select plan(7);
\ir memory_fixture.psql

select pg_temp.memory_put(to_jsonb(v)) from (values
  ('00000000-0000-0000-0000-0000000008c1'::uuid, 'cf newer claim', 'inference', 'agent:x', 'contested'),
  ('00000000-0000-0000-0000-0000000008c2'::uuid, 'cf older claim', 'inference', 'agent:x', 'contested'),
  ('00000000-0000-0000-0000-0000000008c3'::uuid, 'cf gone', 'inference', 'agent:x', 'superseded')
) v(id, content, epistemic_status, writer, status);
insert into contradictions (memory_a, memory_b, kind, reason) values
  ('00000000-0000-0000-0000-0000000008c1', '00000000-0000-0000-0000-0000000008c2', 'conflict', 'cf');
insert into messages (id, from_agent, to_agent, body)
  select '00000000-0000-0000-0000-0000000008f1'::uuid, null::uuid, id, 'yes, the older one is right' from agents where human_channel;
insert into messages (id, from_agent, to_agent, body)
  select '00000000-0000-0000-0000-0000000008f2'::uuid, id, null::uuid, 'I am sure' from agents where human_channel;

select throws_ok($$select memory_confirm('00000000-0000-0000-0000-0000000008c2', '00000000-0000-0000-0000-0000000008f2')$$,
  'P0001', 'message 00000000-0000-0000-0000-0000000008f2 is not the owner''s', 'an Agent''s message is no evidence');
select throws_ok($$select memory_confirm('00000000-0000-0000-0000-0000000008c2', '00000000-0000-0000-0000-0000000008ff')$$,
  'P0001', 'message 00000000-0000-0000-0000-0000000008ff is not the owner''s', 'an unknown message is no evidence');
select is((select memory_confirm('00000000-0000-0000-0000-0000000008c2', '00000000-0000-0000-0000-0000000008f1')->>'status'),
  'active', 'a contested memory the owner confirmed becomes active');
select is((select epistemic_status from memories where id = '00000000-0000-0000-0000-0000000008c2'), 'confirmed_fact',
  'it is a confirmed fact');
select is((select memory_confirm('00000000-0000-0000-0000-0000000008c1', null)->>'status'), 'contested',
  'the newer side of an open conflict stays contested (the owner''s CLI sends no message)');
select throws_ok($$select memory_confirm('00000000-0000-0000-0000-0000000008c3', '00000000-0000-0000-0000-0000000008f1')$$,
  'P0001', 'memory 00000000-0000-0000-0000-0000000008c3 is not an active or contested memory', 'a superseded memory is refused');
select is((select details->>'evidence' from audit_log where action = 'memory.confirm'
           and target = '00000000-0000-0000-0000-0000000008c2'),
  '00000000-0000-0000-0000-0000000008f1', 'the confirm is audited with its evidence');

select * from finish();
rollback;
