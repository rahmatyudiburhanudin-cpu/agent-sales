import Link from "next/link";

export default function NotFound() {
  return (
    <main className="flex min-h-[60vh] items-center justify-center px-4">
      <div className="text-center">
        <p className="text-sm font-medium text-slate-400">404</p>
        <h1 className="mt-1 text-lg font-semibold text-slate-900">Halaman atau data tidak ditemukan</h1>
        <p className="mt-1 text-sm text-slate-500">Mungkin sudah dihapus, atau alamatnya salah.</p>
        <Link
          href="/"
          className="mt-4 inline-block rounded-lg bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800"
        >
          Ke ringkasan
        </Link>
      </div>
    </main>
  );
}
