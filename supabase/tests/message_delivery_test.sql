begin;
create extension if not exists pgtap with schema extensions;
select plan(3);
insert into messages(id,from_agent,body,label,priority)
select '00000000-0000-0000-0000-00000000f201',id,'delivery test','report','high' from agents where human_channel;
select is((select severity from message_content where id='00000000-0000-0000-0000-00000000f201'),
          'high', 'content severity is normalized');
select ok(exists(select 1 from message_delivery where message_id='00000000-0000-0000-0000-00000000f201'),
          'delivery state has a separate owner');
delete from message_content where id='00000000-0000-0000-0000-00000000f201';
select ok(not exists(select 1 from message_delivery where message_id='00000000-0000-0000-0000-00000000f201'),
          'delivery follows message deletion');
select * from finish();
rollback;
