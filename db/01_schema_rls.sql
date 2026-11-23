-- ILAN security baseline: schema + Row Level Security (Supabase Postgres)
-- Principle: default deny. Browser clients get SELECT where needed; the only client
-- writes allowed are parent->study_settings and child->notes. Everything else is
-- written by the FastAPI backend (service role), which must do its own authorization.

------------------------------------------------------------------ 1. TABLES
create table public.profiles (
  id uuid primary key references auth.users(id) on delete cascade,
  role text not null check (role in ('parent','sibling_viewer','child')),
  display_name text check (char_length(display_name) <= 60),
  created_at timestamptz not null default now()
);

create table public.family_links (
  parent_id uuid not null references public.profiles(id) on delete cascade,
  member_id uuid not null references public.profiles(id) on delete cascade,
  member_role text not null check (member_role in ('child','sibling_viewer')),
  created_at timestamptz not null default now(),
  primary key (parent_id, member_id),
  check (parent_id <> member_id)
);
create index on public.family_links (member_id);

create table public.study_settings (
  child_id uuid primary key references public.profiles(id) on delete cascade,
  duration_minutes int not null check (duration_minutes between 5 and 480),
  updated_by uuid,
  updated_at timestamptz not null default now()
);

create table public.sessions (
  id uuid primary key default gen_random_uuid(),
  child_id uuid not null references public.profiles(id) on delete cascade,
  planned_minutes int not null check (planned_minutes between 5 and 480),
  started_at timestamptz not null default now(),
  ended_at timestamptz,
  violation_count int not null default 0 check (violation_count >= 0),
  status text not null default 'active' check (status in ('active','completed','abandoned'))
);
create unique index one_active_session_per_child on public.sessions (child_id) where status = 'active';

create table public.events (
  id bigint generated always as identity primary key,
  child_id uuid not null references public.profiles(id) on delete cascade,
  session_id uuid not null references public.sessions(id) on delete cascade,
  type text not null check (type in ('tab_change','violation','heartbeat','paste','quiz_answer_meta')),
  payload jsonb not null default '{}' check (pg_column_size(payload) <= 8192),
  created_at timestamptz not null default now()
);
create index on public.events (child_id, created_at);

create table public.quiz_attempts (
  id uuid primary key default gen_random_uuid(),
  child_id uuid not null references public.profiles(id) on delete cascade,
  session_id uuid references public.sessions(id) on delete set null,
  score numeric(5,2) check (score between 0 and 100),
  rubric jsonb,
  authenticity jsonb,
  created_at timestamptz not null default now()
);

create table public.notes (
  id uuid primary key default gen_random_uuid(),
  child_id uuid not null references public.profiles(id) on delete cascade,
  filename text not null check (char_length(filename) <= 100),
  storage_path text not null,
  created_at timestamptz not null default now()
);

create table public.export_jobs (
  id uuid primary key default gen_random_uuid(),
  child_id uuid not null references public.profiles(id) on delete cascade,
  requested_by uuid not null,
  status text not null default 'queued' check (status in ('queued','running','done','failed','expired')),
  created_at timestamptz not null default now(),
  expires_at timestamptz
);

-- No foreign keys on purpose: audit rows must survive account deletion.
create table public.audit_log (
  id bigint generated always as identity primary key,
  actor_id uuid,
  child_id uuid,
  action text not null,
  detail jsonb not null default '{}',
  created_at timestamptz not null default now()
);

------------------------------------------------------------------ 2. HELPER FUNCTIONS
create function public.is_parent_of(p_child uuid) returns boolean
language sql stable security definer set search_path = '' as $$
  select exists (select 1 from public.family_links
                 where parent_id = (select auth.uid())
                   and member_id = p_child and member_role = 'child');
$$;

create function public.is_viewer_of(p_child uuid) returns boolean
language sql stable security definer set search_path = '' as $$
  select exists (select 1 from public.family_links v
                 join public.family_links c on c.parent_id = v.parent_id
                 where v.member_id = (select auth.uid()) and v.member_role = 'sibling_viewer'
                   and c.member_id = p_child and c.member_role = 'child');
$$;

create function public.can_view_child(p_child uuid) returns boolean
language sql stable security definer set search_path = '' as $$
  select p_child = (select auth.uid())
      or public.is_parent_of(p_child)
      or public.is_viewer_of(p_child);
$$;

revoke execute on function public.is_parent_of(uuid), public.is_viewer_of(uuid),
  public.can_view_child(uuid) from public, anon;
grant execute on function public.is_parent_of(uuid), public.is_viewer_of(uuid),
  public.can_view_child(uuid) to authenticated;

------------------------------------------------------------------ 3. PROFILE CREATION
-- Role comes from app_metadata (only the service role can set it), NEVER from
-- user_metadata (users can edit that themselves). Open signup => 'parent'.
-- Child / sibling accounts are created by the backend with the admin API.
create function public.handle_new_user() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  insert into public.profiles (id, role)
  values (new.id, coalesce(new.raw_app_meta_data ->> 'role', 'parent'));
  return new;
end $$;
revoke execute on function public.handle_new_user() from public, anon, authenticated;

create trigger on_auth_user_created after insert on auth.users
for each row execute function public.handle_new_user();

------------------------------------------------------------------ 4. TRIGGERS
create function public.audit_log_immutable() returns trigger language plpgsql as $$
begin raise exception 'audit_log is append-only'; end $$;
create trigger audit_log_no_change before update or delete on public.audit_log
for each row execute function public.audit_log_immutable();

create function public.settings_touch() returns trigger language plpgsql set search_path = '' as $$
begin new.updated_by := auth.uid(); new.updated_at := now(); return new; end $$;
create trigger settings_touch_trg before insert or update on public.study_settings
for each row execute function public.settings_touch();

create function public.settings_audit() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  insert into public.audit_log (actor_id, child_id, action, detail)
  values (auth.uid(), new.child_id, 'settings_changed',
          jsonb_build_object('duration_minutes', new.duration_minutes));
  return new;
end $$;
revoke execute on function public.settings_audit() from public, anon, authenticated;
create trigger settings_audit_trg after insert or update on public.study_settings
for each row execute function public.settings_audit();

------------------------------------------------------------------ 5. LOCK DOWN PRIVILEGES
revoke all on all tables in schema public from anon, authenticated;
alter default privileges in schema public revoke all on tables from anon, authenticated;

grant select on public.profiles, public.family_links, public.sessions, public.events,
  public.quiz_attempts, public.export_jobs, public.audit_log to authenticated;
grant select, insert, update on public.study_settings to authenticated;
grant select, insert, delete on public.notes to authenticated;

------------------------------------------------------------------ 6. ROW LEVEL SECURITY
alter table public.profiles       enable row level security;
alter table public.family_links   enable row level security;
alter table public.study_settings enable row level security;
alter table public.sessions       enable row level security;
alter table public.events         enable row level security;
alter table public.quiz_attempts  enable row level security;
alter table public.notes          enable row level security;
alter table public.export_jobs    enable row level security;
alter table public.audit_log      enable row level security;

create policy profiles_select on public.profiles for select to authenticated
using (id = (select auth.uid())
       or exists (select 1 from public.family_links l
                  where l.parent_id = (select auth.uid()) and l.member_id = profiles.id)
       or public.is_viewer_of(id));

create policy links_select on public.family_links for select to authenticated
using (parent_id = (select auth.uid()) or member_id = (select auth.uid()));

-- Duration: anyone in the family can read; ONLY the parent can write (enforced in the DB).
create policy settings_select on public.study_settings for select to authenticated
using (public.can_view_child(child_id));
create policy settings_insert on public.study_settings for insert to authenticated
with check (public.is_parent_of(child_id));
create policy settings_update on public.study_settings for update to authenticated
using (public.is_parent_of(child_id)) with check (public.is_parent_of(child_id));

create policy sessions_select on public.sessions for select to authenticated
using (public.can_view_child(child_id));
create policy events_select on public.events for select to authenticated
using (public.can_view_child(child_id));
create policy quiz_select on public.quiz_attempts for select to authenticated
using (public.can_view_child(child_id));

create policy notes_select on public.notes for select to authenticated
using (public.can_view_child(child_id));
create policy notes_insert on public.notes for insert to authenticated
with check (child_id = (select auth.uid())
            and exists (select 1 from public.profiles p
                        where p.id = (select auth.uid()) and p.role = 'child'));
create policy notes_delete on public.notes for delete to authenticated
using (public.is_parent_of(child_id));

-- Exports and audit trail: parent only.
create policy exports_select on public.export_jobs for select to authenticated
using (public.is_parent_of(child_id));
create policy audit_select on public.audit_log for select to authenticated
using (child_id is not null and public.is_parent_of(child_id));

------------------------------------------------------------------ 7. STORAGE (private bucket 'notes')
-- Create the bucket in the dashboard with public = OFF, a file size limit, and
-- allowed MIME types (application/pdf, text/plain, text/markdown).
-- Files must be stored at  <child_uuid>/<filename>.
create policy notes_objects_insert on storage.objects for insert to authenticated
with check (bucket_id = 'notes'
            and (storage.foldername(name))[1] = (select auth.uid())::text);

-- Uses a security-definer helper: a plain subquery on family_links would run under RLS, and
-- a sibling viewer is not allowed to see the parent->child link row, so it would match nothing.
-- The regex guard makes the uuid cast safe for any folder name.
create function public.can_view_child_folder(p_folder text) returns boolean
language sql stable security definer set search_path = '' as $$
  select case
    when lower(p_folder) ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    then public.can_view_child(p_folder::uuid)
    else false
  end;
$$;
revoke execute on function public.can_view_child_folder(text) from public, anon;
grant execute on function public.can_view_child_folder(text) to authenticated;

create policy notes_objects_select on storage.objects for select to authenticated
using (bucket_id = 'notes' and public.can_view_child_folder((storage.foldername(name))[1]));
