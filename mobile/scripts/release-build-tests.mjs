// The Android release build must stay configured for R8 to shrink,
// optimize and rename — a store measures all three, and a build that fell
// back to the non-optimizing rule file still installs, runs and uploads.
// android/ is generated, so what is tested is what generates it: app.json
// and plugins/with-android-r8-optimize.js. Runs under plain node:
//
//   node scripts/release-build-tests.mjs
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import test from "node:test";

const require = createRequire(import.meta.url);
const { useOptimizingDefaults, withKeepRules } =
  require("../plugins/with-android-r8-optimize.js");
const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");

// the release block as Expo's template writes it
const TEMPLATE = `
        release {
            shrinkResources enableShrinkResources.toBoolean()
            minifyEnabled enableMinifyInReleaseBuilds
            proguardFiles getDefaultProguardFile("proguard-android.txt"), "proguard-rules.pro"
        }`;

test("app.json turns R8 on and registers the plugin that lets it optimize", () => {
  const { plugins } = JSON.parse(read("../app.json")).expo;
  const props = plugins.find((p) => Array.isArray(p)
                                    && p[0] === "expo-build-properties")[1];
  assert.equal(props.android.enableMinifyInReleaseBuilds, true);
  assert.equal(props.android.enableShrinkResourcesInReleaseBuilds, true);
  assert.ok(plugins.includes("./plugins/with-android-r8-optimize.js"));
});

test("the release build is pointed at the optimizing default rules", () => {
  const out = useOptimizingDefaults(TEMPLATE);
  assert.ok(out.includes('getDefaultProguardFile("proguard-android-optimize.txt")'));
  assert.ok(!out.includes('"proguard-android.txt"'));
  // single quotes are the same template, and a second prebuild changes nothing
  assert.equal(useOptimizingDefaults(TEMPLATE.replaceAll('"', "'")), out.replace(
    '"proguard-rules.pro"', "'proguard-rules.pro'"));
  assert.equal(useOptimizingDefaults(out), out);
});

test("a template the plugin does not recognise stops the prebuild", () => {
  assert.throws(() => useOptimizingDefaults("release { minifyEnabled true }"),
                /with-android-r8-optimize/);
});

test("the keep rules land once, however often prebuild runs over android/", () => {
  const rules = read("../plugins/r8-keep-rules.pro");
  const once = withKeepRules("# template rules\n-keep class a.B\n", rules);
  assert.ok(once.startsWith("# template rules\n-keep class a.B\n"));
  assert.ok(once.includes("com.swmansion.rnscreens.ScreenContainer"));
  assert.ok(once.includes("@interface expo.modules.kotlin.records.Field"));
  assert.equal(withKeepRules(once, rules), once);
  // an edited rules file replaces the old block rather than joining it
  const edited = withKeepRules(once, "-keep class c.D\n");
  assert.ok(edited.includes("-keep class c.D") && !edited.includes("rnscreens"));
  assert.ok(edited.startsWith("# template rules\n-keep class a.B\n"));
});

test("the app's own rules never switch a whole R8 step off or keep a package", () => {
  const rules = read("../plugins/r8-keep-rules.pro").split("\n")
    .filter((l) => !l.trimStart().startsWith("#")).join("\n");
  assert.ok(!/-dont(optimize|obfuscate|shrink)\b/.test(rules));
  assert.ok(!/-keep[a-z,]*\s+class\s+[\w.]*\*\*/.test(rules));
});

test("a keep-rules block with no closing marker stops the prebuild", () => {
  const rules = read("../plugins/r8-keep-rules.pro");
  const once = withKeepRules("", rules);
  const cut = once.replace(/# <<< r8-keep-rules\.pro\n/, "") + "-keep class mine.Own\n";
  assert.throws(() => withKeepRules(cut, rules), /closing/);
});

// R8 ignores a keep rule that matches nothing, so a library upgrade that
// renames a member would drop its protection without a word. Where the
// libraries are installed, each rule's class and member are looked up in
// their source.
test("every keep rule still names something the installed libraries have", (t) => {
  const NAMED = [
    ["expo-modules-core/android/src/main/java/expo/modules/kotlin/records/Field.kt",
      /annotation class Field\(/, /val key: String/],
    ["react-native-screens/android/src/main/java/com/swmansion/rnscreens/ScreenContainer.kt",
      /class ScreenContainer\b/, /private val layoutCallback\b/],
    ["react-native-screens/android/src/main/java/com/swmansion/rnscreens/CustomToolbar.kt",
      /class CustomToolbar\b/, /private val layoutCallback\b/],
    ["react-native-screens/android/src/main/java/com/swmansion/rnscreens/gamma/tabs/host/TabsHost.kt",
      /class TabsHost\b/, /private val layoutCoordinator\b/],
  ];
  const modules = new URL("../node_modules/", import.meta.url);
  if (!existsSync(modules)) return t.skip("mobile/node_modules is not installed");
  for (const [rel, cls, member] of NAMED) {
    const file = new URL(rel, modules);
    assert.ok(existsSync(file), `${rel} is gone; its keep rule matches nothing`);
    const src = readFileSync(file, "utf8");
    assert.match(src, cls, rel);
    assert.match(src, member, rel);
  }
});
