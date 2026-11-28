import { NextResponse, type NextRequest } from "next/server";

const PROTECTED = ["/dashboard", "/findings", "/prs", "/ledger", "/onboarding", "/settings"];

export function middleware(req: NextRequest) {
  const { pathname, search } = req.nextUrl;
  const isProtected = PROTECTED.some((p) => pathname === p || pathname.startsWith(`${p}/`));
  if (!isProtected) return NextResponse.next();
  if (req.cookies.get("snipops_session")?.value) return NextResponse.next();
  const url = req.nextUrl.clone();
  url.pathname = "/login";
  url.search = "";
  url.searchParams.set("next", `${pathname}${search}`);
  return NextResponse.redirect(url);
}

export const config = {
  matcher: ["/dashboard/:path*", "/findings/:path*", "/prs/:path*", "/ledger/:path*", "/onboarding/:path*", "/settings/:path*"],
};
