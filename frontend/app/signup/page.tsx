"use client";

import { FormEvent, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { supabase } from "../../lib/auth";

export default function SignupPage() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setNotice("");
    if (password !== confirmPassword) {
      setError("Passwords do not match.");
      return;
    }

    setBusy(true);
    try {
      const { data, error: signupError } = await supabase.auth.signUp({
        email: email.trim().toLowerCase(),
        password,
        options: { emailRedirectTo: `${window.location.origin}/login` },
      });
      if (signupError) throw signupError;
      if (!data.user) throw new Error("Supabase did not return a newly created account.");

      if (data.session) {
        router.replace("/");
      } else {
        setNotice("If this email is eligible for registration, check your inbox for a confirmation link. After confirming, sign in.");
        setPassword("");
        setConfirmPassword("");
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not create your account.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="login-shell">
      <form className="login-card" onSubmit={submit}>
        <p className="eyebrow">ILAN · FAMILY FOCUS</p>
        <h1>Create a parent account</h1>
        <p className="muted">Your account is stored in Supabase. You can add child or sibling accounts after signing in.</p>
        <label>
          Email
          <input
            autoComplete="email"
            type="email"
            value={email}
            onChange={(event) => setEmail(event.target.value)}
            required
          />
        </label>
        <label>
          Password
          <input
            autoComplete="new-password"
            type="password"
            minLength={8}
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            required
          />
        </label>
        <label>
          Confirm password
          <input
            autoComplete="new-password"
            type="password"
            minLength={8}
            value={confirmPassword}
            onChange={(event) => setConfirmPassword(event.target.value)}
            required
          />
        </label>
        {error && <p className="error" role="alert">{error}</p>}
        {notice && <p className="banner success" role="status">{notice}</p>}
        <button className="primary-button" disabled={busy}>
          {busy ? "Creating account…" : "Create account"}
        </button>
        <p className="small-muted">
          Already registered? <Link className="auth-link" href="/login">Sign in</Link>
        </p>
      </form>
    </main>
  );
}
