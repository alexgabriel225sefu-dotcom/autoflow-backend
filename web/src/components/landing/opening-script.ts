/**
 * The opening: the page parts like two doors on a visitor's first visit.
 *
 * Runs inline, before the page paints, so the doors are the first thing drawn
 * and nothing waits for React. The movement itself is CSS. It plays once per
 * browser, never when reduced motion is asked for, and not when the address
 * points at a section. Any click, key, touch or scroll ends it at once.
 * `/?intro` plays it again.
 */
export const OPENING_KEY = "a4t-opening-seen";
export const OPENING_MS = 3600;
/** When the points of light start, counted from the opening's first frame. */
export const OPENING_HERO_DELAY_MS = 1550;

declare global {
  interface Window { __a4tOpeningAt?: number }
}

export const OPENING_SCRIPT = `(function(){try{
var d=document.documentElement,again=/[?&]intro\\b/.test(location.search);
if(matchMedia("(prefers-reduced-motion: reduce)").matches)return;
if(!again&&(location.hash||localStorage.getItem("${OPENING_KEY}")))return;
localStorage.setItem("${OPENING_KEY}","1");
d.setAttribute("data-opening","");window.__a4tOpeningAt=performance.now();
var types=["pointerdown","wheel","touchmove","keydown"];
function end(){d.removeAttribute("data-opening");types.forEach(function(t){removeEventListener(t,end)})}
types.forEach(function(t){addEventListener(t,end,{passive:true})});
setTimeout(end,${OPENING_MS});
}catch(e){document.documentElement.removeAttribute("data-opening")}})();`;
