begin;
create extension if not exists pgtap with schema extensions;
select plan(6);

-- A new client gets read and write; the column default is what the consent page's grant gets.
insert into mem_clients (client_id, client_name) values ('t-rights-new', 'test');
select is((select rights from mem_clients where client_id = 't-rights-new'), '{read,write}'::text[],
  'rights default read write');
select is((select value from settings where key = 'mem.rate_per_minute'), '60'::jsonb, 'the rate limit is 60 a minute');

select throws_ok($$update mem_clients set rights = '{admin}' where client_id = 't-rights-new'$$, '23514', null,
  'rights check refuses admin');
select throws_ok($$update mem_clients set rights = '{}' where client_id = 't-rights-new'$$, '23514', null,
  'rights check refuses an empty set');

update mem_clients set rights = '{read}' where client_id = 't-rights-new';
select is((select details from audit_log where action = 'mem.client_rights' and target = 't-rights-new'),
  '{"old": ["read", "write"], "new": ["read"]}'::jsonb, 'a rights change is audited with old and new');
update mem_clients set client_name = 'renamed' where client_id = 't-rights-new';
select is((select count(*)::int from audit_log where action = 'mem.client_rights' and target = 't-rights-new'), 1,
  'another column changing writes no rights row');

select * from finish();
rollback;
