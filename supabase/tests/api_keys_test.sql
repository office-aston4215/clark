begin;
create extension if not exists pgtap with schema extensions;
select plan(3);
select lives_ok($$insert into api_keys (provider, kind, label, priority) values ('openai', 'token', 'chatgpt', 900001)$$,
  'an openai key may be a ChatGPT token');
select lives_ok($$insert into api_keys (provider, kind, label, priority) values ('anthropic', 'token', 'sub', 900001)$$,
  'an anthropic key may still be a token');
select throws_ok($$insert into api_keys (provider, kind, label, priority) values ('google', 'token', 'g', 900001)$$,
  '23514', null, 'no other provider takes a token');
select * from finish();
rollback;
