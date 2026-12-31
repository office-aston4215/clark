begin;
create extension if not exists pgtap with schema extensions;
create extension if not exists dblink with schema extensions;
select plan(7);
\ir memory_fixture.psql

-- Probe memories are dated 2000, so a claim with a small limit takes them before any live row (the transaction is
-- rolled back; only the dblink block below commits, and it removes its row again).
select pg_temp.memory_put(to_jsonb(v)) from (values
  ('00000000-0000-0000-0000-00000000a001', 'claim probe one', 'inference', 'owner', '2000-01-02'),
  ('00000000-0000-0000-0000-00000000a002', 'claim probe two', 'inference', 'owner', '2000-01-03'),
  ('00000000-0000-0000-0000-00000000a003', 'claim probe three', 'inference', 'owner', '2000-01-04'),
  ('00000000-0000-0000-0000-00000000a004', 'claim probe four', 'inference', 'owner', '2000-01-05'),
  ('00000000-0000-0000-0000-00000000a005', 'claim probe five', 'inference', 'owner', '2000-01-06')) v(id, content, epistemic_status, writer, created_at);

-- 1. Neither claim returns the embedding column.
select pg_temp.memory_embed('00000000-0000-0000-0000-00000000a005',
  ('[' || array_to_string(array_fill(0.1::float8, array[1024]), ',') || ']')::extensions.vector);
select is(
  array[(select array_agg(k order by k) from jsonb_object_keys(
           (select to_jsonb(c) from memory_claim_embed('t', 1) c)) k)::text,
        (select array_agg(k order by k) from jsonb_object_keys(
           (select to_jsonb(c) from memory_claim_extract('t', 1) c)) k)::text],
  array['{content,id}',
        '{content,created_at,epistemic_status,id,occurred_at,valid_from,valid_to,writer}'],
  'a claim returns no embedding column');

-- 2. Two claimers never get the same row: another session commits a probe row, claims it and holds the lock; a
-- third blocks on that row, and when the first commits it must skip the row (its claim condition is rechecked).
-- dblink goes through the local stack's container name with its default password, as memory_test.sql does.
create temp table second_claim (n int);
do $do$
begin
  perform extensions.dblink_connect('a', 'host=supabase_db_clark-test port=5432 dbname=postgres user=postgres password=postgres');
  perform extensions.dblink_connect('b', 'host=supabase_db_clark-test port=5432 dbname=postgres user=postgres password=postgres');
  begin
    perform extensions.dblink_exec('a', $$with c as (insert into memory_content (id, content, writer, created_at, category, sensitivity)
        values ('00000000-0000-0000-0000-00000000a0f1', 'claim race probe', 'owner', '2000-01-01', 'uncategorized', 'normal') returning id),
      f as (insert into memory_facts (id, epistemic_status) select id, 'inference' from c)
      insert into memory_processing (item_id, stage) select id, s from c, (values ('embed'), ('extract')) x(s)$$);
    perform extensions.dblink_exec('a', 'begin');
    perform * from extensions.dblink('a', $$select id from memory_claim_embed('first', 1)$$) as t(id uuid);
    perform extensions.dblink_send_query('b', $$select id from memory_claim_embed('second', 1)$$);
    perform pg_sleep(0.5);  -- the second claim is waiting on the first's row lock
    perform extensions.dblink_exec('a', 'commit');
    insert into second_claim select count(*)::int from extensions.dblink_get_result('b') as t(id uuid)
      where id = '00000000-0000-0000-0000-00000000a0f1';
    perform extensions.dblink_exec('a', $$delete from memory_content where id = '00000000-0000-0000-0000-00000000a0f1'$$);
  exception when others then
    perform extensions.dblink_exec('a', 'rollback', false);
    perform extensions.dblink_exec('a', $$delete from memory_content where id = '00000000-0000-0000-0000-00000000a0f1'$$, false);
    perform extensions.dblink_disconnect('a');
    perform extensions.dblink_disconnect('b');
    raise;
  end;
  perform extensions.dblink_disconnect('a');
  perform extensions.dblink_disconnect('b');
end $do$;
select is((select n from second_claim), 0, 'two claimers never get the same row');

-- 3. A claim older than 10 minutes is free; a younger one is not.
update memory_processing set claimed_by = 'dead', claimed_at = now() - interval '11 minutes'
  where item_id = '00000000-0000-0000-0000-00000000a001' and stage = 'embed';
update memory_processing set claimed_by = 'live', claimed_at = now() - interval '9 minutes'
  where item_id = '00000000-0000-0000-0000-00000000a002' and stage = 'embed';
create temp table taken as select c.id from memory_claim_embed('new', 5) c;
select is(
  array[exists (select 1 from taken where id = '00000000-0000-0000-0000-00000000a001'),
        exists (select 1 from taken where id = '00000000-0000-0000-0000-00000000a002')],
  array[true, false], 'a claim older than 10 minutes is free');

-- 4. Backoff 30 60 120 ... capped at 3600 seconds; the claim is freed.
update memory_processing set claimed_by = 'p', claimed_at = now() where item_id = '00000000-0000-0000-0000-00000000a003' and stage = 'embed';
create temp table waits (n int, secs int);
do $$
begin
  for i in 1..9 loop
    update memory_processing set claimed_by = 'p', claimed_at = now()
      where item_id = '00000000-0000-0000-0000-00000000a003' and stage = 'embed';
    perform memory_failed('00000000-0000-0000-0000-00000000a003', 'boom ' || i, 'p');
    insert into waits select i, extract(epoch from retry_at - now())::int from memories
      where id = '00000000-0000-0000-0000-00000000a003';
  end loop;
end $$;
select is(
  array[(select array_agg(secs order by n) from waits)::text,
        (select (claimed_by is null and retry_tries = 9 and extract_problem = 'boom 9')::text
         from memories where id = '00000000-0000-0000-0000-00000000a003')],
  array['{30,60,120,240,480,960,1920,3600,3600}', 'true'], 'backoff 30 60 120 ... capped 3600');

-- 5. A retry clears the wait: the row is claimable again at once; null retries every row with a problem.
update memory_processing set claimed_by = 'p', claimed_at = now()
  where item_id = '00000000-0000-0000-0000-00000000a004' and stage = 'embed';
select memory_failed('00000000-0000-0000-0000-00000000a004', 'boom', 'p');
create temp table retried (step int, v text);
insert into retried select 1, count(*)::text from memory_claim_embed('r', 100)
  where id = '00000000-0000-0000-0000-00000000a004';
insert into retried select 2, memory_retry('00000000-0000-0000-0000-00000000a004')::text;
insert into retried select 3, (retry_at is null and retry_tries = 0)::text from memories
  where id = '00000000-0000-0000-0000-00000000a004';
insert into retried select 4, count(*)::text from memory_claim_embed('r', 100)
  where id = '00000000-0000-0000-0000-00000000a004';
insert into retried select 5, (memory_retry(null) > 0)::text;
select is((select array_agg(v order by step) from retried), array['0', '1', 'true', '1', 'true'],
  'retry clears the wait');

-- 6. memory_next_retry: the earliest wait of a row, or the end of a claim's 10 minutes.
update memory_processing set retry_at = now() + interval '1 hour', claimed_by = null
  where item_id = '00000000-0000-0000-0000-00000000a003' and stage = 'embed';
update memory_processing set retry_at = now() + interval '5 minutes', claimed_by = null
  where item_id = '00000000-0000-0000-0000-00000000a004' and stage = 'embed';
update memory_processing set claimed_by = 'p', claimed_at = now() where item_id = '00000000-0000-0000-0000-00000000a001' and stage = 'embed';
select ok(memory_next_retry() <= now() + interval '5 minutes' and memory_next_retry() is not null,
  'memory_next_retry is the earliest retry or claim end');

-- 7. A success clears the claim, the wait and the problem.
update memory_processing set claimed_by = 'p', claimed_at = now(), retry_tries = 3, retry_at = now() + interval '1 hour',
  problem = 'x' where item_id = '00000000-0000-0000-0000-00000000a005' and stage = 'extract';
select memory_apply_extraction('{"memory": "00000000-0000-0000-0000-00000000a005"}', 'p');
select is(
  (select (claimed_by is null and claimed_at is null and retry_tries = 0 and retry_at is null
           and extract_problem is null and extracted_at is not null)::text
   from memories where id = '00000000-0000-0000-0000-00000000a005'),
  'true', 'a success clears the claim, the wait and the problem');

select * from finish();
rollback;
