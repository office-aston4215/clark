begin;
create extension if not exists pgtap with schema extensions;
select plan(1);
select is((select value from settings where key = 'web.search_model'), '"gemini-3.8-flash"'::jsonb,
  'web_search model default');
select * from finish();
rollback;
