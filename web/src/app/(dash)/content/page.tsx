import { Empty, PAGE_SIZE, PageHeader, Pager, pageOf, Tabs } from "@/components/ui";
import { apiGet, getMe } from "@/lib/api";
import { badge, CONTENT_LABEL, dateTime, label } from "@/lib/format";
import type { ContentItem, Page } from "@/lib/types";

import ContentActions from "./content-actions";

// Urutan tab mengikuti alur konten; status lain yang muncul di data tetap ditampilkan di belakang.
const ORDER = ["SCRIPT_APPROVAL", "VIDEO_GENERATING", "AWAITING_APPROVAL", "SCHEDULED", "PUBLISHING", "PUBLISHED", "DELETING", "DELETED", "CANCELLED", "PUBLISH_FAILED", "STALE", "REJECTED"];
const SAFE = /^[A-Z_]{2,32}$/;

export default async function ContentPage({
  searchParams,
}: {
  searchParams: Promise<{ status?: string; page?: string }>;
}) {
  const sp = await searchParams;
  const status = sp.status && SAFE.test(sp.status) ? sp.status : undefined;
  const page = pageOf(sp.page);
  const q = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String((page - 1) * PAGE_SIZE) });
  if (status) q.set("status", status);
  const [data, me] = await Promise.all([apiGet<Page<ContentItem>>(`/v1/content?${q}`), getMe()]);
  const canAct = me.role !== "viewer";
  const counts = data.counts as Record<string, number>;
  const statuses = [...ORDER, ...Object.keys(counts).filter((k) => !ORDER.includes(k)).sort()];
  const total = Object.values(counts).reduce((a, b) => a + b, 0);
  const href = (s?: string, p?: number) => {
    const u = new URLSearchParams();
    if (s) u.set("status", s);
    if (p && p > 1) u.set("page", String(p));
    const qs = u.toString();
    return qs ? `/content?${qs}` : "/content";
  };

  return (
    <div>
      <PageHeader title="Content" desc="Konten feed/carousel dari brief Telegram, dari draf sampai terbit." />
      <Tabs
        items={[
          { href: href(), label: "Semua", count: total, active: !status },
          ...statuses.map((s) => ({ href: href(s), label: label(CONTENT_LABEL, s), count: counts[s] ?? 0, active: s === status })),
        ]}
      />

      {data.items.length === 0 ? (
        <Empty
          title={status ? `Tidak ada konten berstatus ${label(CONTENT_LABEL, status)}` : "Belum ada konten"}
          hint={
            <>
              Kirim <code>/brief …</code> (bisa dengan foto) ke bot Telegram; hasilnya muncul di sini dan di Approvals.
            </>
          }
        />
      ) : (
        <ul className="mt-4 space-y-2">
          {data.items.map((c) => (
            <li key={c.id} className="rounded-xl border border-slate-200 bg-white">
              <details className="group">
                <summary className="cursor-pointer list-none px-4 py-3 hover:bg-slate-50">
                  <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
                    <span className="font-medium text-slate-700">#{c.id}</span>
                    <span className="capitalize">{c.format}</span>
                    <span className={badge(c.status)}>{label(CONTENT_LABEL, c.status)}</span>
                    {c.media_kind === "image" && <span className="text-violet-700">gambar AI</span>}
                    {c.media_kind === "video" && <span className="text-violet-700">video AI</span>}
                    {c.images > 0 && <span>{c.images} gambar</span>}
                    {c.ig_media_id && <span className="text-emerald-700">terbit di Instagram</span>}
                    <span className="ml-auto">
                      {c.scheduled_at ? `jadwal ${dateTime(c.scheduled_at)}` : `dibuat ${dateTime(c.created_at)}`}
                    </span>
                  </div>
                  <p className="mt-1 line-clamp-2 break-words text-sm text-slate-800 group-open:hidden">
                    {c.caption_preview || "(belum ada caption)"}
                  </p>
                  <p className="mt-1 hidden text-xs text-slate-400 group-open:block">Klik untuk menutup</p>
                </summary>
                <div className="border-t border-slate-100 px-4 py-3">
                  <p className="whitespace-pre-wrap break-words text-sm leading-relaxed text-slate-800">
                    {c.caption || "(belum ada caption)"}
                  </p>
                  {c.hashtags.length > 0 && <p className="mt-2 break-words text-sm text-sky-700">{c.hashtags.join(" ")}</p>}
                  {c.asset_keys.length > 0 && (
                    <div className="mt-3 flex gap-2 overflow-x-auto">
                      {c.asset_keys.map((k) =>
                        k.endsWith(".mp4") ? (
                          <video
                            key={k}
                            src={`/api/media?key=${encodeURIComponent(k)}`}
                            controls
                            preload="metadata"
                            className="h-64 w-auto shrink-0 rounded-lg bg-black ring-1 ring-slate-200"
                          />
                        ) : (
                          // eslint-disable-next-line @next/next/no-img-element -- aset privat lewat proxy BFF
                          <img
                            key={k}
                            src={`/api/media?key=${encodeURIComponent(k)}`}
                            alt="Gambar konten"
                            loading="lazy"
                            className="h-32 w-auto shrink-0 rounded-lg bg-slate-100 object-cover ring-1 ring-slate-200"
                          />
                        ),
                      )}
                    </div>
                  )}
                  <p className="mt-2 text-xs text-slate-400">{c.caption.length} karakter</p>
                  {canAct && <ContentActions id={c.id} status={c.status} />}
                </div>
              </details>
            </li>
          ))}
        </ul>
      )}
      <Pager page={page} hasMore={data.has_more} hrefFor={(p) => href(status, p)} />
    </div>
  );
}
