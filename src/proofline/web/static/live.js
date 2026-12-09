// A run page that stays still: it asks a small endpoint every few seconds and
// redraws only when something changed. When the run ends or needs a person, it
// plays a chime and shows a desktop notification, so a person in another window
// hears about it. No inline code (the Content-Security-Policy allows none).
(() => {
  "use strict";
  const doc = document;
  const POLL_MS = 5000;
  const PREF = "proofline:notify";
  const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const box = () => doc.getElementById("run");
  if (!box() || !box().dataset.run) return;

  const runId = box().dataset.run;
  const baseTitle = doc.title;
  let audio = null;

  // -- sound: a short two-note chime, synthesised, no file to load ------------------
  function unlockAudio() {
    if (audio) return audio.resume?.();
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (Ctx) audio = new Ctx();
  }
  function chime(good) {
    if (!audio) return;
    audio.resume?.();
    const notes = good ? [659.25, 987.77] : [523.25, 392.0];
    notes.forEach((freq, i) => {
      const start = audio.currentTime + i * 0.18;
      const osc = audio.createOscillator();
      const gain = audio.createGain();
      osc.type = "sine";
      osc.frequency.value = freq;
      gain.gain.setValueAtTime(0.0001, start);
      gain.gain.exponentialRampToValueAtTime(0.25, start + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, start + 0.9);
      osc.connect(gain).connect(audio.destination);
      osc.start(start);
      osc.stop(start + 1);
    });
  }

  // -- the notify button ---------------------------------------------------------------
  const wanted = () => localStorage.getItem(PREF) === "on";
  function paintButton() {
    const button = doc.querySelector("[data-notify]");
    if (!button) return;
    const on = wanted();
    button.setAttribute("aria-pressed", String(on));
    button.classList.toggle("on", on);
    button.querySelector("span").textContent = on ? "You will be notified" : "Notify me when it ends";
  }
  doc.addEventListener("click", async (e) => {
    const button = e.target.closest("[data-notify]");
    if (!button) return;
    unlockAudio();
    if (wanted()) { localStorage.setItem(PREF, "off"); paintButton(); return; }
    if ("Notification" in window && Notification.permission === "default") {
      await Notification.requestPermission();
    }
    localStorage.setItem(PREF, "on");
    paintButton();
    chime(true); // a preview, so the person knows what to listen for
  });
  // Browsers only allow sound after a gesture on the page: any click unlocks it.
  doc.addEventListener("pointerdown", () => { if (wanted()) unlockAudio(); }, { once: true });
  doc.addEventListener("keydown", () => { if (wanted()) unlockAudio(); }, { once: true });

  function announce(data) {
    const good = !["failed", "stopped", "cancelled"].includes(data.state);
    doc.title = `${data.parked ? "Your turn" : good ? "Done" : "Stopped"} · ${baseTitle}`;
    if (!wanted()) return;
    chime(good);
    if ("Notification" in window && Notification.permission === "granted") {
      const note = new Notification("Proofline", {
        body: data.headline,
        icon: "/static/favicon.svg",
        tag: `run-${runId}`,
      });
      note.onclick = () => { window.focus(); note.close(); };
    }
  }

  // -- elapsed time, ticking locally between polls --------------------------------------
  function fmt(seconds) {
    const s = Math.max(0, Math.floor(seconds));
    if (s < 60) return `${s}s`;
    const m = Math.floor(s / 60);
    if (m < 60) return `${m}m ${String(s % 60).padStart(2, "0")}s`;
    return `${Math.floor(m / 60)}h ${String(m % 60).padStart(2, "0")}m`;
  }
  let anchor = Date.now() - Number(box().dataset.elapsed || 0) * 1000;
  setInterval(() => {
    const label = doc.querySelector("[data-elapsed-label]");
    if (label && box().dataset.active === "true") label.textContent = fmt((Date.now() - anchor) / 1000);
  }, 1000);

  // -- polling with a countdown ring -------------------------------------------------------
  let next = Date.now() + POLL_MS;
  function restartRing() {
    const ring = doc.querySelector(".ring");
    if (!ring || reduce) return;
    ring.classList.remove("go");
    void ring.offsetWidth; // restart the CSS animation
    ring.classList.add("go");
  }
  setInterval(() => {
    const label = doc.querySelector("[data-countdown]");
    if (!label) return;
    const left = Math.ceil((next - Date.now()) / 1000);
    label.textContent = left > 0 ? `checking in ${left}s` : "checking…";
  }, 250);

  async function redraw() {
    const response = await fetch(`/review/${runId}`, { headers: { "HX-Request": "true" } });
    if (!response.ok) return;
    const html = await response.text();
    const fresh = new DOMParser().parseFromString(html, "text/html").getElementById("run");
    const current = box();
    if (!fresh || !current) return;
    const y = window.scrollY;
    current.classList.add("swapping");
    await new Promise((r) => setTimeout(r, reduce ? 0 : 140));
    current.replaceWith(fresh);
    fresh.classList.add("swapped");
    window.scrollTo(0, y);
    anchor = Date.now() - Number(fresh.dataset.elapsed || 0) * 1000;
    paintButton();
    window.htmx?.process(fresh); // keep the decision forms working
  }

  async function poll() {
    if (box()?.dataset.active !== "true") return;
    try {
      const response = await fetch(`/review/${runId}/live`, { headers: { Accept: "application/json" } });
      if (response.ok) {
        const data = await response.json();
        const before = box().dataset;
        const stateChanged = data.state !== before.state;
        if (data.signature !== before.signature) await redraw();
        if (stateChanged && (data.finished || data.parked)) announce(data);
        if (data.finished) return; // nothing more will change
      }
    } catch { /* offline for a moment: try again next round */ }
    next = Date.now() + POLL_MS;
    restartRing();
    setTimeout(poll, POLL_MS);
  }

  paintButton();
  restartRing();
  setTimeout(poll, POLL_MS);
})();
