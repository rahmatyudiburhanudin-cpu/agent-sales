import { NextResponse } from "next/server";

import { apiHeaders, apiUrl, sameOrigin, setSessionCookies, type TokenPair } from "@/lib/session";

export async function POST(req: Request) {
  if (!sameOrigin(req)) {
    return NextResponse.json({ error: "BAD_ORIGIN" }, { status: 403 });
  }
  let body: { email?: unknown; password?: unknown };
  try {
    body = await req.json();
  } catch {
    return NextResponse.json({ error: "BAD_REQUEST" }, { status: 400 });
  }
  if (typeof body.email !== "string" || typeof body.password !== "string") {
    return NextResponse.json({ error: "BAD_REQUEST" }, { status: 400 });
  }

  let r: Response;
  try {
    r = await fetch(apiUrl("/v1/auth/login"), {
      method: "POST",
      headers: apiHeaders({ "content-type": "application/json" }),
      body: JSON.stringify({ email: body.email, password: body.password }),
      cache: "no-store",
    });
  } catch {
    return NextResponse.json({ error: "API_UNAVAILABLE" }, { status: 503 });
  }

  if (!r.ok) {
    const error =
      r.status === 429 ? "TOO_MANY_ATTEMPTS" : r.status === 401 || r.status === 422 ? "INVALID_CREDENTIALS" : "API_ERROR";
    return NextResponse.json({ error }, { status: r.status === 422 ? 401 : r.status });
  }

  const tokens = (await r.json()) as TokenPair;
  const res = NextResponse.json({ user: tokens.user });
  setSessionCookies(res.cookies, tokens);
  return res;
}
