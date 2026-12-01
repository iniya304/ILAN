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
type QuizHistory = { id: string; session_id: string | null; score: number | null; created_at: string };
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

export default function DashboardPage() {
  const router = useRouter();
  const [clock, setClock] = useState(0);
  const [role, setRole] = useState<Role | null>(null);
  const [children, setChildren] = useState<Child[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const selectedIdRef = useRef("");
  const [overview, setOverview] = useState<Overview | null>(null);
  const [parentConsent, setParentConsent] = useState<ParentConsentState | null>(null);
  const [childConsent, setChildConsent] = useState<NoteProcessingConsent | null>(null);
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
    return () => { active = false; };
  }, [role]);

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

  if (loading) return <main className="page-shell"><p className="muted">Loading ILAN…</p></main>;
  if (role === "child") {
    return (
      <main className="page-shell">
        <header className="topbar"><Link className="brand" href="/">ILAN</Link><button className="quiet-button" onClick={() => void signOutAndRedirect()}>Sign out</button></header>
        <section className="panel"><h1>Use the ILAN extension</h1><p className="muted">The browser extension is where study sessions are started and monitored.</p></section>
        {error && <p className="error banner" role="alert">{error}</p>}
        {notice && <p className="success banner" role="status">{notice}</p>}
        <section className="panel">
          <p className="eyebrow">PRIVACY CHOICE</p>
          <h2>AI quiz processing</h2>
          <p className="muted">The planned quiz feature may send selected excerpts from your notes to Anthropic to create and grade questions. No note excerpts are sent by this consent page, and the quiz feature is not available yet. Processing will require both your consent and a linked parent&apos;s consent.</p>
          <p>Your consent: <strong>{childConsent?.actor_consented ? "Granted" : "Not granted"}</strong></p>
          <p>Parent consent: <strong>{childConsent?.parent_consented ? "Granted" : "Not granted"}</strong></p>
          <p>Consent gate: <strong>{childConsent?.enabled ? "Both consents recorded" : "Waiting for both consents"}</strong></p>
          <button className="primary-button" disabled={busy || !childConsent} onClick={() => void changeChildConsent(!childConsent?.actor_consented)}>
            {busy ? "Saving…" : childConsent?.actor_consented ? "Withdraw my consent" : "Give my consent"}
          </button>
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
              <p className="muted">The planned quiz feature may send selected excerpts from this child&apos;s notes to Anthropic to create and grade questions. No note excerpts are sent by this consent page, and the quiz feature is not available yet. Processing will require this parent&apos;s consent and the child&apos;s consent.</p>
              <p>Your consent (this parent account): <strong>{parentConsent?.childId === selectedId && parentConsent.consent.actor_consented ? "Granted" : "Not granted"}</strong></p>
              <p>Child consent: <strong>{parentConsent?.childId === selectedId && parentConsent.consent.child_consented ? "Granted" : "Not granted"}</strong></p>
              <p>Consent gate: <strong>{parentConsent?.childId === selectedId && parentConsent.consent.enabled ? "Both consents recorded" : "Waiting for both consents"}</strong></p>
              <button className="primary-button" disabled={busy || parentConsent?.childId !== selectedId} onClick={() => void changeParentConsent(!(parentConsent?.childId === selectedId && parentConsent.consent.actor_consented))}>
                {busy ? "Saving…" : parentConsent?.childId === selectedId && parentConsent.consent.actor_consented ? "Withdraw parent consent" : "Give parent consent"}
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
                  <tr key={`${event.created_at}-${index}`}><td>{event.type.replaceAll("_", " ")}</td><td>{String(event.payload.domain || event.payload.url || "")}</td><td>{new Date(event.created_at).toLocaleString()}</td></tr>
                ))}
              </tbody></table></div>
            ) : <p className="muted empty-state">No session events recorded yet.</p>}
          </section>
        </>
      )}

      <footer className="footer-note">Focus warnings are evidence of navigation attempts, not proof of intent. ILAN does not automatically punish a student.</footer>
    </main>
  );
}
