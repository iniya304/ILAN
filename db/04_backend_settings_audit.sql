-- Preserve the parent actor when study settings are written through the backend service role.
-- Direct authenticated writes still use auth.uid() as the source of truth.

create or replace function public.settings_touch() returns trigger
language plpgsql set search_path = '' as $$
begin
  new.updated_by := coalesce((select auth.uid()), new.updated_by);
  new.updated_at := now();
  return new;
end $$;

create or replace function public.settings_audit() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  insert into public.audit_log (actor_id, child_id, action, detail)
  values (coalesce((select auth.uid()), new.updated_by), new.child_id, 'settings_changed',
          jsonb_build_object('duration_minutes', new.duration_minutes));
  return new;
end $$;
