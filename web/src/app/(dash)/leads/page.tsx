import Link from "next/link";

import { apiGet } from "@/lib/api";
import { badge, dateTime } from "@/lib/format";
import type { LeadItem, LeadStage } from "@/lib/types";

const STAGES: LeadStage[] = ["NEW", "ENGAGED", "QUALIFIED", "NURTURING", "WON", "LOST"];

export default async function LeadsPage({
  searchParams,
}: {
  searchParams: Promise<{ stage?: string; mine?: string }>;
}) {
  const sp = await searchParams;
  const stage = STAGES.find((s) => s === sp.stage);
  const mine = sp.mine === "1";
  const q = new URLSearchParams({ limit: "100" });
  if (stage) q.set("stage", stage);
  if (mine) q.set("assigned_to_me", "true");
  const { items } = await apiGet<{ items: LeadItem[] }>(`/v1/leads?${q}`);

  const link = (s?: LeadStage, m = mine) => {
    const p = new URLSearchParams();
    if (s) p.set("stage", s);
    if (m) p.set("mine", "1");
    const qs = p.toString();
    return qs ? `/leads?${qs}` : "/leads";
  };
  const pill = (active: boolean) =>
    `rounded-md px-3 py-1 ${active ? "bg-slate-900 text-white" : "border border-slate-200 bg-white text-slate-700 hover:bg-slate-50"}`;

  return (
    <div>
      <h1 className="text-xl font-semibold">Leads</h1>
      <nav className="mt-4 flex flex-wrap gap-2 text-sm">
        <Link href={link(undefined)} className={pill(!stage)}>
          Semua
        </Link>
        {STAGES.map((s) => (
          <Link key={s} href={link(s)} className={pill(stage === s)}>
            {s}
          </Link>
        ))}
        <Link href={link(stage, !mine)} className={`${pill(mine)} ml-auto`}>
          {mine ? "✓ Ditugaskan ke saya" : "Ditugaskan ke saya"}
        </Link>
      </nav>

      {items.length === 0 ? (
        <p className="mt-8 text-sm text-slate-500">Belum ada lead.</p>
      ) : (
        <table className="mt-4 w-full overflow-hidden rounded-lg border border-slate-200 bg-white text-sm">
          <thead className="bg-slate-50 text-left text-xs text-slate-500">
            <tr>
              <th className="px-4 py-2">Lead</th>
              <th className="px-4 py-2">Stage</th>
              <th className="px-4 py-2">Intent</th>
              <th className="px-4 py-2">Skor</th>
              <th className="px-4 py-2">Sales</th>
              <th className="px-4 py-2">Pesan terakhir</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {items.map((l) => (
              <tr key={l.id} className="hover:bg-slate-50">
                <td className="px-4 py-2">
                  <Link href={`/leads/${l.id}`} className="font-medium text-slate-900 hover:underline">
                    {l.anonymized ? `(dihapus) #${l.id}` : l.username ? `@${l.username}` : `#${l.id}`}
                  </Link>
                </td>
                <td className="px-4 py-2">
                  <span className={badge(l.stage)}>{l.stage}</span>
                </td>
                <td className="px-4 py-2 text-slate-600">{l.intent ?? "—"}</td>
                <td className="px-4 py-2 text-slate-600">{l.score ?? "—"}</td>
                <td className="px-4 py-2 text-slate-600">{l.assigned_to?.name ?? "—"}</td>
                <td className="px-4 py-2 text-slate-500">{dateTime(l.last_inbound_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
