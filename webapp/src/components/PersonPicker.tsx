/** The person picker of a page's by-person part (Spending, Budget): every
 *  part the server listed — the household's people in its order, then
 *  Shared — or everyone. The figures it picks between are the server's
 *  cuts; the page computes none. Mobile twin: PersonPicker in
 *  mobile/src/components/people-editor.tsx. */

export type ByPersonPart = {
  member: string | null; name: string; colour: string | null;
  total: number; unplaced: boolean; note: string | null;
};

// a part's key: a person's id, or "shared" (never a person's id)
export const partKey = (p: ByPersonPart) => p.member ?? "shared";

export function PersonDot({ colour }: { colour: string | null }) {
  return (
    <span aria-hidden style={{ display: "inline-block", width: 8, height: 8,
      borderRadius: 4, marginRight: 5,
      background: colour ?? "var(--mut)" }} />
  );
}

export default function PersonPicker({ parts, value, onChange }: {
  parts: ByPersonPart[]; value: string; onChange: (v: string) => void;
}) {
  return (
    <select aria-label="Person" value={value}
            style={{ maxWidth: "10rem", fontSize: 12 }}
            onChange={(e) => onChange(e.target.value)}>
      <option value="">everyone</option>
      {parts.map((p) => (
        <option key={partKey(p)} value={partKey(p)}>{p.name}</option>))}
    </select>
  );
}
