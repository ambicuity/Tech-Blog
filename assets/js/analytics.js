// Google Analytics 4 bootstrap. Kept external so the CSP needs no inline
// script, and deferred until the page has loaded and the browser is idle so
// the tag never competes with content. Page views are still recorded: gtag
// queues the initial "config" call and sends it once the library arrives.
(() => {
  const id = document.currentScript && document.currentScript.dataset.gaId;
  if (!id) return;

  const key = "disable-blog-analytics";
  const choice = document.querySelector("[data-ga-choice]");
  let disabled = navigator.globalPrivacyControl === true;
  try {
    disabled ||= localStorage.getItem(key) === "1";
    if (choice && !navigator.globalPrivacyControl) {
      choice.textContent = disabled ? "Enable Google Analytics" : "Disable Google Analytics";
      choice.hidden = false;
      choice.addEventListener("click", () => {
        localStorage.setItem(key, disabled ? "0" : "1");
        location.reload();
      });
    }
  } catch {
    // Respect restricted storage contexts without requiring cookies.
    return;
  }
  if (disabled) return;

  window.dataLayer = window.dataLayer || [];
  function gtag() { window.dataLayer.push(arguments); }
  window.gtag = gtag;
  gtag("consent", "default", {
    ad_storage: "denied", ad_user_data: "denied", ad_personalization: "denied"
  });
  gtag("consent", "default", {
    analytics_storage: "denied",
    region: "AT BE BG CH CY CZ DE DK EE ES FI FR GB GR HR HU IE IS IT LI LT LU LV MT NL NO PL PT RO SE SI SK".split(" ")
  });
  gtag("js", new Date());
  gtag("config", id, {
    page_location: location.origin + location.pathname,
    allow_google_signals: false,
    allow_ad_personalization_signals: false
  });

  const inject = () => {
    const script = document.createElement("script");
    script.async = true;
    script.src = `https://www.googletagmanager.com/gtag/js?id=${encodeURIComponent(id)}`;
    document.head.append(script);
  };
  const whenIdle = () => ("requestIdleCallback" in window ? requestIdleCallback(inject, { timeout: 3000 }) : setTimeout(inject, 1));
  if (document.readyState === "complete") whenIdle();
  else window.addEventListener("load", whenIdle, { once: true });
})();
