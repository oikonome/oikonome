// Where the AI card's draft sends tax documents and checks. The server
// decides what a stored consent covers (sync/restore.documents_moved); this
// only tells the card when its own draft moves them, so the box the consent
// is ticked in reads "not yet" for an endpoint nobody has said yes to. The
// phone's copy is mobile/src/lib/settings-pure.ts, held to this one by its
// logic tests.
export function documentRoute(
  llmUrl: string | null | undefined,
  backends: { id: string; url: string }[],
  roles: Record<string, string>,
  // the custom endpoint is drawn as a row of this list, so a list without
  // the row has removed it
  drawn = false,
): string {
  const url = (id: string) => {
    const b = backends.find((x) => x.id === id);
    return b && aiPlace(b.url);
  };
  // the vision model reads the image; a check's payee and memo then go to
  // the model that categorizes
  return JSON.stringify(["vision", "categorize"].map((task) => {
    const id = roles[task] ?? "";
    if (id === "bundled") return "";
    // unrouted, a task reads through the single custom endpoint when there
    // is one, else through the install's own
    return url(id) ?? (llmUrl
      ? url("legacy") ?? (drawn ? "" : aiPlace(llmUrl)) : "");
  }));
}

/** An endpoint as the server compares two (sync/restore._destination):
 *  the scheme and host case-blind, the scheme's own port written out or
 *  left off alike, and no slash at the end. */
function aiPlace(url: string): string {
  const s = url.trim();
  const m = /^([a-z][a-z0-9+.-]*):\/\/([^/?#]+)([^?#]*)(\?[^#]*)?/i.exec(s);
  if (!m) return s.toLowerCase();
  const scheme = m[1].toLowerCase();
  const at = m[2].lastIndexOf("@");
  const user = at < 0 ? "" : m[2].slice(0, at).split(":")[0];
  const host = m[2].slice(at + 1).toLowerCase()
    .replace(scheme === "https" ? /:443$/ : scheme === "http" ? /:80$/
      : /:$/, "");
  return JSON.stringify([scheme, user, host, m[3].replace(/\/+$/, ""),
                         m[4] ?? ""]);
}

/** Whether a save of these rows takes the single custom endpoint out: the
 *  card drew it as a row (the stored list had none) and the row is gone.
 *  Said with a blank address beside the list, since a list without the row
 *  is also what a card opened before the endpoint was added sends. */
export function removesCustomEndpoint(
  basis: { llm_url?: unknown; llm_backends?: unknown } | null | undefined,
  rows: { id: string }[],
): boolean {
  const stored = basis?.llm_backends;
  return !!basis?.llm_url && !(Array.isArray(stored) && stored.length)
    && !rows.some((r) => r.id === "legacy");
}

/** What the install's own backend is called: only one on this machine or
 *  network is the bundled Ollama, whatever the environment points at. */
export function bundledName(b: { local: boolean }): string {
  return b.local ? "Bundled Ollama" : "Server default";
}

/** What an open AI card does when the stored settings it was built from have
 *  changed under it (an imported connections file, another device). With
 *  nothing edited it shows the stored ones. A draft is kept, but the consent
 *  follows what is stored: a box still ticked after an import withdrew it
 *  would be saved as no change, and the consent would stay off. */
export function aiCardFollows(edited: boolean,
                              was: Record<string, unknown>,
                              now: Record<string, unknown>,
): "all" | "consent" | null {
  const ai = (v: Record<string, unknown>) => JSON.stringify([
    v.llm_url, v.llm_model, v.llm_backends, v.llm_roles,
    v.llm_vision_model, !!v.taxdocs_allow_remote_llm]);
  if (ai(was) === ai(now)) return null;
  if (!edited) return "all";
  return !!was.taxdocs_allow_remote_llm !== !!now.taxdocs_allow_remote_llm
    ? "consent" : null;
}
