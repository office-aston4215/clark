begin;
create extension if not exists pgtap with schema extensions;
select plan(3);

select ok((select system_prompt like 'You are Clark, %' from agents where human_channel), 'Core starts with its prompt');
select ok((select strpos(system_prompt, E'\r') = 0 from agents where human_channel), 'without carriage returns');
select is((select count(*)::int from agents where not human_channel and system_prompt like 'You are Clark, %'), 0,
  'no other Agent has it');

select * from finish();
rollback;
