import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pymupdf
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app import db, main
from app.main import app
from app.rag import EMBEDDING_DIMENSIONS
from app.security import AuthUser, get_current_user


@pytest.fixture
def note_api(monkeypatch):
    child_id = str(uuid.uuid4())
    session_id = str(uuid.uuid4())
    store = {
        "child_id": child_id,
        "session_id": session_id,
        "session": {
            "id": session_id,
            "child_id": child_id,
            "planned_minutes": 45,
            "started_at": (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),
            "status": "active",
        },
        "metadata": None,
        "chunks": [],
        "corpus": [],
        "dense_chunks": [],
        "uploads": [],
        "deletes": [],
    }

    async def select_one(table, params):
        assert table == "sessions"
        if (
            params["id"] == f"eq.{store['session_id']}"
            and params["child_id"] == f"eq.{store['child_id']}"
        ):
            return store["session"]
        return None

    async def insert(table, row):
        assert table == "notes"
        store["metadata"] = {
            **row,
            "id": str(uuid.uuid4()),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        return store["metadata"]

    async def insert_many(table, rows, batch_size=100):
        assert table == "note_chunks"
        assert batch_size == 100
        store["chunks"].extend(rows)

    async def upload(bucket, path, content, content_type):
        store["uploads"].append((bucket, path, content, content_type))

    async def delete(bucket, path):
        store["deletes"].append((bucket, path))

    async def delete_rows(table, params):
        assert table == "notes"
        store["deleted_note"] = params["id"]
        return []

    async def rpc(function, arguments):
        assert arguments["p_child_id"] == store["child_id"]
        assert arguments["p_session_id"] == store["session_id"]
        if function == "get_session_note_chunk_corpus":
            return store["corpus"]
        if function == "search_note_chunks":
            return store["dense_chunks"]
        raise AssertionError(f"Unexpected RPC: {function}")

    class TestTokenizer:
        def __init__(self):
            self.ids = {}
            self.tokens = {}

        def encode(self, text, *, add_special_tokens=False):
            result = []
            for token in text.split():
                token_id = self.ids.setdefault(token, len(self.ids))
                self.tokens[token_id] = token
                result.append(token_id)
            return result

        def decode(self, token_ids, *, skip_special_tokens=True):
            return " ".join(self.tokens[token_id] for token_id in token_ids)

    monkeypatch.setattr(db, "select_one", select_one)
    monkeypatch.setattr(db, "insert", insert)
    monkeypatch.setattr(db, "insert_many", insert_many)
    monkeypatch.setattr(db, "delete", delete_rows)
    monkeypatch.setattr(db, "rpc", rpc)
    monkeypatch.setattr(db, "upload_storage_object", upload)
    monkeypatch.setattr(db, "delete_storage_object", delete)
    test_tokenizer = TestTokenizer()
    monkeypatch.setattr(main, "load_tokenizer", lambda: test_tokenizer)
    monkeypatch.setattr(main, "embed_passages", lambda texts: [[0.0] * EMBEDDING_DIMENSIONS for _ in texts])
    app.dependency_overrides[get_current_user] = lambda: AuthUser(id=child_id, role="child")
    client = TestClient(app, raise_server_exceptions=False)
    yield client, store
    app.dependency_overrides.clear()


def upload(client, session_id, filename, content, content_type="application/octet-stream"):
    return client.post(
        "/sessions/notes",
        data={"session_id": session_id},
        files={"file": (filename, content, content_type)},
    )


def test_text_note_upload_is_stored_with_extracted_text_and_session(note_api):
    client, store = note_api

    response = upload(client, store["session_id"], "lesson.md", b"\xef\xbb\xbf  Algebra basics\n")

    assert response.status_code == 201
    assert response.json()["filename"] == "lesson.md"
    assert response.json()["extracted_chars"] == len("Algebra basics")
    assert response.json()["chunk_count"] == 1
    assert store["metadata"]["session_id"] == store["session_id"]
    assert store["metadata"]["child_id"] == store["child_id"]
    assert store["metadata"]["extracted_text"] == "Algebra basics"
    bucket, path, content, content_type = store["uploads"][0]
    assert bucket == "notes"
    assert path.startswith(store["child_id"] + "/")
    assert content == b"\xef\xbb\xbf  Algebra basics\n"
    assert content_type == "text/markdown"
    chunk = store["chunks"][0]
    assert {key: value for key, value in chunk.items() if key != "embedding"} == {
        "note_id": store["metadata"]["id"],
        "child_id": store["child_id"],
        "chunk_index": 0,
        "content": "Algebra basics",
        "heading": None,
        "token_count": 2,
    }
    assert len(chunk["embedding"].strip("[]").split(",")) == EMBEDDING_DIMENSIONS


def test_pdf_note_upload_extracts_text(note_api):
    client, store = note_api
    document = pymupdf.open()
    document.new_page().insert_text((72, 72), "A PDF topic")
    pdf_content = document.tobytes()
    document.close()

    response = upload(client, store["session_id"], "lesson.pdf", pdf_content)

    assert response.status_code == 201
    assert "A PDF topic" in store["metadata"]["extracted_text"]


def test_scanned_pdf_note_upload_uses_ocr(note_api, monkeypatch):
    client, store = note_api
    source = pymupdf.open()
    source_page = source.new_page()
    source_page.insert_text((72, 72), "A scanned PDF topic")
    image = source_page.get_pixmap(dpi=72).tobytes("png")
    source.close()
    scanned = pymupdf.open()
    scanned_page = scanned.new_page()
    scanned_page.insert_image(scanned_page.rect, stream=image)
    pdf_content = scanned.tobytes()
    scanned.close()
    monkeypatch.setattr(main, "_ocr_pdf_page", lambda page: "A scanned PDF topic")

    response = upload(client, store["session_id"], "scan.pdf", pdf_content)

    assert response.status_code == 201
    assert store["metadata"]["extracted_text"] == "A scanned PDF topic"


def test_scanned_pdf_note_upload_enforces_ocr_page_limit(note_api, monkeypatch):
    client, store = note_api
    source = pymupdf.open()
    source_page = source.new_page()
    source_page.insert_text((72, 72), "Scanned page")
    image = source_page.get_pixmap(dpi=72).tobytes("png")
    source.close()
    scanned = pymupdf.open()
    for _ in range(main.MAX_OCR_PAGES + 1):
        page = scanned.new_page()
        page.insert_image(page.rect, stream=image)
    pdf_content = scanned.tobytes()
    scanned.close()
    monkeypatch.setattr(main, "_ocr_pdf_page", lambda page: "Scanned page")

    response = upload(client, store["session_id"], "scans.pdf", pdf_content)

    assert response.status_code == 413
    assert not store["uploads"]


def test_scanned_or_blank_pdf_is_rejected(note_api):
    client, store = note_api
    document = pymupdf.open()
    document.new_page()
    pdf_content = document.tobytes()
    document.close()

    response = upload(client, store["session_id"], "scan.pdf", pdf_content)

    assert response.status_code == 422
    assert not store["uploads"]


def test_malformed_pdf_is_rejected(note_api):
    client, store = note_api

    response = upload(client, store["session_id"], "broken.pdf", b"%PDF-1.7 broken")

    assert response.status_code == 422
    assert not store["uploads"]


def test_note_upload_requires_owned_active_session(note_api):
    client, store = note_api
    store["child_id"] = str(uuid.uuid4())

    response = upload(client, store["session_id"], "lesson.txt", b"Algebra")

    assert response.status_code == 404
    assert not store["uploads"]


def test_note_upload_requires_active_session(note_api):
    client, store = note_api
    store["session"]["status"] = "completed"

    response = upload(client, store["session_id"], "lesson.txt", b"Algebra")

    assert response.status_code == 409
    assert not store["uploads"]


def test_note_upload_rejects_oversized_file(note_api):
    from app.schemas import MAX_UPLOAD_BYTES

    client, store = note_api

    response = upload(client, store["session_id"], "lesson.txt", b"x" * (MAX_UPLOAD_BYTES + 1))

    assert response.status_code == 413
    assert not store["uploads"]


def test_failed_metadata_insert_deletes_uploaded_object(note_api, monkeypatch):
    client, store = note_api

    async def fail_insert(_table, _row):
        assert _table == "notes"
        assert _row["filename"] == "lesson.txt"
        raise HTTPException(status_code=502, detail="Upstream error")

    monkeypatch.setattr(db, "insert", fail_insert)
    response = upload(client, store["session_id"], "lesson.txt", b"Algebra")

    assert response.status_code == 502
    assert len(store["uploads"]) == 1
    assert store["deletes"] == [("notes", store["uploads"][0][1])]


def test_failed_chunk_insert_removes_note_metadata_and_uploaded_object(note_api, monkeypatch):
    client, store = note_api

    async def fail_insert_many(_table, _rows, batch_size=100):
        raise HTTPException(status_code=502, detail="Upstream error")

    monkeypatch.setattr(db, "insert_many", fail_insert_many)
    response = upload(client, store["session_id"], "lesson.txt", b"Algebra")

    assert response.status_code == 502
    assert store["deleted_note"] == f"eq.{store['metadata']['id']}"
    assert store["deletes"] == [("notes", store["uploads"][0][1])]


def test_note_search_returns_empty_without_loading_models(note_api, monkeypatch):
    client, store = note_api

    def fail_embed(_query):
        raise AssertionError("Models must not be loaded when there are no indexed chunks")

    monkeypatch.setattr(main, "embed_query", fail_embed)

    response = client.post(
        f"/sessions/{store['session_id']}/notes/search",
        json={"query": "algebra"},
    )

    assert response.status_code == 200
    assert response.json() == {"chunks": []}


def test_note_search_is_scoped_to_owned_active_session(note_api, monkeypatch):
    client, store = note_api
    note_id = str(uuid.uuid4())
    chunk = {
        "note_id": note_id,
        "chunk_index": 0,
        "heading": "Algebra",
        "content": "Linear equations solve for an unknown variable.",
        "total_count": 1,
    }
    store["corpus"] = [chunk]
    store["dense_chunks"] = [chunk]
    monkeypatch.setattr(main, "embed_query", lambda _query: [0.0] * EMBEDDING_DIMENSIONS)
    monkeypatch.setattr(main, "hybrid_search", lambda _query, _dense, corpus: corpus)

    response = client.post(
        f"/sessions/{store['session_id']}/notes/search",
        json={"query": "linear equations"},
    )

    assert response.status_code == 200
    assert response.json()["chunks"] == [
        {
            "note_id": note_id,
            "chunk_index": 0,
            "heading": "Algebra",
            "content": "Linear equations solve for an unknown variable.",
        }
    ]


def test_note_search_rejects_sessions_with_more_than_the_corpus_cap(note_api, monkeypatch):
    client, store = note_api
    store["corpus"] = [{"total_count": 1001}]
    monkeypatch.setattr(
        main,
        "embed_query",
        lambda _query: (_ for _ in ()).throw(AssertionError("Should reject before embedding")),
    )

    response = client.post(
        f"/sessions/{store['session_id']}/notes/search",
        json={"query": "linear equations"},
    )

    assert response.status_code == 409


def test_parent_cannot_search_child_notes(note_api):
    client, store = note_api
    app.dependency_overrides[get_current_user] = lambda: AuthUser(
        id=str(uuid.uuid4()),
        role="parent",
    )

    response = client.post(
        f"/sessions/{store['session_id']}/notes/search",
        json={"query": "linear equations"},
    )

    assert response.status_code == 403


def test_storage_client_uploads_bytes_and_deletes_encoded_path(monkeypatch):
    requests = []

    async def handler(request):
        requests.append(request)
        if request.method == "POST":
            assert request.content == b"lesson text"
            assert request.headers["content-type"] == "text/plain"
            assert request.headers["x-upsert"] == "false"
        return httpx.Response(200, json={"ok": True})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(db, "client", client)
    monkeypatch.setattr(db.settings, "supabase_service_role_key", SecretStr("sb_secret_test"))
    try:
        asyncio.run(db.upload_storage_object("notes", "child/folder name.txt", b"lesson text", "text/plain"))
        asyncio.run(db.delete_storage_object("notes", "child/folder name.txt"))
    finally:
        asyncio.run(client.aclose())

    assert [request.method for request in requests] == ["POST", "DELETE"]
    assert all("folder%20name.txt" in str(request.url) for request in requests)
    assert all(request.headers["apikey"] == "sb_secret_test" for request in requests)


def test_rpc_calls_service_role_function_and_returns_rows(monkeypatch):
    requests = []

    async def handler(request):
        requests.append(request)
        return httpx.Response(200, json=[{"chunk_index": 0}])

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(db, "client", client)
    monkeypatch.setattr(db.settings, "supabase_url", "https://ilan.example")
    monkeypatch.setattr(db.settings, "supabase_service_role_key", SecretStr("sb_secret_test"))
    try:
        result = asyncio.run(db.rpc("search_note_chunks", {"p_limit": 5}))
    finally:
        asyncio.run(client.aclose())

    assert result == [{"chunk_index": 0}]
    assert requests[0].url.path == "/rest/v1/rpc/search_note_chunks"
    assert requests[0].headers["apikey"] == "sb_secret_test"
    assert requests[0].read() == b'{"p_limit":5}'
