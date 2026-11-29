/* First-visit tour for the briefing page: a spotlight on the real page and a card that explains it.
   Shown once (remembered in this browser), replayable from "Take the tour" or the guide. The page stays
   usable underneath, and nothing here is needed for the page to work. */
(() => {
  const STEPS = [
    [null, "Welcome to RegThreads", "It reads the notices RBI, NPCI and SEBI publish, works out which ones apply to your company, and tells you what to do and by when. This takes about a minute."],
    ["who-row", "Start by saying what your company is", "Choose “Say what your company is” and pick every type that fits. Rules that are not for you turn grey, and the number at the top recounts."],
    ["horizon", "Every date ahead, on one line", "Each circle is a date and the number in it is the day of the month. Further right means later. Peach means soon, teal means later, grey means it does not apply to you."],
    ["next", "The one to do first", "The dial counts the days you have left. Underneath is what the rule asks for. “See the full story” opens what it says and how its date changed."],
    ["feed-pane", "What is new", "The latest documents. Choose any line to open it."],
    ["monitor", "Is it still watching?", "If a source stops responding you see it here, so a quiet week never means something was missed."],
    ["log", "Search and filter everything", "The full archive, with filters for area, who published it and what kind of change it is. The search box at the top looks through all of it."],
    [null, "That is everything", "Replay this any time from “Take the tour” at the top, or open “How this page works” for the short version."],
  ];
  const $ = id => document.getElementById(id);
  const calm = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
  let step = -1, from = null;

  function place() {
    if (step < 0) return;
    const el = STEPS[step][0] && $(STEPS[step][0]), spot = $("spot"), tip = $("tip");
    /* The scrim covers the screen; the hole is the second ring of this polygon. Same point count every
       time, so the browser can glide the hole from one pane to the next. */
    const hole = (x1, y1, x2, y2) => {
      const p = v => Math.round(v) + "px";
      spot.style.clipPath = `polygon(evenodd, 0 0, 100% 0, 100% 100%, 0 100%, 0 0, ${p(x1)} ${p(y1)}, ${p(x1)} ${p(y2)}, ${p(x2)} ${p(y2)}, ${p(x2)} ${p(y1)}, ${p(x1)} ${p(y1)})`;
    };
    if (!el) {
      hole(innerWidth / 2, innerHeight / 2, innerWidth / 2, innerHeight / 2);
      tip.style.top = ""; tip.style.bottom = "calc(50% - 110px)";
      return;
    }
    const r = el.getBoundingClientRect(), pad = 8, need = tip.offsetHeight + 28;
    hole(r.left - pad, r.top - pad, r.right + pad, r.bottom + pad);
    if (innerHeight - r.bottom >= need) { tip.style.bottom = ""; tip.style.top = Math.min(r.bottom + 18, innerHeight - need + 10) + "px"; }
    else if (r.top >= need) { tip.style.bottom = ""; tip.style.top = Math.max(10, r.top - need + 8) + "px"; }
    else { tip.style.top = ""; tip.style.bottom = "14px"; }
  }
  function show(i) {
    while (i > 0 && i < STEPS.length - 1 && STEPS[i][0] && !$(STEPS[i][0])) i += i > step ? 1 : -1;   /* skip panes this page does not have */
    step = i;
    const [target, title, text] = STEPS[i];
    $("tip-n").textContent = `${i + 1} of ${STEPS.length}`;
    $("tip-h").textContent = title;
    $("tip-p").textContent = text;
    $("tip-back").hidden = i === 0;
    $("tip-skip").hidden = i === STEPS.length - 1;
    $("tip-next").textContent = i === STEPS.length - 1 ? "Done" : i === 0 ? "Show me" : "Next";
    const el = target && $(target);
    if (el) el.scrollIntoView({ behavior: calm() ? "auto" : "smooth", block: "center" });
    else scrollTo({ top: 0, behavior: calm() ? "auto" : "smooth" });
    place(); setTimeout(place, 380); setTimeout(place, 760);
  }
  function start(opener) {
    if (!$("tour") || !$("horizon")) return;                 /* nothing to tour on an empty archive or a search */
    from = opener || null;
    $("tour").hidden = false;
    show(0);
    $("tip-next").focus({ preventScroll: true });
  }
  function end() {
    $("tour").hidden = true; step = -1;
    try { localStorage.setItem("rt-tour", "1"); } catch (e) { /* private window: the tour simply shows again */ }
    scrollTo({ top: 0, behavior: calm() ? "auto" : "smooth" });
    if (from && from.isConnected) from.focus({ preventScroll: true });
  }

  addEventListener("resize", place);
  addEventListener("scroll", place, { passive: true });
  addEventListener("keydown", e => { if (e.key === "Escape" && step >= 0) end(); });
  document.body.addEventListener("htmx:afterSwap", () => setTimeout(place, 60));
  document.addEventListener("click", e => {
    const id = e.target.id;
    if (id === "tip-next") step === STEPS.length - 1 ? end() : show(step + 1);
    else if (id === "tip-back") show(step - 1);
    else if (id === "tip-skip") end();
    else if (id === "tour-open" || id === "tour-replay") start(e.target);
  });

  let seen = false;
  try { seen = localStorage.getItem("rt-tour") === "1"; } catch (e) { /* treat as a first visit */ }
  if (location.hash === "#guide" && $("guide")) $("guide").open = true;
  else if (!seen) setTimeout(() => start(null), 600);
})();
