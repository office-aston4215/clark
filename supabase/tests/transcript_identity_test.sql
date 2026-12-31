begin;
create extension if not exists pgtap with schema extensions;
select plan(3);
insert into sessions(id, agent_id, provider, model, state)
select '00000000-0000-0000-0000-00000000f101', id, 'test', 'test', 'open' from agents where human_channel;
insert into transcript_items(id, session_id, role, content)
values (990000001, '00000000-0000-0000-0000-00000000f101', 'assistant', '{"text":"same sentence. same sentence."}');
select segment_replace('00000000-0000-0000-0000-00000000f101', 'summary', null, array[990000001::bigint]);
select is((select count(*) from transcript_items where session_id='00000000-0000-0000-0000-00000000f101'),
          1::bigint, 'segment replacement does not copy transcript content');
select is((select id from segment_items('00000000-0000-0000-0000-00000000f101', 1)), 990000001::bigint,
          'the next segment references the canonical item');
update transcript_items set content='{"text":"delivered text"}' where id=990000001;
select is((select content->>'text' from segment_items('00000000-0000-0000-0000-00000000f101', 1)),
          'delivered text', 'a late delivery update is visible in every segment containing that item');
select * from finish();
rollback;
