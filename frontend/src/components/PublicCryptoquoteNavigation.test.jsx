import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, test, vi } from "vitest";
import PublicHeader from "./PublicHeader";
import PublicFooter from "./PublicFooter";

test("public header and footer link directly to the standalone puzzle", () => {
  render(<MemoryRouter><PublicHeader onSignIn={vi.fn()} /><PublicFooter /></MemoryRouter>);
  for (const name of ["Public navigation", "Public information"]) {
    const link = within(screen.getByRole("navigation", { name })).getByRole("link", { name: "Daily Cryptoquote" });
    expect(link).toHaveAttribute("href", "/cryptoquote/");
    const event = new MouseEvent("click", { bubbles: true, cancelable: true });
    // A React Router Link would prevent the default navigation.
    expect(link.dispatchEvent(event)).toBe(true);
  }
});
