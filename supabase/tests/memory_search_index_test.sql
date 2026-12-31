begin;
create extension if not exists pgtap with schema extensions;
select plan(15);
\ir memory_fixture.psql

-- Task 3 of hardening plan 5 (R7-1, F7-4): each search leg reads its own index, every filter sits in the leg's where,
-- the vector leg returns its full candidate count under a filter, PPR is bounded by hops.
-- A probe vector: a pseudo-random direction per i (clustered vectors leave HNSW nodes unreachable).
create function pg_temp.ev(i int) returns extensions.vector language sql as $$
  select (array_agg(sin(i * 12.9898 + g * 78.233) order by g))::real[]::extensions.vector
  from generate_series(1, 1024) g $$;
create function pg_temp.ids(p jsonb) returns text[] language sql as $$
  select coalesce(array_agg(s->>'content' order by s->>'content'), '{}') from memory_search(p) s $$;

set local enable_seqscan = off;

-- An index scan inside the function shows in this transaction's scan counters (EXPLAIN cannot see into it).
select pg_temp.memory_put(to_jsonb(v)) from (select 'zqidx note ' || i, 'inference', 'agent:zqidx', pg_temp.ev(i) from generate_series(1, 20) i) v(content, epistemic_status, writer, embedding);
create temp table scans (k text primary key, n bigint);
insert into scans values ('vec', pg_stat_get_xact_numscans('memories_embedding_idx'::regclass)),
  ('fts', pg_stat_get_xact_numscans('memories_fts_idx'::regclass)),
  ('trgm', pg_stat_get_xact_numscans('memories_trgm_idx'::regclass));
do $$ begin
  perform memory_search(jsonb_build_object('query_text', 'zqidx', 'query_embedding', (pg_temp.ev(3))::text::jsonb));
end $$;
select cmp_ok(pg_stat_get_xact_numscans('memories_embedding_idx'::regclass), '>', (select n from scans where k = 'vec'),
  'vector leg uses memories_embedding_idx');
select cmp_ok(pg_stat_get_xact_numscans('memories_fts_idx'::regclass), '>', (select n from scans where k = 'fts'),
  'fulltext leg uses memories_fts_idx');
select cmp_ok(pg_stat_get_xact_numscans('memories_trgm_idx'::regclass), '>', (select n from scans where k = 'trgm'),
  'trigram leg uses memories_trgm_idx');

-- Filters.
select pg_temp.memory_put(to_jsonb(v)) from (values
  ('zqfilt alpha', 'inference', 'agent:core'),
  ('zqfilt beta', 'owner_statement', 'owner'),
  ('zqfilt gamma', 'external_info', 'agent:other'),
  ('zqfilt delta', 'external_info', 'client:zq')) v(content, epistemic_status, writer);
select is(pg_temp.ids('{"query_text": "zqfilt", "statuses": ["inference", "owner_statement"]}'),
  array['zqfilt alpha', 'zqfilt beta'], 'statuses filters');
select is(pg_temp.ids('{"query_text": "zqfilt", "writers": ["agent:"]}'),
  array['zqfilt alpha', 'zqfilt gamma'], 'writers prefix agent: matches');
select is(pg_temp.ids('{"query_text": "zqfilt", "writers": ["owner"]}'),
  array['zqfilt beta'], 'a writer without a trailing colon is exact (owner)');

-- Documents: a chunk next to a memory with the same word.
select memory_write('{"writer": "owner", "epistemic_status": "external_info",
  "document": {"title": "Zq doc", "uri": null, "chunks": [{"seq": 0, "content": "zqdocmode chunk text"}]}}');
select pg_temp.memory_put(to_jsonb(v)) from (values ('zqdocmode plain memory', 'inference', 'owner')) v(content, epistemic_status, writer);
select is(pg_temp.ids('{"query_text": "zqdocmode", "documents": "only"}'), array['zqdocmode chunk text'],
  'documents only returns chunks');
select is(pg_temp.ids('{"query_text": "zqdocmode", "documents": "exclude"}'), array['zqdocmode plain memory'],
  'documents exclude returns memories only');

-- PPR hops: Zqa -r- Zqb -r- Zqc -r- Zqd; the target memory hangs on Zqd, three relations from the query's entity.
insert into entities (id, name, type) values
  ('00000000-0000-0000-0000-0000000005a1', 'Zqalpha', 'project'), ('00000000-0000-0000-0000-0000000005a2', 'Zqbravo', 'person'),
  ('00000000-0000-0000-0000-0000000005a3', 'Zqcharlie', 'place'), ('00000000-0000-0000-0000-0000000005a4', 'Zqdelta', 'place');
select pg_temp.memory_put(to_jsonb(v)) from (values
  ('00000000-0000-0000-0000-0000000005c1', 'link one note', 'inference', 'owner'),
  ('00000000-0000-0000-0000-0000000005c2', 'link two note', 'inference', 'owner'),
  ('00000000-0000-0000-0000-0000000005c3', 'link three note', 'inference', 'owner'),
  ('00000000-0000-0000-0000-0000000005c4', 'the lighthouse keeper writes a log', 'inference', 'owner')) v(id, content, epistemic_status, writer);
insert into relations (subject_id, predicate, object_id, memory_id) values
  ('00000000-0000-0000-0000-0000000005a1', 'with', '00000000-0000-0000-0000-0000000005a2', '00000000-0000-0000-0000-0000000005c1'),
  ('00000000-0000-0000-0000-0000000005a2', 'with', '00000000-0000-0000-0000-0000000005a3', '00000000-0000-0000-0000-0000000005c2'),
  ('00000000-0000-0000-0000-0000000005a3', 'with', '00000000-0000-0000-0000-0000000005a4', '00000000-0000-0000-0000-0000000005c3');
insert into memory_entities (memory_id, entity_id) values
  ('00000000-0000-0000-0000-0000000005c4', '00000000-0000-0000-0000-0000000005a4');
select is((select (s->'ranks'->>'ppr') is not null from memory_search('{"query_text": "Zqalpha", "hops": 3}') s
           where s->>'id' = '00000000-0000-0000-0000-0000000005c4'), true, 'hops 3 reaches the entity three relations away');
select is(coalesce((select (s->'ranks'->>'ppr') is not null from memory_search('{"query_text": "Zqalpha"}') s
                    where s->>'id' = '00000000-0000-0000-0000-0000000005c4'), false), false,
  'hops defaults to 2: three relations away is outside the subgraph');
select is((select count(*)::int from memory_search('{"query_text": "Zqalpha", "hops": 0, "limit": 100}') s
           where s->'ranks' ? 'ppr'), 0, 'hops 0 has no ppr rank');

select is((select (s->'ranks'->>'ppr') is not null from memory_search('{"query_text": "Zqalpha", "hops": 1000000}') s
           where s->>'id' = '00000000-0000-0000-0000-0000000005c4'), true, 'a huge hops value walks the whole graph and stops');

-- Any mode: one of two words is enough; all (default) needs both.
select pg_temp.memory_put(to_jsonb(v)) from (values ('zqanyone only here', 'inference', 'owner')) v(content, epistemic_status, writer);
select is(array[(select (s->'ranks' ? 'fulltext') from memory_search('{"query_text": "zqanyone zqanytwo", "mode": "any"}') s
           where s->>'content' = 'zqanyone only here'),
          (select (s->'ranks' ? 'fulltext') from memory_search('{"query_text": "zqanyone zqanytwo"}') s
           where s->>'content' = 'zqanyone only here')],
  array[true, false], 'any mode finds one of two words by full text; all needs both');

-- Candidates: 150 memories, no leg cuts below the asked limit.
select pg_temp.memory_put(to_jsonb(v)) from (select 'zqbig note ' || i, 'inference', 'client:zqbig' from generate_series(1, 150) i) v(content, epistemic_status, writer);
select cmp_ok((select count(*)::int from memory_search('{"query_text": "zqbig", "limit": 200, "writers": ["client:zqbig"]}')),
  '>', 100, 'a 150-memory corpus returns more than 100 rows at limit 200');

-- A filter that keeps 120 of 150 embedded rows: the vector leg still returns its full candidate count.
select pg_temp.memory_put(to_jsonb(v)) from (select 'zqvec note ' || i, case when i <= 120 then 'inference' else 'external_info' end, 'client:zqvec', pg_temp.ev(i)
from generate_series(1, 150) i) v(content, epistemic_status, writer, embedding);
select is((select count(*)::int from memory_search(jsonb_build_object('query_text', '!!!', 'limit', 110,
             'query_embedding', (pg_temp.ev(5))::text::jsonb, 'statuses', jsonb_build_array('inference'),
             'writers', jsonb_build_array('client:zqvec'))) s where s->'ranks' ? 'vector'), 110,
  'a filtered vector leg returns its full candidate count');

select * from finish();
rollback;
