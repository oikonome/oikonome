// The SPA's design tokens, verbatim (webapp/src/index.css :root) — the
// app must read as the same product. Dark is the design baseline; the
// light palette is the web's data-theme=light block. The palette is
// resolved ONCE, synchronously, at bundle load (every screen's
// StyleSheet.create captures these values at import), so a theme
// change applies on the next app launch — the setting says so.
import { Appearance } from "react-native";
import { MMKV } from "react-native-mmkv";

const store = new MMKV({ id: "oikonome-theme" });

export type ThemeMode = "auto" | "light" | "dark";

const DARK = {
  bg: "#0f141a",
  card: "#1a212b",
  border: "#2a323d",
  hover: "#1f2833",
  text: "#dbe3ea",
  mut: "#8b98a3",
  accent: "#4f9bd6",
  good: "#5cb56b",
  warn: "#f0b429",
  bad: "#e0695d",
  // a business entity's own money — the web's --entity, no other mark uses it
  entity: "#b79af0",
  // the fill under a primary button's label: deeper than the accent,
  // which the label cannot sit on legibly
  btn: "#1f66a8",
  // a field's edge: 3:1 against the card, the page and a hovered row
  // (WCAG 1.4.11), where `border` is a divider and need not be
  field: "#6b7682",
  // a destructive button's fill under a white label (`onDanger`)
  danger: "#b64438",
  onDanger: "#ffffff",
  r: 12,
  rs: 8,
};
const LIGHT = {
  ...DARK,
  bg: "#f2f5f7",
  card: "#ffffff",
  border: "#d8dfe6",
  hover: "#e7edf2",
  text: "#1f2933",
  mut: "#5b6875",
  accent: "#246eb1",
  good: "#287a3c",
  warn: "#89640b",
  bad: "#b64438",
  entity: "#6f47c4",
  field: "#7d8894",
  // light palette: the label is dark ink, so the fill is a light blue
  btn: "#8fc1ea",
};

// Nothing stored means Auto: the app follows the phone's light/dark
// setting until someone pins one (the setup wizard's first step offers
// the choice, with Auto pre-selected). Dark stays the palette the tokens
// were designed in, not the default a new install opens on.
export function getThemeMode(): ThemeMode {
  const v = store.getString("mode");
  return v === "light" || v === "dark" ? v : "auto";
}
export function setThemeMode(mode: ThemeMode) {
  store.set("mode", mode);
}
/** Whether the theme on this phone is one its holder picked for this
 *  phone alone (a member's or a view-only person's pick), so the
 *  household's theme no longer replaces it at launch. */
export function themeOwnChoice(): boolean {
  return store.getBoolean("own") === true;
}
export function setThemeOwnChoice(own: boolean) {
  store.set("own", own);
}
/** A theme picked before this phone knew whose pick it was (the account
 *  read had not answered). Kept on the device so it outlives the screen
 *  and the launch, and settled the next time the role is known. */
export function themePendingPick(): ThemeMode | null {
  const v = store.getString("pending");
  return v === "light" || v === "dark" || v === "auto" ? v : null;
}
export function setThemePendingPick(mode: ThemeMode | null) {
  if (mode === null) store.delete("pending"); else store.set("pending", mode);
}
/** Settles a pick that was waiting for the role: the owner's is written
 *  to the household (`write`), anyone else's marks this phone as having
 *  its own theme, the demonstration login's is dropped. Returns the pick
 *  it settled, or null when there was none or the role is still unknown. */
export function settlePendingTheme(
    who: "wait" | "household" | "device" | "none",
    write: (mode: ThemeMode) => void): ThemeMode | null {
  const m = themePendingPick();
  if (m === null || who === "wait") return null;
  setThemePendingPick(null);
  if (who === "device") setThemeOwnChoice(true);
  if (who === "household") write(m);
  return m;
}
/** true when the palette in use differs from what the current setting
 *  + OS scheme would resolve to — i.e. a restart is pending */
export function themeRestartPending(): boolean {
  return resolveDark(getThemeMode()) !== IS_DARK;
}
const resolveDark = (mode: ThemeMode) =>
  mode === "dark" ? true
    : mode === "light" ? false
    : Appearance.getColorScheme() !== "light";

const IS_DARK = resolveDark(getThemeMode());
export const isDarkTheme = IS_DARK;
export const C = IS_DARK ? DARK : LIGHT;
// both palettes by name, for a surface drawn OUTSIDE the app's theme
// setting — the home-screen widget follows the launcher's light/dark
export const PALETTES = { dark: DARK, light: LIGHT } as const;

// money lives in pure.ts (no RN imports) so plain node can unit-test
// the banker's rounding that keeps mobile's whole-dollar figures in
// lock-step with the server, the web and the daily email
export { money } from "./pure";

export const mmddyy = (iso: string | null | undefined) => {
  // a missing date renders as nothing — never as a crashed screen
  if (!iso || iso.length < 10) return "";
  const [y, m, d] = iso.slice(0, 10).split("-");
  return `${m}/${d}/${y.slice(2)}`;
};
