// Public page layout: extends Telaryn's established presentation for creator and journal content.

import { useLayoutEffect, useRef, useSyncExternalStore } from "react";
import { Outlet, useLocation, useNavigate } from "react-router-dom";
import PublicFooter from "../PublicFooter";
import PublicHeader from "../PublicHeader";
import "../../views/PublicLandingView.css";
import "./PublicPageLayout.css";

function getScrollTop() {
  return document.scrollingElement?.scrollTop
    || document.documentElement.scrollTop
    || document.body.scrollTop
    || 0;
}

function subscribeToScroll(listener) {
  window.addEventListener("scroll", listener, { passive: true });
  return () => window.removeEventListener("scroll", listener);
}

function isBelowFold() {
  return getScrollTop() > 480;
}

export default function PublicPageLayout() {
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const showBackToTop = useSyncExternalStore(subscribeToScroll, isBelowFold);
  const contentRef = useRef(null);
  const isJournal = pathname === "/devlog" || pathname.startsWith("/devlog/");

  function backToTop() {
    contentRef.current?.focus({ preventScroll: true });
    const reduceMotion = window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
    window.scrollTo({ top: 0, behavior: reduceMotion ? "instant" : "smooth" });
  }

  const previousPath = useRef(null);
  const journalScroll = useRef(null);

  function rememberJournalScroll() {
    if (pathname === "/devlog") {
      journalScroll.current = getScrollTop();
    }
  }

  useLayoutEffect(() => {
    // Returning from a chapter restores the index, not the chapter's position.
    // A direct chapter link or a fresh visit to the journal starts at the top.
    const returning = pathname === "/devlog"
      && previousPath.current?.startsWith("/devlog/");
    const top = returning ? journalScroll.current ?? 0 : 0;
    document.documentElement.scrollTop = top;
    document.body.scrollTop = top;
    if (pathname === "/devlog") journalScroll.current = top;
    else if (!pathname.startsWith("/devlog/")) journalScroll.current = null;
    previousPath.current = pathname;

    if (pathname !== "/devlog") return undefined;
    const remember = () => {
      journalScroll.current = getScrollTop();
    };
    window.addEventListener("scroll", remember, { passive: true });
    return () => window.removeEventListener("scroll", remember);
  }, [pathname]);

  return (
    <main className="public-landing public-about-page public-routed-page" onClickCapture={rememberJournalScroll}>
      <a className="public-routed-skip-link" href="#public-content">
        Skip to content
      </a>

      <PublicHeader onSignIn={() => navigate("/login")} />

      <div id="public-content" className="public-routed-content" ref={contentRef} tabIndex={-1}>
        <Outlet />
      </div>

      <PublicFooter />

      {isJournal && showBackToTop && (
        <button type="button" className="devlog-back-to-top" onClick={backToTop}>
          <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <path d="M12 19V5m-7 7 7-7 7 7" />
          </svg>
          <span>Back to top</span>
        </button>
      )}
    </main>
  );
}
