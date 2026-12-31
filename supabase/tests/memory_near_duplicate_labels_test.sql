begin;
create extension if not exists pgtap with schema extensions;
select plan(5);
\ir memory_fixture.psql

-- Every pair gets one embedding of its own: near duplicates by cosine, whatever their words.
create function pg_temp.pair(axis int, a text, b text) returns void language sql as $$
  select pg_temp.memory_put(jsonb_build_object('content', v.content, 'epistemic_status', 'inference', 'writer', 'agent:x',
    'created_at', now() - v.age, 'embedding',
    '[' || (select string_agg(case when i = axis then '1' else '0' end, ',') from generate_series(1, 1024) i) || ']'))
  from (values (a, interval '1 hour'), (b, interval '0')) v(content, age);
  select memory_near_duplicate((select id from memory_content where content = b), 0.95);
$$;
create function pg_temp.outcome(a text, b text) returns text language sql as $$
  select (select status from memories where content = a) || ' / ' || (select status from memories where content = b)
    || ' / ' || (select count(*) from contradictions c join memory_content m on m.id in (c.memory_a, c.memory_b)
                 where m.content = b and c.kind = 'duplicate' and c.resolved_at is null)
$$;

select pg_temp.pair(1, 'ndl 서버 A의 백업은 매일 새벽 3시에 돈다.', 'ndl 서버 B의 백업은 매일 새벽 3시에 돈다.');
select is(pg_temp.outcome('ndl 서버 A의 백업은 매일 새벽 3시에 돈다.', 'ndl 서버 B의 백업은 매일 새벽 3시에 돈다.'),
  'active / active / 1', 'two servers are two facts: both stay and the pair waits in Review');
select pg_temp.pair(2, 'ndl 회의는 3시, 5명이다.', 'ndl 회의는 5시, 3명이다.');
select is(pg_temp.outcome('ndl 회의는 3시, 5명이다.', 'ndl 회의는 5시, 3명이다.'), 'active / active / 1',
  'the same numbers in other places are another fact');
select pg_temp.pair(3, 'ndl 서버 A의 백업은 4시에 돈다.', 'ndl 서버 A의 백업은 4시에 돌아요.');
select is(pg_temp.outcome('ndl 서버 A의 백업은 4시에 돈다.', 'ndl 서버 A의 백업은 4시에 돌아요.'), 'superseded / active / 0',
  'the same fact in other words still replaces the older one');
select pg_temp.pair(4, 'ndl 커피를 좋아한다.', 'ndl 커피를 좋아해요.');
select is(pg_temp.outcome('ndl 커피를 좋아한다.', 'ndl 커피를 좋아해요.'), 'superseded / active / 0',
  'so do two sentences without a label');
select is(has_function_privilege('anon', 'memory_labels(text)', 'execute'), false, 'the helper is not anon''s');

select * from finish();
rollback;
