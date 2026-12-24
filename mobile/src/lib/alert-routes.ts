// Where each alert gets fixed. A live alert carries the server's own `link`
// (a web path), and that wins, exactly as on the web; history rows store
// only kind + message, so they fall back to the kind map, the same map the
// web's Alerts page uses. Shared by the Today strip and the Alerts page so
// the two never disagree.
import type { Alert } from "./api";
import { phoneRouteForSettings } from "./settings-index.ts";

export const KIND_ROUTE: Record<string, string> = {
  "stale-pull": "/accounts", "connection-removed": "/accounts",
  setup: "/bills", proposals: "/bills", drift: "/bills", merges: "/merchants",
  reimb: "/reimburse", funding: "/networth", transfer: "/transactions",
  anomaly: "/transactions", bonus: "/transactions",
  payee: "/transactions", "vendor-mark": "/business",
  "llm-backend": "/doctor",
  "collector-token-revoked": "/settings-advanced?card=tokens",
};

// "Fix" is for something broken; a queue waiting on a yes/no is reviewed,
// not fixed — the web's alertAction, kind for kind, one verb set for every
// surface.
const ALERT_REVIEW = new Set(["proposals", "drift", "merges", "anomaly",
                              "bonus", "reimb", "transfer", "payee",
                              "vendor-mark"]);

// web path → native screen. Only paths with a native twin are listed, so a
// link to a web-only page falls back to the kind map instead of pushing a
// route that does not exist.
const WEB_TO_NATIVE: Record<string, string> = {
  "/accounts": "/accounts", "/bills": "/bills", "/merchants": "/merchants",
  "/reimburse": "/reimburse", "/networth": "/networth",
  "/transactions": "/transactions", "/doctor": "/doctor",
  "/business": "/business",
};

function nativeFor(link: string): string | null {
  const [path, query = ""] = link.split("?", 2);
  // one payee's bill history is its own native screen
  if (path === "/bills/history") {
    const payee = new URLSearchParams(query).get("payee");
    return payee ? `/bill-history?payee=${encodeURIComponent(payee)}` : "/bills";
  }
  // a charge's alert opens Transactions searched for that charge, on its
  // own days when the server names them (a double charge)
  if (path === "/transactions") {
    const sp = new URLSearchParams(query);
    const keep = (["q", "date_from", "date_to"] as const)
      .filter((k) => sp.get(k))
      .map((k) => `${k}=${encodeURIComponent(sp.get(k)!)}`);
    return keep.length ? `/transactions?${keep.join("&")}` : "/transactions";
  }
  // a Settings link opens the screen that holds that section, at the card
  // it names; a section id nothing ever used opens the Settings list
  if (path === "/settings" || path.startsWith("/settings/"))
    return phoneRouteForSettings(link);
  return WEB_TO_NATIVE[path] ?? null;
}

/** The native screen that fixes this alert, or null when only the web
 *  has one. */
export function alertRoute(a: Pick<Alert, "kind"> & { link?: string | null }):
    string | null {
  // an alert stored before the script tokens moved still links to the
  // section they used to be in; its kind says which card it is about
  if (a.kind === "collector-token-revoked") return KIND_ROUTE[a.kind];
  return (a.link ? nativeFor(a.link) : null) ?? KIND_ROUTE[a.kind] ?? null;
}

export const alertCta = (kind: string) =>
  ALERT_REVIEW.has(kind) ? "Review" : "Fix";
