import Link from "next/link";

import { Card, PageHeader } from "@/components/ui";
import { apiGet, getMe } from "@/lib/api";
import { CONTENT_LABEL, isUrgent, label, relative, rupiah, STAGE_LABEL, SUBJECT_LABEL } from "@/lib/format";
import type { LeadStage, Summary } from "@/lib/types";

const FUNNEL: LeadStage[] = ["NEW", "ENGAGED", "QUALIFIED", "NURTURING", "WON", "LOST"];
const SCOPE_LABEL: Record<string, string> = { total: "Total", claude: "Claude", deepseek: "DeepSeek", lead_cap: "Lead (P0)" };

function Stat({ label: l, value, href, tone = "" }: { label: string; value: React.ReactNode; href?: string; tone?: string }) {
  const body = (
    <>
      <p className="text-xs font-medium text-slate-500">{l}</p>
      <p className={`mt-1 text-2xl font-semibold tracking-tight ${tone || "text-slate-900"}`}>{value}</p>
    </>
  );
  return href ? (
    <Link href={href} className="rounded-xl border border-slate-200 bg-white p-4 transition hover:border-slate-300 hover:shadow-sm">
      {body}
    </Link>
  ) : (
    <div className="rounded-xl border border-slate-200 bg-white p-4">{body}</div>
  );
}

export default async function Home() {
  const [me, s] = await Promise.all([getMe(), apiGet<Summary>("/v1/summary")]);
  const leadsTotal = FUNNEL.reduce((n, k) => n + (s.leads.by_stage[k] ?? 0), 0);
  const total = s.cost.budgets.find((b) => b.scope === "total");

  return (
    <div className="space-y-6">
      <PageHeader title={`Halo, ${me.name}`} desc="Ringkasan hari ini. Approval tetap bisa dilakukan lewat Telegram." />

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat
          label="Approval menunggu"
          value={s.approvals.pending}
          href="/approvals"
          tone={s.approvals.pending > 0 ? "text-amber-600" : ""}
        />
        <Stat
          label="Lead potensial belum ditugaskan"
          value={s.leads.qualified_unassigned}
          href="/leads?stage=QUALIFIED"
          tone={s.leads.qualified_unassigned > 0 ? "text-violet-600" : ""}
        />
        <Stat label="Post terbit (30 hari)" value={s.content.published_30d} href="/content?status=PUBLISHED" />
        <Stat label={`Biaya AI ${s.cost.period}`} value={rupiah(s.cost.month_total_idr)} />
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-slate-900">Perlu diputuskan</h2>
            <Link href="/approvals" className="text-xs text-slate-500 hover:text-slate-900">
              Lihat semua →
            </Link>
          </div>
          {s.approvals.urgent.length === 0 ? (
            <p className="mt-6 pb-4 text-center text-sm text-slate-500">
              Tidak ada yang menunggu. Kirim <code className="rounded bg-slate-100 px-1">/brief …</code> di Telegram untuk
              membuat konten baru.
            </p>
          ) : (
            <ul className="mt-3 divide-y divide-slate-100">
              {s.approvals.urgent.map((a) => (
                <li key={a.id}>
                  <Link href={`/approvals/${a.id}`} className="flex items-start gap-3 py-2.5 hover:bg-slate-50">
                    <span className="mt-0.5 w-24 shrink-0 text-xs text-slate-500">{SUBJECT_LABEL[a.subject_type]}</span>
                    <span className="line-clamp-1 min-w-0 flex-1 break-words text-sm text-slate-800">
                      {a.preview || "(tanpa teks)"}
                    </span>
                    {a.risk_flags.length > 0 && <span className="text-xs text-orange-600">⚠</span>}
                    <span
                      className={`shrink-0 text-xs ${isUrgent(a.expires_at) ? "font-semibold text-red-600" : "text-slate-400"}`}
                    >
                      {relative(a.expires_at)}
                    </span>
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <Card>
          <h2 className="text-sm font-semibold text-slate-900">Budget {s.cost.period}</h2>
          {s.cost.budgets.length === 0 ? (
            <p className="mt-3 text-sm text-slate-500">Budget belum diatur (jalankan seed staging).</p>
          ) : (
            <ul className="mt-3 space-y-3">
              {s.cost.budgets.map((b) => {
                const used = b.spent_idr + b.reserved_idr;
                const pct = b.limit_idr > 0 ? Math.min(100, (used / b.limit_idr) * 100) : 0;
                return (
                  <li key={b.scope}>
                    <div className="flex justify-between text-xs">
                      <span className="text-slate-600">{SCOPE_LABEL[b.scope] ?? b.scope}</span>
                      <span className="text-slate-500">
                        {rupiah(used)} / {rupiah(b.limit_idr)}
                      </span>
                    </div>
                    <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-slate-100">
                      <div
                        className={`h-full rounded-full ${pct >= 100 ? "bg-red-500" : pct >= 80 ? "bg-amber-500" : "bg-emerald-500"}`}
                        style={{ width: `${pct}%` }}
                      />
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
          {total && total.limit_idr > 0 && (
            <p className="mt-3 text-xs text-slate-400">Sisa total: {rupiah(Math.max(0, total.limit_idr - total.spent_idr - total.reserved_idr))}</p>
          )}
        </Card>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-slate-900">Lead ({leadsTotal})</h2>
            <Link href="/leads" className="text-xs text-slate-500 hover:text-slate-900">
              Buka →
            </Link>
          </div>
          <div className="mt-3 grid grid-cols-3 gap-2 sm:grid-cols-6">
            {FUNNEL.map((k) => (
              <Link
                key={k}
                href={`/leads?stage=${k}`}
                className="rounded-lg bg-slate-50 px-2 py-2 text-center hover:bg-slate-100"
              >
                <p className="text-lg font-semibold text-slate-900">{s.leads.by_stage[k] ?? 0}</p>
                <p className="text-[11px] text-slate-500">{STAGE_LABEL[k]}</p>
              </Link>
            ))}
          </div>
        </Card>
        <Card>
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-slate-900">Konten</h2>
            <Link href="/content" className="text-xs text-slate-500 hover:text-slate-900">
              Buka →
            </Link>
          </div>
          {Object.keys(s.content.by_status).length === 0 ? (
            <p className="mt-3 text-sm text-slate-500">Belum ada konten.</p>
          ) : (
            <div className="mt-3 flex flex-wrap gap-2">
              {Object.entries(s.content.by_status).map(([k, n]) => (
                <Link
                  key={k}
                  href={`/content?status=${k}`}
                  className="rounded-lg bg-slate-50 px-3 py-2 text-sm hover:bg-slate-100"
                >
                  <span className="font-semibold text-slate-900">{n}</span>{" "}
                  <span className="text-slate-500">{label(CONTENT_LABEL, k)}</span>
                </Link>
              ))}
            </div>
          )}
        </Card>
      </div>
    </div>
  );
}
