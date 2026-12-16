// The two tiny pages HANNAH Pilot shows over the screen (pilot-host.mjs loads them as data: URLs):
// the overlay (the companion that flies to the target, ink, a speech bubble and the status line) and
// the confirmation pill (summary, countdown, Cancel and Now). No React and no app code: plain DOM,
// with their own strict Content-Security-Policy (inline script and style only, nothing loaded).
// The main process talks to them with webContents.executeJavaScript (window.pilotOverlay, window.pilotPill);
// the pill answers by setting document.title to "pilot-pill:<token>:now|cancel" (page-title-updated).

const CSP = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:";

// The 2D companion's palette (src/components/CompanionFallback.tsx).
const STYLE = `
:root{--pearl:#f5f2ec;--navy:#0d1b3d;--blue:#2f7bff;--glow:#7fb2ff;--violet:#8b5cf6;--amber:#f59e0b;--green:#22c55e}
html,body{margin:0;padding:0;background:transparent;overflow:hidden;font:13px/1.35 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:var(--navy);user-select:none}
`;

const OVERLAY_STYLE = `${STYLE}
#ink{position:fixed;inset:0;width:100vw;height:100vh;pointer-events:none}
#buddy{position:fixed;left:0;top:0;width:34px;height:34px;margin:-17px 0 0 -17px;pointer-events:none;opacity:0;transition:opacity .2s}
#buddy.on{opacity:1}
#buddy .halo{position:absolute;inset:-8px;border-radius:50%;background:radial-gradient(circle,rgba(127,178,255,.55),rgba(139,92,246,.18) 60%,transparent 72%)}
#buddy.planning .halo{background:radial-gradient(circle,rgba(139,92,246,.6),rgba(139,92,246,.15) 60%,transparent 72%)}
#buddy.waiting .halo{background:radial-gradient(circle,rgba(245,158,11,.65),rgba(245,158,11,.15) 60%,transparent 72%)}
#buddy.done .halo{background:radial-gradient(circle,rgba(34,197,94,.6),rgba(34,197,94,.15) 60%,transparent 72%)}
.anim #buddy .halo{animation:pulse 1.6s ease-in-out infinite}
.anim #buddy.planning .halo{animation-duration:.9s}
@keyframes pulse{0%,100%{transform:scale(1);opacity:.7}50%{transform:scale(1.12);opacity:1}}
#buddy svg{position:absolute;inset:0;width:34px;height:34px;filter:drop-shadow(0 2px 6px rgba(13,27,61,.45))}
#label{position:fixed;left:0;top:0;transform:translate(22px,-50%);max-width:260px;padding:4px 9px;border-radius:999px;background:rgba(13,27,61,.88);color:var(--pearl);font-weight:600;font-size:12px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;pointer-events:none;opacity:0}
#label.on{opacity:1}
#bubble{position:fixed;left:0;top:0;transform:translate(-50%,calc(-100% - 26px));max-width:340px;padding:8px 12px;border-radius:14px;background:var(--pearl);color:var(--navy);box-shadow:0 8px 24px -8px rgba(13,27,61,.5);font-size:13px;pointer-events:none;opacity:0}
#bubble.on{opacity:1}
#bubble.speaking{border:2px solid var(--blue)}
#status{position:fixed;top:10px;left:50%;transform:translateX(-50%);padding:5px 12px;border-radius:999px;background:rgba(13,27,61,.82);color:var(--pearl);font-size:12px;font-weight:600;pointer-events:none;opacity:0;white-space:nowrap}
#status.on{opacity:1}
.inklabel{font:600 12px system-ui,-apple-system,"Segoe UI",sans-serif;fill:var(--navy);paint-order:stroke;stroke:var(--pearl);stroke-width:3px}
@media (prefers-reduced-motion: reduce){*{animation:none!important;transition:none!important}}
`;

// A small HANNAH: navy head, pearl face, two eyes, an electric-blue emblem.
const BUDDY_SVG = `<svg viewBox="0 0 34 34" aria-hidden="true"><circle cx="17" cy="17" r="15" fill="#0d1b3d"/><circle cx="17" cy="18" r="11" fill="#f5f2ec"/><circle cx="13" cy="17" r="1.8" fill="#0d1b3d"/><circle cx="21" cy="17" r="1.8" fill="#0d1b3d"/><path d="M13.5 21.5q3.5 2.4 7 0" stroke="#0d1b3d" stroke-width="1.4" fill="none" stroke-linecap="round"/><circle cx="17" cy="5.5" r="2.2" fill="#2f7bff"/></svg>`;

const OVERLAY_SCRIPT = `
(function(){
  var ns="http://www.w3.org/2000/svg";
  var buddy=document.getElementById("buddy"),label=document.getElementById("label"),bubble=document.getElementById("bubble"),status=document.getElementById("status"),ink=document.getElementById("ink");
  var pos={x:-100,y:-100},anim=null,still=false;
  var reduced=window.matchMedia&&window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  function place(p){pos=p;buddy.style.transform="translate("+p.x+"px,"+p.y+"px)";label.style.transform="translate("+(p.x+22)+"px,"+(p.y-11)+"px)";bubble.style.left=p.x+"px";bubble.style.top=p.y+"px"}
  function ease(t){return t<.5?4*t*t*t:1-Math.pow(-2*t+2,3)/2}
  function fly(to){
    if(anim)cancelAnimationFrame(anim);
    if(still||reduced||pos.x<0){place(to);return}
    var from={x:pos.x,y:pos.y},d=Math.hypot(to.x-from.x,to.y-from.y),ms=Math.max(180,Math.min(700,d/1.6)),t0=performance.now();
    function step(now){var k=Math.min(1,(now-t0)/ms),e=ease(k);place({x:from.x+(to.x-from.x)*e,y:from.y+(to.y-from.y)*e});if(k<1)anim=requestAnimationFrame(step);else anim=null}
    anim=requestAnimationFrame(step);
  }
  function el(name,attrs){var n=document.createElementNS(ns,name);for(var k in attrs)n.setAttribute(k,attrs[k]);return n}
  function text(s){return String(s==null?"":s).slice(0,200)}
  window.pilotOverlay=function(payload){
    var m=payload&&payload.message;if(!m)return;
    still=payload.still===true;
    document.documentElement.className=still?"":"anim";
    var f=payload.frame,sx=f&&f.width?window.innerWidth/f.width:1,sy=f&&f.height?window.innerHeight/f.height:1;
    function P(x,y){return{x:x*sx,y:y*sy}}
    switch(m.kind){
      case "target":
        buddy.className="on "+(m.state||"acting");fly(P(m.x,m.y));
        label.textContent=text(m.label);label.className=m.label?"on":"";
        break;
      case "ink":
        var g;
        if(m.shape==="point"){var p=P(m.x,m.y);g=el("g",{});g.appendChild(el("circle",{cx:p.x,cy:p.y,r:7,fill:"#2f7bff",stroke:"#f5f2ec","stroke-width":3}));if(m.label){var t=el("text",{x:p.x+12,y:p.y+4,"class":"inklabel"});t.textContent=text(m.label);g.appendChild(t)}}
        else if(m.shape==="circle"){var c=P(m.x,m.y);g=el("circle",{cx:c.x,cy:c.y,r:Math.max(4,m.r*sx),fill:"none",stroke:"#8b5cf6","stroke-width":4})}
        else if(m.shape==="arrow"){var a=P(m.fromX,m.fromY),b=P(m.toX,m.toY),ang=Math.atan2(b.y-a.y,b.x-a.x),h=14;g=el("g",{stroke:"#2f7bff","stroke-width":4,"stroke-linecap":"round",fill:"#2f7bff"});g.appendChild(el("line",{x1:a.x,y1:a.y,x2:b.x,y2:b.y}));g.appendChild(el("polygon",{points:b.x+","+b.y+" "+(b.x-h*Math.cos(ang-.45))+","+(b.y-h*Math.sin(ang-.45))+" "+(b.x-h*Math.cos(ang+.45))+","+(b.y-h*Math.sin(ang+.45))}))}
        else if(m.shape==="highlight"){var r=P(m.x,m.y);g=el("rect",{x:r.x,y:r.y,width:Math.max(1,m.width*sx),height:Math.max(1,m.height*sy),rx:6,fill:"rgba(245,158,11,.18)",stroke:"#f59e0b","stroke-width":3})}
        if(g){ink.appendChild(g);while(ink.childNodes.length>40)ink.removeChild(ink.firstChild)}
        break;
      case "clear":
        while(ink.firstChild)ink.removeChild(ink.firstChild);
        break;
      case "bubble":
        bubble.textContent=text(m.text);bubble.className=m.text?("on"+(m.speaking?" speaking":"")):"";
        if(pos.x<0)place({x:window.innerWidth-220,y:window.innerHeight-120});
        break;
      case "status":
        var s=text(m.text);if(m.sharingWith)s+=(s?"  ·  ":"")+"Screen \\u2192 "+text(m.sharingWith);
        status.textContent=s;status.className=s?"on":"";
        break;
      case "hide":
        while(ink.firstChild)ink.removeChild(ink.firstChild);
        buddy.className="";label.className="";bubble.className="";status.className="";pos={x:-100,y:-100};
        break;
    }
  };
})();
`;

const PILL_STYLE = `${STYLE}
body{display:flex;align-items:center;justify-content:center;height:100vh}
#pill{display:flex;align-items:center;gap:10px;padding:8px 8px 8px 16px;border-radius:999px;background:rgba(245,242,236,.97);box-shadow:0 10px 30px -10px rgba(13,27,61,.55);border:1px solid rgba(13,27,61,.12);max-width:calc(100vw - 16px)}
#summary{font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:250px}
#count{color:#64748b;font-variant-numeric:tabular-nums;white-space:nowrap}
button{font:600 13px system-ui,-apple-system,"Segoe UI",sans-serif;border:0;border-radius:999px;padding:7px 14px;cursor:pointer}
#cancel{background:#e2e8f0;color:var(--navy)}
#now{background:var(--navy);color:var(--pearl)}
button:focus-visible{outline:3px solid var(--blue);outline-offset:2px}
`;

const PILL_SCRIPT = `
(function(){
  var token="",ends=0,timer=null,answered=false;
  function answer(via){if(answered||!token)return;answered=true;if(timer)clearInterval(timer);document.title="pilot-pill:"+token+":"+via}
  function tick(){var left=Math.max(0,Math.ceil((ends-Date.now())/1000));document.getElementById("count").textContent=left>0?"in "+left+" s \\u2014 cancels if you don't answer":"cancelled"}
  window.pilotPill=function(o){
    token=String(o.token||"");answered=false;ends=Date.now()+Number(o.countdownMs||0);
    document.getElementById("summary").textContent=String(o.summary||"").slice(0,160);
    document.getElementById("summary").title=String(o.summary||"").slice(0,400);
    tick();if(timer)clearInterval(timer);timer=setInterval(tick,250);
  };
  document.getElementById("cancel").addEventListener("click",function(){answer("cancel")});
  document.getElementById("now").addEventListener("click",function(){answer("now")});
  document.addEventListener("keydown",function(e){if(e.key==="Enter"){e.preventDefault();answer("now")}else if(e.key==="Escape"){e.preventDefault();answer("cancel")}});
})();
`;

const page = (title, style, body, script) => `<!DOCTYPE html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${CSP}"><title>${title}</title><style>${style}</style></head><body>${body}<script>${script}</script></body></html>`;

export const OVERLAY_HTML = page(
  "HANNAH Pilot",
  OVERLAY_STYLE,
  `<svg id="ink" aria-hidden="true"></svg><div id="buddy">${'<div class="halo"></div>'}${BUDDY_SVG}</div><div id="label"></div><div id="bubble" role="status"></div><div id="status" role="status"></div>`,
  OVERLAY_SCRIPT,
);

export const PILL_HTML = page(
  "HANNAH Pilot",
  PILL_STYLE,
  `<div id="pill" role="alertdialog" aria-labelledby="summary" aria-describedby="count"><span id="summary"></span><span id="count"></span><button id="cancel" type="button">Cancel</button><button id="now" type="button">Now</button></div>`,
  PILL_SCRIPT,
);

/** A page as a data: URL (no files to ship, nothing for the app's own CSP or URL checks to match). */
export const pageUrl = (html) => `data:text/html;charset=utf-8,${encodeURIComponent(html)}`;
