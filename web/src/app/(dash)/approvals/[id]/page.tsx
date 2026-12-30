import Link from "next/link";
import { notFound } from "next/navigation";

import { Card } from "@/components/ui";
import { apiGet, getMe } from "@/lib/api";
import { APPROVAL_LABEL, badge, dateTime, isUrgent, relative, STAGE_LABEL, SUBJECT_LABEL } from "@/lib/format";
import type { ApprovalDetail } from "@/lib/types";

import DecisionPanel from "./decision-panel";

const FLAG_TEXT: Record<string, string> = {
  foto_nama_terlihat: "Ada nama orang terlihat di foto — blur/crop sebelum diposting.",
  foto_data_internal: "Ada data internal terlihat di foto — blur/crop sebelum diposting.",
  video_ai: "Video dengan presenter AI — tonton dulu: cek ucapan, angka, dan logo sebelum menyetujui.",
  gambar_ai: "Gambar dibuat AI — periksa teks, logo, atau wajah yang aneh sebelum menyetujui.",
  mode_tes: "Draf dibuat mode TES (model non-Claude). Jangan dipakai untuk customer sungguhan.",
};

export default async function ApprovalDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  if (!/^\d+$/.test(id) || id.length > 12) notFound();
  const [a, me] = await Promise.all([apiGet<ApprovalDetail>(`/v1/approvals/${id}`), getMe()]);
  const expired = new Date(a.expires_at).getTime() <= Date.now();
  const canDecide = a.status === "PENDING" && me.role !== "viewer" && !expired;
  const p = a.payload;
  const text = p.text ?? "";
  const isScript = a.subject_type === "script";
  const hashtags = Array.isArray(p.hashtags) ? p.hashtags : [];
  const images = Array.isArray(p.asset_keys) ? p.asset_keys.length : 0;

  let blocked: string | null = null;
  if (a.status === "PENDING" && expired) blocked = "Jendela approval sudah lewat; draf ini tidak bisa disetujui lagi.";
  else if (a.status === "PENDING" && me.role === "viewer") blocked = "Role Viewer hanya bisa melihat. Keputusan oleh Admin/Approver.";

  return (
    <div className="grid gap-6 lg:grid-cols-3">
      <div className="min-w-0 space-y-4 lg:col-span-2">
        <Link href={`/approvals?status=${a.status}`} className="text-sm text-slate-500 hover:text-slate-800">
          ← Approvals
        </Link>
        <div className="flex flex-wrap items-center gap-2">
          <h1 className="text-xl font-semibold tracking-tight">
            {SUBJECT_LABEL[a.subject_type] ?? a.subject_type} #{a.id}
          </h1>
          <span className={badge(a.status)}>{APPROVAL_LABEL[a.status] ?? a.status}</span>
          {a.edited_by_human && <span className="text-xs text-sky-700">diedit manusia</span>}
        </div>

        {a.risk_flags.length > 0 && (
          <div className="rounded-xl border border-orange-200 bg-orange-50 px-4 py-3 text-sm text-orange-900">
            <p className="font-medium">Periksa sebelum menyetujui</p>
            <ul className="mt-1 list-disc space-y-0.5 pl-5">
              {a.risk_flags.map((f) => (
                <li key={f}>{FLAG_TEXT[f] ?? f}</li>
              ))}
            </ul>
          </div>
        )}

        <Card>
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-medium text-slate-500">
              {a.subject_type === "reply"
                ? "Draf balasan"
                : isScript
                  ? `Ucapan presenter AI (±${p.seconds ?? "?"} detik)`
                  : "Teks yang akan diposting"}
            </h2>
            <span className="text-xs text-slate-400">
              {isScript ? `${text.split(/\s+/).filter(Boolean).length} kata` : `${text.length} karakter`}
            </span>
          </div>
          <p className="mt-2 whitespace-pre-wrap break-words text-sm leading-relaxed text-slate-900">
            {text || "(tanpa teks)"}
          </p>
          {hashtags.length > 0 && <p className="mt-3 break-words text-sm text-sky-700">{hashtags.join(" ")}</p>}
          {isScript && (
            <div className="mt-3 space-y-2 rounded-lg bg-slate-50 px-3 py-2 text-sm">
              <p className="text-xs text-slate-500">Caption yang akan dipakai</p>
              <p className="whitespace-pre-wrap break-words text-slate-800">{String(p.caption ?? "")}</p>
              <p className="text-xs text-slate-500">
                Estimasi biaya video:{" "}
                <span className="font-medium text-slate-900">
                  {a.video_estimate ? `±Rp${new Intl.NumberFormat("id-ID").format(a.video_estimate.est_cost_idr)}` : "tarif belum diisi"}
                </span>{" "}
                (budget Video). Menyetujui naskah = video dibuat; video jadi dikirim lagi untuk approval akhir.
              </p>
            </div>
          )}
          {images > 0 && (
            <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-3">
              {(p.asset_keys ?? []).slice(0, 10).map((k) =>
                k.endsWith(".mp4") ? (
                  <video
                    key={k}
                    src={`/api/media?key=${encodeURIComponent(k)}`}
                    controls
                    preload="metadata"
                    className="col-span-2 aspect-[9/16] max-h-[70vh] w-full rounded-lg bg-black ring-1 ring-slate-200 sm:col-span-1"
                  />
                ) : (
                  // eslint-disable-next-line @next/next/no-img-element -- aset privat lewat proxy BFF, bukan next/image
                  <img
                    key={k}
                    src={`/api/media?key=${encodeURIComponent(k)}`}
                    alt="Gambar yang akan diposting"
                    loading="lazy"
                    className="aspect-[4/5] w-full rounded-lg bg-slate-100 object-cover ring-1 ring-slate-200"
                  />
                ),
              )}
            </div>
          )}
        </Card>

        {a.context && (
          <Card>
            <h2 className="text-sm font-medium text-slate-500">
              Percakapan dengan{" "}
              <Link href={`/leads/${a.context.lead_id}`} className="text-slate-900 underline underline-offset-2">
                {a.context.username ? `@${a.context.username}` : `lead #${a.context.lead_id}`}
              </Link>
              <span className="text-slate-400">
                {" "}
                · {STAGE_LABEL[a.context.stage] ?? a.context.stage}
                {a.context.intent ? ` · ${a.context.intent}` : ""}
                {a.context.score != null ? ` · skor ${a.context.score}` : ""}
              </span>
            </h2>
            {a.context.messages.length === 0 ? (
              <p className="mt-3 text-sm text-slate-500">Belum ada pesan.</p>
            ) : (
              <ul className="mt-3 space-y-2">
                {a.context.messages.map((m, i) => (
                  <li key={i} className={`flex ${m.direction === "out" ? "justify-end" : ""}`}>
                    <span
                      className={`max-w-[85%] whitespace-pre-wrap break-words rounded-2xl px-3 py-2 text-sm ${m.direction === "out" ? "bg-slate-900 text-white" : "bg-slate-100 text-slate-900"}`}
                    >
                      {m.text}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        )}
      </div>

      <aside className="space-y-4 lg:sticky lg:top-8 lg:self-start">
        <Card className="text-sm">
          <dl className="space-y-1.5 text-slate-600">
            <div className="flex justify-between gap-3">
              <dt className="text-slate-400">Dibuat</dt>
              <dd className="text-right">{dateTime(a.created_at)}</dd>
            </div>
            <div className="flex justify-between gap-3">
              <dt className="text-slate-400">Batas</dt>
              <dd className={`text-right ${a.status === "PENDING" && (expired || isUrgent(a.expires_at)) ? "font-semibold text-red-600" : ""}`}>
                {dateTime(a.expires_at)}
                {a.status === "PENDING" && <span className="block text-xs">{expired ? "sudah lewat" : relative(a.expires_at)}</span>}
              </dd>
            </div>
            {a.decided_at && (
              <div className="flex justify-between gap-3">
                <dt className="text-slate-400">Diputuskan</dt>
                <dd className="text-right">
                  {a.decided_by} via {a.decided_via}
                  <span className="block text-xs">{dateTime(a.decided_at)}</span>
                </dd>
              </div>
            )}
            {a.supersedes_approval_id && (
              <div className="flex justify-between gap-3">
                <dt className="text-slate-400">Mengganti</dt>
                <dd>
                  <Link href={`/approvals/${a.supersedes_approval_id}`} className="underline">
                    #{a.supersedes_approval_id}
                  </Link>
                </dd>
              </div>
            )}
          </dl>
          {a.note && (
            <div className="mt-3 rounded-lg bg-slate-50 px-3 py-2">
              <p className="text-xs text-slate-400">Catatan</p>
              <p className="whitespace-pre-wrap break-words text-slate-700">{a.note}</p>
            </div>
          )}
        </Card>
        {canDecide && (
          <DecisionPanel approvalId={a.id} hashPrefix={a.hash_prefix} text={text} isReply={a.subject_type === "reply"} isScript={isScript} />
        )}
        {blocked && <p className="rounded-xl bg-slate-100 px-4 py-3 text-sm text-slate-600">{blocked}</p>}
      </aside>
    </div>
  );
}
