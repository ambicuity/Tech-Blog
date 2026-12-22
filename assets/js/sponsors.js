// Keep all links in reading order and let touch and keyboard users scroll natively.
(() => {
  const section = document.querySelector(".sponsors");
  if (!section) return;
  const track = section.querySelector(".sponsors__track");
  const controls = section.querySelector(".sponsors__controls");
  const rotate = controls.querySelector("[data-rotate]");
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  let paused = reduced.matches;
  let visible = false;
  let timer;

  function advance(direction) {
    const step = track.children[1].offsetLeft - track.children[0].offsetLeft;
    const end = track.scrollWidth - track.clientWidth;
    let left = track.scrollLeft + direction * step;
    if (direction > 0 && track.scrollLeft >= end - 1) left = 0;
    if (direction < 0 && track.scrollLeft <= 1) left = end;
    track.scrollTo({ left, behavior: reduced.matches ? "instant" : "smooth" });
  }

  function schedule() {
    clearInterval(timer);
    if (paused || !visible || document.hidden || track.matches(":hover, :focus-within")) return;
    timer = setInterval(() => advance(1), 4500);
  }

  function setPaused(value) {
    paused = value;
    rotate.toggleAttribute("data-paused", paused);
    rotate.setAttribute("aria-label", paused ? "Start sponsor rotation" : "Pause sponsor rotation");
    schedule();
  }

  if (track.children.length < 2) return;
  controls.hidden = false;
  rotate.addEventListener("click", () => setPaused(!paused));
  for (const [selector, direction] of [["[data-previous]", -1], ["[data-next]", 1]]) {
    controls.querySelector(selector).addEventListener("click", () => {
      setPaused(true);
      advance(direction);
    });
  }
  track.addEventListener("touchstart", () => setPaused(true), { passive: true });
  track.addEventListener("focusin", () => setPaused(true));
  track.addEventListener("mouseenter", schedule);
  track.addEventListener("mouseleave", schedule);
  document.addEventListener("visibilitychange", schedule);
  reduced.addEventListener("change", () => { if (reduced.matches) setPaused(true); });
  setPaused(paused);
  if ("IntersectionObserver" in window) {
    new IntersectionObserver(([entry]) => {
      visible = entry.isIntersecting;
      schedule();
    }).observe(section);
  } else {
    visible = true;
    schedule();
  }
})();
