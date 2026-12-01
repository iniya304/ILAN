-- Persist heading-aware note chunks for retrieval. Embeddings are nullable until
-- the embedding model is configured; populated vectors use BGE-small's 384 dimensions.

create schema if not exists extensions;
create extension if not exists vector with schema extensions;

alter table public.notes
  add constraint notes_id_child_unique unique (id, child_id);

create table public.note_chunks (
  note_id uuid not null,
  child_id uuid not null references public.profiles(id) on delete cascade,
  chunk_index integer not null check (chunk_index >= 0),
  heading text check (heading is null or char_length(heading) <= 300),
  content text not null check (char_length(content) > 0),
  token_count integer not null check (token_count between 1 and 400),
  embedding extensions.vector(384),
  created_at timestamptz not null default now(),
  primary key (note_id, chunk_index),
  foreign key (note_id, child_id)
    references public.notes(id, child_id) on delete cascade
);

create index note_chunks_child_idx on public.note_chunks (child_id, note_id);
create index note_chunks_embedding_hnsw
  on public.note_chunks using hnsw (embedding extensions.vector_cosine_ops)
  where embedding is not null;

alter table public.note_chunks enable row level security;
revoke all on public.note_chunks from anon, authenticated;
grant select on public.note_chunks to authenticated;
grant all on public.note_chunks to service_role;

create policy note_chunks_select on public.note_chunks for select to authenticated
using (public.can_view_child(child_id));
