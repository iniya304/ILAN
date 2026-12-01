-- Store the child's session syllabus and extracted text from uploaded study notes.

alter table public.sessions
  add column syllabus_text text
  check (syllabus_text is null or char_length(syllabus_text) between 1 and 2000);

alter table public.notes
  add column session_id uuid references public.sessions(id) on delete set null,
  add column extracted_text text
  check (extracted_text is null or char_length(extracted_text) <= 250000);
