// Keep bulk entry tolerant of common pasted list formats without changing text intent.
import { describe, expect, test } from "vitest";

import { appendUniqueStructureItems, parseStructureList, parseSubtaskList } from "./parseStructureList";

describe("parseStructureList", () => {
  test("turns pasted lines into clean, unique items", () => {
    expect(parseStructureList(`
      - First criterion
      2. Second criterion, including a comma
      [x] Third criterion
      first criterion
    `)).toEqual([
      "First criterion",
      "Second criterion, including a comma",
      "Third criterion",
    ]);
  });

  test("accepts spreadsheet tabs as item boundaries", () => {
    expect(parseStructureList("First\tSecond\tThird")).toEqual([
      "First",
      "Second",
      "Third",
    ]);
  });
});

describe("appendUniqueStructureItems", () => {
  test("omits items already present in the draft", () => {
    const existing = [{ title: "Already there" }];
    expect(appendUniqueStructureItems(
      existing,
      ["already there", "New item"],
      (item) => item.title,
    )).toEqual(["New item"]);
  });
});

describe("parseSubtaskList", () => {
  test("preserves headings and multiline descriptions from Markdown", () => {
    expect(parseSubtaskList("**First task**\n\nFirst paragraph.\n\nSecond paragraph.\n\n**Next task**\n\nNext description.")).toEqual([
      { title: "First task", description: "First paragraph.\n\nSecond paragraph." },
      { title: "Next task", description: "Next description." },
    ]);
  });
  test("recognizes rendered title and description pairs", () => {
    expect(parseSubtaskList("Define contextual hint strategy\n\nEstablish hint categories.\n\nImplement contextual hint engine\n\nDevelop deterministic analysis.")).toEqual([
      { title: "Define contextual hint strategy", description: "Establish hint categories." },
      { title: "Implement contextual hint engine", description: "Develop deterministic analysis." },
    ]);
  });
  test("keeps ordinary lists and tabs backward compatible", () => {
    expect(parseSubtaskList("- First\n- Second\nfirst\tThird")).toEqual([
      { title: "First", description: null }, { title: "Second", description: null }, { title: "Third", description: null },
    ]);
  });
  test("supports explicit labels and preserves overlong descriptions", () => {
    const description = "x".repeat(350);
    expect(parseSubtaskList("Title: First\nDescription: " + description + "\nTitle: Second")).toEqual([
      { title: "First", description }, { title: "Second", description: null },
    ]);
  });
});
