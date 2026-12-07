// Browser router: adds stable public URLs around the existing Telaryn product coordinator.

import { useSyncExternalStore } from "react";
import { Navigate, Route, Routes, useLocation } from "react-router-dom";
import "./components/public/PublicPageLayout.css";

import App from "./App";
import PublicPageLayout from "./components/public/PublicPageLayout";
import AboutPage from "./pages/AboutPage";
import AboutJay from "./pages/AboutJay";
import DevlogEntryPage from "./pages/DevlogEntryPage";
import DevlogPage from "./pages/DevlogPage";
import GettingStartedPage from "./pages/GettingStartedPage";
import LoginPage from "./pages/LoginPage";
import NotFoundPage from "./pages/NotFoundPage";
import PrivacyPage from "./pages/PrivacyPage";
import TermsPage from "./pages/TermsPage";

const LEGACY_PUBLIC_HASHES = {
  "#/": "/about",
  "#/getting-started": "/getting-started",
  "#/privacy": "/privacy",
  "#/terms": "/terms",
};

function ProductRoute() {
  const { hash } = useLocation();
  const legacyDestination = LEGACY_PUBLIC_HASHES[hash];

  if (legacyDestination) {
    return <Navigate to={legacyDestination} replace />;
  }

  return <App />;
}

const EXPLORE_PATHS = new Set([
  "/about", "/about-jay", "/devlog", "/getting-started", "/privacy", "/terms",
]);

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

function PublicBackToTop() {
  const { pathname } = useLocation();
  const path = pathname.replace(/\/$/, "") || "/";
  const visible = useSyncExternalStore(subscribeToScroll, isBelowFold);

  if (!visible || !(EXPLORE_PATHS.has(path) || /^\/devlog\/[^/]+$/.test(path))) return null;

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

export default function RouterApp() {
  return (
    <>
    <Routes>
      <Route path="/" element={<ProductRoute />} />
      <Route path="/login" element={<LoginPage />} />
      <Route path="/about" element={<AboutPage />} />
      <Route path="/getting-started" element={<GettingStartedPage />} />
      <Route path="/privacy" element={<PrivacyPage />} />
      <Route path="/terms" element={<TermsPage />} />

      <Route element={<PublicPageLayout />}>
        <Route path="/about-jay" element={<AboutJay />} />
        <Route path="/devlog" element={<DevlogPage />} />
        <Route path="/devlog/:slug" element={<DevlogEntryPage />} />
        <Route path="*" element={<NotFoundPage />} />
      </Route>
    </Routes>
    <PublicBackToTop />
    </>
  );
}
