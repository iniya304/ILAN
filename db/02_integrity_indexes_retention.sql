-- ILAN migration 0002: integrity constraints, junction tables, indexes, retention function.
-- Applies on top of 01_schema_rls.sql, with or without existing data.

------------------------------------------------------------------ A. NO DIVERGING DUPLICATES
-- family_links.member_role repeats profiles.role. Make the database prove they agree.
alter table public.profiles add constraint profiles_id_role_key unique (id, role);
alter table public.family_links
  add constraint family_links_member_role_fk
  foreign key (member_id, member_role) references public.profiles (id, role) on delete cascade;

-- parent_id must belong to a parent profile.
create function public.family_links_check_parent() returns trigger
language plpgsql set search_path = '' as $$
begin
  if not exists (select 1 from public.profiles where id = new.parent_id and role = 'parent') then
    raise exception 'parent_id must reference a parent profile';
  end if;
  return new;
end $$;
create trigger family_links_parent_ck before insert or update on public.family_links
for each row execute function public.family_links_check_parent();

-- events.child_id and quiz_attempts.child_id are kept on purpose (fast RLS, simple retention),
-- so a composite foreign key guarantees they always match the session's child.
alter table public.sessions add constraint sessions_id_child_key unique (id, child_id);

alter table public.events drop constraint events_session_id_fkey;
alter table public.events add constraint events_session_child_fk
  foreign key (session_id, child_id) references public.sessions (id, child_id) on delete cascade;

alter table public.quiz_attempts drop constraint quiz_attempts_session_id_fkey;
alter table public.quiz_attempts add constraint quiz_session_child_fk
  foreign key (session_id, child_id) references public.sessions (id, child_id)
  on delete set null (session_id);

------------------------------------------------------------------ B. VALIDATION RULES
alter table public.sessions add constraint sessions_time_order
  check (ended_at is null or ended_at >= started_at);
alter table public.sessions add constraint sessions_status_end
  check ((status = 'active') = (ended_at is null));

-- A note's file must live in its owner's folder (matches the storage policy) and be unique.
alter table public.notes add constraint notes_path_owner
  check (storage_path like child_id::text || '/%');
alter table public.notes add constraint notes_path_unique unique (storage_path);

------------------------------------------------------------------ C. TOPICS (many-to-many)
-- A topic appears in many sessions; a session covers many topics.
create table public.topics (
  id uuid primary key default gen_random_uuid(),
  child_id uuid not null references public.profiles(id) on delete cascade,
  name text not null check (char_length(name) between 1 and 120),
  created_at timestamptz not null default now(),
  unique (id, child_id)
);
create unique index topics_child_name_key on public.topics (child_id, lower(name));

create table public.session_topics (
  session_id uuid not null,
  topic_id uuid not null,
  child_id uuid not null,
  primary key (session_id, topic_id),
  foreign key (session_id, child_id) references public.sessions (id, child_id) on delete cascade,
  foreign key (topic_id, child_id) references public.topics (id, child_id) on delete cascade
);
create index session_topics_topic_idx on public.session_topics (topic_id);

alter table public.topics enable row level security;
alter table public.session_topics enable row level security;
grant select on public.topics, public.session_topics to authenticated;
create policy topics_select on public.topics for select to authenticated
using (public.can_view_child(child_id));
create policy session_topics_select on public.session_topics for select to authenticated
using (public.can_view_child(child_id));

------------------------------------------------------------------ D. INDEXES
-- Postgres does not index foreign keys automatically. Added for the queries ILAN actually runs.
create index sessions_child_started_idx on public.sessions (child_id, started_at desc);
create index events_session_idx on public.events (session_id);
create index events_created_brin on public.events using brin (created_at);  -- retention purge
create index quiz_child_created_idx on public.quiz_attempts (child_id, created_at desc);
create index quiz_session_idx on public.quiz_attempts (session_id);
create index notes_child_idx on public.notes (child_id, created_at desc);
create index exports_child_idx on public.export_jobs (child_id, created_at desc);
create index audit_child_created_idx on public.audit_log (child_id, created_at desc);

------------------------------------------------------------------ E. RETENTION (60 days)
create function public.purge_old_events(p_days int default 60) returns bigint
language plpgsql security definer set search_path = '' as $$
declare n bigint;
begin
  if p_days < 7 then raise exception 'retention window too short'; end if;
  delete from public.events where created_at < now() - make_interval(days => p_days);
  get diagnostics n = row_count;
  insert into public.audit_log (action, detail)
  values ('retention_purge', jsonb_build_object('table', 'events', 'days', p_days, 'rows_deleted', n));
  return n;
end $$;
revoke execute on function public.purge_old_events(int) from public, anon, authenticated;

-- Schedule once pg_cron is enabled (Dashboard -> Database -> Extensions). pg_cron runs in UTC,
-- so 21:30 UTC is 03:00 India time:
--   select cron.schedule('ilan-purge-events', '30 21 * * *', $$select public.purge_old_events(60)$$);
