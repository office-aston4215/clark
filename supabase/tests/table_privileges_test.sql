begin;
create extension if not exists pgtap with schema extensions;
select plan(5);

create table later_table (id bigint generated always as identity);
create view later_view as select id from later_table;

select is((select array_agg(distinct r || ' ' || p || ' ' || c.relname)
           from pg_class c, unnest(array['anon', 'authenticated']) r,
                unnest(array['select', 'insert', 'update', 'delete', 'truncate', 'references', 'trigger', 'maintain']) p
           where c.relnamespace = 'public'::regnamespace and c.relkind in ('r', 'p', 'v', 'm', 'f')
             and has_table_privilege(r, c.oid, p)),
  null, 'anon and authenticated hold no privilege on any table or view, a new one included');
select is((select array_agg(distinct r || ' ' || c.relname)
           from pg_class c, unnest(array['anon', 'authenticated']) r
           where c.relnamespace = 'public'::regnamespace and c.relkind = 'S'
             and has_sequence_privilege(r, c.oid, 'usage, select, update')),
  null, 'nor on any sequence');
select is((select array_agg(c.relname::text) from pg_class c
           where c.relnamespace = 'public'::regnamespace and c.relkind in ('r', 'p') and not c.relrowsecurity
             and c.relname <> 'later_table'),
  null, 'every table keeps row level security');
select is((select array_agg(c.relname::text) from pg_class c
           where c.relnamespace = 'public'::regnamespace and c.relkind in ('r', 'v')
             and not (has_table_privilege('service_role', c.oid, 'select')
                      and has_table_privilege('service_role', c.oid, 'insert'))),
  null, 'the service role keeps every table, a new one included');

set local role anon;
select throws_ok('select 1 from tasks', '42501', null, 'a read as anon is refused, not empty');
reset role;

select * from finish();
rollback;
