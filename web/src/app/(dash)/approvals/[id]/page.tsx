import Link from "next/link";
import { notFound } from "next/navigation";

import { apiGet, getMe } from "@/lib/api";
import { badge, dateTime, relative, SUBJECT_LABEL } from "@/lib/format";
import type { ApprovalDetail } from "@/lib/types";

import DecisionPanel from "./decision-panel";

export default async function ApprovalDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  if (!/^\d+$/.test(id)) notFound();
  const [a, me] = await Promise.all([apiGet<ApprovalDetail>(`/v1/approvals/${id}`), getMe()]);
  const canDecide = a.status === "PENDING" && me.role !== "viewer" && new Date(a.expires_at).getTime() > Date.now();
  const p = a.payload;

  return (
    <div className="grid gap-6 lg:grid-cols-3">
      <div className="lg:col-span-2 space-y-4">
        <Link href="/approvals" className="text-sm text-slate-500 hover:text-slate-800">
          ← Approvals
        </Link>
        <div className="flex flex-wrap items-center gap-2">
          <h1 className="text-xl font-semibold">
            {SUBJECT_LABEL[a.subject_type] ?? a.subject_type} #{a.id}
          </h1>
          <span className={badge(a.status)}>{a.status}</span>
          {a.edited_by_human && <span className="text-xs text-sky-700">diedit manusia</span>}
        </div>

        {a.risk_flags.length > 0 && (
          <div className="rounded-md border border-orange-200 bg-orange-50 px-4 py-3 text-sm text-orange-900">
            <p className="font-medium">Perlu diperiksa sebelum disetujui:</p>
            <ul className="mt-1 list-disc pl-5">
              {a.risk_flags.map((f) => (
                <li key={f}>{f}</li>
              ))}
            </ul>
          </div>
        )}

        <section className="rounded-lg border border-slate-200 bg-white p-4">
          <h2 className="text-sm font-medium text-slate-500">
            {a.subject_type === "reply" ? "Draf balasan" : "Teks yang akan diposting"}
          </h2>
          <p className="mt-2 whitespace-pre-wrap text-sm text-slate-900">{p.text || "(tanpa teks)"}</p>
          {Array.isArray(p.asset_keys) && p.asset_keys.length > 0 && (
            <p className="mt-3 text-xs text-slate-500">
              {p.asset_keys.length} gambar terlampir (pratinjau gambar tersedia di Telegram).
            </p>
          )}
        </section>

        {a.context && (
          <section className="rounded-lg border border-slate-200 bg-white p-4">
            <h2 className="text-sm font-medium text-slate-500">
              Percakapan dengan{" "}
              <Link href={`/leads/${a.context.lead_id}`} className="text-slate-900 underline">
                {a.context.username ? `@${a.context.username}` : `lead #${a.context.lead_id}`}
              </Link>{" "}
              · {a.context.stage}
              {a.context.intent ? ` · ${a.context.intent}` : ""}
              {a.context.score != null ? ` · skor ${a.context.score}` : ""}
            </h2>
            <ul className="mt-3 space-y-2">
              {a.context.messages.map((m, i) => (
                <li key={i} className={`flex ${m.direction === "out" ? "justify-end" : ""}`}>
                  <span
                    className={`max-w-[85%] whitespace-pre-wrap rounded-lg px-3 py-2 text-sm ${m.direction === "out" ? "bg-slate-900 text-white" : "bg-slate-100 text-slate-900"}`}
                  >
                    {m.text}
                  </span>
                </li>
              ))}
            </ul>
          </section>
        )}
      </div>

      <aside className="space-y-4">
        <section className="rounded-lg border border-slate-200 bg-white p-4 text-sm">
          <dl className="space-y-1 text-slate-600">
            <div>
              <dt className="inline text-slate-400">Dibuat: </dt>
              <dd className="inline">{dateTime(a.created_at)}</dd>
            </div>
            <div>
              <dt className="inline text-slate-400">Batas: </dt>
              <dd className="inline">
                {dateTime(a.expires_at)}
                {a.status === "PENDING" ? ` (${relative(a.expires_at)})` : ""}
              </dd>
            </div>
            {a.decided_at && (
              <div>
                <dt className="inline text-slate-400">Diputuskan: </dt>
                <dd className="inline">
                  {a.decided_by} via {a.decided_via} · {dateTime(a.decided_at)}
                </dd>
              </div>
            )}
            {a.note && (
              <div>
                <dt className="inline text-slate-400">Catatan: </dt>
                <dd className="inline whitespace-pre-wrap">{a.note}</dd>
              </div>
            )}
            {a.supersedes_approval_id && (
              <div>
                <dt className="inline text-slate-400">Mengganti: </dt>
                <dd className="inline">
                  <Link href={`/approvals/${a.supersedes_approval_id}`} className="underline">
                    #{a.supersedes_approval_id}
                  </Link>
                </dd>
              </div>
            )}
          </dl>
        </section>
        {canDecide && (
          <DecisionPanel
            approvalId={a.id}
            hashPrefix={a.hash_prefix}
            text={p.text ?? ""}
            isReply={a.subject_type === "reply"}
          />
        )}
      </aside>
    </div>
  );
}
