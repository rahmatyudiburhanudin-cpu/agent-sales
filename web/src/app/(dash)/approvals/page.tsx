import Link from "next/link";

import { Empty, PAGE_SIZE, PageHeader, Pager, pageOf, Tabs } from "@/components/ui";
import { apiGet } from "@/lib/api";
import { APPROVAL_LABEL, badge, dateTime, isUrgent, relative, SUBJECT_LABEL } from "@/lib/format";
import type { ApprovalItem, ApprovalStatus, Page } from "@/lib/types";

const TABS: ApprovalStatus[] = ["PENDING", "APPROVED", "REJECTED", "REVISION", "SUPERSEDED", "EXPIRED"];
const TYPES = ["content", "script", "reply"] as const;

export default async function ApprovalsPage({
  searchParams,
}: {
  searchParams: Promise<{ status?: string; type?: string; page?: string }>;
}) {
  const sp = await searchParams;
  const status = TABS.find((t) => t === sp.status) ?? "PENDING";
  const type = TYPES.find((t) => t === sp.type);
  const page = pageOf(sp.page);
  const q = new URLSearchParams({ status, limit: String(PAGE_SIZE), offset: String((page - 1) * PAGE_SIZE) });
  if (type) q.set("subject_type", type);
  const data = await apiGet<Page<ApprovalItem, ApprovalStatus>>(`/v1/approvals?${q}`);

  const href = (o: { status?: string; type?: string | null; page?: number }) => {
    const p = new URLSearchParams();
    p.set("status", o.status ?? status);
    const t = o.type === undefined ? type : o.type;
    if (t) p.set("type", t);
    if (o.page && o.page > 1) p.set("page", String(o.page));
    return `/approvals?${p}`;
  };

  return (
    <div>
      <PageHeader title="Approvals" desc="Semua aksi keluar (posting, balasan) menunggu keputusan manusia di sini atau di Telegram." />
      <Tabs
        items={TABS.map((t) => ({
          href: href({ status: t }),
          label: APPROVAL_LABEL[t],
          count: data.counts[t] ?? 0,
          active: t === status,
        }))}
      />
      <Tabs
        className="mt-2"
        items={[
          { href: href({ type: null }), label: "Semua jenis", active: !type },
          { href: href({ type: "content" }), label: "Konten", active: type === "content" },
          { href: href({ type: "script" }), label: "Naskah video", active: type === "script" },
          { href: href({ type: "reply" }), label: "Balasan lead", active: type === "reply" },
        ]}
      />

      {data.items.length === 0 ? (
        <Empty
          title={status === "PENDING" ? "Tidak ada yang menunggu keputusan" : `Belum ada approval berstatus ${APPROVAL_LABEL[status]}`}
          hint={
            status === "PENDING" ? (
              <>
                Draf baru muncul setelah worker selesai menulis. Kirim <code>/brief …</code> ke bot Telegram untuk membuat
                konten.
              </>
            ) : undefined
          }
        />
      ) : (
        <ul className="mt-4 divide-y divide-slate-100 overflow-hidden rounded-xl border border-slate-200 bg-white">
          {data.items.map((a) => {
            const expired = a.status === "PENDING" && new Date(a.expires_at).getTime() <= Date.now();
            return (
              <li key={a.id}>
                <Link href={`/approvals/${a.id}`} className="block px-4 py-3 transition-colors hover:bg-slate-50">
                  <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
                    <span className="font-medium text-slate-700">#{a.id}</span>
                    <span>{SUBJECT_LABEL[a.subject_type] ?? a.subject_type}</span>
                    <span className={badge(a.status)}>{APPROVAL_LABEL[a.status] ?? a.status}</span>
                    {a.edited_by_human && <span className="text-sky-700">diedit manusia</span>}
                    {a.risk_flags.map((f) => (
                      <span key={f} className="rounded-full bg-orange-50 px-2 py-0.5 text-orange-700 ring-1 ring-inset ring-orange-200">
                        ⚠ {f}
                      </span>
                    ))}
                    <span
                      className={`ml-auto ${a.status === "PENDING" && (expired || isUrgent(a.expires_at)) ? "font-semibold text-red-600" : ""}`}
                    >
                      {a.status === "PENDING"
                        ? expired
                          ? "jendela lewat"
                          : `berakhir ${relative(a.expires_at)}`
                        : `${a.decided_by ?? "—"}${a.decided_via ? ` via ${a.decided_via}` : ""} · ${dateTime(a.decided_at)}`}
                    </span>
                  </div>
                  <p className="mt-1 line-clamp-2 break-words text-sm text-slate-800">{a.preview || "(tanpa teks)"}</p>
                </Link>
              </li>
            );
          })}
        </ul>
      )}
      <Pager page={page} hasMore={data.has_more} hrefFor={(p) => href({ page: p })} />
    </div>
  );
}
