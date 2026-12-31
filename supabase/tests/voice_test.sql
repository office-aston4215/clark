begin;
create extension if not exists pgtap with schema extensions;
select plan(9);

insert into devices (id, name, platform) values ('00000000-0000-0000-0000-0000000000d1', 'Phone', 'android');
insert into conversations (device_id) values ('00000000-0000-0000-0000-0000000000d1');

select throws_ok(
  $$insert into conversations (device_id) values ('00000000-0000-0000-0000-0000000000d1')$$,
  '23505', null, 'second open conversation is refused');

select throws_ok(
  $$insert into messages (from_agent, to_agent, body, cut)
    values (null, (select id from agents where slug = 'core'), 'hi', true)$$,
  'P0001', 'cut and unheard are only allowed on core conversation messages', 'cut on an owner row is refused');

select throws_ok(
  $$insert into messages (from_agent, to_agent, body, label, spoken)
    values ((select id from agents where slug = 'core'), null, 'hi', 'conversation', true)$$,
  'P0001', 'spoken and device_id are only allowed on owner messages', 'spoken on a core row is refused');

select throws_ok(
  $$insert into messages (from_agent, to_agent, body, unheard)
    values (null, (select id from agents where slug = 'core'), 'hi', true)$$,
  'P0001', 'cut and unheard are only allowed on core conversation messages', 'unheard on an owner row is refused');

select throws_ok(
  $$insert into messages (from_agent, to_agent, body, label, cut)
    values ((select id from agents where slug = 'core'), null, 'hi', 'report', true)$$,
  'P0001', 'cut and unheard are only allowed on core conversation messages', 'cut on a core report row is refused');

select lives_ok(
  $$insert into messages (from_agent, to_agent, body, spoken, device_id)
    values (null, (select id from agents where slug = 'core'), 'hi', true, '00000000-0000-0000-0000-0000000000d1')$$,
  'an owner row may carry spoken and device_id');

select lives_ok(
  $$insert into messages (from_agent, to_agent, body, label, cut, unheard)
    values ((select id from agents where slug = 'core'), null, 'hi', 'conversation', true, true)$$,
  'a core conversation row may carry cut and unheard');

select is((select count(*) from settings where key in ('voice.stt', 'voice.tts')), 2::bigint,
  'voice settings are seeded');  -- the keys only: the owner changes the values

select col_is_null('conversations', 'opened_by', 'opened_by is nullable');

select * from finish();
rollback;
