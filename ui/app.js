/* Thin-client M0 bootstrap stub for AutoParts.com Supplier Onboarding UI.
 * Zero validation or gate logic lives in JavaScript; all rules execute in Python.
 */

(function bootstrapOnboardingUI() {
  "use strict";

  function readBrandTokens() {
    var styles = window.getComputedStyle(document.documentElement);
    return {
      primary: styles.getPropertyValue("--brand-primary").trim(),
      accent: styles.getPropertyValue("--brand-accent").trim(),
      surface: styles.getPropertyValue("--brand-surface").trim(),
    };
  }

  document.addEventListener("DOMContentLoaded", function onReady() {
    var tokens = readBrandTokens();
    window.__ONBOARD_UI_READY__ = {
      milestone: "M0",
      tokens: tokens,
    };
    if (window.console && typeof window.console.info === "function") {
      window.console.info("[onboard-ui] M0 thin-client ready", tokens);
    }
  });
})();
