import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import db, main, quiz
from app.main import app
from app.security import AuthUser, get_current_user


NOTE_ID = uuid.UUID("a0000000-0000-0000-0000-000000000001")
SOURCE_TEXT = "The net force on an object equals its mass times its acceleration."
SOURCE = {
    "note_id": str(NOTE_ID),
    "chunk_index": 0,
    "heading": "Newton's laws",
    "content": SOURCE_TEXT,
}


def _generated_question(kind, index):
    citation = quiz.Citation(
        note_id=NOTE_ID,
        chunk_index=0,
        quote="net force on an object equals its mass",
    )
    if kind == "multiple_choice":
        return quiz.GeneratedQuestion(
            kind=kind,
            question_text=f"Question {index}: what does net force determine?",
            choices=["Acceleration", "Color", "Volume", "Temperature"],
            answer_key="Acceleration",
            citations=[citation],
        )
    return quiz.GeneratedQuestion(
        kind=kind,
        question_text=f"Question {index}: explain the relationship.",
        rubric=["State the net force relationship.", "Identify mass.", "Identify acceleration."],
        citations=[citation],
    )


def test_generated_quiz_requires_two_questions_of_each_kind():
    questions = [
        _generated_question("multiple_choice", 1),
        _generated_question("multiple_choice", 2),
        _generated_question("descriptive", 3),
        _generated_question("descriptive", 4),
    ]

    assert len(quiz.GeneratedQuiz(questions=questions).questions) == 4
    with pytest.raises(ValueError):
        quiz.GeneratedQuiz(questions=questions[:3])


def test_anthropic_call_uses_forced_structured_tool_and_validates_result(monkeypatch):
    captured = {}

    class FakeMessages:
        def create(self, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace(
                content=[
                    SimpleNamespace(
                        type="tool_use",
                        name="verify_quiz",
                        input={"results": [{"question_index": 0, "supported": True}]},
                    )
                ]
            )

    monkeypatch.setattr(quiz, "_client", lambda: SimpleNamespace(messages=FakeMessages()))

    result = quiz._call_tool(
        model=quiz.GRADING_MODEL,
        max_tokens=100,
        tool_name="verify_quiz",
        output_model=quiz.VerificationOutput,
        tool_schema={"type": "object"},
        system="Check support.",
        prompt="Only source excerpts.",
    )

    assert result.results[0].supported is True
    assert captured["tool_choice"] == {"type": "tool", "name": "verify_quiz"}
    assert captured["temperature"] == 0


def test_verifier_filters_invalid_citations_before_model_review(monkeypatch):
    questions = [
        _generated_question("multiple_choice", 1),
        _generated_question("descriptive", 2),
    ]
    questions[0].citations[0] = quiz.Citation(
        note_id=uuid.uuid4(),
        chunk_index=99,
        quote="citation from another note",
    )
    captured = {}

    def fake_call_tool(**kwargs):
        captured["prompt"] = kwargs["prompt"]
        return quiz.VerificationOutput(
            results=[quiz.VerificationResult(question_index=1, supported=True)]
        )

    monkeypatch.setattr(quiz, "_call_tool", fake_call_tool)

    assert quiz.verify_questions(questions, [SOURCE]) == {1}
    assert "question_index\\\": 0" not in captured["prompt"]


def test_grader_scores_only_criteria_with_quotes_present_in_answer(monkeypatch):
    answer = "Net force equals mass times acceleration."

    def fake_call_tool(**kwargs):
        return quiz.GradeOutput(
            criteria=[
                quiz.CriterionGrade(
                    criterion_index=0,
                    present=True,
                    evidence_quote="mass times acceleration",
                ),
                quiz.CriterionGrade(
                    criterion_index=1,
                    present=True,
                    evidence_quote="mass is present",
                ),
                quiz.CriterionGrade(
                    criterion_index=2,
                    present=False,
                    evidence_quote=None,
                ),
            ]
        )

    monkeypatch.setattr(quiz, "_call_tool", fake_call_tool)
    result = quiz.grade_answer(["net force", "mass", "acceleration"], answer)

    assert result["score"] == 33.33
    assert [item["present"] for item in result["criteria"]] == [True, False, False]
    assert result["missed"] == ["mass", "acceleration"]


@pytest.fixture
def quiz_api_without_consent(monkeypatch):
    child_id = str(uuid.uuid4())
    parent_id = str(uuid.uuid4())
    session_id = str(uuid.uuid4())
    state = {"child_id": child_id, "parent_id": parent_id, "session_id": session_id}

    async def select_one(table, params):
        assert table == "sessions"
        return {
            "id": session_id,
            "planned_minutes": 45,
            "started_at": (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),
            "status": "active",
            "syllabus_text": "Newton's laws of motion",
        }

    async def select_many(table, params):
        if table == "family_links":
            return [{"parent_id": parent_id}]
        assert table == "note_processing_consents"
        return []

    async def rpc(*_args, **_kwargs):
        pytest.fail("Note retrieval must not run without current consent")

    monkeypatch.setattr(db, "select_one", select_one)
    monkeypatch.setattr(db, "select_many", select_many)
    monkeypatch.setattr(db, "rpc", rpc)
    app.dependency_overrides[get_current_user] = lambda: AuthUser(id=child_id, role="child")
    client = TestClient(app, raise_server_exceptions=False)
    yield client, state
    app.dependency_overrides.clear()


def test_quiz_generation_stops_before_retrieval_without_consent(quiz_api_without_consent):
    client, state = quiz_api_without_consent

    response = client.post(f"/sessions/{state['session_id']}/quiz")

    assert response.status_code == 403
    assert response.json()["detail"] == "Current child and parent consent is required"


@pytest.fixture
def quiz_api_with_consent(monkeypatch):
    child_id = str(uuid.uuid4())
    parent_id = str(uuid.uuid4())
    session_id = str(uuid.uuid4())
    quiz_id = str(uuid.uuid4())
    state = {
        "child_id": child_id,
        "parent_id": parent_id,
        "session_id": session_id,
        "quiz_id": quiz_id,
        "session_status": "active",
        "quiz": None,
        "questions": [],
        "question_chunks": [],
        "authenticity_signal_consents": [],
        "attempt": None,
    }

    async def select_one(table, params):
        if table == "sessions":
            return {
                "id": session_id,
                "planned_minutes": 45,
                "started_at": (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),
                "status": state["session_status"],
                "syllabus_text": "Newton's laws of motion",
            }
        if table == "quizzes":
            if params.get("session_id") == f"eq.{session_id}":
                return state["quiz"]
            return state["quiz"] if params.get("id") == f"eq.{quiz_id}" else None
        if table == "quiz_questions":
            question_id = params.get("id", "").removeprefix("eq.")
            return next(
                (question for question in state["questions"] if question["id"] == question_id),
                None,
            )
        if table == "quiz_attempts":
            return None
        pytest.fail(f"Unexpected select_one table: {table}")

    async def select_many(table, params):
        if table == "family_links":
            return [{"parent_id": parent_id}]
        if table == "note_processing_consents":
            now = datetime.now(timezone.utc).isoformat()
            return [
                {
                    "actor_id": child_id,
                    "actor_role": "child",
                    "consented": True,
                    "policy_version": main.NOTE_PROCESSING_POLICY_VERSION,
                    "updated_at": now,
                },
                {
                    "actor_id": parent_id,
                    "actor_role": "parent",
                    "consented": True,
                    "policy_version": main.NOTE_PROCESSING_POLICY_VERSION,
                    "updated_at": now,
                },
            ]
        if table == "authenticity_signal_consents":
            return state["authenticity_signal_consents"]
        if table == "quiz_questions":
            return state["questions"]
        pytest.fail(f"Unexpected select_many table: {table}")

    async def rpc(function, _arguments):
        if function == "get_session_note_chunk_corpus":
            return [{"total_count": 1, **SOURCE}]
        if function == "search_note_chunks":
            return [SOURCE]
        pytest.fail(f"Unexpected RPC: {function}")

    async def insert(table, row):
        if table == "quizzes":
            state["quiz"] = {
                **row,
                "id": quiz_id,
                "session_id": session_id,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "completed_at": None,
            }
            return state["quiz"]
        if table == "quiz_attempts":
            state["attempt"] = {**row, "id": str(uuid.uuid4())}
            return state["attempt"]
        if table == "quiz_questions":
            saved = {
                **row,
                "id": str(uuid.uuid4()),
                "answer_text": None,
                "grading": None,
                "score": None,
                "answer_signals": None,
                "answered_at": None,
            }
            state["questions"].append(saved)
            return saved
        pytest.fail(f"Unexpected insert table: {table}")

    async def insert_many(table, rows):
        assert table == "question_chunks"
        state["question_chunks"].extend(rows)

    async def update(table, params, row):
        if table == "quizzes":
            state["quiz"].update(row)
            return [state["quiz"]]
        assert table == "quiz_questions"
        question_id = params["id"].removeprefix("eq.")
        question = next(question for question in state["questions"] if question["id"] == question_id)
        question.update(row)
        return [question]

    monkeypatch.setattr(db, "select_one", select_one)
    monkeypatch.setattr(db, "select_many", select_many)
    monkeypatch.setattr(db, "rpc", rpc)
    monkeypatch.setattr(db, "insert", insert)
    monkeypatch.setattr(db, "insert_many", insert_many)
    monkeypatch.setattr(db, "update", update)
    monkeypatch.setattr(main, "embed_query", lambda _query: [0.0] * 384)
    monkeypatch.setattr(main, "hybrid_search", lambda *_args: [SOURCE])
    monkeypatch.setattr(main, "_require_anthropic_configuration", lambda: None)
    monkeypatch.setattr(
        main.quiz_service,
        "generate_questions",
        lambda _syllabus, _chunks: quiz.GeneratedQuiz(
            questions=[
                _generated_question("multiple_choice", 1),
                _generated_question("multiple_choice", 2),
                _generated_question("descriptive", 3),
                _generated_question("descriptive", 4),
            ]
        ),
    )
    monkeypatch.setattr(main.quiz_service, "verify_questions", lambda *_args: {0, 1, 2, 3})
    app.dependency_overrides[get_current_user] = lambda: AuthUser(id=child_id, role="child")
    client = TestClient(app, raise_server_exceptions=False)
    yield client, state
    app.dependency_overrides.clear()


def test_quiz_generation_persists_verified_questions_without_exposing_answer_keys(
    quiz_api_with_consent,
):
    client, state = quiz_api_with_consent
    state["session_status"] = "completed"

    response = client.post(f"/sessions/{state['session_id']}/quiz")

    assert response.status_code == 201
    result = response.json()
    assert result["status"] == "in_progress"
    assert len(result["questions"]) == 4
    assert len(state["question_chunks"]) == 4
    assert all("answer_key" not in question for question in result["questions"])


def test_multiple_choice_answers_are_graded_locally(quiz_api_with_consent, monkeypatch):
    client, state = quiz_api_with_consent
    created = client.post(f"/sessions/{state['session_id']}/quiz")
    question = state["questions"][0]
    monkeypatch.setattr(
        main.quiz_service,
        "grade_answer",
        lambda *_args: pytest.fail("Multiple-choice answers should not use Anthropic"),
    )

    response = client.post(
        f"/quizzes/{state['quiz_id']}/questions/{question['id']}/answer",
        json={"answer": question["answer_key"]},
    )

    assert created.status_code == 201
    assert response.status_code == 200
    answered = next(item for item in response.json()["questions"] if item["id"] == question["id"])
    assert answered["score"] == 100
    assert answered["grading"] == {"correct": True}


def test_written_answer_signals_require_both_consents(quiz_api_with_consent):
    client, state = quiz_api_with_consent
    created = client.post(f"/sessions/{state['session_id']}/quiz")
    question = next(row for row in state["questions"] if row["question_type"] == "descriptive")

    response = client.post(
        f"/quizzes/{state['quiz_id']}/questions/{question['id']}/answer",
        json={
            "answer": "The net force equals mass times acceleration.",
            "answer_signals": {
                "input_duration_ms": 12000,
                "keypress_count": 48,
                "correction_count": 2,
                "paste_count": 1,
            },
        },
    )

    assert created.status_code == 201
    assert response.status_code == 403
    assert question["answer_text"] is None


def test_written_answer_stores_only_aggregate_signals_after_both_consents(
    quiz_api_with_consent,
    monkeypatch,
):
    client, state = quiz_api_with_consent
    created = client.post(f"/sessions/{state['session_id']}/quiz")
    question = next(row for row in state["questions"] if row["question_type"] == "descriptive")
    state["authenticity_signal_consents"] = [
        {
            "actor_id": state["child_id"],
            "actor_role": "child",
            "consented": True,
            "policy_version": main.AUTHENTICITY_SIGNAL_POLICY_VERSION,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
        {
            "actor_id": state["parent_id"],
            "actor_role": "parent",
            "consented": True,
            "policy_version": main.AUTHENTICITY_SIGNAL_POLICY_VERSION,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
    ]
    monkeypatch.setattr(
        main.quiz_service,
        "grade_answer",
        lambda *_args: {"score": 50.0, "criteria": [], "missed": []},
    )
    answer = "The net force equals mass times acceleration."

    response = client.post(
        f"/quizzes/{state['quiz_id']}/questions/{question['id']}/answer",
        json={
            "answer": answer,
            "answer_signals": {
                "input_duration_ms": 12000,
                "keypress_count": 48,
                "correction_count": 2,
                "paste_count": 1,
            },
        },
    )

    assert created.status_code == 201
    assert response.status_code == 200
    assert question["answer_signals"] == {
        "input_duration_ms": 12000,
        "keypress_count": 48,
        "correction_count": 2,
        "paste_count": 1,
        "answer_length": len(answer),
    }
    assert response.json()["questions"][question["position"]]["answer_signals"] == question["answer_signals"]
    assert "keystrokes" not in question["answer_signals"]


def test_completed_quiz_snapshots_observed_signals_in_attempt(quiz_api_with_consent):
    import asyncio

    client, state = quiz_api_with_consent
    created = client.post(f"/sessions/{state['session_id']}/quiz")
    assert created.status_code == 201

    signals = {
        "input_duration_ms": 12000,
        "keypress_count": 48,
        "correction_count": 2,
        "paste_count": 1,
        "answer_length": 45,
    }
    for question in state["questions"]:
        question.update(
            {
                "answer_text": "A saved answer",
                "grading": {"score": 100},
                "score": 100,
                "answered_at": datetime.now(timezone.utc).isoformat(),
            }
        )
    state["questions"][2]["answer_signals"] = signals
    state["questions"].append(
        {
            "id": str(uuid.uuid4()),
            "quiz_id": state["quiz_id"],
            "child_id": state["child_id"],
            "position": 4,
            "question_type": "follow_up",
            "question_text": "Explain the example in more detail.",
            "choices": [],
            "answer_key": None,
            "rubric": ["A supported point", "Another supported point", "A third supported point"],
            "citations_snapshot": [],
            "answer_text": "A follow-up answer",
            "grading": {"score": 100},
            "score": 100,
            "answer_signals": None,
            "answered_at": datetime.now(timezone.utc).isoformat(),
        }
    )

    asyncio.run(main._complete_quiz_if_ready(state["quiz"], state["child_id"]))

    assert state["attempt"]["authenticity"] == {
        "status": "evidence_only",
        "answer_signals": [
            {
                "question_position": 2,
                "question_type": "descriptive",
                **signals,
            }
        ],
    }
