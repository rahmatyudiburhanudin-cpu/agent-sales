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
  const text = m < 1 ? "< 1 menit" : m < 60 ? `${m} menit` : m < 48 * 60 ? `${Math.round(m / 60)} jam` : `${Math.round(m / 1440)} hari`;
  return diff >= 0 ? `${text} lagi` : `lewat ${text}`;
}

/** Sisa waktu < 2 jam = mendesak (ARCHITECTURE §7: pengingat sisa < 2 jam). */
export function isUrgent(iso: string, now: number = Date.now()): boolean {
  const diff = new Date(iso).getTime() - now;
  return diff > 0 && diff < 2 * 3600 * 1000;
}

export function rupiah(n: number): string {
  return "Rp" + new Intl.NumberFormat("id-ID").format(Math.round(n));
}

export const SUBJECT_LABEL: Record<string, string> = {
  content: "Konten",
  reply: "Balasan lead",
  script: "Naskah video",
  template: "Template",
};

export const APPROVAL_LABEL: Record<string, string> = {
  PENDING: "Menunggu",
  APPROVED: "Disetujui",
  REJECTED: "Ditolak",
  REVISION: "Revisi",
  STALE: "Basi",
  SUPERSEDED: "Diganti",
  EXPIRED: "Kedaluwarsa",
};

export const STAGE_LABEL: Record<string, string> = {
  NEW: "Baru",
  ENGAGED: "Terlibat",
  QUALIFIED: "Potensial",
  NURTURING: "Dibina",
  WON: "Menang",
  LOST: "Gagal",
};

export const CONTENT_LABEL: Record<string, string> = {
  BRIEF: "Brief",
  ANALYZING: "Dianalisis",
  WRITING: "Ditulis",
  TEXT_QA: "Cek kualitas",
  AWAITING_APPROVAL: "Menunggu approval",
  REVISION: "Revisi",
  SCHEDULED: "Terjadwal",
  PUBLISHING: "Sedang diposting",
  PUBLISHED: "Terbit",
  PUBLISH_FAILED: "Gagal posting",
  QUOTA_WAIT: "Menunggu kuota",
  STALE: "Basi",
  REJECTED: "Ditolak",
  FAILED: "Gagal",
  BLOCKED_BUDGET: "Budget habis",
  ARCHIVED: "Diarsipkan",
  IMAGE_GENERATING: "Gambar dibuat",
  SCRIPT_APPROVAL: "Naskah menunggu approval",
  VIDEO_GENERATING: "Video dibuat",
  COMPOSING: "Video diproses",
  CANCELLED: "Dibatalkan",
  DELETING: "Sedang dihapus",
  DELETED: "Dihapus dari IG",
};

export function label(map: Record<string, string>, key: string): string {
  return map[key] ?? key;
}

const TONE: Record<string, string> = {
  PENDING: "bg-amber-50 text-amber-800 ring-amber-200",
  AWAITING_APPROVAL: "bg-amber-50 text-amber-800 ring-amber-200",
  APPROVED: "bg-emerald-50 text-emerald-800 ring-emerald-200",
  PUBLISHED: "bg-emerald-50 text-emerald-800 ring-emerald-200",
  WON: "bg-emerald-50 text-emerald-800 ring-emerald-200",
  REJECTED: "bg-red-50 text-red-700 ring-red-200",
  PUBLISH_FAILED: "bg-red-50 text-red-700 ring-red-200",
  FAILED: "bg-red-50 text-red-700 ring-red-200",
  BLOCKED_BUDGET: "bg-red-50 text-red-700 ring-red-200",
  REVISION: "bg-sky-50 text-sky-800 ring-sky-200",
  SCHEDULED: "bg-sky-50 text-sky-800 ring-sky-200",
  PUBLISHING: "bg-sky-50 text-sky-800 ring-sky-200",
  QUALIFIED: "bg-violet-50 text-violet-800 ring-violet-200",
  ENGAGED: "bg-indigo-50 text-indigo-800 ring-indigo-200",
  NEW: "bg-blue-50 text-blue-800 ring-blue-200",
};

export function badge(status: string): string {
  return `inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset ${TONE[status] ?? "bg-slate-50 text-slate-700 ring-slate-200"}`;
}

export const ERROR_TEXT: Record<string, string> = {
  ALREADY_DECIDED: "Approval ini sudah diputuskan (mungkin lewat Telegram). Muat ulang halaman.",
  EXPIRED: "Jendela approval sudah lewat.",
  HASH_MISMATCH: "Isi approval sudah berubah sejak halaman dibuka. Muat ulang halaman.",
  PAYLOAD_TAMPERED: "Isi approval di database tidak cocok dengan tanda tangannya. Jangan disetujui; hubungi admin.",
  NOTE_REQUIRED: "Tulis catatan revisi untuk penulis.",
  BANNED_CLAIM: "Teks memuat klaim terlarang brand",
  TOO_LONG: "Balasan DM maksimal 1000 karakter.",
  EMPTY_TEXT: "Teks tidak boleh kosong.",
  FORBIDDEN_ROLE: "Role kamu tidak boleh melakukan ini.",
  SESSION_EXPIRED: "Sesi habis. Muat ulang halaman untuk masuk lagi.",
  API_UNAVAILABLE: "Server sedang tidak bisa dihubungi. Coba lagi sebentar.",
  BAD_ASSIGNEE: "User itu tidak bisa ditugasi lead.",
  NOT_CANCELLABLE: "Konten sudah tidak terjadwal (mungkin sedang/sudah diposting). Muat ulang halaman.",
  NOT_DELETABLE: "Konten belum/tidak berstatus terbit.",
  ALREADY_DELETING: "Permintaan hapus konten ini sedang diproses.",
  NOT_SYSTEM_CONTENT: "Bukan postingan buatan sistem; hapus manual lewat aplikasi Instagram.",
  NO_PUBLISH_RECORD: "Catatan posting tidak ditemukan; hapus manual lewat aplikasi Instagram.",
  ANONYMIZED: "Data lead ini sudah dihapus (hak hapus).",
  NOT_FOUND: "Data tidak ditemukan; mungkin sudah dihapus.",
};
