begin;
create extension if not exists pgtap with schema extensions;
select plan(3);
\ir memory_fixture.psql

select pg_temp.memory_put(jsonb_build_object('id', id, 'content', c, 'epistemic_status', 'inference',
  'writer', 'owner', 'extract_problem', 'boom'))
from (values ('00000000-0000-0000-0000-00000000b001'::uuid, 'retry audit probe one'),
             ('00000000-0000-0000-0000-00000000b002'::uuid, 'retry audit probe two')) v(id, c);

select memory_retry('00000000-0000-0000-0000-00000000b001');
select is((select details::text from audit_log where action = 'memory.retry'
           and target = '00000000-0000-0000-0000-00000000b001'), '{"count": 1}', 'a retry of one memory is audited');

select memory_retry(null);
select ok(exists (select 1 from audit_log where action = 'memory.retry' and target = 'all'
                  and (details->>'count')::int >= 1), 'a retry of all is audited with its count');
select ok(not exists (select 1 from audit_log where action = 'memory.retry' and details::text like '%probe%'),
  'the audit row holds no memory text');

select * from finish();
rollback;
