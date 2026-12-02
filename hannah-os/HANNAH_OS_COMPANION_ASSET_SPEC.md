# HANNAH companion character: asset specification

This is the brief for the artist who builds HANNAH's own 3D character. It is
also the contract the app checks: the tables below are read by the client test
suite (`client/src/__tests__/AvatarRig.test.ts`), so a name changed here
without the code agreeing fails the build.

## Status of the current model

The model the app ships today (`client/public/models/avatar.glb` and
`avatar.draco.glb`) is a **temporary, third-party fan-made model of a
commercial VTuber character**. It is not HANNAH and must not be distributed as
her. The app labels it on screen ("Temporary third-party model; not the final
HANNAH character", linking here). The owner decides when it is removed; until
then:

- a build can make the original 2D portrait the default with
  `VITE_COMPANION_DISPLAY=2d` (or hide the character with `hidden`);
- a build can point at another model with `VITE_AVATAR_MODEL_URL`, which also
  removes the "temporary" label. Only do that for a model that meets this spec.

## 1. Character

An original feminine android companion. She is new work, not based on any
existing character, VTuber, actor or brand.

- **Face:** friendly, calm and adult; natural proportions (not chibi, not
  exaggerated anime). Clear **blue eyes** with a slight inner glow.
- **Hair:** natural-looking, deep navy to near-black; a shoulder-length cut
  that reads at small sizes. Hair cards or a sculpted mass, both fine within
  the budgets below.
- **Suit:** a fitted **pearl-white** bodysuit with **deep navy / black**
  panels, thin **electric-blue** seams that can glow, and **subtle violet**
  accents (temples, cuffs).
- **Emblem:** a glowing **HANNAH emblem** on the chest: a hexagon with an "H",
  emissive electric blue. The 2D portrait in
  `client/src/components/CompanionFallback.tsx` shows the intended layout.
- **Android cues:** a few seam lines at the temples and neck, a faint sensor
  line at each temple (violet). Nothing threatening, no exposed machinery.
- **Palette (sRGB):** pearl `#F5F2EC`, pearl shade `#DCD8E4`, deep navy
  `#0D1B3D`, hair `#141A2E`, electric blue `#2F7BFF` (glow `#7FB2FF`), violet
  `#8B5CF6`. Warnings in the UI use amber `#F59E0B`; it is not part of the
  character.
- **Framing:** the app frames her from the head to about mid-thigh in a
  portrait panel and in a 280×360 companion window; the head and hands must
  read clearly at those sizes.

## 2. Geometry, LOD and file budgets

| Tier | Use | Triangles (max) | Materials (max) | Texture size (max) | GLB with Draco (max) |
| --- | --- | --- | --- | --- | --- |
| LOD0 | desktop with a real GPU | 60,000 | 6 | 2048×2048 body/face atlas, 1024×1024 others | 4 MB |
| LOD1 | laptops, integrated GPUs | 25,000 | 4 | 1024×1024 | 2 MB |
| LOD2 | low-end devices, phones | 8,000 | 2 | 512×512 | 1 MB |

- One skinned mesh per tier where possible (face, body, hair may be separate
  meshes if they share the skeleton). Max **4 bone influences per vertex**.
- All tiers share the **same skeleton and the same blendshape names**; LOD1
  and LOD2 may drop blendshapes marked optional below, never required ones.
- Textures: PNG or JPEG inside the GLB, sRGB for base colour and emissive,
  linear for normal/ORM. KTX2/Basis is **not** supported by the app's loader
  today; do not use it.
- Materials: glTF metallic-roughness PBR. Emissive is used for the eyes'
  glow, the seams and the emblem. No custom shaders, no MToon.
- Deliver the uncompressed `.glb` and the Draco `.glb` for each tier.

The app today loads one model (`avatar.draco.glb`, falling back to
`avatar.glb`). Picking a tier by device is not built yet; LOD1/LOD2 files are
asked for now so it can be added without new art.

## 3. Skeleton

A humanoid skeleton with these bone names (VRM / Unity humanoid naming). The
rig (`client/src/services/avatar/AvatarRig.ts`) finds bones by name through
`boneKey`, so these exact names are required. The third column is what
`boneKey(name).base` must return; the fourth is the role the rig drives.

<!-- spec-table:bones -->
| Bone | Parent | boneKey base | Rig role |
| --- | --- | --- | --- |
| Hips | (root) | hips | none |
| Spine | Hips | spine | spine |
| Chest | Spine | chest | chest |
| UpperChest | Chest | upperchest | chest |
| Neck | UpperChest | neck | neck |
| Head | Neck | head | head |
| LeftEye | Head | eye | eyes |
| RightEye | Head | eye | eyes |
| LeftShoulder | UpperChest | shoulder | none |
| LeftUpperArm | LeftShoulder | upperarm | upperArm |
| LeftLowerArm | LeftUpperArm | lowerarm | lowerArm |
| LeftHand | LeftLowerArm | hand | none |
| RightShoulder | UpperChest | shoulder | none |
| RightUpperArm | RightShoulder | upperarm | upperArm |
| RightLowerArm | RightUpperArm | lowerarm | lowerArm |
| RightHand | RightLowerArm | hand | none |
| LeftUpperLeg | Hips | upperleg | none |
| LeftLowerLeg | LeftUpperLeg | lowerleg | none |
| LeftFoot | LeftLowerLeg | foot | none |
| RightUpperLeg | Hips | upperleg | none |
| RightLowerLeg | RightUpperLeg | lowerleg | none |
| RightFoot | RightLowerLeg | foot | none |
<!-- /spec-table:bones -->

- Fingers: the standard humanoid finger bones (`LeftThumbProximal` …
  `RightLittleDistal`) are expected for the clips; the rig doesn't drive them.
- Rest pose: **A-pose** (arms about 45° down), facing **+Z**, **+Y up**,
  **metres**, standing on the origin, height about 1.65 m. Apply all
  transforms before export; no scale on the armature object.
- No helper or end bones named with `End`, `Nub` or `Top` in place of a
  real bone: the rig ignores those names on purpose.
- When both `Chest` and `UpperChest` exist the rig uses `UpperChest`.

## 4. Face rig and blendshapes

The face is driven by blendshapes (morph targets), never by face bones, so it
works the same in every renderer. Blendshape names are the **ARKit 52** names
plus **15 visemes**, exactly as written here (case and underscores matter for
other tools; the app itself ignores case and punctuation).

The app's face channels (`FACE_CHANNELS` in
`client/src/services/avatar/expressions.ts`: smile, lid, frown, browDown,
browUp, mouthOpen, mouthRound) reach the model through `channelForShape` in
`AvatarRig.ts`. The third column is the channel `channelForShape(name)`
returns; `none` means the app doesn't drive that shape yet, but it is still
required (lip sync and future expressions use them). `lid` is driven through
`blink`, `eyeWide` and `squint`.

<!-- spec-table:blendshapes -->
| Blendshape | Required | channelForShape |
| --- | --- | --- |
| eyeBlinkLeft | yes | blink |
| eyeBlinkRight | yes | blink |
| eyeLookDownLeft | yes | none |
| eyeLookDownRight | yes | none |
| eyeLookInLeft | yes | none |
| eyeLookInRight | yes | none |
| eyeLookOutLeft | yes | none |
| eyeLookOutRight | yes | none |
| eyeLookUpLeft | yes | none |
| eyeLookUpRight | yes | none |
| eyeSquintLeft | yes | squint |
| eyeSquintRight | yes | squint |
| eyeWideLeft | yes | eyeWide |
| eyeWideRight | yes | eyeWide |
| jawForward | optional | none |
| jawLeft | optional | none |
| jawRight | optional | none |
| jawOpen | yes | mouthOpen |
| mouthClose | yes | none |
| mouthFunnel | yes | mouthRound |
| mouthPucker | yes | none |
| mouthLeft | optional | none |
| mouthRight | optional | none |
| mouthSmileLeft | yes | smile |
| mouthSmileRight | yes | smile |
| mouthFrownLeft | yes | frown |
| mouthFrownRight | yes | frown |
| mouthDimpleLeft | optional | none |
| mouthDimpleRight | optional | none |
| mouthStretchLeft | optional | none |
| mouthStretchRight | optional | none |
| mouthRollLower | optional | none |
| mouthRollUpper | optional | none |
| mouthShrugLower | optional | none |
| mouthShrugUpper | optional | none |
| mouthPressLeft | optional | none |
| mouthPressRight | optional | none |
| mouthLowerDownLeft | yes | none |
| mouthLowerDownRight | yes | none |
| mouthUpperUpLeft | yes | none |
| mouthUpperUpRight | yes | none |
| browDownLeft | yes | browDown |
| browDownRight | yes | browDown |
| browInnerUp | yes | browUp |
| browOuterUpLeft | yes | browUp |
| browOuterUpRight | yes | browUp |
| cheekPuff | optional | none |
| cheekSquintLeft | optional | none |
| cheekSquintRight | optional | none |
| noseSneerLeft | optional | none |
| noseSneerRight | optional | none |
| tongueOut | optional | none |
| viseme_sil | yes | none |
| viseme_PP | yes | none |
| viseme_FF | yes | none |
| viseme_TH | yes | none |
| viseme_DD | yes | none |
| viseme_kk | yes | none |
| viseme_CH | yes | none |
| viseme_SS | yes | none |
| viseme_nn | yes | none |
| viseme_RR | yes | none |
| viseme_aa | yes | mouthOpen |
| viseme_E | yes | none |
| viseme_I | yes | none |
| viseme_O | yes | mouthRound |
| viseme_U | yes | none |
<!-- /spec-table:blendshapes -->

- Every shape is a **relative** delta in metres, 0 = rest, 1 = full. Full
  `mouthSmile*` must not show teeth through the lips; full `jawOpen` shows
  the teeth and tongue (model the mouth interior).
- Eye blink shapes close the lids fully, with no gap, at 1.
- The app's lip sync today moves `jawOpen`/`mouthFunnel` with a speech-rate
  rhythm; phoneme-accurate lip sync on the visemes is not built yet.

## 5. Animation clips

The app layers expressions, gaze, gestures and the ten states procedurally on
top of one looping body clip. Clips use these exact names:

| Clip | State | Loop | Length | Notes |
| --- | --- | --- | --- | --- |
| Idle | idle | yes | 6–10 s | Breathing and a small weight shift. **Played today** (the app picks the clip whose name matches `idle`, `stand` or `breath`). |
| Listening | listening | yes | 4–6 s | Leaning in slightly, attentive. |
| Thinking | thinking | yes | 4–6 s | Hand near the chin or cheek on her own side. |
| Speaking | speaking | yes | 4–6 s | Small conversational hand movement. |
| Happy | happy | yes | 3–5 s | Light bounce. |
| Concerned | concerned | yes | 4–6 s | Shoulders slightly in, head tilted. |
| Working | working | yes | 4–8 s | Looking down, hands as if at a keyboard or panel. |
| Explaining | explaining | yes | 4–6 s | Open-palm presenting gestures. |
| Warning | warning | no | 1–2 s | Raises a hand to get attention, then holds. |
| Sleeping | sleeping | yes | 8–12 s | Slow breathing, head lowered, eyes closed. |
| Wave | (greeting) | no | 2–3 s | Right-hand wave. |

- Body clips **must not key blendshapes**: the app strips morph-target tracks
  at load so the face stays under the rig's control. They should not key
  `Head`, `Neck` or the eyes either; the rig drives gaze.
- 30 fps, linear or cubic-spline sampling, root motion none (in place).
- Today only `Idle` plays; the other state clips are asked for now so a clip
  mixer can cross-fade them by exact name. The states already show through
  procedural poses (`ACTIVITY_LAYERS` in `expressions.ts`).

## 6. Export settings

- **Format:** glTF 2.0 binary (`.glb`), one file per LOD tier.
- **Blender glTF exporter:** Include: selected objects; Transform: +Y up;
  Geometry: apply modifiers, UVs, normals, tangents, no vertex colours unless
  used; Shape keys: on, shape key normals off; Skinning: on, 4 influences;
  Animation: NLA strips (one action per clip, names as above), "always sample"
  on, group by NLA track; Compression: off (Draco is applied after export).
- **Draco:** from the client folder, `npm run models:draco`
  (`scripts/compress-avatar.mjs`, glTF Transform `draco` with its defaults:
  edgebreaker, position 14 bits, normal 10, texcoord 12, colour 8, generic 12).
  Check the shapes still look right after compression; raise position bits to
  16 if the face shapes break.
- **Names:** mesh names `Body`, `Face`, `Hair`, `Eyes` (+ `_LOD1`/`_LOD2`);
  material names describe the surface (`Suit`, `Skin`, `Hair`, `Eye`,
  `Emblem`). The face material's name must contain `Face`.
- No cameras, lights or empties in the exported file.

## 7. Licence and originality

- The character, meshes, textures, rig and clips must be **original work**
  made for HANNAH, or under a licence that allows commercial use,
  modification and redistribution inside an app (for example CC0, CC BY 4.0,
  or a written commercial licence). The artist states which.
- No likeness of a real person, actor, VTuber or existing character; no
  third-party logos or trademarks. Generated images may be used only as
  private reference, not as delivered textures, unless their licence allows
  it and the artist says so.
- Deliver the source files (`.blend` and texture sources) with the GLBs and a
  `LICENSE.txt` naming the author, the licence and any third-party parts.

## 8. Acceptance checks

The app runs these; the model is accepted when all pass.

1. **Names in this spec match the code.** `npm --prefix client test` reads the
   two tables above: every blendshape must map to the listed channel through
   `channelForShape`, every bone's `boneKey` base must match, and a skeleton
   built from the bone table must give the rig all nine roles (spine, chest,
   neck, head, eyes, both upper and lower arms).
2. **The model drives every face channel.** Loaded in the app, the rig's
   `capabilities.face` includes `blink`, `smile`, `mouthOpen`, `mouthRound`,
   `frown`, `browDown`, `browUp`, `eyeWide` and `squint`, and
   `capabilities.mouth` is `shape` (not the painted-mouth overlay).
3. **The model has every required blendshape** in the table (each tier).
4. **Budgets:** triangle, material, texture and file-size limits per tier.
5. **Clips:** the names in section 5 exist; no clip keys morph targets.
6. **Visual:** each of the ten states (idle, listening, thinking, speaking,
   happy, concerned, working, explaining, warning, sleeping) looks right in
   the chat panel and the companion window, with reduced motion on and off.
7. **Fallbacks still work:** with WebGL unavailable, or with the model URL
   broken, the app shows the 2D portrait instead of the character.

Checks 1 is automated today. Checks 2–7 are manual until a model that meets
this spec exists to test against.

## 9. What the app shows today (not part of the artist's brief)

- **States reached in the product.** The chat reports idle, listening,
  thinking and speaking; sleeping follows idle time or a hidden window; happy
  and concerned follow the reply's emotion. **Working, explaining and warning
  (and the waiting-for-approval pose, which shows as warning) are built in
  the state machine and the rig but nothing reports them yet**, so they are
  seen only in tests. Settings → Companion says so. Follow-up (owned by the
  lead, outside this package): the chat reports `explaining` for a long
  streamed answer and `error` for a failed request, the approval queue
  (`ApprovalCenter`) reports `waitingApproval`, and the agent runtime reports
  `agentTaskRunning`, each through `reportCompanionSignals`
  (`client/src/services/avatar/companionState.ts`), with one integration test
  per producer.
- **Settings.** Display (3D, 2D, hidden) and motion (system, reduced, full)
  are under Settings, below the settings page, until the settings screen gets
  its own Companion Character section. "Show HANNAH" brings back the display
  she had before she was hidden.
- **Low-end devices.** 2D is chosen up front for no WebGL, a software
  renderer, 2 GB of memory or less (`navigator.deviceMemory`, Chromium only)
  or 2 processor cores or fewer (`navigator.hardwareConcurrency`, all
  browsers). A device that passes those but draws the character below about
  20 fps for 15 seconds (after a 4-second warm-up) switches to the 2D portrait
  for the rest of the page.
- **Companion window (desktop app).** Its minimize button shrinks her to a
  bubble inside the window; the window itself is never OS-minimized, because
  it has no taskbar entry to bring it back from on Windows and Linux. If the
  window manager minimizes it anyway, the tray menu shows "Show Companion" and
  the "Companion Window" item brings it back instead of turning it off.
  Closing the main HANNAH window closes the companion too and keeps it turned
  on, so it returns with the main window. These desktop behaviours are checked
  by source tests only; they have not been tried in a running Electron build
  on Windows or Linux.
