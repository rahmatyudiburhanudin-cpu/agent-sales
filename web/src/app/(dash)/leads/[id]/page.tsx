import Link from "next/link";
import { notFound } from "next/navigation";

import { apiGet, getMe } from "@/lib/api";
import { badge, dateTime } from "@/lib/format";
import type { Assignable, LeadDetail } from "@/lib/types";

import LeadForm from "./lead-form";

export default async function LeadDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  if (!/^\d+$/.test(id)) notFound();
  const [lead, me, users] = await Promise.all([
    apiGet<LeadDetail>(`/v1/leads/${id}`),
    getMe(),
    apiGet<{ items: Assignable[] }>("/v1/users/assignable"),
  ]);
  const canEdit = me.role !== "viewer" && !lead.anonymized;

  return (
    <div className="grid gap-6 lg:grid-cols-3">
      <div className="space-y-4 lg:col-span-2">
        <Link href="/leads" className="text-sm text-slate-500 hover:text-slate-800">
          ← Leads
        </Link>
        <div className="flex flex-wrap items-center gap-2">
          <h1 className="text-xl font-semibold">
            {lead.anonymized ? `Lead #${lead.lead_id} (dihapus)` : lead.username ? `@${lead.username}` : `Lead #${lead.lead_id}`}
          </h1>
          <span className={badge(lead.stage)}>{lead.stage}</span>
        </div>
        <section className="rounded-lg border border-slate-200 bg-white p-4">
          <h2 className="text-sm font-medium text-slate-500">Percakapan ({lead.messages.length} pesan terakhir)</h2>
          {lead.messages.length === 0 ? (
            <p className="mt-3 text-sm text-slate-500">Belum ada pesan.</p>
          ) : (
            <ul className="mt-3 space-y-2">
              {lead.messages.map((m, i) => (
                <li key={i} className={`flex ${m.direction === "out" ? "justify-end" : ""}`}>
                  <span
                    className={`max-w-[85%] whitespace-pre-wrap rounded-lg px-3 py-2 text-sm ${m.direction === "out" ? "bg-slate-900 text-white" : "bg-slate-100 text-slate-900"}`}
                  >
                    <span className="mb-0.5 block text-[10px] uppercase opacity-60">
                      {m.thread === "dm" ? "DM" : "Komentar"}
                    </span>
                    {m.text}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>
      <aside className="space-y-4">
        <section className="rounded-lg border border-slate-200 bg-white p-4 text-sm">
          <dl className="space-y-1 text-slate-600">
            <div>
              <dt className="inline text-slate-400">Intent: </dt>
              <dd className="inline">{lead.intent ?? "—"}</dd>
            </div>
            <div>
              <dt className="inline text-slate-400">Skor: </dt>
              <dd className="inline">{lead.score ?? "—"}</dd>
            </div>
            <div>
              <dt className="inline text-slate-400">Sales: </dt>
              <dd className="inline">{lead.assigned_to?.name ?? "—"}</dd>
            </div>
            <div>
              <dt className="inline text-slate-400">Pesan masuk terakhir: </dt>
              <dd className="inline">{dateTime(lead.last_inbound_at)}</dd>
            </div>
            {lead.won_at && (
              <div>
                <dt className="inline text-slate-400">Menang: </dt>
                <dd className="inline">{dateTime(lead.won_at)}</dd>
              </div>
            )}
          </dl>
        </section>
        {canEdit && (
          <LeadForm leadId={lead.lead_id} stage={lead.stage} assignedTo={lead.assigned_to?.id ?? null} users={users.items} />
        )}
      </aside>
    </div>
  );
}
