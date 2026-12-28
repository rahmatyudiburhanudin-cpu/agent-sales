import Link from "next/link";

import { getMe } from "@/lib/api";

const NAV = [
  { href: "/", label: "Beranda" },
  { href: "/approvals", label: "Approvals" },
  { href: "/leads", label: "Leads" },
  { href: "/content", label: "Content" },
];

const ROLE_LABEL = { admin: "Admin", approver: "Approver", viewer: "Viewer" } as const;

export default async function DashLayout({ children }: { children: React.ReactNode }) {
  const me = await getMe();
  return (
    <div className="min-h-screen">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-6xl items-center justify-between gap-4 px-4 py-3">
          <div className="flex items-center gap-6">
            <span className="font-semibold">ARA Sales Agent</span>
            <nav className="flex gap-4 text-sm text-slate-600">
              {NAV.map((n) => (
                <Link key={n.href} href={n.href} className="hover:text-slate-900">
                  {n.label}
                </Link>
              ))}
            </nav>
          </div>
          <div className="flex items-center gap-3 text-sm">
            <span className="text-slate-600">
              {me.name} · <span className="text-slate-400">{ROLE_LABEL[me.role]}</span>
            </span>
            <form action="/api/auth/logout" method="post">
              <button type="submit" className="rounded-md border border-slate-300 px-3 py-1 hover:bg-slate-50">
                Keluar
              </button>
            </form>
          </div>
        </div>
      </header>
      <main className="mx-auto max-w-6xl px-4 py-6">{children}</main>
    </div>
  );
}
