-- supabase/tests/entity_edit_test.sql
begin;
create extension if not exists pgtap with schema extensions;
select plan(10);

insert into entities (id, name, type, aliases, embedding) values
  ('00000000-0000-0000-0000-0000000007e1', 'T-Ed Mina', 'person', '{"T-Ed MK"}', null),
  ('00000000-0000-0000-0000-0000000007e2', 'T-Ed Minsu', 'person', '{}', null),
  ('00000000-0000-0000-0000-0000000007e3', 'T-Ed Busan', 'place', '{}',
   (array[1::float8] || array_fill(0::float8, array[1023]))::extensions.vector),
  ('00000000-0000-0000-0000-0000000007e4', 'T-Ed Husk', 'person', '{}', null);
update entities set merged_into = '00000000-0000-0000-0000-0000000007e2'
where id = '00000000-0000-0000-0000-0000000007e4';

select entity_edit(jsonb_build_object('id', '00000000-0000-0000-0000-0000000007e1', 'name', 'T-Ed Mina Kim',
  'add_aliases', '["T-Ed M"]'::jsonb, 'remove_aliases', '["t-ed mk"]'::jsonb,
  'embedding', (select jsonb_agg(0.5) from generate_series(1, 1024))));
select is((select name || ' / ' || array_to_string(aliases, ',') from entities
           where id = '00000000-0000-0000-0000-0000000007e1'),
  'T-Ed Mina Kim / T-Ed Mina,T-Ed M', 'a rename keeps the old name as an alias; aliases are added and removed');
select ok((select embedding is not null from entities where id = '00000000-0000-0000-0000-0000000007e1'),
  'a rename stores the new name''s vector');

select entity_edit('{"id": "00000000-0000-0000-0000-0000000007e3", "type": "organization"}');
select is((select type || ' ' || (embedding is not null) from entities where id = '00000000-0000-0000-0000-0000000007e3'),
  'organization true', 'an edit that keeps the name keeps its vector');

select throws_like($$select entity_edit('{"id": "00000000-0000-0000-0000-0000000007e2", "add_aliases": ["t-ed mina kim"]}')$$,
  '%merge instead%', 'a name another entity of the same type has is refused');
select lives_ok($$select entity_edit('{"id": "00000000-0000-0000-0000-0000000007e3", "name": "T-Ed Mina Kim"}')$$,
  'the same name in another type is allowed');
select throws_like($$select entity_edit('{"id": "00000000-0000-0000-0000-0000000007e4", "name": "T-Ed Husk 2"}')$$,
  '%was merged into%', 'an entity merged away is refused');
select throws_like($$select entity_edit('{"id": "00000000-0000-0000-0000-0000000007ff", "name": "x"}')$$,
  '%not found%', 'an unknown entity is refused');
select is((select (details->'before'->>'name') || ' -> ' || (details->'after'->>'name') from audit_log
           where action = 'entity.edit' and target = '00000000-0000-0000-0000-0000000007e1'),
  'T-Ed Mina -> T-Ed Mina Kim', 'the edit is audited with before and after');

select throws_like($$select entity_edit('{"id": "00000000-0000-0000-0000-0000000007e2", "name": "T-ED MINA KIM"}')$$,
  '%merge instead%', 'a name another entity has in different case is refused');
select lives_ok($$select entity_edit('{"id": "00000000-0000-0000-0000-0000000007e2", "name": "T-Ed Minsu 2", "embedding": null}')$$,
  'a null embedding is the same as an absent one');

select * from finish();
rollback;
