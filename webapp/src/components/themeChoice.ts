// The theme a page other than the shell picks (the setup wizard's
// Appearance step). The shell owns the theme: it holds the current value
// for its nav control, knows whether this login keeps the choice per device
// (anyone but the owner) or saves it to the household, and applies it. So a page
// asks the shell through this event rather than writing the setting itself
// — two writers would disagree about the per-device rule, and the nav
// control would keep showing the old choice.

export type Theme = "auto" | "light" | "dark";

export const THEME_EVENT = "oiko-theme-choice";
// the shell says what it applied, so a page showing the choice keeps up
// with the nav's control
export const THEME_APPLIED = "oiko-theme-applied";
// set once a person who is not the owner picks a theme in this browser:
// from then on it keeps their choice instead of following the household's
export const THEME_OWN_KEY = "oiko-theme-own";

/** Back to following the household's theme in this browser: on sign-out
 *  (the next person here is someone else) and on "Follow the household". */
export function forgetThemeChoice(): void {
  try { localStorage.removeItem(THEME_OWN_KEY); } catch { /* private mode */ }
}

// asks the shell to drop this browser's own choice and apply the
// household's theme again
export const THEME_FOLLOW = "oiko-theme-follow";

export function followHouseholdTheme(): void {
  window.dispatchEvent(new Event(THEME_FOLLOW));
}

export function chooseTheme(t: Theme): void {
  window.dispatchEvent(new CustomEvent<Theme>(THEME_EVENT, { detail: t }));
}
