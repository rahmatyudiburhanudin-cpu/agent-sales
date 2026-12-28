import Link from "next/link";
import { notFound } from "next/navigation";

import { Card } from "@/components/ui";
import { apiGet, getMe } from "@/lib/api";
import { badge, dateTime, STAGE_LABEL } from "@/lib/format";
import type { Assignable, LeadDetail } from "@/lib/types";

import LeadForm from "./lead-form";

export default async function LeadDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  if (!/^\d+$/.test(id) || id.length > 12) notFound();
  const [lead, me, users] = await Promise.all([
    apiGet<LeadDetail>(`/v1/leads/${id}`),
    getMe(),
    apiGet<{ items: Assignable[] }>("/v1/users/assignable"),
  ]);
  const canEdit = me.role !== "viewer" && !lead.anonymized;
  const name = lead.anonymized
    ? `Lead #${lead.lead_id} (dihapus)`
    : lead.username
      ? `@${lead.username}`
      : `Lead #${lead.lead_id}`;

  return (
    <div className="grid gap-6 lg:grid-cols-3">
      <div className="min-w-0 space-y-4 lg:col-span-2">
        <Link href="/leads" className="text-sm text-slate-500 hover:text-slate-800">
          ← Leads
        </Link>
        <div className="flex flex-wrap items-center gap-2">
          <h1 className="truncate text-xl font-semibold tracking-tight">{name}</h1>
          <span className={badge(lead.stage)}>{STAGE_LABEL[lead.stage]}</span>
        </div>
        {lead.anonymized && (
          <p className="rounded-xl bg-slate-100 px-4 py-3 text-sm text-slate-600">
            Data pribadi lead ini sudah dihapus atas permintaan (hak hapus). Isi pesan tidak tersedia.
          </p>
        )}
        <Card>
          <h2 className="text-sm font-medium text-slate-500">
            Percakapan <span className="text-slate-400">({lead.messages.length} pesan terakhir)</span>
          </h2>
          {lead.messages.length === 0 ? (
            <p className="mt-3 text-sm text-slate-500">Belum ada pesan.</p>
          ) : (
            <ul className="mt-3 space-y-2">
              {lead.messages.map((m, i) => (
                <li key={i} className={`flex ${m.direction === "out" ? "justify-end" : ""}`}>
                  <span
                    className={`max-w-[85%] whitespace-pre-wrap break-words rounded-2xl px-3 py-2 text-sm ${m.direction === "out" ? "bg-slate-900 text-white" : "bg-slate-100 text-slate-900"}`}
                  >
                    <span className="mb-0.5 block text-[10px] uppercase tracking-wide opacity-60">
                      {m.thread === "dm" ? "DM" : "Komentar"} · {m.direction === "out" ? "ARA" : "Customer"}
                    </span>
                    {m.text}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>
      <aside className="space-y-4 lg:sticky lg:top-8 lg:self-start">
        <Card className="text-sm">
          <dl className="space-y-1.5 text-slate-600">
            {[
              ["Intent", lead.intent ?? "—"],
              ["Skor", lead.score ?? "—"],
              ["Sales", lead.assigned_to?.name ?? "belum ditugaskan"],
              ["Pesan masuk terakhir", dateTime(lead.last_inbound_at)],
              ["Lead sejak", dateTime(lead.created_at)],
              ...(lead.won_at ? [["Menang", dateTime(lead.won_at)]] : []),
            ].map(([k, v]) => (
              <div key={String(k)} className="flex justify-between gap-3">
                <dt className="text-slate-400">{k}</dt>
                <dd className="text-right">{v}</dd>
              </div>
            ))}
          </dl>
        </Card>
        {canEdit ? (
          <LeadForm leadId={lead.lead_id} stage={lead.stage} assignedTo={lead.assigned_to?.id ?? null} users={users.items} />
        ) : (
          !lead.anonymized && (
            <p className="rounded-xl bg-slate-100 px-4 py-3 text-sm text-slate-600">
              Role Viewer hanya bisa melihat. Perubahan stage/sales oleh Admin/Approver.
            </p>
          )
        )}
      </aside>
    </div>
  );
}
