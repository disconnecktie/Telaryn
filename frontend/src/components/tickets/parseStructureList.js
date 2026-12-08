// Parse pasted lists without treating punctuation inside normal prose as a
// delimiter. Newlines and spreadsheet tabs are safe, predictable boundaries.
export function parseStructureList(value) {
  const seen = new Set();
  return String(value)
    .split(/\r?\n|\t/)
    .map((item) => item
      .trim()
      .replace(/^(?:[-*•]+|\d+[.)]|\[[ xX]\])\s*/, "")
      .trim())
    .filter((item) => {
      if (!item) return false;
      const key = item.toLocaleLowerCase();
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
}

export function appendUniqueStructureItems(existing, incoming, getText) {
  const keys = new Set(existing.map((item) => getText(item).toLocaleLowerCase()));
  return incoming.filter((item) => {
    const key = item.toLocaleLowerCase();
    if (keys.has(key)) return false;
    keys.add(key);
    return true;
  });
}


// Explicit Markdown headings and Title: labels identify structured pairs.
// Plain lists retain their established one-line-per-item meaning.
export function parseSubtaskList(value) {
  const lines = String(value).replace(/\r\n?/g, "\n").split("\n");
  const heading = (line) => {
    const trimmed = line.trim();
    return trimmed.match(/^(?:[-*•]\s+|\d+[.)]\s+)?\*\*(.+?)\*\*\s*$/)?.[1]
      ?? trimmed.match(/^#{1,6}\s+(.+)$/)?.[1]
      ?? trimmed.match(/^Title:\s*(.+)$/i)?.[1]
      ?? null;
  };
  // Spreadsheet title/description rows use tabs, unlike criterion lists.
  let items = [];
  if (lines.some((line) => heading(line) !== null)) {
    let current = null;
    let description = [];
    const flush = () => {
      if (current !== null) items.push({ title: current.trim(), description: description.join("\n").trim() || null });
    };
    for (const line of lines) {
      const title = heading(line);
      if (title !== null) {
        flush();
        current = title;
        description = [];
      } else if (current !== null) {
        description.push(line.replace(/^\s*Description:\s*/i, ""));
      } else if (line.trim()) {
        items.push({ title: line.trim(), description: null });
      }
    }
    flush();
  } else {
    // Copied rendered Markdown may lose bold formatting. Recognize the
    // title / blank / description / blank sequence when unambiguous:
    // an even number of paragraphs, each title a single short line.
    const blocks = lines.join("\n").trim().split(/\n[ \t]*\n+/).map((x) => x.trim()).filter(Boolean);
    const paired = blocks.length >= 2 && blocks.length % 2 === 0
      && blocks.every((block, index) => index % 2 === 0
        ? !block.includes("\n") && !block.includes("\t") && block.length <= 200 && !/[.!?]$/.test(block) && !/^[-*•]|^\d+[.)]/.test(block)
        : !block.includes("\t") && /[.!?]$/.test(block));
    if (paired) {
      for (let i = 0; i < blocks.length; i += 2) items.push({ title: blocks[i], description: blocks[i + 1] });
    } else {
      items = parseStructureList(value).map((title) => ({ title, description: null }));
    }
  }
  const seen = new Set();
  return items.filter(({ title }) => {
    const key = title.toLocaleLowerCase();
    if (!title || seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}
