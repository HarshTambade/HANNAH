#!/usr/bin/env node
/**
 * Native permission audit: every permission the Android and iOS apps declare
 * must be listed, with its reason, in docs/NATIVE_PERMISSIONS.json. A new
 * permission fails CI until someone writes down why HANNAH needs it; a listed
 * permission that's no longer declared is reported so the list stays true.
 *
 * Checked: Android <uses-permission> in the app manifest, iOS NS*UsageDescription
 * keys and UIBackgroundModes in Info.plist. Permissions that Capacitor plugins
 * merge in at build time aren't in these files; docs/PLATFORM_SUPPORT.md lists them.
 *
 * Android build flavors and source sets (client/android/app/src/<name>/AndroidManifest.xml,
 * such as debug and sideload) are checked too: their <uses-permission> and the
 * permissions that guard their services (android:permission, such as
 * BIND_ACCESSIBILITY_SERVICE) must be listed under "androidSourceSets" → <name>.
 *
 * Google Play allows AccessibilityService only for accessibility tools, so
 * HANNAH's phone control lives in the sideload flavor alone. The audit fails
 * if an accessibility service, its permission or its Java class appears in
 * any other source set, where the Play build would pick it up.
 *
 *   node scripts/check-native-permissions.mjs [--root <repository>]
 */
import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";

const rootFlag = process.argv.indexOf("--root");
const root = rootFlag > 0 ? resolve(process.argv[rootFlag + 1]) : resolve(import.meta.dirname, "..");
const expected = JSON.parse(readFileSync(resolve(root, "docs/NATIVE_PERMISSIONS.json"), "utf8"));

/** <uses-permission> names, and the permissions that guard <service> elements. */
const declared = (xml) => ({
  uses: [...xml.matchAll(/<uses-permission(?:-sdk-23)?\s+android:name="([^"]+)"/g)].map((match) => match[1]),
  services: [...xml.matchAll(/<service\b[^>]*?android:permission="([^"]+)"/g)].map((match) => match[1]),
});

const sourceRoot = resolve(root, "client/android/app/src");
const manifest = readFileSync(join(sourceRoot, "main/AndroidManifest.xml"), "utf8");
const main = declared(manifest);
const android = [...main.uses, ...main.services];

const plist = readFileSync(resolve(root, "client/ios/App/App/Info.plist"), "utf8");
const ios = [...plist.matchAll(/<key>(NS[A-Za-z]+UsageDescription)<\/key>\s*<string>([^<]*)<\/string>/g)].map((match) => ({ key: match[1], text: match[2].trim() }));
const backgroundModes = /<key>UIBackgroundModes<\/key>\s*<array>([\s\S]*?)<\/array>/.exec(plist)?.[1] ?? "";
const modes = [...backgroundModes.matchAll(/<string>([^<]+)<\/string>/g)].map((match) => match[1]);

const problems = [];
const stale = [];
for (const name of android) if (!expected.android[name]) problems.push(`Android declares ${name}, which isn't in docs/NATIVE_PERMISSIONS.json.`);
for (const name of Object.keys(expected.android)) if (!android.includes(name)) stale.push(`docs/NATIVE_PERMISSIONS.json lists Android ${name}, which the manifest no longer declares.`);

// Flavors and source sets other than main.
const sourceSets = readdirSync(sourceRoot).filter((name) => name !== "main" && statSync(join(sourceRoot, name)).isDirectory());
let flavorCount = 0;
for (const name of sourceSets) {
  const file = join(sourceRoot, name, "AndroidManifest.xml");
  const listed = expected.androidSourceSets?.[name] ?? {};
  const found = existsSync(file) ? declared(readFileSync(file, "utf8")) : { uses: [], services: [] };
  const all = [...found.uses, ...found.services];
  flavorCount += all.length;
  for (const permission of all) if (!listed[permission]) problems.push(`Android source set "${name}" declares ${permission}, which isn't under androidSourceSets.${name} in docs/NATIVE_PERMISSIONS.json.`);
  for (const permission of Object.keys(listed)) if (!all.includes(permission)) stale.push(`docs/NATIVE_PERMISSIONS.json lists ${permission} for the Android source set "${name}", whose manifest no longer declares it.`);
}
for (const name of Object.keys(expected.androidSourceSets ?? {})) if (!name.startsWith("_") && !sourceSets.includes(name)) stale.push(`docs/NATIVE_PERMISSIONS.json lists the Android source set "${name}", which doesn't exist.`);

// Accessibility only in the sideload flavor: nothing the Play build compiles may declare or implement it.
const ACCESSIBILITY = /BIND_ACCESSIBILITY_SERVICE|android\.accessibilityservice\.AccessibilityService\b|\bextends\s+AccessibilityService\b/;
function* files(dir) {
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const path = join(dir, entry.name);
    // assets holds the built web app (copied by cap sync), not native code.
    if (entry.isDirectory()) { if (entry.name !== "assets") yield* files(path); }
    else if (/\.(xml|java|kt)$/.test(entry.name)) yield path;
  }
}
for (const name of ["main", ...sourceSets]) {
  if (/^(sideload|testSideload|androidTestSideload)/.test(name)) continue;
  for (const path of files(join(sourceRoot, name))) {
    if (ACCESSIBILITY.test(readFileSync(path, "utf8"))) problems.push(`${relative(root, path)} declares or implements an AccessibilityService outside the sideload flavor. Google Play allows it only for accessibility tools: keep it in client/android/app/src/sideload.`);
  }
}

for (const { key, text } of ios) {
  if (!expected.ios[key]) problems.push(`iOS declares ${key}, which isn't in docs/NATIVE_PERMISSIONS.json.`);
  else if (text.length < 40) problems.push(`iOS ${key} has a one-line reason ("${text}"); App Review expects a full sentence.`);
}
for (const key of Object.keys(expected.ios)) if (!ios.some((item) => item.key === key)) stale.push(`docs/NATIVE_PERMISSIONS.json lists iOS ${key}, which Info.plist no longer declares.`);
for (const mode of modes) if (!expected.iosBackgroundModes?.[mode]) problems.push(`iOS declares the background mode "${mode}", which isn't in docs/NATIVE_PERMISSIONS.json.`);
for (const mode of Object.keys(expected.iosBackgroundModes ?? {})) if (!modes.includes(mode)) stale.push(`docs/NATIVE_PERMISSIONS.json lists the iOS background mode "${mode}", which Info.plist no longer declares.`);

for (const line of stale) console.log(`note: ${line}`);
if (problems.length) {
  console.error("Native permission audit failed:");
  for (const problem of problems) console.error(`  ${problem}`);
  process.exit(1);
}
console.log(`Native permission audit: ${android.length} Android permissions, ${flavorCount} in other Android source sets, ${ios.length} iOS usage descriptions and ${modes.length} background modes, all documented.`);
