// Public page layout: extends Telaryn's established presentation for creator and journal content.

import { useLayoutEffect, useRef } from "react";
import { Outlet, useLocation, useNavigate } from "react-router-dom";
import PublicFooter from "../PublicFooter";
import PublicHeader from "../PublicHeader";
import "../../views/PublicLandingView.css";
import "./PublicPageLayout.css";

export default function PublicPageLayout() {
  const { pathname } = useLocation();
  const navigate = useNavigate();

  const previousPath = useRef(null);
  const journalScroll = useRef(null);

  function rememberJournalScroll() {
    if (pathname === "/devlog") {
      journalScroll.current = document.scrollingElement?.scrollTop
        || document.documentElement.scrollTop
        || document.body.scrollTop
        || 0;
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
      journalScroll.current = document.scrollingElement?.scrollTop
        || document.documentElement.scrollTop
        || document.body.scrollTop
        || 0;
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

      <div id="public-content" className="public-routed-content">
        <Outlet />
      </div>

      <PublicFooter />
    </main>
  );
}
