import { cookies } from "next/headers";
import { NextResponse } from "next/server";

import { apiHeaders, apiUrl, clearSessionCookies, redirectTo, REFRESH_COOKIE, sameOrigin } from "@/lib/session";

export async function POST(req: Request) {
  if (!sameOrigin(req)) {
    return NextResponse.json({ error: "BAD_ORIGIN" }, { status: 403 });
  }
  const rt = (await cookies()).get(REFRESH_COOKIE)?.value;
  if (rt) {
    // cabut sesi di api; kalau api tidak bisa dihubungi, cookie tetap dihapus
    await fetch(apiUrl("/v1/auth/logout"), {
      method: "POST",
      headers: apiHeaders({ "content-type": "application/json" }),
      body: JSON.stringify({ refresh_token: rt }),
      cache: "no-store",
    }).catch(() => undefined);
  }
  const res = redirectTo("/login");
  clearSessionCookies(res.cookies);
  return res;
}
