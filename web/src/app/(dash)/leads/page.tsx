import Link from "next/link";

import { Empty, PAGE_SIZE, PageHeader, Pager, pageOf, Tabs } from "@/components/ui";
import { apiGet } from "@/lib/api";
import { badge, dateTime, STAGE_LABEL } from "@/lib/format";
import type { LeadItem, LeadStage, Page } from "@/lib/types";

const STAGES: LeadStage[] = ["NEW", "ENGAGED", "QUALIFIED", "NURTURING", "WON", "LOST"];

function leadName(l: LeadItem) {
  return l.anonymized ? `(dihapus) #${l.id}` : l.username ? `@${l.username}` : `Lead #${l.id}`;
}

export default async function LeadsPage({
  searchParams,
}: {
  searchParams: Promise<{ stage?: string; mine?: string; page?: string }>;
}) {
  const sp = await searchParams;
  const stage = STAGES.find((s) => s === sp.stage);
  const mine = sp.mine === "1";
  const page = pageOf(sp.page);
  const q = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String((page - 1) * PAGE_SIZE) });
  if (stage) q.set("stage", stage);
  if (mine) q.set("assigned_to_me", "true");
  const data = await apiGet<Page<LeadItem, LeadStage>>(`/v1/leads?${q}`);
  const total = STAGES.reduce((n, s) => n + (data.counts[s] ?? 0), 0);

  const href = (o: { stage?: LeadStage | null; mine?: boolean; page?: number }) => {
    const p = new URLSearchParams();
    const st = o.stage === undefined ? stage : o.stage;
    if (st) p.set("stage", st);
    if (o.mine ?? mine) p.set("mine", "1");
    if (o.page && o.page > 1) p.set("page", String(o.page));
    const qs = p.toString();
    return qs ? `/leads?${qs}` : "/leads";
  };

  return (
    <div>
      <PageHeader
        title="Leads"
        desc="Orang yang menghubungi lewat DM atau komentar Instagram. Urut dari pesan masuk terbaru."
        actions={
          <Link
            href={href({ mine: !mine, page: 1 })}
            className={`rounded-lg px-3 py-1.5 text-sm ring-1 ring-inset ${mine ? "bg-slate-900 text-white ring-slate-900" : "bg-white text-slate-600 ring-slate-200 hover:bg-slate-50"}`}
          >
            {mine ? "✓ Ditugaskan ke saya" : "Ditugaskan ke saya"}
          </Link>
        }
      />
      <Tabs
        items={[
          { href: href({ stage: null, page: 1 }), label: "Semua", count: total, active: !stage },
          ...STAGES.map((s) => ({
            href: href({ stage: s, page: 1 }),
            label: STAGE_LABEL[s],
            count: data.counts[s] ?? 0,
            active: stage === s,
          })),
        ]}
      />

      {data.items.length === 0 ? (
        <Empty
          title={mine ? "Belum ada lead yang ditugaskan ke kamu" : "Belum ada lead"}
          hint="Lead masuk otomatis saat ada DM atau komentar di akun Instagram yang tersambung (webhook Meta)."
        />
      ) : (
        <>
          {/* HP: kartu */}
          <ul className="mt-4 space-y-2 md:hidden">
            {data.items.map((l) => (
              <li key={l.id}>
                <Link href={`/leads/${l.id}`} className="block rounded-xl border border-slate-200 bg-white p-3 hover:bg-slate-50">
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate font-medium text-slate-900">{leadName(l)}</span>
                    <span className={badge(l.stage)}>{STAGE_LABEL[l.stage]}</span>
                  </div>
                  <p className="mt-1 text-xs text-slate-500">
                    {l.intent ?? "intent belum ada"}
                    {l.score != null ? ` · skor ${l.score}` : ""} · {l.assigned_to?.name ?? "belum ditugaskan"}
                  </p>
                  <p className="mt-0.5 text-xs text-slate-400">Pesan terakhir {dateTime(l.last_inbound_at)}</p>
                </Link>
              </li>
            ))}
          </ul>
          {/* desktop: tabel */}
          <div className="mt-4 hidden overflow-hidden rounded-xl border border-slate-200 bg-white md:block">
            <table className="w-full text-sm">
              <thead className="bg-slate-50 text-left text-xs text-slate-500">
                <tr>
                  <th className="px-4 py-2.5 font-medium">Lead</th>
                  <th className="px-4 py-2.5 font-medium">Stage</th>
                  <th className="px-4 py-2.5 font-medium">Intent</th>
                  <th className="px-4 py-2.5 font-medium">Skor</th>
                  <th className="px-4 py-2.5 font-medium">Sales</th>
                  <th className="px-4 py-2.5 font-medium">Pesan terakhir</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {data.items.map((l) => (
                  <tr key={l.id} className="hover:bg-slate-50">
                    <td className="max-w-[16rem] px-4 py-2.5">
                      <Link href={`/leads/${l.id}`} className="block truncate font-medium text-slate-900 hover:underline">
                        {leadName(l)}
                      </Link>
                    </td>
                    <td className="px-4 py-2.5">
                      <span className={badge(l.stage)}>{STAGE_LABEL[l.stage]}</span>
                    </td>
                    <td className="max-w-[12rem] truncate px-4 py-2.5 text-slate-600">{l.intent ?? "—"}</td>
                    <td className="px-4 py-2.5 text-slate-600">{l.score ?? "—"}</td>
                    <td className="px-4 py-2.5 text-slate-600">{l.assigned_to?.name ?? <span className="text-slate-400">—</span>}</td>
                    <td className="whitespace-nowrap px-4 py-2.5 text-slate-500">{dateTime(l.last_inbound_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
      <Pager page={page} hasMore={data.has_more} hrefFor={(p) => href({ page: p })} />
    </div>
  );
}
