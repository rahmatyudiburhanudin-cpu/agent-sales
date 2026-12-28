"use client";

// Error boundary root: menangkap error dari layout dashboard (mis. getMe gagal saat api mati), yang tidak
// bisa ditangkap error.tsx di segmen yang sama.
// Catatan: di produksi Next menyembunyikan pesan error server dari browser (hanya `digest`), jadi pesannya umum.
export default function DashError({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return (
    <div className="mx-auto mt-10 max-w-md rounded-xl border border-red-200 bg-white p-6 text-center">
      <p className="font-semibold text-slate-900">Halaman gagal dimuat</p>
      <p className="mt-1 text-sm text-slate-500">
        Biasanya karena server sedang restart atau deploy. Tunggu sebentar lalu coba lagi; kalau tetap gagal,
        kirim kode di bawah ke admin.
      </p>
      {error.digest && <p className="mt-2 font-mono text-xs text-slate-400">kode: {error.digest}</p>}
      <button
        onClick={reset}
        className="mt-4 rounded-lg bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800"
      >
        Coba lagi
      </button>
    </div>
  );
}
