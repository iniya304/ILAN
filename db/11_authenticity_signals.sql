-- Record only derived answer-interaction counts, behind current parent and child consent.

create table public.authenticity_signal_consents (
  child_id uuid not null references public.profiles(id) on delete cascade,
  actor_id uuid not null references public.profiles(id) on delete cascade,
  actor_role text not null check (actor_role in ('parent', 'child')),
  consented boolean not null,
  policy_version text not null check (char_length(policy_version) between 1 and 64),
  updated_at timestamptz not null default now(),
  primary key (child_id, actor_id)
);

alter table public.authenticity_signal_consents enable row level security;
revoke all on public.authenticity_signal_consents from public, anon, authenticated;
grant select, insert, update on public.authenticity_signal_consents to service_role;

create function public.audit_authenticity_signal_consent() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  insert into public.audit_log (actor_id, child_id, action, detail)
  values (
    new.actor_id,
    new.child_id,
    'authenticity_signal_consent_changed',
    jsonb_build_object(
      'actor_role', new.actor_role,
      'consented', new.consented,
      'policy_version', new.policy_version
    )
  );
  return new;
end $$;
revoke execute on function public.audit_authenticity_signal_consent() from public, anon, authenticated;

create trigger authenticity_signal_consent_audit
after insert or update on public.authenticity_signal_consents
for each row execute function public.audit_authenticity_signal_consent();

alter table public.quiz_questions
  add column answer_signals jsonb;
alter table public.quiz_questions
  add constraint quiz_question_answer_signals_shape check (
    answer_signals is null or (
      jsonb_typeof(answer_signals) = 'object'
      and answer_signals ?& array[
        'input_duration_ms', 'keypress_count', 'correction_count', 'paste_count', 'answer_length'
      ]
      and (answer_signals - array[
        'input_duration_ms', 'keypress_count', 'correction_count', 'paste_count', 'answer_length'
      ]) = '{}'::jsonb
      and jsonb_typeof(answer_signals -> 'input_duration_ms') = 'number'
      and jsonb_typeof(answer_signals -> 'keypress_count') = 'number'
      and jsonb_typeof(answer_signals -> 'correction_count') = 'number'
      and jsonb_typeof(answer_signals -> 'paste_count') = 'number'
      and jsonb_typeof(answer_signals -> 'answer_length') = 'number'
      and (answer_signals ->> 'input_duration_ms')::integer between 0 and 3600000
      and (answer_signals ->> 'keypress_count')::integer between 0 and 10000
      and (answer_signals ->> 'correction_count')::integer between 0 and 4000
      and (answer_signals ->> 'paste_count')::integer between 0 and 100
      and (answer_signals ->> 'answer_length')::integer between 0 and 4000
      and (answer_signals ->> 'correction_count')::integer
        <= (answer_signals ->> 'keypress_count')::integer
    )
  );

create function public.capture_quiz_answer_signals() returns trigger
language plpgsql security definer set search_path = '' as $$
declare session_id uuid;
begin
  if new.answer_signals is null or old.answer_signals is not null then
    return new;
  end if;
  if new.question_type not in ('descriptive', 'follow_up') then
    raise exception 'answer signals are only valid for written answers';
  end if;

  if not exists (
    select 1
    from public.authenticity_signal_consents c
    where c.child_id = new.child_id
      and c.actor_id = new.child_id
      and c.actor_role = 'child'
      and c.consented
      and c.policy_version = 'quiz-answer-signals-v1'
  ) or not exists (
    select 1
    from public.family_links l
    join public.authenticity_signal_consents c
      on c.child_id = l.member_id and c.actor_id = l.parent_id
    where l.member_id = new.child_id
      and l.member_role = 'child'
      and c.actor_role = 'parent'
      and c.consented
      and c.policy_version = 'quiz-answer-signals-v1'
  ) then
    raise exception 'current child and parent consent is required for answer signals';
  end if;

  select q.session_id into session_id
  from public.quizzes q
  where q.id = new.quiz_id and q.child_id = new.child_id;
  if session_id is null then
    raise exception 'quiz session is unavailable for answer signals';
  end if;

  insert into public.events (child_id, session_id, type, payload)
  values (
    new.child_id,
    session_id,
    'quiz_answer_meta',
    jsonb_build_object(
      'question_id', new.id,
      'question_position', new.position,
      'signals', new.answer_signals
    )
  );
  return new;
end $$;
revoke execute on function public.capture_quiz_answer_signals() from public, anon, authenticated;

create trigger quiz_question_answer_signals
after update of answer_signals on public.quiz_questions
for each row
when (old.answer_signals is null and new.answer_signals is not null)
execute function public.capture_quiz_answer_signals();
