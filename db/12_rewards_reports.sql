-- Award non-punitive completion badges and store evidence-based daily summaries.

create table public.badges (
  id uuid primary key default gen_random_uuid(),
  child_id uuid not null references public.profiles(id) on delete cascade,
  badge_code text not null check (
    badge_code in ('first_completed_session', 'three_day_streak', 'seven_day_streak')
  ),
  awarded_at timestamptz not null default now(),
  unique (child_id, badge_code)
);

create index badges_child_awarded_idx on public.badges (child_id, awarded_at desc);

create table public.daily_reports (
  child_id uuid not null references public.profiles(id) on delete cascade,
  report_date date not null,
  timezone text not null default 'UTC' check (timezone = 'UTC'),
  report jsonb not null check (jsonb_typeof(report) = 'object'),
  generated_at timestamptz not null default now(),
  primary key (child_id, report_date)
);

create index daily_reports_child_date_idx on public.daily_reports (child_id, report_date desc);

alter table public.badges enable row level security;
alter table public.daily_reports enable row level security;
revoke all on public.badges, public.daily_reports from public, anon, authenticated;
grant select on public.badges, public.daily_reports to authenticated;
grant all on public.badges, public.daily_reports to service_role;

create policy badges_select on public.badges for select to authenticated
using (public.can_view_child(child_id));
create policy daily_reports_select on public.daily_reports for select to authenticated
using (public.can_view_child(child_id));

create function public.award_completion_badges() returns trigger
language plpgsql security definer set search_path = '' as $$
declare
  completion_day date;
  streak_days integer;
begin
  if new.status <> 'completed' or old.status = 'completed' then
    return new;
  end if;

  completion_day := (new.ended_at at time zone 'UTC')::date;
  insert into public.badges (child_id, badge_code)
  values (new.child_id, 'first_completed_session')
  on conflict (child_id, badge_code) do nothing;

  with days as (
    select distinct (s.ended_at at time zone 'UTC')::date as day
    from public.sessions s
    where s.child_id = new.child_id
      and s.status = 'completed'
      and s.ended_at <= new.ended_at
    order by day desc
    limit 7
  ),
  ranked as (
    select day, row_number() over (order by day desc) - 1 as day_offset
    from days
  )
  select count(*) into streak_days
  from ranked
  where day = completion_day - day_offset::integer;

  if streak_days >= 3 then
    insert into public.badges (child_id, badge_code)
    values (new.child_id, 'three_day_streak')
    on conflict (child_id, badge_code) do nothing;
  end if;

  if streak_days >= 7 then
    insert into public.badges (child_id, badge_code)
    values (new.child_id, 'seven_day_streak')
    on conflict (child_id, badge_code) do nothing;
  end if;

  return new;
end $$;

create trigger sessions_award_completion_badges
after update of status on public.sessions
for each row execute function public.award_completion_badges();

revoke all on function public.award_completion_badges() from public, anon, authenticated;

create function public.generate_daily_report(p_child_id uuid, p_report_date date)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  day_start timestamptz;
  day_end timestamptz;
  report_data jsonb;
begin
  if p_report_date > (now() at time zone 'UTC')::date then
    raise exception 'report date cannot be in the future';
  end if;

  day_start := p_report_date::timestamp at time zone 'UTC';
  day_end := (p_report_date + 1)::timestamp at time zone 'UTC';

  select jsonb_build_object(
    'report_date', p_report_date,
    'timezone', 'UTC',
    'session_count', (
      select count(*)
      from public.sessions s
      where s.child_id = p_child_id
        and s.started_at >= day_start
        and s.started_at < day_end
    ),
    'planned_minutes', coalesce((
      select sum(s.planned_minutes)
      from public.sessions s
      where s.child_id = p_child_id
        and s.started_at >= day_start
        and s.started_at < day_end
    ), 0),
    'actual_minutes', coalesce((
      select round(sum(greatest(
        0,
        extract(epoch from (
          least(coalesce(s.ended_at, now()), day_end, s.started_at + s.planned_minutes * interval '1 minute')
          - greatest(s.started_at, day_start)
        )) / 60
      ))::numeric, 1)
      from public.sessions s
      where s.child_id = p_child_id
        and s.started_at < day_end
        and coalesce(s.ended_at, now()) > day_start
    ), 0),
    'violation_count', (
      select count(*)
      from public.events e
      where e.child_id = p_child_id
        and e.type = 'violation'
        and e.created_at >= day_start
        and e.created_at < day_end
    ),
    'quiz_count', (
      select count(*)
      from public.quiz_attempts q
      where q.child_id = p_child_id
        and q.created_at >= day_start
        and q.created_at < day_end
    ),
    'average_quiz_score', (
      select round(avg(q.score), 1)
      from public.quiz_attempts q
      where q.child_id = p_child_id
        and q.created_at >= day_start
        and q.created_at < day_end
    ),
    'presence_percentage', null,
    'badges', coalesce((
      select jsonb_agg(jsonb_build_object('badge_code', b.badge_code, 'awarded_at', b.awarded_at))
      from public.badges b
      where b.child_id = p_child_id
        and b.awarded_at >= day_start
        and b.awarded_at < day_end
    ), '[]'::jsonb)
  ) into report_data;

  insert into public.daily_reports (child_id, report_date, report, generated_at)
  values (p_child_id, p_report_date, report_data, now())
  on conflict (child_id, report_date) do update
    set report = excluded.report, generated_at = excluded.generated_at;
  return report_data;
end $$;

revoke all on function public.generate_daily_report(uuid, date) from public, anon, authenticated;
grant execute on function public.generate_daily_report(uuid, date) to service_role;

create function public.generate_yesterdays_daily_reports() returns integer
language plpgsql security definer set search_path = '' as $$
declare
  child_record record;
  generated_count integer := 0;
  report_day date := (now() at time zone 'UTC')::date - 1;
begin
  for child_record in
    select p.id from public.profiles p where p.role = 'child'
  loop
    perform public.generate_daily_report(child_record.id, report_day);
    generated_count := generated_count + 1;
  end loop;
  return generated_count;
end $$;

revoke all on function public.generate_yesterdays_daily_reports() from public, anon, authenticated;

-- Enable pg_cron, then schedule once in the Supabase SQL Editor:
-- select cron.schedule(
--   'ilan-daily-reports',
--   '15 0 * * *',
--   'select public.generate_yesterdays_daily_reports()'
-- );
