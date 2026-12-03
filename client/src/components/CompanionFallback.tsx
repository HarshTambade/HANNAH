import { useId } from "react";
import { STATE_LABELS, type CompanionState } from "../services/avatar/companionState";

/**
 * HANNAH as a flat portrait: an original inline SVG in the HANNAH palette
 * (pearl white, deep navy, electric blue, violet). No WebGL, no image files.
 * Shown when the device can't draw the 3D character, when the model fails to
 * load, or when the user picks the 2D companion.
 *
 * The state shows through the face (eyes, brows, mouth) and small marks around
 * her (rings, dots, a "!" or "z"). Movement is CSS only and stops entirely when
 * `still` is set. With `followSystemMotion` (the default) it also stops when the
 * system asks for reduced motion; the companion's "Full motion" choice turns
 * that off, so the user's choice wins over the system setting.
 */

const PALETTE = {
  pearl: "#f5f2ec",
  pearlShade: "#dcd8e4",
  navy: "#0d1b3d",
  hair: "#141a2e",
  blue: "#2f7bff",
  blueGlow: "#7fb2ff",
  violet: "#8b5cf6",
  amber: "#f59e0b",
};

const CSS = `
.cf-root{width:100%;height:100%;display:block}
.cf-halo{transform-origin:100px 112px}
.cf-emblem{transform-origin:100px 206px}
.cf-mouth{transform-origin:100px 132px;transform-box:view-box}
.cf-lids{transform-origin:100px 104px;transform-box:view-box}
.cf-dots circle{transform-origin:100px 112px;transform-box:view-box}
.cf-head{transform-origin:100px 150px;transform-box:view-box;transition:transform .6s ease}
@keyframes cf-breathe{0%,100%{transform:translateY(0)}50%{transform:translateY(1.5px)}}
@keyframes cf-pulse{0%,100%{transform:scale(1);opacity:.55}50%{transform:scale(1.06);opacity:.95}}
@keyframes cf-glow{0%,100%{opacity:.7}50%{opacity:1}}
@keyframes cf-talk{0%,100%{transform:scaleY(.35)}30%{transform:scaleY(1)}60%{transform:scaleY(.55)}}
@keyframes cf-blink{0%,94%,100%{transform:scaleY(0)}97%{transform:scaleY(1)}}
@keyframes cf-orbit{from{transform:rotate(0)}to{transform:rotate(360deg)}}
@keyframes cf-float{0%{transform:translate(0,0);opacity:0}30%{opacity:1}100%{transform:translate(8px,-16px);opacity:0}}
.cf-anim .cf-body{animation:cf-breathe 4s ease-in-out infinite}
.cf-anim .cf-emblem{animation:cf-glow 3s ease-in-out infinite}
.cf-anim .cf-lids{animation:cf-blink 5s linear infinite}
.cf-anim.cf-listening .cf-halo{animation:cf-pulse 1.4s ease-in-out infinite}
.cf-anim.cf-speaking .cf-mouth,.cf-anim.cf-explaining .cf-mouth{animation:cf-talk .42s ease-in-out infinite}
.cf-anim.cf-thinking .cf-dots,.cf-anim.cf-working .cf-dots{animation:cf-orbit 2.4s linear infinite;transform-origin:100px 112px;transform-box:view-box}
.cf-anim.cf-working .cf-dots{animation-duration:1.2s}
.cf-anim.cf-warning .cf-halo{animation:cf-pulse .9s ease-in-out infinite}
.cf-anim.cf-sleeping .cf-z{animation:cf-float 3s ease-out infinite}
.cf-anim.cf-sleeping .cf-lids{animation:none}
.cf-anim.cf-sleeping .cf-body{animation-duration:7s}
@media (prefers-reduced-motion: reduce){.cf-system *{animation:none!important;transition:none!important}}
`;

/** Face features per state: eye openness, brow tilt (+ = worried), brow lift, mouth curve and openness. */
const FACE: Record<CompanionState, { eyes: number; browTilt: number; browLift: number; smile: number; open: number; head: number }> = {
  idle: { eyes: 1, browTilt: 0, browLift: 0, smile: 0.4, open: 0, head: 0 },
  listening: { eyes: 1, browTilt: 0, browLift: 2, smile: 0.3, open: 0, head: 4 },
  thinking: { eyes: 0.75, browTilt: -1, browLift: 1, smile: 0.1, open: 0, head: -5 },
  speaking: { eyes: 1, browTilt: 0, browLift: 1, smile: 0.3, open: 1, head: 0 },
  happy: { eyes: 0.55, browTilt: 0, browLift: 2, smile: 1, open: 0.3, head: 3 },
  concerned: { eyes: 0.9, browTilt: 3, browLift: 1, smile: -0.4, open: 0, head: -2 },
  working: { eyes: 0.6, browTilt: -1, browLift: 0, smile: 0.15, open: 0, head: 0 },
  explaining: { eyes: 1, browTilt: 0, browLift: 2, smile: 0.4, open: 1, head: 2 },
  warning: { eyes: 1.15, browTilt: 2, browLift: 3, smile: -0.2, open: 0.25, head: 0 },
  sleeping: { eyes: 0, browTilt: 0, browLift: -1, smile: 0.2, open: 0, head: 5 },
};

export default function CompanionFallback({ state, still = false, note, followSystemMotion = true }: {
  state: CompanionState;
  /** No animation at all (reduced motion, or the "static" mode). */
  still?: boolean;
  /** Also stop moving when the system asks for reduced motion (false when the user chose "Full motion"). */
  followSystemMotion?: boolean;
  /** Why this portrait is shown instead of the 3D character, if it should be said. */
  note?: string;
}) {
  const id = useId().replace(/[^a-zA-Z0-9_-]/g, "");
  const face = FACE[state];
  const ring = state === "warning" ? PALETTE.amber : state === "listening" ? PALETTE.blue : PALETTE.violet;
  const eyeRy = 7 * Math.max(0.05, Math.min(1.2, face.eyes));
  const mouthY = 132;
  const curve = mouthY + face.smile * 6;
  return (
    <div className="relative grid h-full w-full place-items-center" data-companion-state={state} data-companion-mode={still ? "static" : "2d"}>
      <svg
        viewBox="0 0 200 240"
        className={`cf-root cf-${state} ${still ? "" : "cf-anim"} ${followSystemMotion ? "cf-system" : ""}`}
        role="img"
        aria-label={`HANNAH companion, 2D portrait: ${STATE_LABELS[state]}`}
        preserveAspectRatio="xMidYMid meet"
      >
        <style>{CSS}</style>
        <defs>
          <radialGradient id={`${id}-halo`} cx="50%" cy="45%" r="55%">
            <stop offset="0%" stopColor={ring} stopOpacity="0.55" />
            <stop offset="70%" stopColor={ring} stopOpacity="0.12" />
            <stop offset="100%" stopColor={ring} stopOpacity="0" />
          </radialGradient>
          <linearGradient id={`${id}-suit`} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={PALETTE.pearl} />
            <stop offset="100%" stopColor={PALETTE.pearlShade} />
          </linearGradient>
          <radialGradient id={`${id}-iris`} cx="50%" cy="40%" r="60%">
            <stop offset="0%" stopColor={PALETTE.blueGlow} />
            <stop offset="100%" stopColor={PALETTE.blue} />
          </radialGradient>
        </defs>

        <circle className="cf-halo" cx="100" cy="112" r="92" fill={`url(#${id}-halo)`} />
        <circle cx="100" cy="112" r="86" fill="none" stroke={ring} strokeOpacity="0.35" strokeWidth="1.5" />

        <g className="cf-body">
          {/* Shoulders and suit: pearl white with navy panels and electric-blue seams. */}
          <path d="M36 240 C40 196 66 180 100 178 C134 180 160 196 164 240 Z" fill={`url(#${id}-suit)`} />
          <path d="M58 240 C62 210 76 196 90 190 L100 214 L110 190 C124 196 138 210 142 240 Z" fill={PALETTE.navy} />
          <path d="M66 238 C70 214 80 202 92 196" stroke={PALETTE.blue} strokeWidth="1.6" fill="none" strokeLinecap="round" />
          <path d="M134 238 C130 214 120 202 108 196" stroke={PALETTE.blue} strokeWidth="1.6" fill="none" strokeLinecap="round" />
          <path d="M88 162 L88 182 C92 188 108 188 112 182 L112 162 Z" fill={PALETTE.pearlShade} />
          {/* The HANNAH emblem: a hexagon with an H, glowing electric blue. */}
          <g className="cf-emblem">
            <polygon points="100,194 111,200 111,212 100,218 89,212 89,200" fill={PALETTE.navy} stroke={PALETTE.blueGlow} strokeWidth="1.5" />
            <path d="M95 200 V212 M105 200 V212 M95 206 H105" stroke={PALETTE.blueGlow} strokeWidth="2" strokeLinecap="round" />
          </g>

          <g className="cf-head" transform={`rotate(${face.head} 100 150)`}>
            {/* Hair behind the face. */}
            <path d="M52 108 C48 60 76 36 102 36 C130 36 154 60 150 110 C150 140 146 166 140 176 C132 160 130 140 130 128 L72 128 C72 140 70 160 60 176 C54 164 52 140 52 108 Z" fill={PALETTE.hair} />
            {/* Face. */}
            <path d="M68 100 C68 72 84 58 100 58 C116 58 132 72 132 100 C132 128 118 150 100 152 C82 150 68 128 68 100 Z" fill={PALETTE.pearl} />
            {/* Fringe. */}
            <path d="M64 96 C66 62 88 48 104 50 C124 52 138 70 136 96 C126 80 114 72 100 70 C88 76 76 84 64 96 Z" fill={PALETTE.hair} />
            {/* Violet accent at the temple: the android's sensor line. */}
            <path d="M131 92 L136 104" stroke={PALETTE.violet} strokeWidth="2.2" strokeLinecap="round" />
            <path d="M69 92 L64 104" stroke={PALETTE.violet} strokeWidth="2.2" strokeLinecap="round" />

            {/* Brows. */}
            <path d={`M78 ${88 - face.browLift + face.browTilt} L94 ${88 - face.browLift - face.browTilt * 0.4}`} stroke={PALETTE.navy} strokeWidth="2.4" strokeLinecap="round" />
            <path d={`M106 ${88 - face.browLift - face.browTilt * 0.4} L122 ${88 - face.browLift + face.browTilt}`} stroke={PALETTE.navy} strokeWidth="2.4" strokeLinecap="round" />

            {/* Eyes: blue irises; closed eyes are a soft curve. */}
            {face.eyes > 0.05 ? (
              <g>
                <ellipse cx="86" cy="104" rx="7.5" ry={eyeRy} fill="#ffffff" stroke={PALETTE.navy} strokeWidth="1.2" />
                <ellipse cx="114" cy="104" rx="7.5" ry={eyeRy} fill="#ffffff" stroke={PALETTE.navy} strokeWidth="1.2" />
                <circle cx="86" cy="104" r={Math.min(5, eyeRy)} fill={`url(#${id}-iris)`} />
                <circle cx="114" cy="104" r={Math.min(5, eyeRy)} fill={`url(#${id}-iris)`} />
                <circle cx="87.6" cy="102" r="1.4" fill="#ffffff" />
                <circle cx="115.6" cy="102" r="1.4" fill="#ffffff" />
                {/* Blink: lids that close for a moment (CSS). */}
                <g className="cf-lids" style={{ transform: "scaleY(0)" }}>
                  <ellipse cx="86" cy="104" rx="8" ry="7.5" fill={PALETTE.pearl} />
                  <ellipse cx="114" cy="104" rx="8" ry="7.5" fill={PALETTE.pearl} />
                </g>
              </g>
            ) : (
              <g stroke={PALETTE.navy} strokeWidth="2" fill="none" strokeLinecap="round">
                <path d="M79 105 Q86 110 93 105" />
                <path d="M107 105 Q114 110 121 105" />
              </g>
            )}

            {/* Mouth: a curve, with an opening that moves while she talks. */}
            <path d={`M90 ${mouthY} Q100 ${curve} 110 ${mouthY}`} stroke="#b4536a" strokeWidth="2" fill="none" strokeLinecap="round" />
            {face.open > 0 && (
              <ellipse className="cf-mouth" cx="100" cy={mouthY + 2} rx="5.5" ry={4 * face.open} fill="#6b2135" />
            )}
          </g>
        </g>

        {(state === "thinking" || state === "working") && (
          <g className="cf-dots" fill={state === "working" ? PALETTE.blue : PALETTE.violet}>
            <circle cx="100" cy="24" r="4" />
            <circle cx="176" cy="112" r="3" opacity="0.75" />
            <circle cx="24" cy="112" r="2.5" opacity="0.5" />
          </g>
        )}
        {state === "warning" && (
          <g>
            <circle cx="162" cy="44" r="13" fill={PALETTE.amber} />
            <path d="M162 36 V47 M162 52 V52.5" stroke={PALETTE.navy} strokeWidth="3" strokeLinecap="round" />
          </g>
        )}
        {state === "sleeping" && (
          <text className="cf-z" x="146" y="60" fill={PALETTE.violet} fontSize="18" fontWeight="600" fontFamily="system-ui, sans-serif" aria-hidden="true">z</text>
        )}
      </svg>
      {note ? (
        <p className="pointer-events-none absolute inset-x-2 bottom-2 rounded-lg bg-[#0d1b3d]/80 px-2 py-1 text-center text-[10px] leading-snug text-slate-100">
          {note}
        </p>
      ) : null}
    </div>
  );
}
