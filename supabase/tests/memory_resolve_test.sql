begin;
create extension if not exists pgtap with schema extensions;
select plan(29);
\ir memory_fixture.psql

create function pg_temp.vec(a float8, b float8) returns extensions.vector language sql as $$
  select (array[a, b] || array_fill(0::float8, array[1022]))::extensions.vector $$;

select pg_temp.memory_put(to_jsonb(v)) from (values
  ('00000000-0000-0000-0000-00000000c001', 'mr probe A', 'inference', 'owner', 'contested', now() - interval '3 hours'),
  ('00000000-0000-0000-0000-00000000c002', 'mr probe B', 'inference', 'owner', 'contested', now() - interval '2 hours'),
  ('00000000-0000-0000-0000-00000000c003', 'mr probe C', 'inference', 'owner', 'contested', now() - interval '1 hours'),
  ('00000000-0000-0000-0000-00000000c004', 'mr probe D', 'inference', 'owner', 'active', now())) v(id, content, epistemic_status, writer, status, created_at);
insert into contradictions (id, memory_a, memory_b, kind, reason) values
  ('00000000-0000-0000-0000-00000000d001', '00000000-0000-0000-0000-00000000c001', '00000000-0000-0000-0000-00000000c002', 'conflict', 'mr first'),
  ('00000000-0000-0000-0000-00000000d002', '00000000-0000-0000-0000-00000000c003', '00000000-0000-0000-0000-00000000c001', 'conflict', 'mr second');

-- Resolve: keep A, which another open conflict (d002, A is memory_b of C) still names.
select throws_ok($$select memory_resolve('00000000-0000-0000-0000-00000000d001', '00000000-0000-0000-0000-00000000c004', 'x', 'owner')$$,
  'memory 00000000-0000-0000-0000-00000000c004 is neither side of pair 00000000-0000-0000-0000-00000000d001',
  'a keep that is neither side is refused');
select is((select memory_resolve('00000000-0000-0000-0000-00000000d001', '00000000-0000-0000-0000-00000000c001',
  'A was right', 'owner')->>'kept'), '00000000-0000-0000-0000-00000000c001', 'resolve answers the kept id');
select is((select status || ' ' || coalesce(superseded_by::text, '') from memories
           where id = '00000000-0000-0000-0000-00000000c002'),
  'superseded 00000000-0000-0000-0000-00000000c001', 'the other side is superseded by the kept one');
select is((select status from memories where id = '00000000-0000-0000-0000-00000000c001'), 'contested',
  'kept stays contested with another open conflict');
select is((select resolution from contradictions where id = '00000000-0000-0000-0000-00000000d001'), 'A was right',
  'the note is stored');
select ok((select resolved_at is not null from contradictions where id = '00000000-0000-0000-0000-00000000d001'),
  'the pair is resolved');
select throws_ok($$select memory_resolve('00000000-0000-0000-0000-00000000d001', '00000000-0000-0000-0000-00000000c001', null, 'owner')$$,
  'pair 00000000-0000-0000-0000-00000000d001 is already resolved', 'resolve twice refused');
select throws_ok($$select memory_resolve('00000000-0000-0000-0000-00000000dfff', '00000000-0000-0000-0000-00000000c001', null, 'owner')$$,
  'pair 00000000-0000-0000-0000-00000000dfff not found', 'an unknown pair is refused');
select is((select count(*)::int from audit_log where action = 'memory.resolve'
           and target = '00000000-0000-0000-0000-00000000d001' and details::text not like '%mr probe%'
           and details::text not like '%A was right%'), 1, 'resolve is audited without memory text');

-- Resolving the second conflict: A keeps nothing open, so it is active.
select memory_resolve('00000000-0000-0000-0000-00000000d002', '00000000-0000-0000-0000-00000000c001', null, 'owner');
select is((select status from memories where id = '00000000-0000-0000-0000-00000000c001'), 'active',
  'kept is active when no other open conflict names it');

-- Near duplicates.
select pg_temp.memory_put(to_jsonb(v)) from (values
  ('00000000-0000-0000-0000-00000000e001', 'mr dup old', 'inference', 'owner', 'active', now() - interval '1 hours', pg_temp.vec(1, 0), null, null),
  ('00000000-0000-0000-0000-00000000e002', 'mr dup new', 'inference', 'owner', 'active', now(), pg_temp.vec(1, 0.1), null, null),
  ('00000000-0000-0000-0000-00000000e003', 'mr dup other writer', 'inference', 'agent:x', 'active', now(), pg_temp.vec(1, 0.12), null, null),
  ('00000000-0000-0000-0000-00000000e004', 'mr other status', 'external_info', 'owner', 'active', now(), pg_temp.vec(1, 0.02), null, null),
  ('00000000-0000-0000-0000-00000000e005', 'mr far away', 'inference', 'owner', 'active', now(), pg_temp.vec(0, 1), null, null)) v(id, content, epistemic_status, writer, status, created_at, embedding, valid_from, valid_to);

select is(memory_near_duplicate('00000000-0000-0000-0000-00000000e005', 0.95), null, 'a distant memory has no duplicate');
select is(memory_near_duplicate('00000000-0000-0000-0000-00000000e004', 0.95), null, 'different status is not a duplicate');
select is(memory_near_duplicate('00000000-0000-0000-0000-00000000e003', 0.95), '00000000-0000-0000-0000-00000000e002'::uuid,
  'the nearest same-status memory is returned');
select is((select count(*)::int from memories where id in ('00000000-0000-0000-0000-00000000e001',
  '00000000-0000-0000-0000-00000000e002') and status = 'active')
  + (select count(*)::int from contradictions where kind = 'duplicate'
     and memory_a = '00000000-0000-0000-0000-00000000e003'), 4,
  'near duplicate other writer only marks (both stay active, two pairs recorded)');
update memory_facts set status = 'superseded' where id = '00000000-0000-0000-0000-00000000e003';
select memory_near_duplicate('00000000-0000-0000-0000-00000000e002', 0.95);
select is((select status || ' ' || superseded_by::text from memories where id = '00000000-0000-0000-0000-00000000e001'),
  'superseded 00000000-0000-0000-0000-00000000e002', 'near duplicate same writer supersedes older');

-- Dates: the same words about two days are two memories; with one day unknown the owner decides.
select pg_temp.memory_put(to_jsonb(v)) from (values
  ('00000000-0000-0000-0000-00000000e011', 'mr visit', 'inference', 'owner', 'active', now() - interval '1 hours', pg_temp.vec(-1, 0), '2026-03-01T00:00:00Z'::timestamptz),
  ('00000000-0000-0000-0000-00000000e012', 'mr visit again', 'inference', 'owner', 'active', now(), pg_temp.vec(-1, 0.05), '2026-06-01T00:00:00Z'),
  ('00000000-0000-0000-0000-00000000e013', 'mr call', 'inference', 'owner', 'active', now() - interval '1 hours', pg_temp.vec(0, -1), '2026-03-01T00:00:00Z'),
  ('00000000-0000-0000-0000-00000000e014', 'mr call again', 'inference', 'owner', 'active', now(), pg_temp.vec(0.05, -1), null)) v(id, content, epistemic_status, writer, status, created_at, embedding, occurred_at);
select is(memory_near_duplicate('00000000-0000-0000-0000-00000000e012', 0.95), null, 'two known, different dates are no duplicate');
select is((select count(*)::int from memories where status = 'active' and id in
  ('00000000-0000-0000-0000-00000000e011', '00000000-0000-0000-0000-00000000e012')), 2, 'both dated memories stay active');
select is(memory_near_duplicate('00000000-0000-0000-0000-00000000e014', 0.95), '00000000-0000-0000-0000-00000000e013'::uuid,
  'one unknown date is still a candidate');
select is((select count(*)::int from memories where status = 'active' and id in
  ('00000000-0000-0000-0000-00000000e013', '00000000-0000-0000-0000-00000000e014'))
  + (select count(*)::int from contradictions where kind = 'duplicate' and resolved_at is null
     and memory_a = '00000000-0000-0000-0000-00000000e014'), 3, 'one unknown date leaves an open pair for the owner');

-- Chunks and derived memories are never checked.
insert into documents (id, title, writer) values ('00000000-0000-0000-0000-00000000f001', 'mr doc', 'owner');
select pg_temp.memory_put(to_jsonb(v)) from (values
  ('00000000-0000-0000-0000-00000000e006', 'mr chunk', 'inference', 'owner', 'active', pg_temp.vec(1, 0.1), '00000000-0000-0000-0000-00000000f001', 0)) v(id, content, epistemic_status, writer, status, embedding, document_id, seq);
select is(memory_near_duplicate('00000000-0000-0000-0000-00000000e006', 0.95), null, 'a chunk is never checked');

-- The bundle's contradictions carry both memory ids.
insert into contradictions (id, memory_a, memory_b, kind, reason) values
  ('00000000-0000-0000-0000-00000000d003', '00000000-0000-0000-0000-00000000c003', '00000000-0000-0000-0000-00000000c004', 'conflict', 'mr bundle');
select is((select (c->>'a_id') || ' ' || (c->>'b_id')
           from jsonb_array_elements(memory_bundle('{"facts": 0, "episodes": 0, "days": 1, "entities": 0, "contradictions": 50}')->'contradictions') c
           where c->>'id' = '00000000-0000-0000-0000-00000000d003'),
  '00000000-0000-0000-0000-00000000c003 00000000-0000-0000-0000-00000000c004', 'bundle contradictions carry ids');

-- C1: a client cannot supersede the owner's memory or a confirmed fact; the owner can.
select pg_temp.memory_put(to_jsonb(v)) from (values
  ('00000000-0000-0000-0000-00000000a001', 'mr owner fact', 'confirmed_fact', 'owner'),
  ('00000000-0000-0000-0000-00000000a002', 'mr client claim', 'inference', 'client:x'),
  ('00000000-0000-0000-0000-00000000a003', 'mr owner note', 'inference', 'owner'),
  ('00000000-0000-0000-0000-00000000a004', 'mr agent claim', 'inference', 'agent:y')) v(id, content, epistemic_status, writer);
insert into contradictions (id, memory_a, memory_b, kind, reason) values
  ('00000000-0000-0000-0000-00000000d101', '00000000-0000-0000-0000-00000000a002', '00000000-0000-0000-0000-00000000a001', 'conflict', 'mr c1'),
  ('00000000-0000-0000-0000-00000000d102', '00000000-0000-0000-0000-00000000a004', '00000000-0000-0000-0000-00000000a003', 'duplicate', 'mr c1b');
select throws_ok($$select memory_resolve('00000000-0000-0000-0000-00000000d101', '00000000-0000-0000-0000-00000000a002', null, 'client:x')$$,
  'only the owner can supersede the owner''s memory or a confirmed fact; keep memory 00000000-0000-0000-0000-00000000a001 and ask the owner to resolve pair 00000000-0000-0000-0000-00000000d101',
  'a client cannot supersede a confirmed fact');
select is((select status from memories where id = '00000000-0000-0000-0000-00000000a001'), 'active', 'nothing changed after the refusal');
select throws_ok($$select memory_resolve('00000000-0000-0000-0000-00000000d102', '00000000-0000-0000-0000-00000000a004', null, 'agent:y')$$,
  'only the owner can supersede the owner''s memory or a confirmed fact; keep memory 00000000-0000-0000-0000-00000000a003 and ask the owner to resolve pair 00000000-0000-0000-0000-00000000d102',
  'an agent cannot supersede the owner''s memory either');
-- Keeping the owner's side is allowed for a client; a duplicate pair resolves like a conflict.
select is((select memory_resolve('00000000-0000-0000-0000-00000000d102', '00000000-0000-0000-0000-00000000a003', null, 'agent:y')->>'superseded'),
  '00000000-0000-0000-0000-00000000a004', 'a duplicate pair resolves; an agent may keep the owner''s memory');

-- I2: a superseded memory cannot be kept.
select pg_temp.memory_put(to_jsonb(v)) from (values
  ('00000000-0000-0000-0000-00000000a005', 'mr gone', 'inference', 'owner', 'superseded', '00000000-0000-0000-0000-00000000a003'),
  ('00000000-0000-0000-0000-00000000a006', 'mr other', 'inference', 'owner', 'active', null)) v(id, content, epistemic_status, writer, status, superseded_by);
insert into contradictions (id, memory_a, memory_b, kind, reason) values
  ('00000000-0000-0000-0000-00000000d103', '00000000-0000-0000-0000-00000000a005', '00000000-0000-0000-0000-00000000a006', 'duplicate', 'mr i2');
select throws_ok($$select memory_resolve('00000000-0000-0000-0000-00000000d103', '00000000-0000-0000-0000-00000000a005', null, 'owner')$$,
  'memory 00000000-0000-0000-0000-00000000a005 is already superseded by 00000000-0000-0000-0000-00000000a003; keep a current memory',
  'keeping a superseded memory is refused');
select is((select status from memories where id = '00000000-0000-0000-0000-00000000a006'), 'active', 'nothing changed after the I2 refusal');

-- Derived memories are never checked; the automatic resolve is audited.
select pg_temp.memory_put(to_jsonb(v)) from (values
  ('00000000-0000-0000-0000-00000000e007', 'mr derived', 'inference', 'owner', 'active', pg_temp.vec(1, 0.1), '00000000-0000-0000-0000-00000000f001')) v(id, content, epistemic_status, writer, status, embedding, derived_from);
select is(memory_near_duplicate('00000000-0000-0000-0000-00000000e007', 0.95), null, 'a derived memory is never checked');
select ok(exists (select 1 from audit_log where action = 'memory.resolve' and details @> '{"auto": true}'),
  'the automatic supersede is audited');

select * from finish();
rollback;
