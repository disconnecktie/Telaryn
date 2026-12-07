// Shared public navigation shortcut; mounted only on public content surfaces.
import { useSyncExternalStore } from "react";
import "./PublicPageLayout.css";

function subscribeToScroll(listener) {
  window.addEventListener("scroll", listener, { passive: true });
  return () => window.removeEventListener("scroll", listener);
}

function isBelowFold() {
  return (document.scrollingElement?.scrollTop
    || document.documentElement.scrollTop
    || document.body.scrollTop
    || 0) > 480;
}

export default function PublicBackToTop() {
  const visible = useSyncExternalStore(subscribeToScroll, isBelowFold);

  if (!visible) return null;

  function backToTop() {
    const target = document.querySelector("#public-content") || document.querySelector("main");
    if (target) {
      if (!target.hasAttribute("tabindex")) target.setAttribute("tabindex", "-1");
      target.focus({ preventScroll: true });
    }
    const reduceMotion = window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
    window.scrollTo({ top: 0, behavior: reduceMotion ? "instant" : "smooth" });
  }

  return (
    <button type="button" className="public-back-to-top" onClick={backToTop}>
      <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <path d="M12 19V5m-7 7 7-7 7 7" />
      </svg>
      <span>Back to top</span>
    </button>
  );
}

