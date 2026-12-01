-- Retrieval RPCs are restricted to the service role. The API must first verify
-- that the requesting child owns the active session.

create function public.get_session_note_chunk_corpus(
  p_child_id uuid,
  p_session_id uuid,
  p_limit integer default 1000
)
returns table (
  note_id uuid,
  chunk_index integer,
  heading text,
  content text,
  total_count bigint
)
language sql
stable
set search_path = ''
as $$
  select nc.note_id, nc.chunk_index, nc.heading, nc.content, count(*) over ()
  from public.note_chunks nc
  join public.notes n on n.id = nc.note_id and n.child_id = nc.child_id
  where nc.child_id = p_child_id
    and n.session_id = p_session_id
  order by n.created_at desc, nc.chunk_index
  limit least(greatest(coalesce(p_limit, 1000), 1), 1000);
$$;

create function public.search_note_chunks(
  p_child_id uuid,
  p_session_id uuid,
  p_embedding text,
  p_limit integer default 20
)
returns table (
  note_id uuid,
  chunk_index integer,
  heading text,
  content text,
  similarity double precision
)
language sql
stable
set search_path = ''
as $$
  select
    nc.note_id,
    nc.chunk_index,
    nc.heading,
    nc.content,
    1 - (nc.embedding operator(extensions.<=>) p_embedding::extensions.vector(384)) as similarity
  from public.note_chunks nc
  join public.notes n on n.id = nc.note_id and n.child_id = nc.child_id
  where nc.child_id = p_child_id
    and n.session_id = p_session_id
    and nc.embedding is not null
  order by nc.embedding operator(extensions.<=>) p_embedding::extensions.vector(384)
  limit least(greatest(coalesce(p_limit, 20), 1), 100);
$$;

revoke all on function public.get_session_note_chunk_corpus(uuid, uuid, integer)
  from public, anon, authenticated;
revoke all on function public.search_note_chunks(uuid, uuid, text, integer)
  from public, anon, authenticated;
grant execute on function public.get_session_note_chunk_corpus(uuid, uuid, integer)
  to service_role;
grant execute on function public.search_note_chunks(uuid, uuid, text, integer)
  to service_role;
