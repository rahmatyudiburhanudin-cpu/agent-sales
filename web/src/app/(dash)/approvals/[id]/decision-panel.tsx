"use client";

import { useRouter } from "next/navigation";
import { useState, useTransition } from "react";

import { ERROR_TEXT } from "@/lib/format";

import { decideAction, editApproveAction, type ActionState } from "../actions";

type Mode = "idle" | "reject" | "revise" | "edit";

export default function DecisionPanel({
  approvalId,
  hashPrefix,
  text,
  isReply,
  isScript = false,
}: {
  approvalId: number;
  hashPrefix: string;
  text: string;
  isReply: boolean;
  isScript?: boolean;
}) {
  const router = useRouter();
  const [mode, setMode] = useState<Mode>("idle");
  const [note, setNote] = useState("");
  const [draft, setDraft] = useState(text);
  const [result, setResult] = useState<ActionState>(null);
  const [pending, startTransition] = useTransition();

  function run(fn: () => Promise<ActionState>) {
    setResult(null);
    startTransition(async () => {
      const r = await fn();
      setResult(r);
      if (r?.ok) {
        if (r.newId) router.push(`/approvals/${r.newId}`);
        else router.refresh();
      } else if (r?.error === "SESSION_EXPIRED") {
        router.refresh(); // middleware merotasi token; user cukup menekan tombol lagi
      }
    });
  }

  const limit = isReply ? 1000 : 2200;
  const errorText = result && !result.ok ? (ERROR_TEXT[result.error ?? ""] ?? `Gagal: ${result.error}`) : null;
  const detail =
    result && !result.ok && Array.isArray(result.detail) ? `: ${(result.detail as string[]).join(", ")}` : "";
  const stale = result && !result.ok && ["ALREADY_DECIDED", "HASH_MISMATCH", "EXPIRED"].includes(result.error ?? "");

  return (
    <section className="rounded-xl border border-slate-200 bg-white p-4 text-sm">
      <h2 className="font-medium text-slate-900">Keputusan</h2>

      {mode === "idle" && (
        <div className="mt-3 grid gap-2">
          <button
            disabled={pending}
            onClick={() => {
              const msg = isScript
                ? "Setujui naskah ini? Sistem akan MEMBUAT VIDEO (biaya video terpakai)."
                : "Setujui? Setelah disetujui, sistem akan memposting/mengirim teks ini.";
              if (confirm(msg)) {
                run(() => decideAction(approvalId, hashPrefix, "approve", null));
              }
            }}
            className="rounded-md bg-emerald-600 px-3 py-2 font-medium text-white hover:bg-emerald-700 disabled:opacity-60"
          >
            {isScript ? "🎬 Setujui naskah & buat video" : "✅ Setujui"}
          </button>
          {!isScript && (
            <button
              disabled={pending}
              onClick={() => setMode("edit")}
              className="rounded-md border border-slate-300 px-3 py-2 hover:bg-slate-50 disabled:opacity-60"
            >
              📝 Edit &amp; Setujui
            </button>
          )}
          <button
            disabled={pending}
            onClick={() => setMode("revise")}
            className="rounded-md border border-slate-300 px-3 py-2 hover:bg-slate-50 disabled:opacity-60"
          >
            ✏️ Minta revisi
          </button>
          <button
            disabled={pending}
            onClick={() => setMode("reject")}
            className="rounded-md border border-red-200 px-3 py-2 text-red-700 hover:bg-red-50 disabled:opacity-60"
          >
            ❌ Tolak
          </button>
        </div>
      )}

      {(mode === "revise" || mode === "reject") && (
        <div className="mt-3 space-y-2">
          <label className="block text-slate-600">
            {mode === "revise" ? "Catatan revisi untuk penulis (wajib)" : "Alasan penolakan (opsional)"}
            <textarea
              value={note}
              onChange={(e) => setNote(e.target.value)}
              rows={4}
              maxLength={2000}
              className="mt-1 w-full rounded-md border border-slate-300 px-3 py-2 text-slate-900"
            />
          </label>
          <div className="flex gap-2">
            <button
              disabled={pending || (mode === "revise" && !note.trim())}
              onClick={() => run(() => decideAction(approvalId, hashPrefix, mode, note))}
              className={`rounded-md px-3 py-2 font-medium text-white disabled:opacity-60 ${mode === "reject" ? "bg-red-600 hover:bg-red-700" : "bg-slate-900 hover:bg-slate-800"}`}
            >
              {mode === "reject" ? "Tolak" : "Kirim revisi"}
            </button>
            <button onClick={() => setMode("idle")} className="rounded-md px-3 py-2 text-slate-600 hover:bg-slate-50">
              Batal
            </button>
          </div>
        </div>
      )}

      {mode === "edit" && (
        <div className="mt-3 space-y-2">
          <label className="block text-slate-600">
            Teks final (yang disetujui = persis teks ini)
            <textarea
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              rows={10}
              maxLength={limit}
              className="mt-1 w-full rounded-md border border-slate-300 px-3 py-2 text-slate-900"
            />
          </label>
          <p className="text-xs text-slate-500">
            {draft.length}/{limit} karakter
          </p>
          <div className="flex gap-2">
            <button
              disabled={pending || !draft.trim()}
              onClick={() => {
                if (confirm("Setujui teks hasil edit ini?")) run(() => editApproveAction(approvalId, hashPrefix, draft));
              }}
              className="rounded-md bg-emerald-600 px-3 py-2 font-medium text-white hover:bg-emerald-700 disabled:opacity-60"
            >
              Setujui teks ini
            </button>
            <button onClick={() => setMode("idle")} className="rounded-md px-3 py-2 text-slate-600 hover:bg-slate-50">
              Batal
            </button>
          </div>
        </div>
      )}

      {pending && <p className="mt-3 text-slate-500">Memproses…</p>}
      {errorText && (
        <p role="alert" className="mt-3 rounded-md bg-red-50 px-3 py-2 text-red-700">
          {errorText}
          {detail}
          {stale && (
            <button onClick={() => router.refresh()} className="ml-2 font-medium underline">
              Muat ulang
            </button>
          )}
        </p>
      )}
    </section>
  );
}
