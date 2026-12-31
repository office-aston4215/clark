begin;
create extension if not exists pgtap with schema extensions;
select plan(4);

select is((select array_agg(p.oid::regprocedure::text order by 1) from pg_proc p
           where p.pronamespace = 'public'::regnamespace
             and (has_function_privilege('anon', p.oid, 'execute')
                  or has_function_privilege('authenticated', p.oid, 'execute'))),
  null, 'no Clark function is executable by anon or authenticated');

create function pg_temp_new_function() returns int language sql as $$ select 1 $$;
select is(has_function_privilege('anon', 'pg_temp_new_function()', 'execute'), false,
  'a new function is not executable by anon');
select is(has_function_privilege('authenticated', 'pg_temp_new_function()', 'execute'), false,
  'nor by authenticated');
select is(has_function_privilege('service_role', 'pg_temp_new_function()', 'execute'), true,
  'the service role may call a new function without a grant line');

select * from finish();
rollback;
