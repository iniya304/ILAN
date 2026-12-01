create table public.note_processing_consents (
  child_id uuid not null references public.profiles(id) on delete cascade,
  actor_id uuid not null references public.profiles(id) on delete cascade,
  actor_role text not null check (actor_role in ('parent', 'child')),
  consented boolean not null,
  policy_version text not null check (char_length(policy_version) between 1 and 64),
  updated_at timestamptz not null default now(),
  primary key (child_id, actor_id)
);

alter table public.note_processing_consents enable row level security;
revoke all on public.note_processing_consents from public, anon, authenticated;
grant select, insert, update on public.note_processing_consents to service_role;

create function public.audit_note_processing_consent() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  insert into public.audit_log (actor_id, child_id, action, detail)
  values (
    new.actor_id,
    new.child_id,
    'note_processing_consent_changed',
    jsonb_build_object(
      'actor_role', new.actor_role,
      'consented', new.consented,
      'policy_version', new.policy_version
    )
  );
  return new;
end $$;
revoke execute on function public.audit_note_processing_consent() from public, anon, authenticated;

create trigger note_processing_consent_audit
after insert or update on public.note_processing_consents
for each row execute function public.audit_note_processing_consent();
