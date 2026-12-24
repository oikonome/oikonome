import type { ReactNode } from "react";
import { Pressable, Text, View } from "react-native";

import { C } from "../lib/theme";

// the account-state lockouts the web shell renders when /api/me 403s —
// the account is frozen, data intact; sign-out works, and ending the
// support access the household granted
export function Lockout({ title, body, action, exit, onOut }: {
  title: string; body: string;
  // the one way out that isn't signing out — an add-on's lockout screen
  // may offer one, which is the whole point of the screen existing
  // rather than being a dead end
  action?: { label: string; onPress: () => void };
  // what else the server leaves open in this state, under Sign out
  exit?: ReactNode;
  onOut: () => void;
}) {
  return (
    <View style={{ flex: 1, backgroundColor: C.bg,
                   justifyContent: "center", padding: 24, gap: 12 }}>
      <Text style={{ color: C.text, fontSize: 18, fontWeight: "700" }}>
        {title}
      </Text>
      <Text style={{ color: C.mut, fontSize: 14, lineHeight: 20 }}>
        {body}
      </Text>
      {action && (
        <Pressable accessibilityRole="button" onPress={action.onPress}
                   style={{ backgroundColor: C.btn, borderRadius: 8,
                            paddingVertical: 11, alignItems: "center" }}>
          <Text style={{ color: C.text, fontWeight: "700" }}>
            {action.label}
          </Text>
        </Pressable>
      )}
      <Pressable accessibilityRole="button" onPress={onOut}
                 style={{ backgroundColor: C.hover, borderRadius: 8,
                          paddingVertical: 10, alignItems: "center" }}>
        <Text style={{ color: C.mut, fontWeight: "600" }}>Sign out</Text>
      </Pressable>
      {exit}
    </View>
  );
}
