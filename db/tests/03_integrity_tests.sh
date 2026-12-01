#!/usr/bin/env bash
# Integrity, junction, index and retention checks for migration 0002 (plain Postgres + stub).
PA=a0000000-0000-0000-0000-00000000000a; CA=a1000000-0000-0000-0000-00000000000a
PB=b0000000-0000-0000-0000-00000000000b; CB=b1000000-0000-0000-0000-00000000000b
SA=a9000000-0000-0000-0000-00000000000a
run() { printf '%-64s' "$1"; out=$(su postgres -c "psql -d t -At -v ON_ERROR_STOP=1" <<SQL 2>&1
begin; set local role $2; select set_config('request.jwt.claims', '{"sub":"$3"}', true);
$4
rollback;
SQL
); echo "$(echo "$out" | grep -v -e '^BEGIN' -e '^SET' -e '^ROLLBACK' -e '^$' -e '^{"sub"' | tr '\n' ' ' | cut -c1-110)"; }
echo "--- INTEGRITY (each should be REJECTED)"
run "event whose child differs from its session"      postgres $PA "insert into events (child_id,session_id,type) values ('$CB','$SA','heartbeat');"
run "link with wrong member_role"                     postgres $PA "insert into family_links values ('$PA','$CB','sibling_viewer');"
run "link whose parent_id is a child"                 postgres $PA "insert into family_links values ('$CA','$CB','child');"
run "session ended before it started"                 postgres $PA "insert into sessions (child_id,planned_minutes,status,started_at,ended_at) values ('$CB',30,'completed',now(),now()-interval '1 hour');"
run "non-active session with no end time"             postgres $PA "insert into sessions (child_id,planned_minutes,status) values ('$CB',30,'abandoned');"
run "note path outside owner's folder"                postgres $PA "insert into notes (child_id,filename,storage_path) values ('$CA','a.pdf','$CB/x.pdf');"
run "duplicate note storage path"                     postgres $PA "insert into notes (child_id,filename,storage_path) values ('$CA','a.pdf','$CA/x.pdf'),('$CA','b.pdf','$CA/x.pdf');"
run "topic name differing only by case (same child)"  postgres $PA "insert into topics (child_id,name) values ('$CA','Algebra'),('$CA','ALGEBRA');"
run "session of child A linked to topic of child B"   postgres $PA "insert into topics (id,child_id,name) values ('c0000000-0000-0000-0000-000000000001','$CB','Optics'); insert into session_topics values ('$SA','c0000000-0000-0000-0000-000000000001','$CA');"
echo "--- ALLOWED (should succeed)"
run "same topic name in a different family"           postgres $PA "insert into topics (child_id,name) values ('$CA','Algebra'),('$CB','Algebra'); select 'ok';"
run "session -> topics junction, same child"          postgres $PA "insert into topics (id,child_id,name) values ('c0000000-0000-0000-0000-000000000002','$CA','Algebra'); insert into session_topics values ('$SA','c0000000-0000-0000-0000-000000000002','$CA'); select count(*) from session_topics;"
run "quiz attempt without a session"                  postgres $PA "insert into quiz_attempts (child_id, score) values ('$CA', 80); select 'ok';"
run "deleting a session keeps the quiz attempt (child kept)" postgres $PA "insert into quiz_attempts (child_id, session_id, score) values ('$CA','$SA',80); delete from events where session_id='$SA'; delete from sessions where id='$SA'; select session_id is null and child_id is not null from quiz_attempts;"
echo "--- RLS ON NEW TABLES"
SEEDT="insert into topics (id,child_id,name) values ('c0000000-0000-0000-0000-00000000000a','$CA','Algebra'),('c0000000-0000-0000-0000-00000000000b','$CB','Optics'); insert into session_topics values ('$SA','c0000000-0000-0000-0000-00000000000a','$CA');"
run "childA reads topics (expect 1: own)"             postgres $CA "$SEEDT set local role authenticated; select count(*) from topics;"
run "parentA reads topics (expect 1: child A only)"   postgres $PA "$SEEDT set local role authenticated; select count(*) from topics;"
run "viewerA reads session_topics (expect 1)"        postgres a2000000-0000-0000-0000-00000000000a "$SEEDT set local role authenticated; select count(*) from session_topics;"
run "parentB reads session_topics (expect 0)"        postgres $PB "$SEEDT set local role authenticated; select count(*) from session_topics;"
run "childA inserts a topic directly (expect denied)" authenticated $CA "insert into topics (child_id,name) values ('$CA','x');"
echo "--- RETENTION"
OLD="insert into events (child_id,session_id,type,created_at) values ('$CA','$SA','heartbeat', now()-interval '100 days'),('$CA','$SA','heartbeat', now()-interval '61 days'),('$CA','$SA','heartbeat', now()-interval '59 days');"
run "purge(60) removes only events older than 60 days" postgres $PA "$OLD select public.purge_old_events(60) as deleted, (select count(*) from events where created_at < now()-interval '60 days') as old_left, (select count(*) from events) as total_left;"
run "purge logs an audit row"                         postgres $PA "$OLD select public.purge_old_events(60); select action, detail->>'rows_deleted' from audit_log where action='retention_purge';"
run "purge refuses a 3-day window"                    postgres $PA "select public.purge_old_events(3);"
run "authenticated cannot call purge"                 authenticated $CA "select public.purge_old_events(60);"
echo "--- MONITORING ALERTS"
run "third violation increments count and creates one alert" postgres $PA "insert into events (child_id,session_id,type) select '$CA','$SA','violation' from generate_series(1,3); select (select violation_count=3 from sessions where id='$SA') and (select count(*)=1 from session_alerts where session_id='$SA' and alert_type='violation_threshold');"
run "missed heartbeat alert resolves after heartbeat resumes" postgres $PA "delete from events where session_id='$SA' and type='heartbeat'; update sessions set started_at=now()-interval '3 minutes' where id='$SA'; select public.create_missed_heartbeat_alerts(); insert into events (child_id,session_id,type,created_at) values ('$CA','$SA','heartbeat',clock_timestamp()+interval '1 second'); select public.create_missed_heartbeat_alerts(); select resolved_at is not null from session_alerts where session_id='$SA' and alert_type='missed_heartbeat';"
run "parent reads own session alerts"                  postgres $PA "insert into session_alerts (child_id,session_id,alert_type) values ('$CA','$SA','violation_threshold'); set local role authenticated; select count(*) from session_alerts where child_id='$CA';"
run "child cannot read parent session alerts"          postgres $CA "insert into session_alerts (child_id,session_id,alert_type) values ('$CA','$SA','violation_threshold'); set local role authenticated; select count(*) from session_alerts;"
run "authenticated cannot run heartbeat alert job"      authenticated $CA "select public.create_missed_heartbeat_alerts();"
echo "--- INDEXES PRESENT"
su postgres -c "psql -d t -At" <<'SQL'
select 'indexes created by 0002: ' || count(*) from pg_indexes where schemaname='public' and indexname in
 ('sessions_child_started_idx','events_session_idx','events_created_brin','quiz_child_created_idx','quiz_session_idx','notes_child_idx','exports_child_idx','audit_child_created_idx','session_topics_topic_idx','topics_child_name_key');
SQL
