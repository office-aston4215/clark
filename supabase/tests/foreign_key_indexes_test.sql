begin;
create extension if not exists pgtap with schema extensions;
select plan(12);

select has_index('tasks', 'tasks_parent_idx', array['parent_id'], 'subtasks are found by parent');
select has_index('memory_facts', 'memory_facts_superseded_by_idx', array['superseded_by'], 'facts by superseding memory');
select has_index('memory_facts', 'memory_facts_derived_from_idx', array['derived_from'], 'facts by source document');
select has_index('message_content', 'message_content_item_idx', array['item_id'], 'messages by transcript item');
select has_index('message_delivery', 'message_delivery_call_idx', array['call_id'], 'deliveries by call');
select has_index('message_delivery', 'message_delivery_ladder_event_idx', array['ladder_event'], 'deliveries by ladder event');
select has_index('usage', 'usage_task_idx', array['task_id'], 'usage by task');
select has_index('usage', 'usage_session_idx', array['session_id'], 'usage by session');
select has_index('tool_calls', 'tool_calls_session_idx', array['session_id'], 'tool calls by session');
select has_index('segment_members', 'segment_members_item_idx', array['item_id'], 'segment memberships by transcript item');

insert into documents (title, uri, writer) values ('a', 'pgtap://one', 'owner'), ('b', null, 'owner'), ('c', null, 'owner');
select throws_ok($$insert into documents (title, uri, writer) values ('a2', 'pgtap://one', 'owner')$$,
  '23505', null, 'one document per uri and writer');
select lives_ok($$insert into documents (title, uri, writer) values ('a3', 'pgtap://one', 'agent:x')$$,
  'another writer may hold the same uri');

select * from finish();
rollback;
