import type { Metadata } from "next";

import LoginForm from "./login-form";

export const metadata: Metadata = { title: "Masuk — ARA Sales Agent" };

export default async function LoginPage({ searchParams }: { searchParams: Promise<{ next?: string }> }) {
  const { next } = await searchParams;
  // hanya path lokal (cegah open redirect ke situs lain)
  const target = next && next.startsWith("/") && !next.startsWith("//") ? next : "/";
  return (
    <main className="flex min-h-screen items-center justify-center bg-slate-50 px-4">
      <div className="w-full max-w-sm rounded-xl border border-slate-200 bg-white p-8 shadow-sm">
        <h1 className="text-xl font-semibold text-slate-900">ARA Sales Agent</h1>
        <p className="mt-1 text-sm text-slate-500">Masuk ke dashboard</p>
        <LoginForm next={target} />
      </div>
    </main>
  );
}
