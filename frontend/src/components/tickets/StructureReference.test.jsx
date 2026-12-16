// Protects stable persisted references and honest unsaved-item presentation.
import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";

import StructureReference from "./StructureReference";

test("renders a copyable persisted nested-work reference", () => {
  render(
    <StructureReference
      prefix="ST"
      id={416}
      referenceNumber={5}
      ticketPublicId="TKT-AAAA-AAAA-AAAA"
      itemName="Subtask"
    />,
  );

  expect(
    screen.getByLabelText("Subtask reference TKT-AAAA-AAAA-AAAA-ST-005"),
  ).toHaveTextContent("ST-005");
});

test("does not invent a permanent reference for an unsaved item", () => {
  render(
    <StructureReference
      prefix="AC"
      id={null}
      itemName="Acceptance criterion"
    />,
  );

  expect(
    screen.getByLabelText(
      "New Acceptance criterion; a permanent reference will be assigned after save",
    ),
  ).toHaveTextContent("NEW");
  expect(screen.queryByText(/AC-/)).not.toBeInTheDocument();
});

test("never presents a database ID as a missing work reference", () => {
  render(<StructureReference prefix="AC" id={1660} itemName="Acceptance criterion" />);
  expect(screen.getByLabelText("Acceptance criterion reference unavailable")).toHaveTextContent("AC-???");
  expect(screen.queryByText("AC-1660")).not.toBeInTheDocument();
});
