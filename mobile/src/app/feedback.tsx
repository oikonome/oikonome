// Feedback & bug reports — a message (and optionally a screenshot)
// straight to the operator, numbered like the web page's flow. One form,
// two kinds: feedback, or a bug report shaped by three prompts, so a
// person who hit a defect recognises this as the place to say so.
import { useMutation, useQuery } from "@tanstack/react-query";
import * as ImagePicker from "expo-image-picker";
import { useState } from "react";
import { Pressable, ScrollView, StyleSheet, Text, TextInput,
         View } from "react-native";

import { Card } from "../components/ui";
import { FailedLine } from "../components/loaded";
import { discardPicked, PickedFile } from "../lib/api";
import { composeBugReport, failLine } from "../lib/pure";
import { useSession } from "../lib/session";
import { useSingleFlight } from "../lib/single-flight";
import { C } from "../lib/theme";

type Kind = "feedback" | "bug";

export default function Feedback() {
  const { client } = useSession();
  const testing = useQuery({ queryKey: ["testing"],
    queryFn: () => client!.testing(), enabled: !!client });
  const [kind, setKind] = useState<Kind>("feedback");
  const [message, setMessage] = useState("");
  const [happened, setHappened] = useState("");
  const [expected, setExpected] = useState("");
  const [where, setWhere] = useState("");
  const [shot, setShot] = useState<PickedFile | null>(null);
  const text = kind === "bug"
    ? composeBugReport(happened, expected, where) : message.trim();
  const send = useMutation({
    mutationFn: () => client!.testingFeedback(text, shot, kind),
    // the screenshot's picker copy goes once it is sent; a failed send
    // keeps it for the retry
    onSuccess: () => { setMessage(""); setHappened(""); setExpected("");
                       setWhere(""); void discardPicked(shot?.uri);
                       setShot(null); },
  });
  const sendOnce = useSingleFlight(send);
  const pickShot = async () => {
    const res = await ImagePicker.launchImageLibraryAsync(
      { mediaTypes: ["images"], quality: 0.8 });
    if (!res.canceled && res.assets[0])
      setShot({ uri: res.assets[0].uri,
                name: res.assets[0].fileName ?? "screenshot.jpg",
                mime: res.assets[0].mimeType ?? "image/jpeg" });
  };
  return (
    <ScrollView style={s.wrap} contentContainerStyle={{ paddingBottom: 24 }}>
      {/* a failed read of where reports go says so; the form stays, and a
          send still gets the server's own answer */}
      {testing.data === undefined && testing.isError && (
        <FailedLine q={testing} what="the feedback page" />)}
      {/* no card title: the screen's own header already says it */}
      <Card>
        <View style={s.seg} accessibilityRole="radiogroup">
          {(["feedback", "bug"] as Kind[]).map((k) => (
            <Pressable key={k} accessibilityRole="radio"
                       accessibilityState={{ checked: kind === k }}
                       style={[s.segBtn, kind === k && s.segOn]}
                       onPress={() => setKind(k)}>
              <Text style={[s.segText, kind === k && { color: C.text }]}>
                {k === "bug" ? "Report a bug" : "Feedback"}
              </Text>
            </Pressable>
          ))}
        </View>
        {/* one line, as on the web: what to write, and where it goes */}
        <Text style={s.mut}>
          {kind === "bug"
            ? "Say what happened, what you expected, and where"
            : "Something confusing, missing, or worth changing?"}
          {" — it goes to "}
          {testing.data?.feedback_to || "the maintainer"}
          {" with a diagnostic bundle (no bank names or transactions)."}
        </Text>
        {testing.data && testing.data.enabled === false && (
          <Text style={{ color: C.warn, fontSize: 12, marginTop: 4 }}>
            Feedback is turned off on this instance — the owner can turn
            it back on under Settings → App & display.
          </Text>
        )}
        {kind === "bug" ? (
          <>
            <TextInput style={s.input} multiline
                       placeholder="What happened?"
                       accessibilityLabel="What happened"
                       placeholderTextColor={C.mut}
                       value={happened} onChangeText={setHappened} />
            <TextInput style={[s.input, s.inputShort]} multiline
                       placeholder="What did you expect instead?"
                       accessibilityLabel="What you expected"
                       placeholderTextColor={C.mut}
                       value={expected} onChangeText={setExpected} />
            <TextInput style={[s.input, s.inputLine]}
                       placeholder="Which screen were you on?"
                       accessibilityLabel="Where it happened"
                       placeholderTextColor={C.mut}
                       value={where} onChangeText={setWhere} />
          </>
        ) : (
          <TextInput style={s.input} multiline
                     placeholder="what you'd change, what was confusing, what you'd want…"
                     accessibilityLabel="Your feedback"
                     placeholderTextColor={C.mut}
                     value={message} onChangeText={setMessage} />
        )}
        <View style={{ flexDirection: "row", gap: 8, marginTop: 8,
                       alignItems: "center" }}>
          <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet]} onPress={pickShot}>
            <Text style={[s.btnText, { color: C.mut }]}>
              {shot ? "replace screenshot" : "attach screenshot"}
            </Text>
          </Pressable>
          {shot ? (
            <Text style={s.mut} onPress={() => setShot(null)}>
              {shot.name} ✕
            </Text>
          ) : null}
        </View>
        {send.isError ? (
          <Text style={{ color: C.bad, fontSize: 12, marginTop: 6 }}>
            {failLine(send.error, "your report", "phone", "send").text}
          </Text>
        ) : null}
        {send.isSuccess ? (
          <Text style={{ color: C.good, fontSize: 12, marginTop: 6 }}>
            {send.data.delivery === "zip"
              ? `Packaged as feedback #${send.data.number || "?"} — this `
                + "instance has no email set up, so the report was built "
                + "as a .zip and offered to your share sheet. Attach it "
                + "to an email by hand."
              : `Sent — ${kind === "bug" ? "bug report" : "feedback"} `
                + `#${send.data.number}. Thank you.`}
          </Text>
        ) : null}
        <Pressable accessibilityRole="button" style={[s.btn, { alignSelf: "flex-start",
                     marginTop: 10 },
                     (!text.trim() || send.isPending)
                       && { opacity: 0.5 }]}
                   disabled={!text.trim() || send.isPending}
                   onPress={() => sendOnce()}>
          <Text style={s.btnText}>
            {send.isPending ? "sending…" : "Send"}
          </Text>
        </Pressable>
      </Card>
    </ScrollView>
  );
}

const s = StyleSheet.create({
  wrap: { flex: 1, backgroundColor: C.bg },
  mut: { color: C.mut, fontSize: 12, lineHeight: 17 },
  input: { backgroundColor: C.bg, borderColor: C.field, borderWidth: 1,
           borderRadius: 8, color: C.text, fontSize: 14,
           paddingHorizontal: 10, paddingVertical: 8, minHeight: 120,
           textAlignVertical: "top", marginTop: 8 },
  inputShort: { minHeight: 72 },
  inputLine: { minHeight: 40 },
  seg: { flexDirection: "row", gap: 6, marginTop: 6, marginBottom: 4 },
  segBtn: { backgroundColor: C.hover, borderRadius: 8,
            paddingHorizontal: 12, paddingVertical: 6 },
  segOn: { backgroundColor: C.accent },
  segText: { color: C.mut, fontSize: 13, fontWeight: "600" },
  btn: { backgroundColor: C.btn, borderRadius: 8,
         paddingHorizontal: 16, paddingVertical: 8 },
  btnQuiet: { backgroundColor: C.hover },
  btnText: { color: C.text, fontSize: 13, fontWeight: "600" },
});
