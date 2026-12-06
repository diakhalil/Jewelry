import React from "react";

function renderInlineMarkdown(text) {
  return text.split(/(\*\*[^*]+\*\*|\*[^*]+\*)/g).map((part, index) => {
    if (part.startsWith("**") && part.endsWith("**")) {
      return <strong key={index}>{part.slice(2, -2)}</strong>;
    }
    if (part.startsWith("*") && part.endsWith("*")) {
      return <em key={index}>{part.slice(1, -1)}</em>;
    }
    return part;
  });
}

export default function FormattedAnswer({ content, className = "sc-chat-formatted" }) {
  const lines = String(content || "").replace(/\r/g, "").split("\n");
  const blocks = [];
  let index = 0;

  while (index < lines.length) {
    const line = lines[index].trim();
    if (!line) {
      index += 1;
      continue;
    }
    if (/^[-*_]{3,}$/.test(line)) {
      blocks.push(<hr key={`rule-${index}`} />);
      index += 1;
      continue;
    }

    const heading = line.match(/^(#{1,3})\s+(.+)$/);
    const boldHeading = line.match(/^\*\*(.+)\*\*:?$/);
    if (heading || boldHeading) {
      blocks.push(
        <h4 key={`heading-${index}`}>
          {renderInlineMarkdown(heading ? heading[2] : boldHeading[1].replace(/:$/, ""))}
        </h4>,
      );
      index += 1;
      continue;
    }

    const listItem = lines[index].match(/^(\s*)([-*]|\d+[.)])\s+(.+)$/);
    if (listItem) {
      const items = [];
      while (index < lines.length) {
        const match = lines[index].match(/^(\s*)([-*]|\d+[.)])\s+(.+)$/);
        if (!match) break;
        items.push(
          <li key={`item-${index}`} style={{ marginLeft: `${Math.min(match[1].length, 6) * 3}px` }}>
            {renderInlineMarkdown(match[3])}
          </li>,
        );
        index += 1;
      }
      blocks.push(<ul key={`list-${index}`}>{items}</ul>);
      continue;
    }

    const paragraph = [line];
    index += 1;
    while (index < lines.length && lines[index].trim()) {
      const next = lines[index].trim();
      if (/^(#{1,3})\s+/.test(next) || /^\*\*.+\*\*:?$/.test(next)
        || /^[-*_]{3,}$/.test(next) || /^\s*([-*]|\d+[.)])\s+/.test(lines[index])) break;
      paragraph.push(next);
      index += 1;
    }
    blocks.push(<p key={`paragraph-${index}`}>{renderInlineMarkdown(paragraph.join(" "))}</p>);
  }

  return <div className={className}>{blocks}</div>;
}
