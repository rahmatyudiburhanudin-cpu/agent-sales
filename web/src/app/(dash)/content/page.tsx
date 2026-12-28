import Link from "next/link";

import { apiGet } from "@/lib/api";
import { badge, dateTime } from "@/lib/format";
import type { ContentItem } from "@/lib/types";

const STATUSES = ["AWAITING_APPROVAL", "SCHEDULED", "PUBLISHING", "PUBLISHED", "PUBLISH_FAILED", "STALE", "REJECTED"];

export default async function ContentPage({ searchParams }: { searchParams: Promise<{ status?: string }> }) {
  const { status: raw } = await searchParams;
  const status = STATUSES.find((s) => s === raw);
  const { items } = await apiGet<{ items: ContentItem[] }>(
    `/v1/content?limit=100${status ? `&status=${status}` : ""}`,
  );
  const pill = (active: boolean) =>
    `rounded-md px-3 py-1 ${active ? "bg-slate-900 text-white" : "border border-slate-200 bg-white text-slate-700 hover:bg-slate-50"}`;

  return (
    <div>
      <h1 className="text-xl font-semibold">Content</h1>
      <nav className="mt-4 flex flex-wrap gap-2 text-sm">
        <Link href="/content" className={pill(!status)}>
          Semua
        </Link>
        {STATUSES.map((s) => (
          <Link key={s} href={`/content?status=${s}`} className={pill(status === s)}>
            {s}
          </Link>
        ))}
      </nav>

      {items.length === 0 ? (
        <p className="mt-8 text-sm text-slate-500">Belum ada konten.</p>
      ) : (
        <ul className="mt-4 divide-y divide-slate-200 rounded-lg border border-slate-200 bg-white">
          {items.map((c) => (
            <li key={c.id} className="px-4 py-3">
              <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
                <span className="font-medium text-slate-700">#{c.id}</span>
                <span>{c.format}</span>
                <span className={badge(c.status)}>{c.status}</span>
                {c.images > 0 && <span>{c.images} gambar</span>}
                {c.ig_media_id && (
                  <span className="text-emerald-700" title={`ig_media_id ${c.ig_media_id}`}>
                    terbit di Instagram
                  </span>
                )}
                <span className="ml-auto">
                  {c.scheduled_at ? `jadwal ${dateTime(c.scheduled_at)}` : `dibuat ${dateTime(c.created_at)}`}
                </span>
              </div>
              <p className="mt-1 line-clamp-2 text-sm text-slate-800">{c.caption_preview || "(belum ada caption)"}</p>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
