PA=a0000000-0000-0000-0000-00000000000a; CA=a1000000-0000-0000-0000-00000000000a; VA=a2000000-0000-0000-0000-00000000000a
PB=b0000000-0000-0000-0000-00000000000b; CB=b1000000-0000-0000-0000-00000000000b
# run <label> <role> <sub> <sql> : executes as that role/user, prints result or the error
run() { printf '%-62s' "$1"; out=$(su postgres -c "psql -d t -At -v ON_ERROR_STOP=1" <<SQL 2>&1
begin; set local role $2; select set_config('request.jwt.claims', '{"sub":"$3"}', true);
$4
rollback;
SQL
); echo "$(echo "$out" | grep -v -e '^BEGIN' -e '^SET' -e '^ROLLBACK' -e '^$' -e '^{"sub"' | tr '\n' ' ')"; }
su postgres -c "psql -q -d t -v ON_ERROR_STOP=1 -f /home/claude/ilan-security/db/tests/01_seed.sql" && echo SEEDED
echo "--- profiles created by trigger"; su postgres -c "psql -d t -At -c \"select role, count(*) from profiles group by 1 order by 1\""
echo "--- ISOLATION (expect only own family rows)"
run "childA reads events (expect 1)"                  authenticated $CA "select count(*) from events;"
run "childA reads sessions of B (expect 0)"           authenticated $CA "select count(*) from sessions where child_id='$CB';"
run "parentA reads events (expect 1, child A only)"   authenticated $PA "select count(*) from events;"
run "viewerA reads events (expect 1)"                 authenticated $VA "select count(*) from events;"
run "parentB reads events (expect 1, child B only)"   authenticated $PB "select child_id::text from events;"
run "childA reads settings of B (expect 0)"           authenticated $CA "select count(*) from study_settings where child_id='$CB';"
echo "--- ROLE RESTRICTIONS"
run "child edits own duration (expect denied/0)"      authenticated $CA "update study_settings set duration_minutes=480 where child_id='$CA'; select 'rows updated: '||(select count(*) from study_settings where duration_minutes=480);"
run "viewer edits duration (expect 0 rows)"           authenticated $VA "update study_settings set duration_minutes=480 where child_id='$CA'; select count(*) from study_settings where duration_minutes=480;"
run "parentA edits OWN child duration (expect ok)"    authenticated $PA "update study_settings set duration_minutes=120 where child_id='$CA'; select duration_minutes from study_settings where child_id='$CA';"
run "parentA edits OTHER family duration (expect 0)"  authenticated $PA "update study_settings set duration_minutes=1 where child_id='$CB'; select count(*) from study_settings where duration_minutes=1;"
run "duration 9999 rejected by CHECK"                 authenticated $PA "update study_settings set duration_minutes=9999 where child_id='$CA';"
run "child inserts event directly (expect denied)"    authenticated $CA "insert into events (child_id,session_id,type) values ('$CA','a9000000-0000-0000-0000-00000000000a','heartbeat');"
run "child updates own role to parent (expect denied)" authenticated $CA "update profiles set role='parent' where id='$CA';"
run "child inserts profile (expect denied)"           authenticated $CA "insert into profiles (id, role) values (gen_random_uuid(),'parent');"
run "child links itself to family B (expect denied)"  authenticated $CA "insert into family_links values ('$PB','$CA','child');"
run "child uploads note for itself (expect ok)"       authenticated $CA "insert into notes (child_id, filename, storage_path) values ('$CA','a.pdf','$CA/a.pdf'); select 'inserted';"
run "child uploads note as child B (expect denied)"   authenticated $CA "insert into notes (child_id, filename, storage_path) values ('$CB','a.pdf','$CB/a.pdf');"
run "parent uploads note (expect denied: not a child)" authenticated $PA "insert into notes (child_id, filename, storage_path) values ('$CA','a.pdf','$CA/a.pdf');"
echo "--- AUDIT + EXPORTS"
run "parentA edit leaves audit row w/ actor (expect 1)" authenticated $PA "update study_settings set duration_minutes=75 where child_id='$CA'; select count(*) from audit_log where actor_id='$PA';"
run "backend settings write preserves parent actor" postgres $PA "select set_config('request.jwt.claims','{}',true); insert into study_settings (child_id,duration_minutes,updated_by) values ('$CA',77,'$PA') on conflict (child_id) do update set duration_minutes=excluded.duration_minutes,updated_by=excluded.updated_by; select actor_id::text from audit_log where child_id='$CA' and action='settings_changed' and detail->>'duration_minutes'='77' order by id desc limit 1;"
su postgres -c "psql -q -d t -c \"set role authenticated; \" " >/dev/null 2>&1
run "parentB sees audit rows about child A (expect 0)"  authenticated $PB "select count(*) from audit_log where child_id='$CA';"
run "parentB sees audit rows about own child (expect >=1)" authenticated $PB "select count(*)>=1 from audit_log where child_id='$CB';"
run "childA cannot read audit (expect 0)"             authenticated $CA "select count(*) from audit_log;"
run "audit_log UPDATE blocked even for superuser"     postgres $PA "update audit_log set action='x';"
run "audit_log DELETE blocked even for superuser"     postgres $PA "delete from audit_log;"
echo "--- ANON + STORAGE"
run "anon reads events (expect permission denied)"    anon $CA "select count(*) from events;"
run "anon reads profiles (expect permission denied)"  anon $CA "select count(*) from profiles;"
run "childA sees storage objects (expect 1: own)"     authenticated $CA "select count(*) from storage.objects;"
run "parentA sees storage objects (expect 1: child A)" authenticated $PA "select name from storage.objects;"
run "viewerA sees storage objects (expect 1)"         authenticated $VA "select count(*) from storage.objects;"
run "childA uploads into B's folder (expect denied)"  authenticated $CA "insert into storage.objects (bucket_id,name) values ('notes','$CB/evil.pdf');"
run "childA uploads into own folder (expect ok)"      authenticated $CA "insert into storage.objects (bucket_id,name) values ('notes','$CA/new.pdf'); select 'inserted';"
