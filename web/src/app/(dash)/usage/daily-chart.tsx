"use client";

import { useState } from "react";

// Palet kategori tervalidasi (slot 1–3, dataviz: CVD ΔE ≥ 9.2). Aqua < 3:1 vs surface → legenda + tabel wajib.
export type Kind = "llm" | "image" | "video";
export const KIND_COLOR: Record<Kind, string> = { llm: "#2a78d6", image: "#eb6834", video: "#1baf7a" };
export const KIND_NAME: Record<Kind, string> = { llm: "Teks (LLM)", image: "Gambar", video: "Video" };
const ORDER: Kind[] = ["llm", "image", "video"];
const rp = (n: number) => "Rp" + new Intl.NumberFormat("id-ID").format(Math.round(n));

/** Stacked bar harian: satu batang per hari, segmen per jenis (urutan tetap), 2px celah antar segmen. */
export default function DailyChart({ daily }: { daily: { date: string; kind: Kind; cost_idr: number }[] }) {
  const [hover, setHover] = useState<string | null>(null);
  const [table, setTable] = useState(false);

  const days = new Map<string, Record<Kind, number>>();
  for (const d of daily) {
    const row = days.get(d.date) ?? { llm: 0, image: 0, video: 0 };
    row[d.kind] += d.cost_idr;
    days.set(d.date, row);
  }
  const rows = [...days.entries()].sort(([a], [b]) => a.localeCompare(b));
  const max = Math.max(1, ...rows.map(([, r]) => r.llm + r.image + r.video));
  const H = 160;
  const label = (iso: string) => new Date(iso + "T00:00:00").toLocaleDateString("id-ID", { day: "numeric", month: "short" });
  const hovered = rows.find(([d]) => d === hover);

  return (
    <div className="mt-3">
      <div className="mb-3 flex flex-wrap items-center gap-4 text-xs text-slate-600">
        {ORDER.map((k) => (
          <span key={k} className="flex items-center gap-1.5">
            <span aria-hidden className="h-2.5 w-2.5 rounded-sm" style={{ background: KIND_COLOR[k] }} />
            {KIND_NAME[k]}
          </span>
        ))}
        <button onClick={() => setTable((t) => !t)} className="ml-auto text-slate-500 underline-offset-2 hover:underline">
          {table ? "Lihat grafik" : "Lihat tabel"}
        </button>
      </div>

      {table ? (
        <table className="w-full text-sm">
          <thead className="text-left text-xs text-slate-500">
            <tr>
              <th className="py-1 font-medium">Tanggal</th>
              {ORDER.map((k) => (
                <th key={k} className="py-1 text-right font-medium">
                  {KIND_NAME[k]}
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {rows.map(([d, r]) => (
              <tr key={d}>
                <td className="py-1 text-slate-600">{label(d)}</td>
                {ORDER.map((k) => (
                  <td key={k} className="py-1 text-right text-slate-700">
                    {rp(r[k])}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <div className="relative">
          <div className="flex items-end gap-1 border-b border-slate-200" style={{ height: H }} onMouseLeave={() => setHover(null)}>
            {rows.map(([d, r]) => (
              <div
                key={d}
                className="flex h-full flex-1 cursor-default flex-col-reverse items-stretch justify-start gap-[2px] rounded-sm px-px hover:bg-slate-50"
                onMouseEnter={() => setHover(d)}
                aria-label={`${label(d)}: ${ORDER.map((k) => `${KIND_NAME[k]} ${rp(r[k])}`).join(", ")}`}
              >
                {ORDER.filter((k) => r[k] > 0).map((k, i, arr) => (
                  <div
                    key={k}
                    className={i === arr.length - 1 ? "rounded-t-[4px]" : ""}
                    style={{ height: Math.max(2, (r[k] / max) * (H - 8)), background: KIND_COLOR[k] }}
                  />
                ))}
              </div>
            ))}
          </div>
          <div className="mt-1 flex justify-between text-[11px] text-slate-400">
            <span>{rows.length ? label(rows[0][0]) : ""}</span>
            <span>{rows.length ? label(rows[rows.length - 1][0]) : ""}</span>
          </div>
          {hovered && (
            <div className="pointer-events-none absolute right-0 top-0 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs shadow-sm">
              <p className="font-medium text-slate-900">{label(hovered[0])}</p>
              {ORDER.map((k) => (
                <p key={k} className="flex items-center gap-1.5 text-slate-600">
                  <span aria-hidden className="h-2 w-2 rounded-sm" style={{ background: KIND_COLOR[k] }} />
                  {KIND_NAME[k]}: <span className="text-slate-900">{rp(hovered[1][k])}</span>
                </p>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
