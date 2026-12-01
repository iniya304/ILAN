-- Parent-managed block rules and durable alerts for violations and missed heartbeats.

create table public.site_rules (
  id uuid primary key default gen_random_uuid(),
  child_id uuid not null references public.profiles(id) on delete cascade,
  domain text not null
    check (domain = lower(domain) and domain ~ '^[a-z0-9-]+([.][a-z0-9-]+)+$'),
  created_at timestamptz not null default now(),
  unique (child_id, domain)
);

create table public.session_alerts (
  id uuid primary key default gen_random_uuid(),
  child_id uuid not null references public.profiles(id) on delete cascade,
  session_id uuid references public.sessions(id) on delete set null,
  alert_type text not null check (alert_type in ('violation_threshold', 'missed_heartbeat')),
  detail jsonb not null default '{}',
  created_at timestamptz not null default now(),
  resolved_at timestamptz,
  unique (session_id, alert_type)
);

create index site_rules_child_idx on public.site_rules (child_id);
create index session_alerts_child_idx on public.session_alerts (child_id, created_at desc);

alter table public.site_rules enable row level security;
alter table public.session_alerts enable row level security;
revoke all on public.site_rules, public.session_alerts from anon, authenticated;
grant select on public.site_rules, public.session_alerts to authenticated;

create policy site_rules_select on public.site_rules for select to authenticated
using (child_id = (select auth.uid()) or public.is_parent_of(child_id));
create policy session_alerts_select on public.session_alerts for select to authenticated
using (public.is_parent_of(child_id));

create function public.bump_session_violation_count() returns trigger
language plpgsql security definer set search_path = '' as $$
declare
  new_count int;
begin
  if new.type = 'violation' then
    update public.sessions
      set violation_count = violation_count + 1
      where id = new.session_id and child_id = new.child_id and status = 'active'
      returning violation_count into new_count;
    if new_count = 3 then
      insert into public.session_alerts (child_id, session_id, alert_type, detail)
      values (
        new.child_id,
        new.session_id,
        'violation_threshold',
        jsonb_build_object('violation_count', new_count)
      )
      on conflict (session_id, alert_type) do nothing;
    end if;
  end if;
  return new;
end $$;

create trigger events_bump_session_violation_count
after insert on public.events
for each row execute function public.bump_session_violation_count();

revoke all on function public.bump_session_violation_count() from public, anon, authenticated;

create function public.create_missed_heartbeat_alerts() returns void
language plpgsql security definer set search_path = '' as $$
begin
  update public.session_alerts a
    set resolved_at = now()
    where a.alert_type = 'missed_heartbeat'
      and a.resolved_at is null
      and exists (
        select 1 from public.events e
        where e.session_id = a.session_id
          and e.type = 'heartbeat'
          and e.created_at > a.created_at
      );

  insert into public.session_alerts (child_id, session_id, alert_type, detail)
    select s.child_id, s.id, 'missed_heartbeat', jsonb_build_object('threshold_seconds', 120)
    from public.sessions s
    where s.status = 'active'
      and coalesce(
        (select max(e.created_at) from public.events e
         where e.session_id = s.id and e.type = 'heartbeat'),
        s.started_at
      ) < now() - interval '2 minutes'
    on conflict (session_id, alert_type) do nothing;
end $$;

revoke all on function public.create_missed_heartbeat_alerts() from public, anon, authenticated;

-- Enable pg_cron, then schedule one-minute checks in the Supabase SQL Editor:
-- select cron.schedule(
--   'ilan-missed-heartbeats',
--   '* * * * *',
--   'select public.create_missed_heartbeat_alerts()'
-- );
