import Link from "next/link";

import { apiGet } from "@/lib/api";
import { badge, dateTime, relative, SUBJECT_LABEL } from "@/lib/format";
import type { ApprovalItem, ApprovalStatus } from "@/lib/types";

const TABS: { status: ApprovalStatus; label: string }[] = [
  { status: "PENDING", label: "Menunggu" },
  { status: "APPROVED", label: "Disetujui" },
  { status: "REJECTED", label: "Ditolak" },
  { status: "REVISION", label: "Revisi" },
  { status: "SUPERSEDED", label: "Diganti" },
  { status: "EXPIRED", label: "Kedaluwarsa" },
];

export default async function ApprovalsPage({ searchParams }: { searchParams: Promise<{ status?: string }> }) {
  const { status: raw } = await searchParams;
  const status = TABS.find((t) => t.status === raw)?.status ?? "PENDING";
  const { items } = await apiGet<{ items: ApprovalItem[] }>(`/v1/approvals?status=${status}&limit=100`);

  return (
    <div>
      <h1 className="text-xl font-semibold">Approvals</h1>
      <nav className="mt-4 flex flex-wrap gap-2 text-sm">
        {TABS.map((t) => (
          <Link
            key={t.status}
            href={`/approvals?status=${t.status}`}
            className={`rounded-md px-3 py-1 ${t.status === status ? "bg-slate-900 text-white" : "bg-white text-slate-700 border border-slate-200 hover:bg-slate-50"}`}
          >
            {t.label}
          </Link>
        ))}
      </nav>

      {items.length === 0 ? (
        <p className="mt-8 text-sm text-slate-500">Tidak ada approval dengan status ini.</p>
      ) : (
        <ul className="mt-4 divide-y divide-slate-200 rounded-lg border border-slate-200 bg-white">
          {items.map((a) => (
            <li key={a.id}>
              <Link href={`/approvals/${a.id}`} className="block px-4 py-3 hover:bg-slate-50">
                <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
                  <span className="font-medium text-slate-700">#{a.id}</span>
                  <span>{SUBJECT_LABEL[a.subject_type] ?? a.subject_type}</span>
                  <span className={badge(a.status)}>{a.status}</span>
                  {a.edited_by_human && <span className="text-sky-700">diedit manusia</span>}
                  {a.risk_flags.map((f) => (
                    <span key={f} className="rounded bg-orange-100 px-1.5 py-0.5 text-orange-800">
                      ⚠ {f}
                    </span>
                  ))}
                  <span className="ml-auto">
                    {a.status === "PENDING"
                      ? `berakhir ${relative(a.expires_at)}`
                      : `${a.decided_by ?? "—"}${a.decided_via ? ` via ${a.decided_via}` : ""} · ${dateTime(a.decided_at)}`}
                  </span>
                </div>
                <p className="mt-1 line-clamp-2 text-sm text-slate-800">{a.preview || "(tanpa teks)"}</p>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
