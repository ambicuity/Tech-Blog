// One publisher script in the head. Each content boundary requests at most one unit.
(() => {
  "use strict";
  const config = document.currentScript.dataset;
  const loader = document.querySelector('script[src^="https://pagead2.googlesyndication.com/"]');
  if (!loader || !config.client) return;

  const fc = window.googlefc = window.googlefc || {};
  fc.callbackQueue = fc.callbackQueue || [];
  fc.callbackQueue.push({
    CONSENT_API_READY() {
      const button = document.querySelector("[data-ad-privacy]");
      if (!button || !window.__tcfapi) return;
      window.__tcfapi("addEventListener", 2, (data, ok) => {
        if (ok) button.hidden = !data.gdprApplies;
      });
      button.addEventListener("click", () => fc.showRevocationMessage());
    }
  });

  const formats = {
    display: { adFormat: "auto", fullWidthResponsive: "true" },
    article: { adFormat: "fluid", adLayout: "in-article" },
    feed: { adFormat: "fluid", adLayoutKey: config.layoutKey },
    multiplex: { adFormat: "autorelaxed" }
  };

  function request(box) {
    const kind = box.dataset.placement;
    const unit = document.createElement("ins");
    unit.className = "adsbygoogle";
    Object.assign(unit.dataset, formats[kind], { adClient: config.client, adSlot: config[kind] });
    box.append("Advertisement", unit);
    box.hidden = false;
    try {
      (window.adsbygoogle = window.adsbygoogle || []).push({});
    } catch {
      box.remove();
    }
  }

  // Observe existing content rather than zero-height ad placeholders.
  const pending = new Map();
  const observer = new IntersectionObserver(entries => {
    for (const { target, isIntersecting } of entries) {
      if (!isIntersecting || !target.clientWidth) continue;
      observer.unobserve(target);
      const box = pending.get(target);
      pending.delete(target);
      request(box);
    }
  }, { rootMargin: "600px 0px" });

  function place(anchor, kind) {
    if (!config[kind]) return;
    const box = document.createElement(anchor.matches("li") ? "li" : "aside");
    box.hidden = true;
    box.className = "placement";
    box.dataset.placement = kind;
    anchor.before(box);
    pending.set(anchor, box);
    observer.observe(anchor);
  }

  function mount() {
    const prose = document.querySelector("[data-prose]");
    const feed = document.querySelector(".post-list:not(.lead-grid)");
    if (prose && prose.clientHeight > 2200) {
      const bounds = prose.getBoundingClientRect();
      const boundary = Array.from(prose.querySelectorAll(":scope > h2")).find(heading => {
        const top = heading.getBoundingClientRect().top;
        return top > bounds.top + 900 && top < bounds.bottom - 900;
      });
      if (boundary) place(boundary, "article");
    } else if (feed && feed.children.length >= 5) {
      // Leave both columns complete when the feed uses a desktop grid.
      place(feed.children[feed.matches(".post-list--grid") ? 4 : 3], config.layoutKey ? "feed" : "display");
    } else {
      const months = document.querySelectorAll(".timeline-month");
      if (months.length >= 5) place(months[3], config.layoutKey ? "feed" : "display");
    }
    const footer = document.querySelector(".site-footer");
    if (footer) place(footer, prose && prose.clientHeight > 3000 ? "multiplex" : "display");
  }

  // Failed or blocked loaders leave no empty boxes.
  if (window.adsbygoogle?.loaded) mount();
  else loader.addEventListener("load", mount, { once: true });
})();
