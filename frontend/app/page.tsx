"use client";

import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { apiFetch, logout, supabase, watchSignOut } from "../lib/auth";
import { useIdleLogout } from "../lib/useIdleLogout";

type Role = "parent" | "sibling_viewer" | "child";
type Child = { id: string; display_name: string | null; duration_minutes: number | null };
type Alert = {
  id: string;
  alert_type: "violation_threshold" | "missed_heartbeat";
  detail: Record<string, unknown>;
  created_at: string;
  resolved_at: string | null;
};
type BadgeCode = "first_completed_session" | "three_day_streak" | "seven_day_streak";
type Badge = { id: string; badge_code: BadgeCode; awarded_at: string };
type DailyReport = {
  child_id: string;
  report_date: string;
  timezone: "UTC";
  generated_at: string;
  report: {
    session_count: number;
    planned_minutes: number;
    actual_minutes: number;
    violation_count: number;
    quiz_count: number;
    average_quiz_score: number | null;
    presence_percentage: number | null;
    badges: { badge_code: BadgeCode; awarded_at: string }[];
  };
};
type Event = {
  type: string;
  payload: Record<string, unknown>;
  created_at: string;
};
type SessionHistory = {
  id: string;
  started_at: string;
  planned_minutes: number;
  status: "active" | "completed" | "abandoned";
  ended_at: string | null;
  violation_count: number;
  syllabus_text: string | null;
};
type QuizGrade = {
  correct?: boolean;
  score?: number;
  missed?: string[];
  criteria?: { criterion: string; present: boolean; evidence_quote: string | null }[];
};
type QuizQuestionResult = {
  question_type: "multiple_choice" | "descriptive" | "follow_up";
  question_text: string;
  rubric: string[];
  citations: { note_id: string; chunk_index: number; quote: string }[];
  answer_text: string;
  grading: QuizGrade;
  score: number;
};
type AnswerSignalMetrics = {
  input_duration_ms: number;
  keypress_count: number;
  correction_count: number;
  paste_count: number;
  answer_length: number;
};
type AnswerSignalSummary = AnswerSignalMetrics & {
  question_position: number;
  question_type: "descriptive" | "follow_up";
};
type AnswerSignalDraft = {
  startedAt: number | null;
  keypress_count: number;
  correction_count: number;
  paste_count: number;
};
type QuizHistory = {
  id: string;
  session_id: string | null;
  score: number | null;
  created_at: string;
};
type QuizAttemptDetail = {
  rubric: { questions?: QuizQuestionResult[] } | null;
  authenticity: { status: "evidence_only"; answer_signals: AnswerSignalSummary[] } | null;
};
type ActiveStudySession = {
  id: string;
  planned_minutes: number;
  started_at: string;
  syllabus_text: string | null;
  violation_count: number;
};
type StudentQuizQuestion = {
  id: string;
  position: number;
  question_type: "multiple_choice" | "descriptive" | "follow_up";
  question_text: string;
  choices: string[];
  answer_text: string | null;
  grading: QuizGrade | null;
  score: number | null;
  rubric: string[] | null;
  answer_signals: AnswerSignalMetrics | null;
  answered_at: string | null;
};
type StudentQuiz = {
  id: string;
  session_id: string;
  status: "in_progress" | "completed";
  questions: StudentQuizQuestion[];
  score: number | null;
  created_at: string;
  completed_at: string | null;
};
type NoteProcessingConsent = {
  policy_version: string;
  actor_consented: boolean;
  child_consented: boolean;
  child_consented_at: string | null;
  parent_consented: boolean;
  parent_consented_at: string | null;
  enabled: boolean;
};
type ParentConsentState = { childId: string; consent: NoteProcessingConsent };
type Rule = { id: string; domain: string };
type Overview = {
  child: Child;
  active_session: {
    started_at: string;
    planned_minutes: number;
    violation_count: number;
    syllabus_text: string | null;
  } | null;
  session_history: SessionHistory[];
  quiz_history: QuizHistory[];
  recent_events: Event[];
  alerts: Alert[];
  site_rules: Rule[];
  badges: Badge[];
};
type CreatedMember = { email: string; temporary_password: string };

async function responseError(response: Response) {
  try {
    const body = await response.json();
    return typeof body.detail === "string" ? body.detail : `Request failed (${response.status}).`;
  } catch {
    return `Request failed (${response.status}).`;
  }
}

function badgeName(code: BadgeCode) {
  return {
    first_completed_session: "First completed session",
    three_day_streak: "Three-day study streak",
    seven_day_streak: "Seven-day study streak",
  }[code];
}

function DailyReportPanel({
  report,
  reportDate,
  maxDate,
  badges,
  onDateChange,
  onRefresh,
}: {
  report: DailyReport | null;
  reportDate: string;
  maxDate: string;
  badges: Badge[];
  onDateChange: (value: string) => void;
  onRefresh: () => void;
}) {
  return (
    <section className="panel">
      <div className="section-heading">
        <div><p className="eyebrow">DAILY SUMMARY · UTC</p><h2>Study report</h2></div>
        <div>
          <label>Report date<input type="date" value={reportDate} max={maxDate} onChange={(event) => {
            if (event.target.value) onDateChange(event.target.value);
          }} /></label>
          <button className="text-button" type="button" onClick={onRefresh}>Refresh report</button>
        </div>
      </div>
      {report ? (
        <>
          <div className="summary-grid">
            <article className="summary-card"><span className="muted">Study time</span><strong>{report.report.actual_minutes} / {report.report.planned_minutes} min</strong><span className="small-muted">{report.report.session_count} sessions</span></article>
            <article className="summary-card"><span className="muted">Blocked-site attempts</span><strong>{report.report.violation_count}</strong><span className="small-muted">Evidence, not a judgment</span></article>
            <article className="summary-card"><span className="muted">Quiz average</span><strong>{report.report.average_quiz_score === null ? "—" : `${report.report.average_quiz_score}%`}</strong><span className="small-muted">{report.report.quiz_count} completed quizzes</span></article>
            <article className="summary-card"><span className="muted">Camera presence</span><strong>{report.report.presence_percentage === null ? "Not collected" : `${report.report.presence_percentage}%`}</strong><span className="small-muted">Does not represent attention</span></article>
          </div>
          <p className="muted">Badges earned this day: {report.report.badges.length ? report.report.badges.map((badge) => badgeName(badge.badge_code)).join(", ") : "none"}.</p>
        </>
      ) : <p className="muted">Loading report…</p>}
      <div>
        <h3>Completion badges</h3>
        {badges.length
          ? <ul className="item-list">{badges.map((badge) => <li key={badge.id}><span>{badgeName(badge.badge_code)}</span><small>{new Date(badge.awarded_at).toLocaleDateString()}</small></li>)}</ul>
          : <p className="muted">No badges earned yet. Badges recognize completed sessions and streaks; they do not rank or penalize students.</p>}
      </div>
    </section>
  );
}

export default function DashboardPage() {
  const router = useRouter();
  const [clock, setClock] = useState(0);
  const [role, setRole] = useState<Role | null>(null);
  const [children, setChildren] = useState<Child[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const selectedIdRef = useRef("");
  const [overview, setOverview] = useState<Overview | null>(null);
  const [dailyReport, setDailyReport] = useState<DailyReport | null>(null);
  const [childBadges, setChildBadges] = useState<Badge[]>([]);
  const [reportDate, setReportDate] = useState(
    () => new Date(Date.now() - 24 * 60 * 60 * 1000).toISOString().slice(0, 10),
  );
  const [reportRefresh, setReportRefresh] = useState(0);
  const [parentConsent, setParentConsent] = useState<ParentConsentState | null>(null);
  const [childConsent, setChildConsent] = useState<NoteProcessingConsent | null>(null);
  const [parentAuthenticityConsent, setParentAuthenticityConsent] = useState<ParentConsentState | null>(null);
  const [childAuthenticityConsent, setChildAuthenticityConsent] = useState<NoteProcessingConsent | null>(null);
  const [activeStudySession, setActiveStudySession] = useState<ActiveStudySession | null>(null);
  const [studentQuiz, setStudentQuiz] = useState<StudentQuiz | null>(null);
  const [quizAnswers, setQuizAnswers] = useState<Record<string, string>>({});
  const answerSignalDrafts = useRef<Record<string, AnswerSignalDraft>>({});
  const [quizDetails, setQuizDetails] = useState<Record<string, QuizAttemptDetail>>({});
  const [quizDetailLoading, setQuizDetailLoading] = useState("");
  const [duration, setDuration] = useState("45");
  const [newDomain, setNewDomain] = useState("");
  const [memberEmail, setMemberEmail] = useState("");
  const [memberName, setMemberName] = useState("");
  const [createdMember, setCreatedMember] = useState<CreatedMember | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const signOutAndRedirect = useCallback(async () => {
    try {
      await logout();
      router.replace("/login");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not sign out.");
    }
  }, [router]);

  const idleLogout = useCallback(() => { void signOutAndRedirect(); }, [signOutAndRedirect]);
  useIdleLogout(30, idleLogout);

  const refreshChildren = useCallback(async () => {
    const response = await apiFetch("/children");
    if (!response.ok) throw new Error(await responseError(response));
    const rows = (await response.json()) as Child[];
    setChildren(rows);
    const selected = rows.find((child) => child.id === selectedIdRef.current) || rows[0];
    selectedIdRef.current = selected?.id || "";
    setSelectedId(selectedIdRef.current);
    setDuration(String(selected?.duration_minutes ?? 45));
  }, []);

  useEffect(() => {
    let active = true;
    const stopWatching = watchSignOut(() => router.replace("/login"));
    async function initialize() {
      try {
        const { data: { session } } = await supabase.auth.getSession();
        if (!session) {
          router.replace("/login");
          return;
        }
        const response = await apiFetch("/me");
        if (!response.ok) throw new Error(await responseError(response));
        const current = (await response.json()) as { role: Role };
        if (!active) return;
        setRole(current.role);
        if (current.role !== "child") await refreshChildren();
      } catch (reason) {
        if (active) setError(reason instanceof Error ? reason.message : "Could not load the dashboard.");
      } finally {
        if (active) setLoading(false);
      }
    }
    void initialize();
    return () => {
      active = false;
      stopWatching();
    };
  }, [refreshChildren, router]);

  useEffect(() => {
    if (!selectedId) return;
    let active = true;
    async function loadOverview() {
      try {
        const response = await apiFetch(`/children/${selectedId}/overview`);
        if (!response.ok) throw new Error(await responseError(response));
        const data = (await response.json()) as Overview;
        if (active) {
          setOverview(data);
        }
      } catch (reason) {
        if (active) setError(reason instanceof Error ? reason.message : "Could not load child details.");
      }
    }
    void loadOverview();
    const timer = window.setInterval(loadOverview, 15_000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [selectedId]);

  useEffect(() => {
    if (role !== "child" && !selectedId) return;
    let active = true;
    async function loadDailyReport() {
      try {
        const path = role === "child"
          ? `/me/daily-reports/${reportDate}`
          : `/children/${selectedId}/daily-reports/${reportDate}`;
        const response = await apiFetch(path);
        if (!response.ok) throw new Error(await responseError(response));
        if (active) setDailyReport((await response.json()) as DailyReport);
      } catch (reason) {
        if (active) setError(reason instanceof Error ? reason.message : "Could not load the daily report.");
      }
    }
    void loadDailyReport();
    return () => { active = false; };
  }, [role, selectedId, reportDate, reportRefresh]);

  useEffect(() => {
    if (role !== "child") return;
    let active = true;
    async function loadBadges() {
      try {
        const response = await apiFetch("/me/badges");
        if (!response.ok) throw new Error(await responseError(response));
        if (active) setChildBadges((await response.json()) as Badge[]);
      } catch (reason) {
        if (active) setError(reason instanceof Error ? reason.message : "Could not load badges.");
      }
    }
    void loadBadges();
    return () => { active = false; };
  }, [role]);

  useEffect(() => {
    if (role !== "parent" || !selectedId) return;
    let active = true;
    async function loadConsent() {
      try {
        const response = await apiFetch(`/children/${selectedId}/note-processing-consent`);
        if (!response.ok) throw new Error(await responseError(response));
        if (active) {
          setParentConsent({
            childId: selectedId,
            consent: (await response.json()) as NoteProcessingConsent,
          });
        }
      } catch (reason) {
        if (active) setError(reason instanceof Error ? reason.message : "Could not load consent status.");
      }
    }
    void loadConsent();
    return () => { active = false; };
  }, [role, selectedId]);

  useEffect(() => {
    if (role !== "parent" || !selectedId) return;
    let active = true;
    async function loadConsent() {
      try {
        const response = await apiFetch(`/children/${selectedId}/authenticity-consent`);
        if (!response.ok) throw new Error(await responseError(response));
        if (active) {
          setParentAuthenticityConsent({
            childId: selectedId,
            consent: (await response.json()) as NoteProcessingConsent,
          });
        }
      } catch (reason) {
        if (active) setError(reason instanceof Error ? reason.message : "Could not load answer-signal consent.");
      }
    }
    void loadConsent();
    return () => { active = false; };
  }, [role, selectedId]);

  useEffect(() => {
    if (role !== "child") return;
    let active = true;
    async function loadConsent() {
      try {
        const response = await apiFetch("/me/note-processing-consent");
        if (!response.ok) throw new Error(await responseError(response));
        if (active) setChildConsent((await response.json()) as NoteProcessingConsent);
      } catch (reason) {
        if (active) setError(reason instanceof Error ? reason.message : "Could not load consent status.");
      }
    }
    void loadConsent();
    const timer = window.setInterval(loadConsent, 15_000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [role]);

  useEffect(() => {
    if (!childAuthenticityConsent?.enabled) answerSignalDrafts.current = {};
  }, [childAuthenticityConsent?.enabled]);

  useEffect(() => {
    if (role !== "child") return;
    let active = true;
    async function loadConsent() {
      try {
        const response = await apiFetch("/me/authenticity-consent");
        if (!response.ok) throw new Error(await responseError(response));
        if (active) setChildAuthenticityConsent((await response.json()) as NoteProcessingConsent);
      } catch (reason) {
        if (active) setError(reason instanceof Error ? reason.message : "Could not load answer-signal consent.");
      }
    }
    void loadConsent();
    const timer = window.setInterval(loadConsent, 15_000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [role]);

  useEffect(() => {
    if (role !== "child") return;
    let active = true;
    async function loadActiveSession() {
      try {
        const response = await apiFetch("/me/quiz-session");
        if (!response.ok) throw new Error(await responseError(response));
        if (active) setActiveStudySession((await response.json()) as ActiveStudySession | null);
      } catch (reason) {
        if (active) setError(reason instanceof Error ? reason.message : "Could not load the active session.");
      }
    }
    void loadActiveSession();
    const timer = window.setInterval(loadActiveSession, 15_000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [role]);

  useEffect(() => {
    const sessionId = activeStudySession?.id;
    if (role !== "child" || !childConsent?.enabled || !sessionId) return;
    let active = true;
    async function loadQuiz() {
      try {
        const response = await apiFetch(`/sessions/${sessionId}/quiz`);
        if (!response.ok) throw new Error(await responseError(response));
        if (active) setStudentQuiz((await response.json()) as StudentQuiz | null);
      } catch (reason) {
        if (active) setError(reason instanceof Error ? reason.message : "Could not load the session quiz.");
      }
    }
    void loadQuiz();
    return () => { active = false; };
  }, [role, childConsent?.enabled, activeStudySession?.id]);

  useEffect(() => {
    const timer = window.setInterval(() => setClock(Date.now()), 1_000);
    return () => window.clearInterval(timer);
  }, []);

  async function submitDuration(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selectedId) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const response = await apiFetch(`/children/${selectedId}/study-settings`, {
        method: "PUT",
        body: JSON.stringify({ duration_minutes: Number(duration) }),
      });
      if (!response.ok) throw new Error(await responseError(response));
      setNotice("Daily study duration saved.");
      setDuration(String(Number(duration)));
      await refreshChildren();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not save duration.");
    } finally {
      setBusy(false);
    }
  }

  async function addRule(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selectedId) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const response = await apiFetch(`/children/${selectedId}/site-rules`, {
        method: "POST",
        body: JSON.stringify({ domain: newDomain }),
      });
      if (!response.ok) throw new Error(await responseError(response));
      setNewDomain("");
      setNotice("Blocked domain added. It applies to the next study session.");
      await refreshOverview();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not add domain.");
    } finally {
      setBusy(false);
    }
  }

  async function removeRule(domain: string) {
    if (!selectedId) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const response = await apiFetch(`/children/${selectedId}/site-rules/${encodeURIComponent(domain)}`, {
        method: "DELETE",
      });
      if (!response.ok) throw new Error(await responseError(response));
      setNotice("Blocked domain removed. The active session keeps its current rules.");
      await refreshOverview();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not remove domain.");
    } finally {
      setBusy(false);
    }
  }

  async function addChild(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setNotice("");
    setCreatedMember(null);
    try {
      const response = await apiFetch("/members", {
        method: "POST",
        body: JSON.stringify({ member_role: "child", email: memberEmail, display_name: memberName }),
      });
      if (!response.ok) throw new Error(await responseError(response));
      const created = (await response.json()) as CreatedMember;
      setCreatedMember(created);
      setMemberEmail("");
      setMemberName("");
      await refreshChildren();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not create child account.");
    } finally {
      setBusy(false);
    }
  }

  async function refreshOverview() {
    if (!selectedId) return;
    const response = await apiFetch(`/children/${selectedId}/overview`);
    if (!response.ok) throw new Error(await responseError(response));
    setOverview((await response.json()) as Overview);
  }

  function changeReportDate(value: string) {
    setDailyReport(null);
    setReportDate(value);
  }

  function refreshDailyReport() {
    setDailyReport(null);
    setReportRefresh((previous) => previous + 1);
  }

  async function loadQuizAttemptDetail(attemptId: string) {
    if (!selectedId || quizDetails[attemptId]) return;
    setQuizDetailLoading(attemptId);
    try {
      const response = await apiFetch(`/children/${selectedId}/quiz-attempts/${attemptId}`);
      if (!response.ok) throw new Error(await responseError(response));
      const detail = (await response.json()) as QuizAttemptDetail;
      setQuizDetails((previous) => ({
        ...previous,
        [attemptId]: detail,
      }));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not load quiz details.");
    } finally {
      setQuizDetailLoading("");
    }
  }

  async function changeParentConsent(consented: boolean) {
    if (!selectedId) return;
    const childId = selectedId;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const response = await apiFetch(`/children/${childId}/note-processing-consent`, {
        method: "POST",
        body: JSON.stringify({ consented }),
      });
      if (!response.ok) throw new Error(await responseError(response));
      setParentConsent({
        childId,
        consent: (await response.json()) as NoteProcessingConsent,
      });
      setNotice(consented ? "Parent consent recorded." : "Parent consent withdrawn.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not update consent.");
    } finally {
      setBusy(false);
    }
  }

  async function changeChildConsent(consented: boolean) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const response = await apiFetch("/me/note-processing-consent", {
        method: "POST",
        body: JSON.stringify({ consented }),
      });
      if (!response.ok) throw new Error(await responseError(response));
      setChildConsent((await response.json()) as NoteProcessingConsent);
      setNotice(consented ? "Your consent is recorded." : "Your consent has been withdrawn.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not update consent.");
    } finally {
      setBusy(false);
    }
  }

  async function changeParentAuthenticityConsent(consented: boolean) {
    if (!selectedId) return;
    const childId = selectedId;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const response = await apiFetch(`/children/${childId}/authenticity-consent`, {
        method: "POST",
        body: JSON.stringify({ consented }),
      });
      if (!response.ok) throw new Error(await responseError(response));
      setParentAuthenticityConsent({
        childId,
        consent: (await response.json()) as NoteProcessingConsent,
      });
      setNotice(consented ? "Parent answer-signal consent recorded." : "Parent answer-signal consent withdrawn.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not update answer-signal consent.");
    } finally {
      setBusy(false);
    }
  }

  async function changeChildAuthenticityConsent(consented: boolean) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const response = await apiFetch("/me/authenticity-consent", {
        method: "POST",
        body: JSON.stringify({ consented }),
      });
      if (!response.ok) throw new Error(await responseError(response));
      setChildAuthenticityConsent((await response.json()) as NoteProcessingConsent);
      setNotice(consented ? "Your answer-signal consent is recorded." : "Your answer-signal consent has been withdrawn.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not update answer-signal consent.");
    } finally {
      setBusy(false);
    }
  }

  function getAnswerSignalDraft(questionId: string) {
    let draft = answerSignalDrafts.current[questionId];
    if (!draft) {
      draft = { startedAt: null, keypress_count: 0, correction_count: 0, paste_count: 0 };
      answerSignalDrafts.current[questionId] = draft;
    }
    return draft;
  }

  function recordAnswerKey(questionId: string, key: string, repeat: boolean) {
    if (!childAuthenticityConsent?.enabled || repeat) return;
    const draft = getAnswerSignalDraft(questionId);
    draft.startedAt ??= performance.now();
    if (key.length === 1 || key === "Backspace" || key === "Delete" || key === "Enter") {
      draft.keypress_count += 1;
    }
    if (key === "Backspace" || key === "Delete") draft.correction_count += 1;
  }

  function recordAnswerPaste(questionId: string) {
    if (!childAuthenticityConsent?.enabled) return;
    const draft = getAnswerSignalDraft(questionId);
    draft.startedAt ??= performance.now();
    draft.paste_count += 1;
  }

  function answerSignalsFor(questionId: string, submittedAt: number) {
    if (!childAuthenticityConsent?.enabled) return undefined;
    const draft = answerSignalDrafts.current[questionId];
    if (!draft || draft.startedAt === null) return undefined;
    return {
      input_duration_ms: Math.max(0, Math.round(submittedAt - draft.startedAt)),
      keypress_count: draft.keypress_count,
      correction_count: draft.correction_count,
      paste_count: draft.paste_count,
    };
  }

  async function createSessionQuiz() {
    if (!activeStudySession || !childConsent?.enabled) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const response = await apiFetch(`/sessions/${activeStudySession.id}/quiz`, { method: "POST" });
      if (!response.ok) throw new Error(await responseError(response));
      setStudentQuiz((await response.json()) as StudentQuiz);
      setNotice("Your session quiz is ready.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not create the session quiz.");
    } finally {
      setBusy(false);
    }
  }

  async function submitQuizAnswer(event: FormEvent<HTMLFormElement>, questionId: string) {
    event.preventDefault();
    if (!studentQuiz) return;
    const answer = quizAnswers[questionId]?.trim();
    if (!answer) return;
    const question = studentQuiz.questions.find((item) => item.id === questionId);
    if (!question) return;
    const submittedAt = event.timeStamp;
    const answerSignals = question.question_type === "multiple_choice"
      ? undefined
      : answerSignalsFor(questionId, submittedAt);
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const response = await apiFetch(
        `/quizzes/${studentQuiz.id}/questions/${questionId}/answer`,
        {
          method: "POST",
          body: JSON.stringify({
            answer,
            ...(answerSignals ? { answer_signals: answerSignals } : {}),
          }),
        },
      );
      if (!response.ok) throw new Error(await responseError(response));
      setStudentQuiz((await response.json()) as StudentQuiz);
      setQuizAnswers((previous) => ({ ...previous, [questionId]: "" }));
      delete answerSignalDrafts.current[questionId];
      setNotice("Answer recorded.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not submit the answer.");
    } finally {
      setBusy(false);
    }
  }

  if (loading) return <main className="page-shell"><p className="muted">Loading ILAN…</p></main>;
  if (role === "child") {
    const activeQuiz = childConsent?.enabled
      && studentQuiz?.session_id === activeStudySession?.id
      ? studentQuiz
      : null;
    const nextQuestion = activeQuiz?.questions.find((question) => question.answer_text === null);
    return (
      <main className="page-shell">
        <header className="topbar"><Link className="brand" href="/">ILAN</Link><button className="quiet-button" onClick={() => void signOutAndRedirect()}>Sign out</button></header>
        <section className="panel"><h1>Use the ILAN extension</h1><p className="muted">The browser extension is where study sessions are started and monitored.</p></section>
        {error && <p className="error banner" role="alert">{error}</p>}
        {notice && <p className="success banner" role="status">{notice}</p>}
        <DailyReportPanel
          report={dailyReport}
          reportDate={reportDate}
          maxDate={new Date().toISOString().slice(0, 10)}
          badges={childBadges}
          onDateChange={changeReportDate}
          onRefresh={refreshDailyReport}
        />
        <section className="panel">
          <p className="eyebrow">PRIVACY CHOICE</p>
          <h2>AI quiz processing</h2>
          <p className="muted">If both consents are current, selected note excerpts and your syllabus are sent to Anthropic to create questions, and your written answers are sent for rubric grading. This page sends nothing until you request a quiz or submit an answer. Consent is tied to this notice, so earlier versions must be renewed. You can withdraw consent at any time; at least one linked parent&apos;s current consent is also required.</p>
          <p>Your consent: <strong>{childConsent?.actor_consented ? "Granted" : "Not granted"}</strong></p>
          <p>Parent consent: <strong>{childConsent?.parent_consented ? "Granted" : "Not granted"}</strong></p>
          <p>Consent gate: <strong>{childConsent?.enabled ? "Both consents recorded" : "Waiting for both consents"}</strong></p>
          <button className="primary-button" disabled={busy || !childConsent} onClick={() => void changeChildConsent(!childConsent?.actor_consented)}>
            {busy ? "Saving…" : childConsent?.actor_consented ? "Withdraw my consent" : "Give my consent"}
          </button>
        </section>
        <section className="panel">
          <p className="eyebrow">OPTIONAL · PRIVACY CHOICE</p>
          <h2>Answer interaction summaries</h2>
          <p className="muted">If you and a linked parent both opt in, ILAN records only the answer length, elapsed input time, keypress count, corrections, and paste count for written quiz answers. It does not record typed characters or clipboard contents. These are evidence only: there is no authenticity label, automatic punishment, or effect on quiz scores. Alternative input tools may not be reflected. Withdrawing consent stops new collection; previously saved summaries remain with quiz results.</p>
          <p>Your consent: <strong>{childAuthenticityConsent?.actor_consented ? "Granted" : "Not granted"}</strong></p>
          <p>Parent consent: <strong>{childAuthenticityConsent?.parent_consented ? "Granted" : "Not granted"}</strong></p>
          <p>Collection status: <strong>{childAuthenticityConsent?.enabled ? "Enabled by both consents" : "Off"}</strong></p>
          <button
            className="primary-button"
            disabled={busy || !childAuthenticityConsent}
            onClick={() => void changeChildAuthenticityConsent(!childAuthenticityConsent?.actor_consented)}
          >
            {busy
              ? "Saving…"
              : childAuthenticityConsent?.actor_consented
                ? "Withdraw answer-signal consent"
                : "Opt in to answer summaries"}
          </button>
        </section>
        <section className="panel">
          <p className="eyebrow">SESSION QUIZ</p>
          <h2>Check what you learned</h2>
          {activeStudySession ? (
            <p className="muted">Session syllabus: {activeStudySession.syllabus_text || "Not set"}</p>
          ) : (
            <p className="muted">Start a study session in the browser extension before creating a quiz.</p>
          )}
          {!childConsent?.enabled && <p className="muted">A current consent from you and at least one linked parent is required.</p>}
          {activeStudySession && !activeQuiz && (
            <button className="primary-button" disabled={busy || !childConsent?.enabled} onClick={() => void createSessionQuiz()}>
              {busy ? "Preparing quiz…" : "Create session quiz"}
            </button>
          )}
          {activeQuiz?.status === "completed" && (
            <p className="success" role="status">Quiz complete. Score: {activeQuiz.score ?? 0}%.</p>
          )}
          {activeQuiz?.questions.filter((question) => question.answer_text !== null).map((question) => (
            <details className="quiz-result" key={question.id}>
              <summary>Question {question.position + 1} · {question.score ?? 0}%</summary>
              <p>{question.question_text}</p>
              {question.grading?.correct !== undefined && (
                <p>{question.grading.correct ? "Correct" : "Not correct"}</p>
              )}
              {question.grading?.missed?.length ? (
                <p>Review: {question.grading.missed.join("; ")}</p>
              ) : null}
              {question.grading?.criteria?.map((criterion, index) => (
                <p key={`${question.id}-${index}`}>
                  {criterion.present ? "Covered" : "Missed"}: {criterion.criterion}
                  {criterion.evidence_quote ? ` — “${criterion.evidence_quote}”` : ""}
                </p>
              ))}
              {question.answer_signals && (
                <p className="muted">
                  Stored answer signals: {question.answer_signals.answer_length} characters,
                  {(question.answer_signals.input_duration_ms / 1000).toFixed(1)} seconds of input,
                  {question.answer_signals.keypress_count} keypresses,
                  {question.answer_signals.correction_count} corrections,
                  {question.answer_signals.paste_count} paste events. Evidence only; no authenticity score.
                </p>
              )}
            </details>
          ))}
          {nextQuestion && (
            <form className="quiz-answer-form" onSubmit={(event) => void submitQuizAnswer(event, nextQuestion.id)}>
              <h3>{nextQuestion.question_text}</h3>
              {nextQuestion.question_type === "multiple_choice" ? (
                <label>
                  Choose one answer
                  <select
                    required
                    value={quizAnswers[nextQuestion.id] || ""}
                    onChange={(event) => setQuizAnswers((previous) => ({
                      ...previous,
                      [nextQuestion.id]: event.target.value,
                    }))}
                  >
                    <option value="">Select an answer</option>
                    {nextQuestion.choices.map((choice) => <option key={choice}>{choice}</option>)}
                  </select>
                </label>
              ) : (
                <label>
                  Your answer
                  <textarea
                    required
                    maxLength={4000}
                    rows={5}
                    value={quizAnswers[nextQuestion.id] || ""}
                    onChange={(event) => setQuizAnswers((previous) => ({
                      ...previous,
                      [nextQuestion.id]: event.target.value,
                    }))}
                    onKeyDown={(event) => recordAnswerKey(nextQuestion.id, event.key, event.repeat)}
                    onPaste={() => recordAnswerPaste(nextQuestion.id)}
                  />
                </label>
              )}
              <button className="primary-button" disabled={busy || !quizAnswers[nextQuestion.id]?.trim()}>
                {busy ? "Submitting…" : "Submit answer"}
              </button>
            </form>
          )}
        </section>
      </main>
    );
  }

  const canManage = role === "parent";
  const currentOverview = selectedId && overview?.child.id === selectedId ? overview : null;
  const activeSession = currentOverview?.active_session;
  const remainingMinutes = activeSession && clock
    ? Math.max(0, Math.ceil((new Date(activeSession.started_at).getTime() + activeSession.planned_minutes * 60_000 - clock) / 60_000))
    : null;

  return (
    <main className="page-shell">
      <header className="topbar">
        <Link className="brand" href="/">ILAN</Link>
        <div className="topbar-actions">
          <span className="role-tag">{canManage ? "Parent view" : "Sibling view · read only"}</span>
          <button className="quiet-button" onClick={() => void signOutAndRedirect()}>Sign out</button>
        </div>
      </header>

      <section className="welcome-row">
        <div><p className="eyebrow">FAMILY DASHBOARD</p><h1>Study overview</h1></div>
        {children.length > 0 && (
          <label className="child-picker">
            Child
            <select value={selectedId} onChange={(event) => {
              const nextId = event.target.value;
              selectedIdRef.current = nextId;
              setSelectedId(nextId);
              setDailyReport(null);
              const child = children.find((item) => item.id === nextId);
              setDuration(String(child?.duration_minutes ?? 45));
            }}>
              {children.map((child) => <option key={child.id} value={child.id}>{child.display_name || "Student"}</option>)}
            </select>
          </label>
        )}
      </section>

      {error && <p className="error banner" role="alert">{error}</p>}
      {notice && <p className="success banner" role="status">{notice}</p>}

      {canManage && (
        <section className="panel narrow-panel">
          <h2>{children.length ? "Add another child" : "Create a child account"}</h2>
          <p className="muted">ILAN generates a temporary password, shown only once.</p>
          <form className="stack-form" onSubmit={addChild}>
            <label>Display name<input value={memberName} onChange={(event) => setMemberName(event.target.value)} maxLength={60} required /></label>
            <label>Email<input type="email" value={memberEmail} onChange={(event) => setMemberEmail(event.target.value)} required /></label>
            <button className="primary-button" disabled={busy}>{busy ? "Creating…" : "Create child account"}</button>
          </form>
        </section>
      )}

      {createdMember && (
        <section className="panel narrow-panel credential-box">
          <strong>Save this temporary password now</strong>
          <span>{createdMember.email}</span>
          <code>{createdMember.temporary_password}</code>
          <button className="text-button" onClick={() => setCreatedMember(null)}>Hide password</button>
        </section>
      )}

      {!children.length && !canManage && <section className="panel"><p>No child account is linked to this viewer account.</p></section>}

      {currentOverview && (
        <>
          <DailyReportPanel
            report={dailyReport?.child_id === selectedId ? dailyReport : null}
            reportDate={reportDate}
            maxDate={new Date().toISOString().slice(0, 10)}
            badges={currentOverview.badges}
            onDateChange={changeReportDate}
            onRefresh={refreshDailyReport}
          />
          <section className="summary-grid">
            <article className="panel summary-card">
              <span className="muted">Session status</span>
              <strong className={activeSession ? "status-active" : "status-idle"}>{activeSession ? "Studying" : "Not active"}</strong>
              <span className="small-muted">{remainingMinutes === null ? "No current session" : `${remainingMinutes} min remaining`}</span>
            </article>
            <article className="panel summary-card">
              <span className="muted">Daily duration</span>
              <strong>{currentOverview.child.duration_minutes ?? "Not set"}{currentOverview.child.duration_minutes ? " min" : ""}</strong>
              <span className="small-muted">Rolling 24-hour study budget</span>
            </article>
            <article className="panel summary-card">
              <span className="muted">Session warnings</span>
              <strong>{activeSession?.violation_count ?? 0}</strong>
              <span className="small-muted">Blocked-site attempts recorded</span>
            </article>
          </section>

          {activeSession && (
            <section className="panel session-panel">
              <div><p className="eyebrow">CURRENT SESSION</p><h2>{activeSession.syllabus_text || "Syllabus not recorded"}</h2></div>
              <span className="small-muted">Started {new Date(activeSession.started_at).toLocaleString()}</span>
            </section>
          )}

          <div className="content-grid">
            <section className="panel">
              <p className="eyebrow">RECENT</p><h2>Study sessions</h2>
              {currentOverview.session_history.length ? (
                <div className="table-scroll"><table><thead><tr><th>Started</th><th>Topics</th><th>Planned</th><th>Status</th><th>Warnings</th></tr></thead><tbody>
                  {currentOverview.session_history.map((session) => (
                    <tr key={session.id}>
                      <td>{new Date(session.started_at).toLocaleString()}</td>
                      <td>{session.syllabus_text || "—"}</td>
                      <td>{session.planned_minutes} min</td>
                      <td>{session.status}</td>
                      <td>{session.violation_count}</td>
                    </tr>
                  ))}
                </tbody></table></div>
              ) : <p className="muted empty-state">No completed sessions recorded.</p>}
            </section>

            <section className="panel">
              <p className="eyebrow">RECENT</p><h2>Quiz scores</h2>
              {currentOverview.quiz_history.length ? (
                <ul className="item-list">
                  {currentOverview.quiz_history.map((attempt) => (
                    <li key={attempt.id}>
                      <span>{attempt.score === null ? "Not scored" : `${attempt.score}%`}</span>
                      <small>{new Date(attempt.created_at).toLocaleString()}</small>
                      <details
                        className="quiz-result"
                        onToggle={(event) => {
                          if (event.currentTarget.open) void loadQuizAttemptDetail(attempt.id);
                        }}
                      >
                        <summary>View rubric and answer details</summary>
                        {quizDetailLoading === attempt.id && <p className="muted">Loading details…</p>}
                        {quizDetails[attempt.id]?.rubric?.questions?.map((question, index) => (
                          <div key={`${attempt.id}-${index}`}>
                            <h3>{question.question_type.replaceAll("_", " ")} · {question.score}%</h3>
                            <p>{question.question_text}</p>
                            {question.answer_text && <p>Answer: {question.answer_text}</p>}
                            {question.grading.missed?.length ? (
                              <p>Missed rubric points: {question.grading.missed.join("; ")}</p>
                            ) : null}
                            {question.grading.criteria?.map((criterion, criterionIndex) => (
                              <p key={`${attempt.id}-${index}-${criterionIndex}`}>
                                {criterion.present ? "Covered" : "Missed"}: {criterion.criterion}
                                {criterion.evidence_quote ? ` — “${criterion.evidence_quote}”` : ""}
                              </p>
                            ))}
                            {question.citations.map((citation, citationIndex) => (
                              <p className="muted" key={`${attempt.id}-${index}-source-${citationIndex}`}>
                                Cited notes: “{citation.quote}”
                              </p>
                            ))}
                          </div>
                        ))}
                        {quizDetails[attempt.id]?.authenticity?.answer_signals.length ? (
                          <section>
                            <h3>Observed answer signals</h3>
                            <p className="muted">These are uncalibrated evidence summaries, not an authenticity judgment. They do not affect quiz scores.</p>
                            {quizDetails[attempt.id].authenticity?.answer_signals.map((signal) => (
                              <p className="muted" key={`${attempt.id}-${signal.question_position}`}>
                                Question {signal.question_position + 1}: {signal.answer_length} characters,
                                {(signal.input_duration_ms / 1000).toFixed(1)} seconds of input,
                                {signal.keypress_count} keypresses,
                                {signal.correction_count} corrections,
                                {signal.paste_count} paste events.
                              </p>
                            ))}
                          </section>
                        ) : quizDetails[attempt.id] ? (
                          <p className="muted">No answer interaction summaries are available for this attempt.</p>
                        ) : null}
                      </details>
                    </li>
                  ))}
                </ul>
              ) : <p className="muted empty-state">No quiz scores recorded yet.</p>}
            </section>
          </div>

          {canManage && (
            <section className="panel">
              <h2>Daily study time</h2>
              <form className="inline-form" onSubmit={submitDuration}>
                <label>Minutes per rolling 24 hours<input type="number" min={5} max={480} value={duration} onChange={(event) => setDuration(event.target.value)} required /></label>
                <button className="primary-button" disabled={busy}>Save duration</button>
              </form>
            </section>
          )}

          {canManage && (
            <section className="panel">
              <p className="eyebrow">PRIVACY CHOICE</p>
              <h2>AI quiz processing</h2>
              <p className="muted">When both consents are current, selected excerpts from this child&apos;s notes and syllabus are sent to Anthropic to create questions, and the child&apos;s written answers are sent for rubric grading. This page sends nothing until a quiz is requested or answered. Consent is tied to this notice, so earlier versions must be renewed. Processing requires this parent&apos;s consent and the child&apos;s current consent.</p>
              <p>Your consent (this parent account): <strong>{parentConsent?.childId === selectedId && parentConsent.consent.actor_consented ? "Granted" : "Not granted"}</strong></p>
              <p>Child consent: <strong>{parentConsent?.childId === selectedId && parentConsent.consent.child_consented ? "Granted" : "Not granted"}</strong></p>
              <p>Consent gate: <strong>{parentConsent?.childId === selectedId && parentConsent.consent.enabled ? "Both consents recorded" : "Waiting for both consents"}</strong></p>
              <button className="primary-button" disabled={busy || parentConsent?.childId !== selectedId} onClick={() => void changeParentConsent(!(parentConsent?.childId === selectedId && parentConsent.consent.actor_consented))}>
                {busy ? "Saving…" : parentConsent?.childId === selectedId && parentConsent.consent.actor_consented ? "Withdraw parent consent" : "Give parent consent"}
              </button>
            </section>
          )}

          {canManage && (
            <section className="panel">
              <p className="eyebrow">OPTIONAL · PRIVACY CHOICE</p>
              <h2>Answer interaction summaries</h2>
              <p className="muted">With both parent and child opt-in, written quiz answers store only answer length, elapsed input time, keypress count, corrections, and paste count. Typed characters and clipboard contents are never recorded. These summaries are evidence only, not a calibrated authenticity score, and never affect quiz scores or trigger punishment. Withdrawing consent stops new collection; previously saved summaries remain with quiz results.</p>
              <p>Your consent: <strong>{parentAuthenticityConsent?.childId === selectedId && parentAuthenticityConsent.consent.actor_consented ? "Granted" : "Not granted"}</strong></p>
              <p>Child consent: <strong>{parentAuthenticityConsent?.childId === selectedId && parentAuthenticityConsent.consent.child_consented ? "Granted" : "Not granted"}</strong></p>
              <p>Collection status: <strong>{parentAuthenticityConsent?.childId === selectedId && parentAuthenticityConsent.consent.enabled ? "Enabled by both consents" : "Off"}</strong></p>
              <button
                className="primary-button"
                disabled={busy || parentAuthenticityConsent?.childId !== selectedId}
                onClick={() => void changeParentAuthenticityConsent(
                  !(parentAuthenticityConsent?.childId === selectedId && parentAuthenticityConsent.consent.actor_consented),
                )}
              >
                {busy
                  ? "Saving…"
                  : parentAuthenticityConsent?.childId === selectedId && parentAuthenticityConsent.consent.actor_consented
                    ? "Withdraw parent answer-signal consent"
                    : "Opt in to answer summaries"}
              </button>
            </section>
          )}

          <div className="content-grid">
            <section className="panel">
              <div className="section-heading"><div><p className="eyebrow">PARENT-MANAGED</p><h2>Blocked sites</h2></div></div>
              {canManage && (
                <form className="inline-form rule-form" onSubmit={addRule}>
                  <label>Domain<input placeholder="example.com" value={newDomain} onChange={(event) => setNewDomain(event.target.value)} maxLength={253} required /></label>
                  <button className="primary-button" disabled={busy}>Add domain</button>
                </form>
              )}
              {currentOverview.site_rules.length ? (
                <ul className="item-list">
                  {currentOverview.site_rules.map((rule) => (
                    <li key={rule.id}><span>{rule.domain}</span>{canManage && <button className="text-button" disabled={busy} onClick={() => void removeRule(rule.domain)}>Remove</button>}</li>
                  ))}
                </ul>
              ) : <p className="muted empty-state">No blocked domains configured.</p>}
            </section>

            <section className="panel">
              <p className="eyebrow">RECENT</p><h2>Alerts</h2>
              {currentOverview.alerts.length ? (
                <ul className="item-list">
                  {currentOverview.alerts.map((alert) => (
                    <li className="alert-row" key={alert.id}>
                      <span><strong>{alert.alert_type === "violation_threshold" ? "Blocked-site threshold" : "Missed heartbeat"}</strong><small>{new Date(alert.created_at).toLocaleString()}{alert.resolved_at ? " · resolved" : ""}</small></span>
                    </li>
                  ))}
                </ul>
              ) : <p className="muted empty-state">No alerts recorded.</p>}
            </section>
          </div>

          <section className="panel">
            <p className="eyebrow">LATEST ACTIVITY</p><h2>Session events</h2>
            {currentOverview.recent_events.length ? (
              <div className="table-scroll"><table><thead><tr><th>Event</th><th>Details</th><th>Time</th></tr></thead><tbody>
                {currentOverview.recent_events.map((event, index) => (
                  <tr key={`${event.created_at}-${index}`}>
                    <td>{event.type.replaceAll("_", " ")}</td>
                    <td>
                      {String(event.payload.domain || event.payload.url || "")}
                      {typeof event.payload.relevance_score === "number" && (
                        <><br /><span className="small-muted">Topic similarity: {event.payload.relevance_score.toFixed(2)} (uncalibrated)</span></>
                      )}
                    </td>
                    <td>{new Date(event.created_at).toLocaleString()}</td>
                  </tr>
                ))}
              </tbody></table></div>
            ) : <p className="muted empty-state">No session events recorded yet.</p>}
            {currentOverview.recent_events.some((event) => typeof event.payload.relevance_score === "number") && (
              <p className="small-muted">Similarity scores are computed on-device from visible page text and the session syllabus. Page text is not sent or stored; scores are not calibrated and are not proof of distraction.</p>
            )}
          </section>
        </>
      )}

      <footer className="footer-note">Focus warnings are evidence of navigation attempts, not proof of intent. ILAN does not automatically punish a student.</footer>
    </main>
  );
}
