// node --test scripts/check-native-permissions.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";

const script = resolve(import.meta.dirname, "check-native-permissions.mjs");

function audit(root) {
  try {
    const stdout = execFileSync(process.execPath, [script, ...(root ? ["--root", root] : [])], { encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] });
    return { code: 0, output: stdout };
  } catch (error) {
    return { code: error.status, output: `${error.stdout}${error.stderr}` };
  }
}

const SERVICE = `<service android:name=".HannahControlService" android:exported="true"
    android:permission="android.permission.BIND_ACCESSIBILITY_SERVICE">
    <intent-filter><action android:name="android.accessibilityservice.AccessibilityService" /></intent-filter>
</service>`;

/** A minimal repository: one main permission, and the files given. */
function repo(files, sourceSets = { sideload: { "android.permission.BIND_ACCESSIBILITY_SERVICE": "Phone control." } }) {
  const root = mkdtempSync(join(tmpdir(), "hannah-permissions-"));
  const all = {
    "docs/NATIVE_PERMISSIONS.json": JSON.stringify({ android: { "android.permission.INTERNET": "Reach the server." }, androidSourceSets: sourceSets, ios: {}, iosBackgroundModes: {} }),
    "client/ios/App/App/Info.plist": "<plist><dict></dict></plist>",
    "client/android/app/src/main/AndroidManifest.xml": `<manifest><uses-permission android:name="android.permission.INTERNET" /><application /></manifest>`,
    ...files,
  };
  for (const [path, text] of Object.entries(all)) {
    mkdirSync(dirname(join(root, path)), { recursive: true });
    writeFileSync(join(root, path), text);
  }
  return root;
}

test("the repository's own manifests are all documented", () => {
  const result = audit();
  assert.equal(result.code, 0, result.output);
  assert.match(result.output, /1 in other Android source sets/);
});

test("a sideload accessibility service passes when its permission is documented", () => {
  const result = audit(repo({ "client/android/app/src/sideload/AndroidManifest.xml": `<manifest><application>${SERVICE}</application></manifest>`, "client/android/app/src/sideload/java/A.java": "class A extends AccessibilityService {}" }));
  assert.equal(result.code, 0, result.output);
});

test("a source set's undocumented permission or service permission fails", () => {
  const result = audit(repo({ "client/android/app/src/sideload/AndroidManifest.xml": `<manifest><uses-permission android:name="android.permission.READ_SMS" /><application>${SERVICE}</application></manifest>` }, {}));
  assert.equal(result.code, 1);
  assert.match(result.output, /"sideload" declares android\.permission\.READ_SMS/);
  assert.match(result.output, /"sideload" declares android\.permission\.BIND_ACCESSIBILITY_SERVICE/);
});

test("an accessibility service anywhere the Play build compiles fails", () => {
  const inMain = audit(repo({ "client/android/app/src/main/AndroidManifest.xml": `<manifest><uses-permission android:name="android.permission.INTERNET" /><application>${SERVICE}</application></manifest>` }));
  assert.equal(inMain.code, 1);
  assert.match(inMain.output, /main\/AndroidManifest\.xml declares or implements an AccessibilityService outside the sideload flavor/);

  const inPlay = audit(repo({ "client/android/app/src/play/java/com/hannah/companion/Control.java": "public class Control extends AccessibilityService {}" }));
  assert.equal(inPlay.code, 1);
  assert.match(inPlay.output, /play\/java\/com\/hannah\/companion\/Control\.java/);
});

test("a documented source set that's gone is reported, not failed", () => {
  const result = audit(repo({}));
  assert.equal(result.code, 0, result.output);
  assert.match(result.output, /source set "sideload", which doesn't exist/);
});
