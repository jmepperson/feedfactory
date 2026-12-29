"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { auth } from "@/lib/api";

const inputClass = "w-full bg-background/60 border border-white/10 rounded-lg px-3 py-2 text-sm focus:outline-none focus:border-primary transition-colors";
const buttonClass = "px-3 py-2 rounded-lg border border-white/10 text-sm hover:bg-white/8 transition-all disabled:opacity-50";

export default function LoginSettings() {
  const { data: status } = useQuery({ queryKey: ["auth-status"], queryFn: auth.status });
  const [current, setCurrent] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; message: string } | null>(null);

  const run = async (action: () => Promise<unknown>, message: string) => {
    setBusy(true);
    setResult(null);
    try {
      await action();
      setResult({ ok: true, message });
      setCurrent("");
      setPassword("");
    } catch (err: any) {
      setResult({ ok: false, message: err.message });
    }
    setBusy(false);
  };

  const handlePassword = (e: React.FormEvent) => {
    e.preventDefault();
    run(() => auth.changePassword(current, password), "Password changed. Other sessions were signed out.");
  };

  const handleNewToken = () => {
    if (!confirm("Make new digest feed addresses? The current ones stop working, so other feed readers need the new ones.")) return;
    run(auth.newFeedToken, "The old digest feed addresses no longer work. Copy the new ones from the Digest page.");
  };

  if (!status) return <div className="flex justify-center py-4"><div className="spinner" /></div>;
  if (!status.enabled) {
    return (
      <p className="text-sm text-danger">
        Login is turned off (AUTH_MODE=none). Anyone who can reach this app has full control of it.
      </p>
    );
  }
  if (status.demo_mode) return <p className="text-sm text-muted">Login settings are locked in demo mode.</p>;

  return (
    <>
      <p className="text-sm">
        Signed in as <span className="font-medium">{status.user?.name}</span>
        {status.user?.method === "oidc" && ` with ${status.sso_name}`}
      </p>

      {status.password_login && (
        <form onSubmit={handlePassword} className="space-y-3">
          <div>
            <label htmlFor="current-password" className="block text-xs text-muted mb-1.5">Current password</label>
            <input id="current-password" type="password" value={current} onChange={(e) => setCurrent(e.target.value)} className={inputClass} autoComplete="current-password" required />
          </div>
          <div>
            <label htmlFor="new-password" className="block text-xs text-muted mb-1.5">New password (at least 12 characters)</label>
            <input id="new-password" type="password" value={password} onChange={(e) => setPassword(e.target.value)} className={inputClass} autoComplete="new-password" minLength={12} required />
          </div>
          <button type="submit" disabled={busy} className={buttonClass}>Change password</button>
        </form>
      )}

      <div className="flex flex-wrap gap-3">
        <button type="button" disabled={busy} onClick={() => run(auth.logoutOthers, "Other sessions were signed out.")} className={buttonClass}>
          Sign out other devices
        </button>
        <button type="button" disabled={busy} onClick={handleNewToken} className={buttonClass}>
          Replace digest feed addresses
        </button>
      </div>
      <p className="text-xs text-muted">
        Digest feed addresses contain a secret, so that other feed readers can use them without signing in. Replace them if one gets out.
      </p>

      {result && <p role="status" className={`text-sm ${result.ok ? "text-success" : "text-danger"}`}>{result.message}</p>}
    </>
  );
}
