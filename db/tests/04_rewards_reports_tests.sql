-- Run against the database after migrations 01-12 and the Supabase test stub.
begin;

insert into auth.users (id, raw_app_meta_data)
values ('d1000000-0000-0000-0000-00000000000d', '{"role":"child"}');

do $$
declare
  v_child_id uuid := 'd1000000-0000-0000-0000-00000000000d';
  session_id uuid;
  start_time timestamptz;
  day_offset integer;
  report_data jsonb;
  today_utc date := (now() at time zone 'UTC')::date;
begin
  for day_offset in reverse 6..0 loop
    session_id := gen_random_uuid();
    start_time := ((today_utc - day_offset)::timestamp + interval '10 hours') at time zone 'UTC';
    insert into public.sessions (id, child_id, planned_minutes, started_at, status)
    values (session_id, v_child_id, 45, start_time, 'active');
    update public.sessions
      set status = 'completed', ended_at = start_time + interval '45 minutes'
      where id = session_id;
  end loop;

  if (select count(*) from public.badges b where b.child_id = v_child_id) <> 3 then
    raise exception 'expected first-session, three-day, and seven-day badges';
  end if;

  insert into public.events (child_id, session_id, type, created_at)
  select v_child_id, s.id, 'violation', ((today_utc - 1)::timestamp + interval '11 hours') at time zone 'UTC'
  from public.sessions s
  where s.child_id = v_child_id
    and (s.ended_at at time zone 'UTC')::date = today_utc - 1;

  insert into public.quiz_attempts (child_id, score, created_at)
  values (v_child_id, 80, ((today_utc - 1)::timestamp + interval '12 hours') at time zone 'UTC');

  report_data := public.generate_daily_report(v_child_id, today_utc - 1);
  if (report_data->>'session_count')::integer <> 1 then
    raise exception 'daily report session count is incorrect';
  end if;
  if (report_data->>'actual_minutes')::numeric <> 45 then
    raise exception 'daily report actual duration is incorrect';
  end if;
  if (report_data->>'violation_count')::integer <> 1 then
    raise exception 'daily report violation count is incorrect';
  end if;
  if (report_data->>'average_quiz_score')::numeric <> 80 then
    raise exception 'daily report quiz average is incorrect';
  end if;
  if report_data->'presence_percentage' <> 'null'::jsonb then
    raise exception 'daily report must not invent camera presence data';
  end if;
end $$;

rollback;
