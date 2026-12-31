begin;
create extension if not exists pgtap with schema extensions;
select plan(7);
\ir memory_fixture.psql
select pg_temp.memory_put(jsonb_build_object('id', '00000000-0000-0000-0000-00000000f001', 'content', 'fencing test',
  'epistemic_status', 'inference', 'writer', 'owner', 'claimed_by', 'new-token', 'claimed_at', now()));
select is(memory_failed('00000000-0000-0000-0000-00000000f001', 'stale', 'old-token'), false,
          'an old worker cannot fail the new claim');
select is((select claimed_by from memories where id='00000000-0000-0000-0000-00000000f001'), 'new-token',
          'a stale failure cannot clear the new claim');
select is(memory_apply_extraction('{"memory":"00000000-0000-0000-0000-00000000f001","entities":[],"relations":[],"judgments":[]}',
                                 'old-token'), false, 'a stale extraction cannot apply');
update memory_processing set claimed_at = now() - interval '11 minutes' where claimed_by = 'new-token';
select is(memory_failed('00000000-0000-0000-0000-00000000f001', 'expired', 'new-token'), false,
          'an expired claim is not valid even before reassignment');
select is(worker_claim_renew('new-token'), 0, 'renewal cannot revive an expired claim');
update memory_processing set claimed_at = now() where claimed_by = 'new-token';
select is(memory_failed('00000000-0000-0000-0000-00000000f001', 'current', 'new-token'), true,
          'the current worker can report failure');
select is(has_function_privilege('service_role', '_document_failed(uuid, text)', 'execute'), false,
          'a worker cannot call the unfenced helper');
select * from finish();
rollback;
