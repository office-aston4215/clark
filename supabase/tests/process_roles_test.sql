-- The roles per kind of process: exactly what each may do. A new privilege is added here on purpose.
begin;
create extension if not exists pgtap with schema extensions;
select plan(49);

-- "table privilege", and "table.column privilege" where the role has it on some columns only
create function pg_temp.tables_of(r text, p text) returns text language sql as $$
  select string_agg(c.relname, ' ' order by c.relname) from pg_class c
  where c.relnamespace = 'public'::regnamespace and c.relkind in ('r', 'p', 'v', 'm', 'f')
    and has_table_privilege(r, c.oid, p) $$;
create function pg_temp.columns_of(r text) returns text language sql as $$
  select string_agg(c.relname || '.' || a.attname || ' ' || p, ', ' order by c.relname, p, a.attname)
  from pg_class c join pg_attribute a on a.attrelid = c.oid and a.attnum > 0 and not a.attisdropped,
       unnest(array['select', 'insert', 'update']) p
  where c.relnamespace = 'public'::regnamespace and c.relkind in ('r', 'p', 'v', 'm', 'f')
    and has_column_privilege(r, c.oid, a.attnum, p) and not has_table_privilege(r, c.oid, p) $$;
create function pg_temp.functions_of(r text) returns text language sql as $$
  select string_agg(p.proname, ' ' order by p.proname) from pg_proc p
  where p.pronamespace = 'public'::regnamespace and has_function_privilege(r, p.oid, 'execute') $$;

select is(pg_temp.tables_of('clark_mcp_host', 'select'), 'heartbeats mcp_servers settings', 'mcp-host reads');
select is(pg_temp.tables_of('clark_mcp_host', 'insert'), 'heartbeats', 'mcp-host inserts');
select is(pg_temp.tables_of('clark_mcp_host', 'update'), 'heartbeats', 'mcp-host updates');
select is(pg_temp.columns_of('clark_mcp_host'), null, 'mcp-host has no single column');
select is(pg_temp.functions_of('clark_mcp_host'), 'db_now', 'mcp-host calls');

select is(pg_temp.tables_of('clark_screen', 'select'),
  'agent_routes agents heartbeats message_content message_delivery messages system_state', 'screen reads');
select is(pg_temp.tables_of('clark_screen', 'insert'), 'heartbeats message_content message_delivery messages',
  'screen inserts');
select is(pg_temp.tables_of('clark_screen', 'update'), 'heartbeats', 'screen updates');
select is(pg_temp.columns_of('clark_screen'),
  'tasks.id select, tasks.origin_message_id select, tasks.state select', 'screen: single columns');
select is(pg_temp.functions_of('clark_screen'), 'agent_above agent_reaches agent_superior db_now device_stop',
  'screen calls');

select is(pg_temp.tables_of('clark_agent', 'select'),
  'agent_groups agent_routes agents api_keys approvals calls conversations credentials device_recipes device_sessions '
  'devices events health_samples heartbeats key_budgets key_usage key_windows mcp_servers message_content '
  'message_delivery message_spans messages model_limits model_prices phone_notifications segment_members '
  'session_segments sessions settings system_state tasks tool_calls transcript_items triggers usage', 'an Agent reads');
select is(pg_temp.tables_of('clark_agent', 'insert'),
  'device_recipes device_sessions events heartbeats key_usage key_windows message_content message_delivery '
  'message_spans messages model_limits segment_members session_segments sessions tasks tool_calls transcript_items '
  'triggers usage', 'an Agent inserts');
select is(pg_temp.tables_of('clark_agent', 'update'),
  'device_recipes device_sessions events heartbeats key_windows message_spans model_limits sessions tasks tool_calls '
  'transcript_items triggers', 'an Agent updates');
select is(pg_temp.tables_of('clark_agent', 'delete'), 'device_recipes message_spans triggers', 'an Agent deletes');
select is(pg_temp.columns_of('clark_agent'),
  'api_keys.broken update, approvals.agent_id insert, approvals.args insert, approvals.session_id insert, '
  'approvals.summary insert, approvals.task_id insert, approvals.tool insert, approvals.executed_at update, '
  'approvals.outcome update, approvals.reported_at update, approvals.state update, mcp_servers.tool_pins update, '
  'message_content.body update, message_content.item_id update, message_content.item_offset update, '
  'message_content.streaming update, message_delivery.cut update, message_delivery.unheard update',
  'an Agent: single columns');
select is(pg_temp.functions_of('clark_agent'),
  'agent_above agent_reaches agent_superior agent_wake approval_take audit_write db_now device_hold errors_waiting '
  'event_fail key_spent memory_bundle segment_items segment_replace span_cut span_finish task_beat task_cancel '
  'task_close task_finish task_release task_split task_unwait task_wait tasks_claim tasks_open '
  'trigger_cursor_store work_report',
  'an Agent calls');

-- Core: an Agent's, and this
create function pg_temp.more(core text, agent text) returns text language sql as $$
  select string_agg(w, ' ' order by w) from (
    select unnest(string_to_array(core, ' ')) except select unnest(string_to_array(agent, ' '))) x(w) $$;
select is(pg_temp.more(pg_temp.tables_of('clark_core', 'select'), pg_temp.tables_of('clark_agent', 'select')), null,
  'Core reads no more');
select is(pg_temp.more(pg_temp.tables_of('clark_core', 'insert'), pg_temp.tables_of('clark_agent', 'insert')),
  'agent_routes calls', 'Core inserts more');
select is(pg_temp.more(pg_temp.tables_of('clark_core', 'update'), pg_temp.tables_of('clark_agent', 'update')),
  'agent_routes calls', 'Core updates more');
select is(pg_temp.more(pg_temp.tables_of('clark_core', 'delete'), pg_temp.tables_of('clark_agent', 'delete')),
  'agent_routes', 'Core deletes more');
select is(replace(pg_temp.columns_of('clark_core'),
    'message_delivery.call_id update, message_delivery.cut update, message_delivery.ladder_state update',
    'message_delivery.cut update'), pg_temp.columns_of('clark_agent'), 'Core: two more columns');
select is(pg_temp.more(pg_temp.functions_of('clark_core'), pg_temp.functions_of('clark_agent')),
  'agent_define_core approval_decide_voice call_end_request call_finish call_start', 'Core calls more');

select is((select string_agg(r || ' ' || c.relname || ' ' || p, ', ')
           from pg_class c, unnest(array['clark_mcp_host', 'clark_screen', 'clark_agent', 'clark_core']) r,
                unnest(array['truncate', 'references', 'trigger', 'maintain']) p
           where c.relnamespace = 'public'::regnamespace and c.relkind in ('r', 'p') and has_table_privilege(r, c.oid, p)),
  null, 'no role truncates or puts a trigger on a table');
select is((select string_agg(rolname, ' ' order by rolname) from pg_roles
           where rolname like 'clark\_%' and rolbypassrls and not rolcanlogin and not rolsuper and not rolcreaterole
             and not rolcreatedb and pg_has_role('authenticator', oid, 'set')),
  'clark_agent clark_core clark_mcp_host clark_screen', 'the roles cannot sign in and are the API''s to take');
select is((select string_agg(r || ' in ' || m.rolname, ', ') from unnest(
             array['clark_mcp_host', 'clark_screen', 'clark_agent', 'clark_core']) r, pg_roles m
           where m.rolname <> r and pg_has_role(r, m.oid, 'member')), null, 'and are members of no other role');

-- Realtime says nothing when a role may not read a table it watches: the change does not come. Every `watch(...)`
-- each process reaches, by table (kernel/live.py).
select is((select string_agg(w.role || ' ' || w.tab, ', ') from (values
    ('clark_screen', 'system_state'),
    ('clark_agent', 'agents'), ('clark_agent', 'api_keys'), ('clark_agent', 'conversations'),
    ('clark_agent', 'device_sessions'), ('clark_agent', 'events'), ('clark_agent', 'mcp_servers'),
    ('clark_agent', 'message_content'), ('clark_agent', 'message_delivery'), ('clark_agent', 'system_state'),
    ('clark_agent', 'tasks'), ('clark_agent', 'triggers'),
    ('clark_core', 'agents'), ('clark_core', 'api_keys'), ('clark_core', 'conversations'),
    ('clark_core', 'device_sessions'), ('clark_core', 'events'), ('clark_core', 'mcp_servers'),
    ('clark_core', 'message_content'), ('clark_core', 'message_delivery'), ('clark_core', 'system_state'),
    ('clark_core', 'tasks'), ('clark_core', 'triggers')) w(role, tab)
  where not has_table_privilege(w.role, 'public.' || w.tab, 'select')
     or not exists (select 1 from pg_publication_tables p
                    where p.pubname = 'supabase_realtime' and p.schemaname = 'public' and p.tablename = w.tab)),
  null, 'each role may read every table its processes watch, and Realtime publishes it');

-- What the boundary is for. `tried` is the error code of a statement run as the role, or ok.
grant clark_agent, clark_core, clark_screen to postgres;
create function pg_temp.tried(r text, statement text) returns text language plpgsql as $$
begin
  execute format('set local role %I', r);
  begin
    execute statement;
  exception when others then
    reset role;
    return sqlstate;
  end;
  reset role;
  return 'ok';
end $$;
insert into agents (id, slug, name) values ('00000000-0000-0000-0000-0000000006d1', 'roles-a', 'A');
insert into tasks (id, agent_id, title) values
  ('00000000-0000-0000-0000-0000000006e1', '00000000-0000-0000-0000-0000000006d1', 't');
insert into approvals (id, agent_id, task_id, tool, summary) values
  ('00000000-0000-0000-0000-0000000006a1', '00000000-0000-0000-0000-0000000006d1',
   '00000000-0000-0000-0000-0000000006e1', 'bash', 'bash: x');

select is(pg_temp.tried('clark_agent', $$update approvals set state = 'approved'
  where id = '00000000-0000-0000-0000-0000000006a1'$$), '42501', 'an Agent does not approve its own request');
select is(pg_temp.tried('clark_agent', $$update approvals set state = 'executing'
  where id = '00000000-0000-0000-0000-0000000006a1'$$), '42501', 'nor runs it undecided');
select is(pg_temp.tried('clark_agent', $$insert into approvals (agent_id, task_id, tool, summary, state) values
  ('00000000-0000-0000-0000-0000000006d1', '00000000-0000-0000-0000-0000000006e1', 'bash', 'x', 'approved')$$),
  '42501', 'nor files one already approved');
select is(pg_temp.tried('clark_core', $$select approval_decide('00000000-0000-0000-0000-0000000006a1', true, 'cli')$$),
  '42501', 'Core has no decision of the owner''s');
select is(pg_temp.tried('clark_core', $$insert into messages (from_agent, to_agent, body, spoken) values
  (null, (select id from agents where human_channel), 'yes', true)$$), '42501', 'nor writes the owner''s spoken yes');
select is(pg_temp.tried('clark_agent', $$update agents set permissions = '{"bash": true}'$$), '42501',
  'an Agent does not change permissions');
select is(pg_temp.tried('clark_agent', $$insert into agent_routes select '00000000-0000-0000-0000-0000000006d1', id
  from agents where human_channel$$), '42501', 'nor routes');
select is(pg_temp.tried('clark_core', $$update settings set value = value$$), '42501', 'nor does Core set a setting');
select is(pg_temp.tried('clark_agent', $$select 1 from mem_clients$$), '42501', 'nor an Agent read memory''s clients');
select is(pg_temp.tried('clark_agent', $$insert into messages (from_agent, to_agent, body, kind) values
  ('00000000-0000-0000-0000-0000000006d1', (select id from agents where human_channel), 'x', 'error')$$), 'ok',
  'an Agent still reports to its superior');
select is(pg_temp.tried('clark_agent', $$select task_cancel('00000000-0000-0000-0000-0000000006e1', 'no')$$), 'ok',
  'and cancels a task it oversees, request and all');
select is((select state from approvals where id = '00000000-0000-0000-0000-0000000006a1'), 'denied',
  'the cancelled task''s request is denied');
select is(pg_temp.tried('clark_screen', $$select device_stop(true, now() + interval '9 years')$$), 'ok',
  'computer-use sets the stop');
select ok((select emergency_stop and greatest(stop_set_at, device_stop_at) <= now() from system_state where id = 1),
  'at no later time than now: a later clear is not stale');
select is(pg_temp.tried('clark_screen', $$select device_stop(false, now() + interval '1 second')$$), '42501',
  'and does not clear it');
select is(pg_temp.tried('clark_screen', $$select device_stop(null, now())$$), '42501', 'by no other word either');
select is((select emergency_stop from system_state where id = 1), true, 'the stop stands');

-- The owner's hold on a device: an Agent's key makes it longer, never shorter.
insert into devices (id, name, platform) values ('00000000-0000-4000-8000-0000000006f1', 'roles', 'android');
select device_hold('00000000-0000-4000-8000-0000000006f1', 180);
select is(pg_temp.tried('clark_agent', $$select device_hold('00000000-0000-4000-8000-0000000006f1', -60)$$), 'ok',
  'an Agent asks for a hold that has ended');
select is(pg_temp.tried('clark_core', $$select device_hold('00000000-0000-4000-8000-0000000006f1', 1)$$), 'ok',
  'and Core for a shorter one');
select is((select owner_until from devices where id = '00000000-0000-4000-8000-0000000006f1'),
  now() + interval '180 seconds', 'the owner''s hold stays');
select is(pg_temp.tried('clark_agent', $$select device_hold('00000000-0000-4000-8000-0000000006f1', 600)$$), 'ok',
  'an Agent asks for a longer one');
select is((select owner_until from devices where id = '00000000-0000-4000-8000-0000000006f1'),
  now() + interval '600 seconds', 'and gets it');
set local role service_role;
select device_hold('00000000-0000-4000-8000-0000000006f1', 60);
reset role;
select is((select owner_until from devices where id = '00000000-0000-4000-8000-0000000006f1'),
  now() + interval '60 seconds', 'the service key sets what it is given, as before');

select * from finish();
rollback;
