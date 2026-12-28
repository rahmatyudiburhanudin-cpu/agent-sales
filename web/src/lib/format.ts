const TZ = "Asia/Jakarta";

export function dateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  return new Intl.DateTimeFormat("id-ID", { dateStyle: "medium", timeStyle: "short", timeZone: TZ }).format(
    new Date(iso),
  );
}

/** "3 jam lagi" / "lewat 5 menit" — untuk jendela approval. */
export function relative(iso: string, now: number = Date.now()): string {
  const diff = new Date(iso).getTime() - now;
  const abs = Math.abs(diff);
  const m = Math.round(abs / 60000);
  const text = m < 60 ? `${m} menit` : m < 48 * 60 ? `${Math.round(m / 60)} jam` : `${Math.round(m / 1440)} hari`;
  return diff >= 0 ? `${text} lagi` : `lewat ${text}`;
}

export const SUBJECT_LABEL: Record<string, string> = {
  content: "Konten",
  reply: "Balasan lead",
  script: "Naskah video",
  template: "Template",
};

export const STATUS_STYLE: Record<string, string> = {
  PENDING: "bg-amber-100 text-amber-800",
  APPROVED: "bg-emerald-100 text-emerald-800",
  REJECTED: "bg-red-100 text-red-800",
  REVISION: "bg-sky-100 text-sky-800",
  STALE: "bg-slate-200 text-slate-700",
  SUPERSEDED: "bg-slate-200 text-slate-700",
  EXPIRED: "bg-slate-200 text-slate-700",
  PUBLISHED: "bg-emerald-100 text-emerald-800",
  SCHEDULED: "bg-sky-100 text-sky-800",
  PUBLISH_FAILED: "bg-red-100 text-red-800",
  WON: "bg-emerald-100 text-emerald-800",
  LOST: "bg-slate-200 text-slate-700",
  QUALIFIED: "bg-violet-100 text-violet-800",
};

export function badge(status: string): string {
  return `inline-block rounded px-2 py-0.5 text-xs font-medium ${STATUS_STYLE[status] ?? "bg-slate-100 text-slate-700"}`;
}

export const ERROR_TEXT: Record<string, string> = {
  ALREADY_DECIDED: "Approval ini sudah diputuskan (mungkin lewat Telegram). Muat ulang halaman.",
  EXPIRED: "Jendela approval sudah lewat.",
  HASH_MISMATCH: "Isi approval sudah berubah sejak halaman dibuka. Muat ulang halaman.",
  PAYLOAD_TAMPERED: "Isi approval di database tidak cocok dengan tanda tangannya. Jangan disetujui; hubungi admin.",
  NOTE_REQUIRED: "Tulis catatan revisi untuk penulis.",
  BANNED_CLAIM: "Teks memuat klaim terlarang brand.",
  TOO_LONG: "Balasan DM maksimal 1000 karakter.",
  EMPTY_TEXT: "Teks tidak boleh kosong.",
  FORBIDDEN_ROLE: "Role kamu tidak boleh melakukan ini.",
  SESSION_EXPIRED: "Sesi habis. Muat ulang halaman untuk masuk lagi.",
  API_UNAVAILABLE: "Server sedang tidak bisa dihubungi.",
  BAD_ASSIGNEE: "User itu tidak bisa ditugasi lead.",
  ANONYMIZED: "Data lead ini sudah dihapus (hak hapus).",
};
