"use client";

import { useRouter } from "next/navigation";
import { useState, useTransition } from "react";

import { ERROR_TEXT } from "@/lib/format";

import { cancelContentAction, deleteContentAction, type ContentActionState } from "./actions";

/** Tombol per konten: batalkan (SCHEDULED) atau hapus dari Instagram (PUBLISHED). Konfirmasi 1 orang. */
export default function ContentActions({ id, status }: { id: number; status: string }) {
  const router = useRouter();
  const [pending, start] = useTransition();
  const [result, setResult] = useState<ContentActionState>(null);

  const mode = status === "SCHEDULED" ? "cancel" : status === "PUBLISHED" ? "delete" : null;
  if (!mode) return null;

  function go() {
    const msg =
      mode === "cancel"
        ? `Batalkan posting terjadwal konten #${id}? Konten tidak akan diposting.`
        : `Hapus PERMANEN konten #${id} dari Instagram? Tidak bisa dikembalikan; like & komentar ikut hilang.`;
    if (!confirm(msg)) return;
    setResult(null);
    start(async () => {
      const r = mode === "cancel" ? await cancelContentAction(id) : await deleteContentAction(id);
      setResult(r);
      if (r?.ok) router.refresh();
    });
  }

  return (
    <div className="mt-3 flex flex-wrap items-center gap-2">
      <button
        onClick={go}
        disabled={pending}
        className={`rounded-lg px-3 py-1.5 text-sm font-medium ring-1 ring-inset disabled:opacity-60 ${
          mode === "delete"
            ? "text-red-700 ring-red-200 hover:bg-red-50"
            : "text-slate-700 ring-slate-300 hover:bg-slate-50"
        }`}
      >
        {pending ? "Memproses…" : mode === "cancel" ? "🚫 Batalkan posting" : "🗑 Hapus dari Instagram"}
      </button>
      {result?.ok && (
        <span className="text-sm text-emerald-700">
          {mode === "cancel" ? "Dibatalkan." : "Permintaan hapus diterima; diproses dalam beberapa detik."}
        </span>
      )}
      {result && !result.ok && (
        <span role="alert" className="text-sm text-red-700">
          {ERROR_TEXT[result.error ?? ""] ?? `Gagal: ${result.error}`}
        </span>
      )}
    </div>
  );
}
