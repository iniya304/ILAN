insert into auth.users (id, raw_app_meta_data) values
 ('a0000000-0000-0000-0000-00000000000a', '{}'),                    -- parent A
 ('a1000000-0000-0000-0000-00000000000a', '{"role":"child"}'),      -- child A
 ('a2000000-0000-0000-0000-00000000000a', '{"role":"sibling_viewer"}'), -- viewer A
 ('b0000000-0000-0000-0000-00000000000b', '{}'),                    -- parent B
 ('b1000000-0000-0000-0000-00000000000b', '{"role":"child"}');      -- child B
insert into family_links values
 ('a0000000-0000-0000-0000-00000000000a','a1000000-0000-0000-0000-00000000000a','child'),
 ('a0000000-0000-0000-0000-00000000000a','a2000000-0000-0000-0000-00000000000a','sibling_viewer'),
 ('b0000000-0000-0000-0000-00000000000b','b1000000-0000-0000-0000-00000000000b','child');
insert into study_settings (child_id, duration_minutes) values
 ('a1000000-0000-0000-0000-00000000000a', 60), ('b1000000-0000-0000-0000-00000000000b', 90);
insert into sessions (id, child_id, planned_minutes) values
 ('a9000000-0000-0000-0000-00000000000a','a1000000-0000-0000-0000-00000000000a',60),
 ('b9000000-0000-0000-0000-00000000000b','b1000000-0000-0000-0000-00000000000b',90);
insert into events (child_id, session_id, type) values
 ('a1000000-0000-0000-0000-00000000000a','a9000000-0000-0000-0000-00000000000a','heartbeat'),
 ('b1000000-0000-0000-0000-00000000000b','b9000000-0000-0000-0000-00000000000b','heartbeat');
insert into storage.objects (bucket_id, name) values
 ('notes','a1000000-0000-0000-0000-00000000000a/algebra.pdf'),
 ('notes','b1000000-0000-0000-0000-00000000000b/physics.pdf');
