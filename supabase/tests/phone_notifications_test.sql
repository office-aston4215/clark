begin;
create extension if not exists pgtap with schema extensions;
select plan(5);

insert into devices (id, name, platform) values ('00000000-0000-0000-0000-0000000000a1', 'pgtap phone', 'android');
insert into phone_notifications (device_id, key, package, app, title, text, can_reply, posted_at, received_at) values
  ('00000000-0000-0000-0000-0000000000a1', 'old', 'p', 'a', 't', 'x', false, now() - interval '4 days', now() - interval '4 days'),
  ('00000000-0000-0000-0000-0000000000a1', 'new', 'p', 'a', 't', 'x', false, now() - interval '2 days', now() - interval '2 days'),
  ('00000000-0000-0000-0000-0000000000a1', 'ahead', 'p', 'a', 't', 'x', false, now() + interval '30 days', now() - interval '5 days');

select ok(phone_notifications_prune(3) >= 2, 'rows received more than 3 days ago are deleted');
select is((select count(*)::int from phone_notifications where key = 'ahead'), 0, 'a phone clock set ahead keeps nothing');
select is((select array_agg(key) from phone_notifications
           where device_id = '00000000-0000-0000-0000-0000000000a1'), array['new'], 'the newer row stays');
select is(phone_notifications_prune(3), 0, 'a second prune deletes nothing');

insert into agents (id, slug, name) values ('00000000-0000-0000-0000-00000000000a', 'a', 'A');
select lives_ok(
  $$insert into triggers (agent_id, kind, spec) values
    ('00000000-0000-0000-0000-00000000000a', 'notification', '{"app": "*"}')$$,
  'the notification kind is accepted');

select * from finish();
rollback;
