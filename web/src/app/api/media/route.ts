import { cookies } from "next/headers";

import { ACCESS_COOKIE, apiHeaders, apiUrl } from "@/lib/session";

// Proxy pratinjau gambar/video untuk dashboard: browser tidak pernah memegang token api.
// Key = hash isi (immutable) → boleh di-cache privat lama.
const KEY = /^media\/[0-9a-f]{64}\.(png|jpg|webp|mp4)$/;

export async function GET(req: Request) {
  const key = new URL(req.url).searchParams.get("key") ?? "";
  if (!KEY.test(key)) return new Response("bad key", { status: 400 });
  const token = (await cookies()).get(ACCESS_COOKIE)?.value;
  if (!token) return new Response("unauthorized", { status: 401 });
  let r: Response;
  try {
    r = await fetch(apiUrl(`/v1/media?key=${encodeURIComponent(key)}`), {
      headers: apiHeaders({ authorization: `Bearer ${token}` }),
      cache: "no-store",
      signal: AbortSignal.timeout(20_000),
    });
  } catch {
    return new Response("api unavailable", { status: 503 });
  }
  if (!r.ok || !r.body) return new Response(null, { status: r.status === 401 ? 401 : r.status === 404 ? 404 : 502 });
  return new Response(r.body, {
    status: 200,
    headers: {
      "content-type": r.headers.get("content-type") ?? "application/octet-stream",
      "cache-control": "private, max-age=86400, immutable",
      "x-content-type-options": "nosniff",
    },
  });
}
