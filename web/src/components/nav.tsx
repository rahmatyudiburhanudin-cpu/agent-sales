"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const ITEMS = [
  { href: "/", label: "Ringkasan", icon: "◧" },
  { href: "/approvals", label: "Approvals", icon: "✓", badge: true },
  { href: "/leads", label: "Leads", icon: "☺" },
  { href: "/content", label: "Content", icon: "▤" },
  { href: "/usage", label: "Usage & biaya", icon: "▥" },
  { href: "/users", label: "Users", icon: "⚙", adminOnly: true },
];

function active(path: string, href: string) {
  return href === "/" ? path === "/" : path === href || path.startsWith(href + "/");
}

/** Navigasi dashboard: sidebar di desktop, baris geser horizontal di HP. */
export default function Nav({ pending, variant, isAdmin = false }: { pending: number; variant: "side" | "top"; isAdmin?: boolean }) {
  const path = usePathname();
  const side = variant === "side";
  return (
    <nav className={side ? "flex flex-col gap-1" : "flex gap-1 overflow-x-auto"}>
      {ITEMS.filter((it) => !("adminOnly" in it && it.adminOnly) || isAdmin).map((it) => {
        const on = active(path, it.href);
        return (
          <Link
            key={it.href}
            href={it.href}
            aria-current={on ? "page" : undefined}
            className={`flex shrink-0 items-center gap-2 rounded-lg px-3 py-2 text-sm transition-colors ${
              on ? "bg-slate-900 text-white" : "text-slate-600 hover:bg-slate-100 hover:text-slate-900"
            }`}
          >
            <span aria-hidden className="w-4 text-center opacity-70">
              {it.icon}
            </span>
            <span>{it.label}</span>
            {it.badge && pending > 0 && (
              <span
                className={`ml-auto rounded-full px-1.5 text-xs font-semibold ${on ? "bg-white text-slate-900" : "bg-amber-500 text-white"}`}
              >
                {pending > 99 ? "99+" : pending}
              </span>
            )}
          </Link>
        );
      })}
    </nav>
  );
}
