"use client";

import Link from "next/link";
import { useId, useState } from "react";
import { useRouter } from "next/navigation";
import { z } from "zod";
import { api, ApiError } from "@/lib/api/client";
import { safeNext } from "@/lib/safe-next";
import { Wordmark } from "@/components/brand/Logo";
import { DemoButton, DemoProvider } from "./demo";

// Zod otherwise probes `new Function`, which the Content-Security-Policy forbids.
z.config({ jitless: true });

const loginSchema = z.object({
  email: z.string().trim().email("Enter a valid work email."),
  password: z.string().min(1, "Enter your password."),
});
const registerSchema = loginSchema.extend({
  org_name: z.string().trim().min(2, "Organization name needs at least 2 characters."),
  full_name: z.string().trim().min(2, "Enter your full name."),
  password: z.string().min(10, "Use at least 10 characters."),
});

type Mode = "login" | "register";
type Errors = Record<string, string>;

function Field({ name, label, type = "text", autoComplete, error }: { name: string; label: string; type?: string; autoComplete?: string; error?: string }) {
  const id = useId();
  return (
    <div className="mk-field">
      <label htmlFor={id}>{label}</label>
      <input id={id} name={name} type={type} autoComplete={autoComplete} aria-invalid={!!error} aria-describedby={error ? `${id}-e` : undefined} />
      {error && <p id={`${id}-e`} className="mk-ferr">{error}</p>}
    </div>
  );
}

function Form({ mode }: { mode: Mode }) {
  const router = useRouter();
  const [errors, setErrors] = useState<Errors>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const reg = mode === "register";

  async function onSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setFormError(null);
    const raw = Object.fromEntries(new FormData(e.currentTarget)) as Record<string, string>;
    const parsed = (reg ? registerSchema : loginSchema).safeParse(raw);
    if (!parsed.success) {
      const next: Errors = {};
      for (const i of parsed.error.issues) next[String(i.path[0])] ??= i.message;
      setErrors(next);
      return;
    }
    setErrors({});
    setBusy(true);
    try {
      const d = parsed.data as z.infer<typeof registerSchema>;
      if (reg) await api.auth.register({ org_name: d.org_name, full_name: d.full_name, email: d.email, password: d.password });
      else await api.auth.login(d.email, d.password);
      const next = new URLSearchParams(window.location.search).get("next");
      router.push(safeNext(next, window.location.origin));
    } catch (err) {
      setFormError(
        err instanceof ApiError && err.status < 502 && err.status !== 0
          ? err.message
          : "Couldn't reach the SnipOps API. Start the API with run.bat (or scripts/dev.sh), then try again.",
      );
      setBusy(false);
    }
  }

  return (
    <form onSubmit={onSubmit} noValidate className="mk-form">
      {reg && (
        <>
          <Field name="org_name" label="Organization" autoComplete="organization" error={errors.org_name} />
          <Field name="full_name" label="Full name" autoComplete="name" error={errors.full_name} />
        </>
      )}
      <Field name="email" label="Work email" type="email" autoComplete="email" error={errors.email} />
      <Field name="password" label="Password" type="password" autoComplete={reg ? "new-password" : "current-password"} error={errors.password} />
      {formError && <p className="mk-ferr mk-ferr--form" role="alert">{formError}</p>}
      <button className="mk-btn mk-btn--dark mk-btn--block" disabled={busy} aria-busy={busy}>
        {busy ? (reg ? "Creating workspace…" : "Signing in…") : reg ? "Create workspace" : "Sign in"}
      </button>
    </form>
  );
}

export function AuthShell({ mode }: { mode: Mode }) {
  const reg = mode === "register";
  return (
    <DemoProvider>
      <main className="mk-auth">
        <section className="mk-sheet mk-auth-card">
          <div className="mk-auth-glow" aria-hidden />
          <Link href="/" aria-label="SnipOps home"><Wordmark /></Link>
          <h1 className="mk-h2 mk-auth-h">
            {reg ? (<>Start with <span className="mk-serif">a workspace.</span></>) : (<>Welcome <span className="mk-serif">back.</span></>)}
          </h1>
          <p className="mk-lede">{reg ? "Read-only access. Every change arrives as a pull request." : "Sign in to review findings and pull requests."}</p>
          <Form mode={mode} />
          <div className="mk-or"><span>or</span></div>
          <DemoButton className="mk-btn mk-btn--ghost mk-btn--block">Launch Live Demo Workspace</DemoButton>
          <p className="mk-auth-alt">
            {reg ? (<>Already have a workspace? <Link href="/login">Sign in</Link></>) : (<>New to SnipOps? <Link href="/register">Create a workspace</Link></>)}
          </p>
        </section>
      </main>
    </DemoProvider>
  );
}
