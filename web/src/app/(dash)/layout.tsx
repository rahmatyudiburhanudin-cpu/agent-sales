import Link from "next/link";

import Nav from "@/components/nav";
import { getMe } from "@/lib/api";

const ROLE_LABEL = { admin: "Admin", approver: "Approver", viewer: "Viewer" } as const;

function Logout({ compact = false }: { compact?: boolean }) {
  return (
    <form action="/api/auth/logout" method="post">
      <button
        type="submit"
        className={`rounded-lg text-sm text-slate-600 ring-1 ring-inset ring-slate-200 hover:bg-slate-50 ${compact ? "px-2.5 py-1" : "w-full px-3 py-1.5"}`}
      >
        Keluar
      </button>
    </form>
  );
}

export default async function DashLayout({ children }: { children: React.ReactNode }) {
  const me = await getMe();
  const initials = me.name
    .split(/\s+/)
    .map((w) => w[0])
    .join("")
    .slice(0, 2)
    .toUpperCase();

  return (
    <div className="min-h-screen lg:flex">
      {/* desktop: sidebar */}
      <aside className="hidden w-60 shrink-0 flex-col border-r border-slate-200 bg-white px-3 py-5 lg:flex lg:sticky lg:top-0 lg:h-screen">
        <div className="px-3">
          <p className="text-sm font-semibold text-slate-900">ARA Sales Agent</p>
          <p className="text-xs text-slate-400">Dashboard</p>
        </div>
        <div className="mt-6 flex-1">
          <Nav pending={me.pending_approvals} variant="side" isAdmin={me.role === "admin"} />
        </div>
        <div className="space-y-3 border-t border-slate-100 px-1 pt-4">
          <Link href="/account" title="Akun saya & ganti password" className="flex items-center gap-2 rounded-lg px-2 py-1 hover:bg-slate-50">
            <span className="flex h-8 w-8 items-center justify-center rounded-full bg-slate-900 text-xs font-semibold text-white">
              {initials}
            </span>
            <div className="min-w-0">
              <p className="truncate text-sm font-medium text-slate-800">{me.name}</p>
              <p className="text-xs text-slate-400">{ROLE_LABEL[me.role]} · Akun saya</p>
            </div>
          </Link>
          <Logout />
        </div>
      </aside>

      {/* HP: bar atas */}
      <header className="sticky top-0 z-10 border-b border-slate-200 bg-white/95 px-4 py-3 backdrop-blur lg:hidden">
        <div className="flex items-center justify-between">
          <p className="text-sm font-semibold">ARA Sales Agent</p>
          <div className="flex items-center gap-2">
            <Link href="/account" className="text-xs text-slate-500 underline-offset-2 hover:underline">
              {me.name}
            </Link>
            <Logout compact />
          </div>
        </div>
        <div className="mt-2">
          <Nav pending={me.pending_approvals} variant="top" isAdmin={me.role === "admin"} />
        </div>
      </header>

      <main className="mx-auto w-full max-w-6xl px-4 py-6 lg:px-8 lg:py-8">{children}</main>
    </div>
  );
}
