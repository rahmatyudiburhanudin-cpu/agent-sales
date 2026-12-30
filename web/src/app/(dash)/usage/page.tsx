import { Card, Empty, PageHeader } from "@/components/ui";
import { apiGet } from "@/lib/api";
import { dateTime, rupiah } from "@/lib/format";

import DailyChart, { KIND_COLOR, KIND_NAME, type Kind } from "./daily-chart";

type ByKind = {
  kind: Kind;
  calls: number;
  cost_idr: number;
  input_tokens: number;
  output_tokens: number;
  images: number;
  video_tokens: number;
  video_seconds: number;
};
type Usage = {
  period: string;
  budgets: { scope: string; limit_idr: number; spent_idr: number; reserved_idr: number }[];
  by_kind: ByKind[];
  daily: { date: string; kind: Kind; cost_idr: number }[];
  month_by_model: { key: string; calls: number; cost_idr: number }[];
  media_jobs: {
    id: number;
    kind: "image" | "video";
    provider: string;
    model: string;
    status: string;
    cost_idr: number | null;
    content_id: number | null;
    created_at: string;
    seconds: number | null;
    error: string | null;
  }[];
};

const SCOPE_LABEL: Record<string, string> = {
  total: "Total",
  claude: "Claude (teks)",
  deepseek: "DeepSeek (teks)",
  image: "Gambar",
  video: "Video",
  lead_cap: "Lead (P0)",
  seedance: "Seedance (lama)",
};
const nf = new Intl.NumberFormat("id-ID");

function quantity(k: ByKind): string {
  if (k.kind === "llm") return `${nf.format(k.input_tokens)} token masuk · ${nf.format(k.output_tokens)} token keluar`;
  if (k.kind === "image") return `${nf.format(k.images)} gambar`;
  return `±${nf.format(k.video_seconds)} detik · ${nf.format(k.video_tokens)} video token`;
}

export default async function UsagePage() {
  const u = await apiGet<Usage>("/v1/usage");
  const total = u.by_kind.reduce((n, k) => n + k.cost_idr, 0);

  return (
    <div className="space-y-6">
      <PageHeader
        title="Usage & biaya"
        desc={`Periode ${u.period}. Biaya teks (LLM), gambar, dan video dihitung terpisah; semua lewat cost-gateway.`}
      />

      <div className="grid gap-3 sm:grid-cols-3">
        {u.by_kind.map((k) => (
          <div key={k.kind} className="rounded-xl border border-slate-200 bg-white p-4">
            <p className="flex items-center gap-2 text-xs font-medium text-slate-500">
              <span aria-hidden className="h-2.5 w-2.5 rounded-sm" style={{ background: KIND_COLOR[k.kind] }} />
              {KIND_NAME[k.kind]}
            </p>
            <p className="mt-1 text-2xl font-semibold tracking-tight text-slate-900">{rupiah(k.cost_idr)}</p>
            <p className="mt-1 text-xs text-slate-500">
              {nf.format(k.calls)} panggilan · {quantity(k)}
            </p>
          </div>
        ))}
      </div>
      <p className="-mt-3 text-xs text-slate-400">Total bulan ini: {rupiah(total)}</p>

      <Card>
        <h2 className="text-sm font-semibold text-slate-900">Biaya harian (30 hari)</h2>
        {u.daily.length === 0 ? (
          <p className="mt-3 text-sm text-slate-500">Belum ada pemakaian.</p>
        ) : (
          <DailyChart daily={u.daily} />
        )}
      </Card>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <h2 className="text-sm font-semibold text-slate-900">Budget {u.period}</h2>
          <ul className="mt-3 space-y-3">
            {u.budgets.map((b) => {
              const used = b.spent_idr + b.reserved_idr;
              const pct = b.limit_idr > 0 ? Math.min(100, (used / b.limit_idr) * 100) : 0;
              return (
                <li key={b.scope}>
                  <div className="flex justify-between text-xs">
                    <span className="text-slate-600">{SCOPE_LABEL[b.scope] ?? b.scope}</span>
                    <span className="text-slate-500">
                      {rupiah(used)} / {rupiah(b.limit_idr)} ({pct.toFixed(0)}%)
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
          <p className="mt-3 text-xs text-slate-400">Ubah limit lewat Telegram: /setlimit gambar 200rb · /setlimit video 1jt</p>
        </Card>
        <Card>
          <h2 className="text-sm font-semibold text-slate-900">Per model bulan ini</h2>
          {u.month_by_model.length === 0 ? (
            <p className="mt-3 text-sm text-slate-500">Belum ada pemakaian.</p>
          ) : (
            <table className="mt-3 w-full text-sm">
              <tbody className="divide-y divide-slate-100">
                {u.month_by_model.map((m) => (
                  <tr key={m.key}>
                    <td className="py-1.5 text-slate-700">{m.key}</td>
                    <td className="py-1.5 text-right text-slate-500">{nf.format(m.calls)}x</td>
                    <td className="py-1.5 text-right font-medium text-slate-900">{rupiah(m.cost_idr)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Card>
      </div>

      <section>
        <h2 className="mb-2 text-sm font-semibold text-slate-900">Riwayat generate gambar & video</h2>
        {u.media_jobs.length === 0 ? (
          <Empty title="Belum ada gambar/video yang dibuat" hint="Kirim /gambar atau /video ke bot Telegram." />
        ) : (
          <div className="overflow-x-auto rounded-xl border border-slate-200 bg-white">
            <table className="w-full min-w-[40rem] text-sm">
              <thead className="bg-slate-50 text-left text-xs text-slate-500">
                <tr>
                  <th className="px-4 py-2 font-medium">#</th>
                  <th className="px-4 py-2 font-medium">Jenis</th>
                  <th className="px-4 py-2 font-medium">Model</th>
                  <th className="px-4 py-2 font-medium">Status</th>
                  <th className="px-4 py-2 font-medium">Biaya</th>
                  <th className="px-4 py-2 font-medium">Waktu</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {u.media_jobs.map((j) => (
                  <tr key={j.id}>
                    <td className="px-4 py-2 text-slate-500">{j.id}</td>
                    <td className="px-4 py-2">
                      {j.kind === "image" ? "Gambar" : `Video${j.seconds ? ` ${j.seconds} dtk` : ""}`}
                      {j.provider === "fake" && <span className="ml-1 text-xs text-amber-700">(uji)</span>}
                    </td>
                    <td className="px-4 py-2 text-slate-600">{j.model}</td>
                    <td className="px-4 py-2">
                      <span className={j.status === "FAILED" || j.status === "UNKNOWN" ? "text-red-700" : "text-slate-700"}>
                        {j.status}
                      </span>
                      {j.error && <span className="block max-w-xs truncate text-xs text-slate-400">{j.error}</span>}
                    </td>
                    <td className="px-4 py-2 text-slate-700">{j.cost_idr != null ? rupiah(j.cost_idr) : "—"}</td>
                    <td className="px-4 py-2 whitespace-nowrap text-slate-500">{dateTime(j.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
