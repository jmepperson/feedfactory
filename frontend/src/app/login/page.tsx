"use client";

import { useState, useEffect } from "react";
import Image from "next/image";
import { auth, type AuthStatus } from "@/lib/api";

const SSO_ERRORS: Record<string, string> = {
  not_allowed: "Your account is not on the list of people allowed to use this app.",
  sso_failed: "Single sign-on did not work. Try again; the server log has the reason.",
};

const inputClass = "w-full bg-background/60 border border-white/10 rounded-lg px-3 py-2.5 text-sm focus:outline-none focus:border-primary transition-colors";
const buttonClass = "block w-full py-2.5 rounded-lg text-center font-medium text-sm transition-all disabled:opacity-50";
const primaryClass = `${buttonClass} bg-primary text-white hover:bg-primary-hover hover:shadow-[0_0_20px_rgb(var(--primary)/0.4)]`;

// A full page load, so that nothing cached from before signing in is kept.
const openApp = () => window.location.replace("/");

export default function LoginPage() {
  const [status, setStatus] = useState<AuthStatus | null>(null);
  const [code, setCode] = useState("");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    const reason = new URLSearchParams(window.location.search).get("error");
    if (reason) setError(SSO_ERRORS[reason] || SSO_ERRORS.sso_failed);
    auth.status().then((s) => {
      if (s.authenticated) openApp();
      else setStatus(s);
    }).catch(() => setError("The server cannot be reached. Reload the page to try again."));
  }, []);

  const setup = status?.setup_required ?? false;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    if (setup && password !== repeat) {
      setError("The passwords are not the same.");
      return;
    }
    setLoading(true);
    try {
      if (setup) await auth.setup(code, username, password);
      else await auth.login(username, password);
      openApp();
    } catch (err: any) {
      setError(err.message);
      setLoading(false);
    }
  };

  return (
    <div className="min-h-screen flex items-center justify-center bg-background p-4 relative overflow-hidden">
      {/* Ambient glow behind the card */}
      <div className="absolute inset-0 pointer-events-none">
        <div className="absolute top-1/2 left-1/2 -translate-x-1/2 -translate-y-1/2 w-[500px] h-[400px] rounded-full bg-primary/8 blur-3xl" />
      </div>
      <div className="glass-heavy rounded-3xl p-8 w-full max-w-sm relative">
        <div className="flex flex-col items-center mb-8 text-center">
          <Image src="/logo.png" alt="" width={48} height={48} className="mb-3" />
          <h1 className="text-2xl font-bold">Feed Factory</h1>
          {status?.demo_mode && <p className="text-muted text-sm mt-1">Demo Mode</p>}
          {setup && <p className="text-muted text-sm mt-1">Create your account</p>}
        </div>

        {status?.demo_mode && (
          <div className="mb-6 p-4 glass-card rounded-xl text-sm">
            <p className="text-muted mb-1">Demo credentials:</p>
            <p className="font-mono">
              <span className="text-muted">User: </span>
              <span className="text-primary">{status.demo_user}</span>
            </p>
            <p className="font-mono">
              <span className="text-muted">Pass: </span>
              <span className="text-primary">{status.demo_pass}</span>
            </p>
          </div>
        )}

        {error && <p role="alert" className="text-danger text-sm mb-4">{error}</p>}
        {!status && !error && <div className="flex justify-center py-4"><div className="spinner" /></div>}

        {status?.sso_name && (
          <a href="/api/auth/oidc/login" className={primaryClass}>Sign in with {status.sso_name}</a>
        )}
        {status?.sso_name && status.password_login && (
          <p className="text-muted text-xs text-center my-4">or with your password</p>
        )}

        {status && (setup || status.password_login) && (
          <form onSubmit={handleSubmit} className="space-y-4">
            {setup && (
              <div>
                <label htmlFor="code" className="block text-sm text-muted mb-1.5">Setup code</label>
                <input id="code" type="text" value={code} onChange={(e) => setCode(e.target.value)} className={`${inputClass} font-mono`} autoComplete="off" autoCapitalize="none" spellCheck={false} aria-describedby="code-help" required />
                <p id="code-help" className="text-xs text-muted mt-1.5">
                  Shown in the server log: <code className="break-words">docker compose logs feedfactory</code>
                </p>
              </div>
            )}
            <div>
              <label htmlFor="username" className="block text-sm text-muted mb-1.5">Username</label>
              <input id="username" type="text" value={username} onChange={(e) => setUsername(e.target.value)} className={inputClass} autoComplete="username" autoCapitalize="none" maxLength={100} required />
            </div>
            <div>
              <label htmlFor="password" className="block text-sm text-muted mb-1.5">Password</label>
              <input id="password" type="password" value={password} onChange={(e) => setPassword(e.target.value)} className={inputClass} autoComplete={setup ? "new-password" : "current-password"} minLength={setup ? 12 : undefined} required />
              {setup && <p className="text-xs text-muted mt-1.5">At least 12 characters.</p>}
            </div>
            {setup && (
              <div>
                <label htmlFor="repeat" className="block text-sm text-muted mb-1.5">Repeat password</label>
                <input id="repeat" type="password" value={repeat} onChange={(e) => setRepeat(e.target.value)} className={inputClass} autoComplete="new-password" required />
              </div>
            )}
            <button type="submit" disabled={loading} className={status.sso_name ? `${buttonClass} border border-white/10 hover:bg-white/8` : primaryClass}>
              {setup ? (loading ? "Creating..." : "Create account") : (loading ? "Signing in..." : "Sign in")}
            </button>
          </form>
        )}
      </div>
    </div>
  );
}
