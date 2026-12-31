begin;
create extension if not exists pgtap with schema extensions;
create extension if not exists dblink with schema extensions;
select plan(1);
create temp table delivery_race_result(n int);
do $test$
begin
 perform extensions.dblink_connect('delivery_a','host=supabase_db_clark-test dbname=postgres user=postgres password=postgres');
 perform extensions.dblink_connect('delivery_b','host=supabase_db_clark-test dbname=postgres user=postgres password=postgres');
 begin
  perform extensions.dblink_exec('delivery_a',$$insert into messages(id,from_agent,label,body)
   select '00000000-0000-0000-0000-00000000dc01',id,'conversation','race' from agents where human_channel$$);
  perform extensions.dblink_exec('delivery_a','begin');
  perform extensions.dblink_exec('delivery_a',$$update message_delivery set cut=true
   where message_id='00000000-0000-0000-0000-00000000dc01'$$);
  perform extensions.dblink_send_query('delivery_b',$$update message_delivery set unheard=true
   where message_id='00000000-0000-0000-0000-00000000dc01' and not cut returning message_id$$);
  perform pg_sleep(0.3);
  perform extensions.dblink_exec('delivery_a','commit');
  insert into delivery_race_result select count(*)::int from extensions.dblink_get_result('delivery_b') as r(id uuid);
  perform extensions.dblink_exec('delivery_a',$$delete from message_content where id='00000000-0000-0000-0000-00000000dc01'$$);
 exception when others then
  perform extensions.dblink_exec('delivery_a','rollback',false);
  perform extensions.dblink_exec('delivery_a',$$delete from message_content where id='00000000-0000-0000-0000-00000000dc01'$$,false);
  perform extensions.dblink_disconnect('delivery_a');
  perform extensions.dblink_disconnect('delivery_b');
  raise;
 end;
 perform extensions.dblink_disconnect('delivery_a');
 perform extensions.dblink_disconnect('delivery_b');
end $test$;
select is((select n from delivery_race_result),0,'a competing cut invalidates the unheard predicate after the lock wait');
select * from finish();
rollback;
