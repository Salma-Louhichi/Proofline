// Proofline onboarding: a spotlight tour per page, the getting-started checklist,
// copy buttons and the run stages on the guide. No dependencies, no inline code
// (the page's Content-Security-Policy allows scripts from this site only).
(() => {
  "use strict";
  const doc = document;
  const root = doc.documentElement;
  root.classList.add("js");
  const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const store = {
    get: (k) => { try { return localStorage.getItem(k); } catch { return null; } },
    set: (k, v) => { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
  };

  // -- the tour ---------------------------------------------------------------------
  // Elements carry data-tour="<order>", data-tour-title and data-tour-text. The
  // element with data-tour-name names the page's tour; data-tour-auto starts it on
  // the first visit. Any [data-tour-start] button starts it again.

  const visible = (el) => el.getClientRects().length > 0;
  const steps = () => [...doc.querySelectorAll("[data-tour]")]
    .filter(visible)
    .sort((a, b) => Number(a.dataset.tour) - Number(b.dataset.tour));
  const page = doc.querySelector("[data-tour-name]");
  const key = page ? `proofline:tour:${page.dataset.tourName}` : null;

  let layer = null;
  let current = 0;
  let list = [];
  let opener = null;

  function build() {
    layer = doc.createElement("div");
    layer.className = "tour";
    layer.innerHTML = `
      <div class="tour-spot" aria-hidden="true"></div>
      <section class="tour-pop" role="dialog" aria-modal="true" aria-labelledby="tour-title" aria-describedby="tour-text">
        <div class="tour-bar" aria-hidden="true"><span></span></div>
        <p class="tour-count"></p>
        <h2 id="tour-title"></h2>
        <p id="tour-text"></p>
        <div class="tour-actions">
          <button type="button" class="btn ghost sm" data-act="skip">Skip tour</button>
          <span class="push"></span>
          <button type="button" class="btn ghost sm" data-act="back">Back</button>
          <button type="button" class="btn sm" data-act="next">Next</button>
        </div>
      </section>`;
    layer.addEventListener("click", (e) => {
      const act = e.target.closest("[data-act]")?.dataset.act;
      if (act === "next") go(current + 1);
      else if (act === "back") go(current - 1);
      else if (act === "skip") end();
      else if (e.target === layer) end();
    });
    doc.body.append(layer);
  }

  function place() {
    if (!layer) return;
    const target = list[current];
    const spot = layer.querySelector(".tour-spot");
    const pop = layer.querySelector(".tour-pop");
    const r = target.getBoundingClientRect();
    const pad = 8;
    Object.assign(spot.style, {
      top: `${r.top - pad}px`, left: `${r.left - pad}px`,
      width: `${r.width + pad * 2}px`, height: `${r.height + pad * 2}px`,
    });
    const gap = 16;
    const w = pop.offsetWidth;
    const h = pop.offsetHeight;
    const below = r.bottom + pad + gap;
    const top = below + h < window.innerHeight ? below : Math.max(16, r.top - pad - gap - h);
    const left = Math.min(Math.max(16, r.left), window.innerWidth - w - 16);
    Object.assign(pop.style, { top: `${top}px`, left: `${left}px` });
  }

  function go(i) {
    if (i < 0) return;
    if (i >= list.length) { end(); return; }
    current = i;
    const target = list[i];
    target.scrollIntoView({ block: "center", behavior: reduce ? "auto" : "smooth" });
    const pop = layer.querySelector(".tour-pop");
    pop.classList.remove("in");
    layer.querySelector(".tour-count").textContent = `${i + 1} of ${list.length}`;
    layer.querySelector("#tour-title").textContent = target.dataset.tourTitle || "";
    layer.querySelector("#tour-text").textContent = target.dataset.tourText || "";
    layer.querySelector(".tour-bar span").style.width = `${((i + 1) / list.length) * 100}%`;
    layer.querySelector('[data-act="back"]').hidden = i === 0;
    layer.querySelector('[data-act="next"]').textContent = i === list.length - 1 ? "Done" : "Next";
    // Let the smooth scroll settle before measuring.
    setTimeout(() => { place(); pop.classList.add("in"); pop.querySelector('[data-act="next"]').focus(); },
      reduce ? 0 : 280);
  }

  function start() {
    list = steps();
    if (!list.length) { window.location.href = "/guide"; return; }
    opener = doc.activeElement;
    if (!layer) build();
    layer.hidden = false;
    root.classList.add("touring");
    go(0);
  }

  function end() {
    if (!layer) return;
    layer.hidden = true;
    root.classList.remove("touring");
    if (key) store.set(key, "done");
    if (opener && opener.focus) opener.focus();
  }

  doc.addEventListener("keydown", (e) => {
    if (!layer || layer.hidden) return;
    if (e.key === "Escape") end();
    else if (e.key === "ArrowRight") go(current + 1);
    else if (e.key === "ArrowLeft") go(current - 1);
    else if (e.key === "Tab") {  // keep focus inside the dialog
      const buttons = [...layer.querySelectorAll("button:not([hidden])")];
      const first = buttons[0];
      const last = buttons[buttons.length - 1];
      if (e.shiftKey && doc.activeElement === first) { last.focus(); e.preventDefault(); }
      else if (!e.shiftKey && doc.activeElement === last) { first.focus(); e.preventDefault(); }
    }
  });
  window.addEventListener("resize", place);
  window.addEventListener("scroll", place, { passive: true });

  doc.addEventListener("click", (e) => {
    const trigger = e.target.closest("[data-tour-start]");
    if (!trigger) return;
    e.preventDefault();
    trigger.closest("details")?.removeAttribute("open");
    start();
  });
  if (page && page.hasAttribute("data-tour-auto") && !store.get(key)) {
    window.addEventListener("load", () => setTimeout(start, reduce ? 0 : 400));
  }

  // -- the getting-started checklist ---------------------------------------------------

  doc.addEventListener("click", (e) => {
    const hide = e.target.closest("[data-hide-start]");
    if (!hide) return;
    // A cookie, so the server stops rendering it; the guide can bring it back.
    doc.cookie = `proofline_start=${hide.dataset.hideStart}; path=/; max-age=31536000; samesite=lax`;
    if (hide.dataset.hideStart === "hidden") {
      hide.closest(".start")?.classList.add("leaving");
      setTimeout(() => hide.closest(".start")?.remove(), reduce ? 0 : 220);
    } else {
      window.location.href = "/review";
    }
  });

  // -- copy buttons -------------------------------------------------------------------

  doc.addEventListener("click", async (e) => {
    const button = e.target.closest("[data-copy]");
    if (!button) return;
    const source = doc.getElementById(button.dataset.copy);
    if (!source) return;
    try {
      await navigator.clipboard.writeText(source.innerText.trim());
      const label = button.querySelector("span");
      const before = label.textContent;
      label.textContent = "Copied";
      setTimeout(() => { label.textContent = before; }, 1600);
    } catch { /* clipboard refused: the text stays selectable */ }
  });

  // -- the run stages on the guide -------------------------------------------------------

  const rail = doc.querySelector("[data-stages]");
  if (rail) {
    const tabs = [...rail.querySelectorAll('[role="tab"]')];
    const panels = tabs.map((t) => doc.getElementById(t.getAttribute("aria-controls")));
    let timer = null;
    const show = (i, focus = false) => {
      tabs.forEach((t, j) => {
        const on = i === j;
        t.setAttribute("aria-selected", String(on));
        t.tabIndex = on ? 0 : -1;
        t.classList.toggle("passed", j < i);
        panels[j].hidden = !on;
      });
      if (focus) tabs[i].focus();
      rail.style.setProperty("--at", String(i));
    };
    const stop = () => {
      clearInterval(timer); timer = null;
      rail.classList.remove("playing");
      const play = doc.querySelector("[data-stages-play] span");
      if (play) play.textContent = "Play the run";
    };
    tabs.forEach((t, i) => {
      t.addEventListener("click", () => { stop(); show(i); });
      t.addEventListener("keydown", (e) => {
        const n = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
        if (n) { stop(); show((i + n + tabs.length) % tabs.length, true); e.preventDefault(); }
      });
    });
    doc.querySelector("[data-stages-play]")?.addEventListener("click", (e) => {
      if (timer) { stop(); return; }
      let i = 0;
      show(0);
      rail.classList.add("playing");
      e.currentTarget.querySelector("span").textContent = "Pause";
      timer = setInterval(() => {
        i += 1;
        if (i >= tabs.length) { stop(); return; }
        show(i);
      }, 2600);
    });
    show(0);
  }
})();
