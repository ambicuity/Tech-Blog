// Social links work without JavaScript. Only the interactive controls need setup.
(() => {
  const title = document.querySelector(".article-head__title").textContent.trim();
  for (const group of document.querySelectorAll(".article-share")) {
    const url = group.dataset.shareUrl;
    const status = group.querySelector(".share-status");
    let timer;
    function announce(message) {
      clearTimeout(timer);
      status.textContent = message;
      timer = setTimeout(() => { status.textContent = ""; }, 2500);
    }

    const copy = group.querySelector('[data-share="copy"]');
    copy.hidden = false;
    copy.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(url);
        announce("Link copied");
      } catch {
        window.prompt("Copy this link", url);
      }
    });

    const more = group.querySelector('[data-share="more"]');
    if (!more) continue;
    const extra = group.querySelector("#share-extra");
    function expand(open) {
      more.setAttribute("aria-expanded", String(open));
      extra.hidden = !open;
    }
    expand(false);
    more.hidden = false;
    more.addEventListener("click", () => expand(extra.hidden));
    group.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !extra.hidden) {
        expand(false);
        more.focus();
      }
    });

    if (navigator.share) {
      const native = group.querySelector('[data-share="native"]');
      native.hidden = false;
      native.addEventListener("click", async () => {
        try {
          await navigator.share({ title, url });
        } catch (error) {
          if (error.name !== "AbortError") announce("Sharing unavailable. Try Copy link.");
        }
      });
    }
  }
})();
