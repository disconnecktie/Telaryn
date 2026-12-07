// Protect stable public routes, legacy links, and the routed sign-in boundary.
import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, test, vi } from "vitest";
import RouterApp from "./RouterApp";

vi.mock("./App", () => ({
  default: () => <div>Telaryn application route</div>,
}));

function renderRoute(route) {
  return render(
    <MemoryRouter initialEntries={[route]}>
      <RouterApp />
    </MemoryRouter>
  );
}

test("keeps the established public landing presentation at its stable About route", () => {
  renderRoute("/about");
  expect(screen.getByRole("heading", { name: "Every action has a purpose." })).toBeInTheDocument();
  expect(screen.getByText("AI proposes. Humans approve. Telaryn records.")).toBeInTheDocument();
});

test("shares public navigation across established and journal pages", () => {
  renderRoute("/about");
  const publicNavigation = within(screen.getByRole("navigation", { name: "Public navigation" }));
  expect(publicNavigation.getByRole("link", { name: "Journal" })).toHaveAttribute("href", "/devlog");
  expect(publicNavigation.getByRole("link", { name: "Developer" })).toHaveAttribute("href", "/about-jay");
});

test("navigates between public pages inside the router", () => {
  renderRoute("/about");
  fireEvent.click(screen.getByRole("link", { name: "Privacy" }));
  expect(screen.getByRole("heading", { name: "Privacy should be understandable." })).toBeInTheDocument();
});

test("renders development journal entries by slug", () => {
  renderRoute("/devlog/why-i-built-telaryn");
  expect(screen.getByRole("heading", { name: "Why I Built Telaryn" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "← Engineering Journal" })).toHaveAttribute("href", "/devlog");
});

test("redirects legacy public hashes to stable routes", async () => {
  renderRoute("/#/privacy");
  expect(await screen.findByRole("heading", { name: "Privacy should be understandable." })).toBeInTheDocument();
});

test("renders the credential frame directly at the sign-in route", () => {
  renderRoute("/login");
  expect(screen.getByRole("heading", { name: "Welcome back." })).toBeInTheDocument();
  expect(screen.getByLabelText("Email")).toBeInTheDocument();
  expect(screen.getByLabelText("Password")).toBeInTheDocument();
});

test("opens the credential frame from the public header", () => {
  renderRoute("/about");
  fireEvent.click(screen.getByRole("button", { name: "Sign In" }));
  expect(screen.getByRole("heading", { name: "Welcome back." })).toBeInTheDocument();
});

test("renders an intentional public fallback for unknown routes", () => {
  renderRoute("/missing-page");
  expect(screen.getByRole("heading", { name: "That page does not exist." })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Return to Telaryn" })).toHaveAttribute("href", "/");
});

test.each(["Return to the journal", "← Engineering Journal"])("restores journal scroll when returning via %s", (returnLabel) => {
  renderRoute("/devlog");
  document.documentElement.scrollTop = 860;
  fireEvent.click(screen.getByRole("link", { name: "Why I Built Telaryn" }));
  expect(screen.getByRole("heading", { name: "Why I Built Telaryn" })).toBeInTheDocument();
  expect(document.documentElement.scrollTop).toBe(0);
  document.documentElement.scrollTop = 240;
  fireEvent.click(screen.getByRole("link", { name: returnLabel, exact: false }));
  expect(screen.getByRole("heading", { name: "From rough idea to working system." })).toBeInTheDocument();
  expect(document.documentElement.scrollTop).toBe(860);
});

test("a directly opened journal chapter returns to the top of the index", () => {
  renderRoute("/devlog/why-i-built-telaryn");
  document.documentElement.scrollTop = 420;
  fireEvent.click(screen.getByRole("link", { name: /Return to the journal/ }));
  expect(screen.getByRole("heading", { name: "From rough idea to working system." })).toBeInTheDocument();
  expect(document.documentElement.scrollTop).toBe(0);
});

test.each(["/about", "/about-jay", "/devlog", "/devlog/why-i-built-telaryn", "/getting-started", "/privacy", "/terms"])("offers back to top after scrolling on %s", (route) => {
  renderRoute(route);
  document.documentElement.scrollTop = 0;
  fireEvent.scroll(window);
  expect(screen.queryByRole("button", { name: "Back to top" })).not.toBeInTheDocument();
  document.documentElement.scrollTop = 650;
  fireEvent.scroll(window);
  const button = screen.getByRole("button", { name: "Back to top" });
  const scrollTo = vi.spyOn(window, "scrollTo").mockImplementation(() => {
    document.documentElement.scrollTop = 0;
    fireEvent.scroll(window);
  });
  try {
    fireEvent.click(button);
    expect(scrollTo).toHaveBeenCalledWith({ top: 0, behavior: "smooth" });
    expect(document.querySelector("#public-content") || document.querySelector("main")).toHaveFocus();
    expect(screen.queryByRole("button", { name: "Back to top" })).not.toBeInTheDocument();
  } finally {
    scrollTo.mockRestore();
  }
});

test("back to top respects reduced motion", () => {
  renderRoute("/devlog");
  vi.stubGlobal("matchMedia", vi.fn(() => ({ matches: true })));
  const scrollTo = vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  try {
    document.documentElement.scrollTop = 650;
    fireEvent.scroll(window);
    fireEvent.click(screen.getByRole("button", { name: "Back to top" }));
    expect(scrollTo).toHaveBeenCalledWith({ top: 0, behavior: "instant" });
  } finally {
    scrollTo.mockRestore();
    vi.unstubAllGlobals();
    document.documentElement.scrollTop = 0;
    fireEvent.scroll(window);
  }
});

test.each(["/", "/login", "/missing-page"])("does not offer back to top outside Explore pages on %s", (route) => {
  renderRoute(route);
  document.documentElement.scrollTop = 650;
  fireEvent.scroll(window);
  expect(screen.queryByRole("button", { name: "Back to top" })).not.toBeInTheDocument();
  document.documentElement.scrollTop = 0;
  fireEvent.scroll(window);
});
