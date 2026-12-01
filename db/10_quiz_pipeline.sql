-- Persist consent-gated quizzes, grounded question citations, and rubric grades.

create table public.quizzes (
  id uuid primary key default gen_random_uuid(),
  child_id uuid not null references public.profiles(id) on delete cascade,
  session_id uuid not null,
  status text not null default 'in_progress'
    check (status in ('in_progress', 'completed')),
  created_at timestamptz not null default now(),
  completed_at timestamptz,
  unique (id, child_id),
  unique (session_id),
  foreign key (session_id, child_id)
    references public.sessions(id, child_id) on delete cascade,
  check ((status = 'completed') = (completed_at is not null))
);

create table public.quiz_questions (
  id uuid primary key default gen_random_uuid(),
  quiz_id uuid not null,
  child_id uuid not null,
  position integer not null check (position between 0 and 4),
  question_type text not null
    check (question_type in ('multiple_choice', 'descriptive', 'follow_up')),
  question_text text not null check (char_length(question_text) between 10 and 500),
  choices jsonb not null default '[]'::jsonb
    check (jsonb_typeof(choices) = 'array'),
  answer_key text,
  rubric jsonb not null default '[]'::jsonb
    check (jsonb_typeof(rubric) = 'array'),
  citations_snapshot jsonb not null
    check (jsonb_typeof(citations_snapshot) = 'array'),
  answer_text text check (answer_text is null or char_length(answer_text) <= 4000),
  grading jsonb check (grading is null or jsonb_typeof(grading) = 'object'),
  score numeric(5,2) check (score is null or score between 0 and 100),
  follow_up_to uuid,
  created_at timestamptz not null default now(),
  answered_at timestamptz,
  unique (id, child_id),
  unique (quiz_id, position),
  foreign key (quiz_id, child_id)
    references public.quizzes(id, child_id) on delete cascade,
  foreign key (follow_up_to, child_id)
    references public.quiz_questions(id, child_id) on delete set null (follow_up_to),
  check (
    (question_type = 'multiple_choice' and answer_key is not null
      and jsonb_array_length(choices) = 4 and jsonb_array_length(rubric) = 0)
    or
    (question_type in ('descriptive', 'follow_up') and answer_key is null
      and jsonb_array_length(choices) = 0 and jsonb_array_length(rubric) between 3 and 5)
  ),
  check ((answer_text is null) = (answered_at is null)),
  check ((answer_text is null) = (score is null))
);

alter table public.note_chunks
  add constraint note_chunks_note_index_child_key
  unique (note_id, chunk_index, child_id);

create table public.question_chunks (
  question_id uuid not null,
  child_id uuid not null,
  note_id uuid not null,
  chunk_index integer not null,
  source_quote text not null check (char_length(source_quote) between 12 and 500),
  primary key (question_id, note_id, chunk_index),
  foreign key (question_id, child_id)
    references public.quiz_questions(id, child_id) on delete cascade,
  foreign key (note_id, chunk_index, child_id)
    references public.note_chunks(note_id, chunk_index, child_id) on delete cascade
);

alter table public.quiz_attempts add column quiz_id uuid unique;
alter table public.quiz_attempts
  add constraint quiz_attempts_quiz_child_fk
  foreign key (quiz_id, child_id)
  references public.quizzes(id, child_id) on delete set null (quiz_id);

create index quizzes_child_created_idx on public.quizzes (child_id, created_at desc);
create index quiz_questions_quiz_position_idx on public.quiz_questions (quiz_id, position);
create index question_chunks_note_idx on public.question_chunks (note_id, chunk_index);

alter table public.quizzes enable row level security;
alter table public.quiz_questions enable row level security;
alter table public.question_chunks enable row level security;
revoke all on public.quizzes, public.quiz_questions, public.question_chunks
  from public, anon, authenticated;
grant all on public.quizzes, public.quiz_questions, public.question_chunks
  to service_role;
