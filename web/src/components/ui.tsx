import Link from "next/link";

/** Tab filter berupa link (state di URL → bisa di-bookmark, tombol back berfungsi). */
export function Tabs({
  items,
  className = "",
}: {
  items: { href: string; label: string; count?: number; active: boolean }[];
  className?: string;
}) {
  return (
    <nav className={`flex gap-1 overflow-x-auto pb-1 ${className}`}>
      {items.map((t) => (
        <Link
          key={t.href + t.label}
          href={t.href}
          aria-current={t.active ? "page" : undefined}
          className={`flex shrink-0 items-center gap-1.5 rounded-lg px-3 py-1.5 text-sm transition-colors ${
            t.active
              ? "bg-slate-900 text-white"
              : "bg-white text-slate-600 ring-1 ring-inset ring-slate-200 hover:bg-slate-50 hover:text-slate-900"
          }`}
        >
          {t.label}
          {t.count !== undefined && (
            <span className={`rounded-full px-1.5 text-xs ${t.active ? "bg-white/20" : "bg-slate-100 text-slate-500"}`}>
              {t.count}
            </span>
          )}
        </Link>
      ))}
    </nav>
  );
}

/** Sebelumnya / Berikutnya berbasis ?page=N. */
export function Pager({ page, hasMore, hrefFor }: { page: number; hasMore: boolean; hrefFor: (p: number) => string }) {
  if (page <= 1 && !hasMore) return null;
  const btn = "rounded-lg px-3 py-1.5 text-sm ring-1 ring-inset ring-slate-200 bg-white hover:bg-slate-50";
  return (
    <div className="mt-4 flex items-center justify-between text-sm text-slate-500">
      {page > 1 ? (
        <Link href={hrefFor(page - 1)} className={btn}>
          ← Sebelumnya
        </Link>
      ) : (
        <span />
      )}
      <span>Halaman {page}</span>
      {hasMore ? (
        <Link href={hrefFor(page + 1)} className={btn}>
          Berikutnya →
        </Link>
      ) : (
        <span />
      )}
    </div>
  );
}

export function Empty({ title, hint }: { title: string; hint?: React.ReactNode }) {
  return (
    <div className="mt-4 rounded-xl border border-dashed border-slate-300 bg-white px-6 py-12 text-center">
      <p className="font-medium text-slate-700">{title}</p>
      {hint && <p className="mx-auto mt-1 max-w-md text-sm text-slate-500">{hint}</p>}
    </div>
  );
}

export function PageHeader({ title, desc, actions }: { title: string; desc?: string; actions?: React.ReactNode }) {
  return (
    <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 className="text-xl font-semibold tracking-tight text-slate-900">{title}</h1>
        {desc && <p className="mt-1 text-sm text-slate-500">{desc}</p>}
      </div>
      {actions}
    </div>
  );
}

export function Card({ children, className = "" }: { children: React.ReactNode; className?: string }) {
  return <section className={`rounded-xl border border-slate-200 bg-white p-4 ${className}`}>{children}</section>;
}

/** Nomor halaman dari query (?page=), aman terhadap nilai aneh. */
export function pageOf(raw: string | undefined): number {
  const n = Number(raw);
  return Number.isInteger(n) && n >= 1 && n <= 1000 ? n : 1;
}

export const PAGE_SIZE = 50;
