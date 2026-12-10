import type { ReactNode } from "react";

const INLINE_RE =
  /(\*\*`[^`]+`\*\*|\*\*[^*]+\*\*|`[^`]+`|\*[^*\n]+\*|\[[^\]]+\]\(https?:\/\/[^)\s]+\))/g;

function renderInline(text: string): ReactNode[] {
  const parts: ReactNode[] = [];
  let last = 0;
  let key = 0;
  for (const m of text.matchAll(INLINE_RE)) {
    const idx = m.index ?? 0;
    if (idx > last) parts.push(text.slice(last, idx));
    const tok = m[0];
    if (tok.startsWith("**`") && tok.endsWith("`**")) {
      parts.push(
        <strong key={key++} className="font-semibold">
          <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">{tok.slice(3, -3)}</code>
        </strong>,
      );
    } else if (tok.startsWith("**") && tok.endsWith("**")) {
      parts.push(<strong key={key++} className="font-semibold">{renderInline(tok.slice(2, -2))}</strong>);
    } else if (tok.startsWith("`") && tok.endsWith("`")) {
      parts.push(
        <code key={key++} className="rounded bg-muted px-1 py-0.5 font-mono text-xs">
          {tok.slice(1, -1)}
        </code>,
      );
    } else if (tok.startsWith("*") && tok.endsWith("*")) {
      parts.push(<em key={key++}>{tok.slice(1, -1)}</em>);
    } else if (tok.startsWith("[")) {
      const split = tok.indexOf("](");
      const label = tok.slice(1, split);
      const href = tok.slice(split + 2, -1);
      parts.push(
        <a
          key={key++}
          href={href}
          target="_blank"
          rel="noopener noreferrer"
          className="text-primary underline underline-offset-4"
        >
          {label}
        </a>,
      );
    }
    last = idx + tok.length;
  }
  if (last < text.length) parts.push(text.slice(last));
  return parts;
}

type ListItem = { indent: number; ordered: boolean; text: string };

const LIST_RE = /^(\s*)(?:([-*+])|(\d+)\.)\s+(.*)$/;
const HEADING_RE = /^(#{1,4})\s+(.*)$/;

function renderList(items: ListItem[], keyPrefix: string): ReactNode {
  if (items.length === 0) return null;
  const baseIndent = items[0]!.indent;
  const ordered = items[0]!.ordered;
  const nodes: ReactNode[] = [];
  let i = 0;
  while (i < items.length) {
    const item = items[i]!;
    const children: ListItem[] = [];
    let j = i + 1;
    while (j < items.length && items[j]!.indent > baseIndent) {
      children.push(items[j]!);
      j++;
    }
    nodes.push(
      <li key={`${keyPrefix}-${i}`} className="leading-relaxed">
        <span>{renderInline(item.text)}</span>
        {children.length > 0 && (
          <div className="mt-1">{renderList(children, `${keyPrefix}-${i}`)}</div>
        )}
      </li>,
    );
    i = j;
  }
  const Tag = ordered ? "ol" : "ul";
  const cls = ordered ? "list-decimal pl-5 space-y-1" : "list-disc pl-5 space-y-1";
  return <Tag key={keyPrefix} className={cls}>{nodes}</Tag>;
}

/**
 * Safe, zero-HTML-injection Markdown renderer for agent reports (headings, lists, code, inline).
 */
export function Markdown({ children, className = "" }: { children: string; className?: string }) {
  const lines = children.replace(/\r\n/g, "\n").split("\n");
  const blocks: ReactNode[] = [];
  let i = 0;
  let k = 0;

  while (i < lines.length) {
    const line = lines[i]!;

    // Blank line
    if (!line.trim()) {
      i++;
      continue;
    }

    // Fenced code block
    if (line.trimStart().startsWith("```")) {
      const codeLines: string[] = [];
      i++;
      while (i < lines.length && !lines[i]!.trimStart().startsWith("```")) {
        codeLines.push(lines[i]!);
        i++;
      }
      if (i < lines.length) i++;
      blocks.push(
        <pre
          key={k++}
          className="overflow-x-auto rounded-md border bg-muted/60 p-3 font-mono text-xs leading-relaxed"
        >
          <code>{codeLines.join("\n")}</code>
        </pre>,
      );
      continue;
    }

    // Horizontal rule
    if (/^\s*[-*_]{3,}\s*$/.test(line)) {
      blocks.push(<hr key={k++} className="my-2 border-border" />);
      i++;
      continue;
    }

    // Heading
    const hm = HEADING_RE.exec(line);
    if (hm) {
      const level = hm[1]!.length;
      const content = renderInline(hm[2]!.trim());
      const cls =
        level === 1
          ? "text-base font-semibold tracking-tight pt-1"
          : level === 2
            ? "text-sm font-semibold tracking-tight pt-1"
            : "text-sm font-medium pt-0.5";
      blocks.push(<h3 key={k++} className={cls}>{content}</h3>);
      i++;
      continue;
    }

    // Blockquote
    if (line.trimStart().startsWith("> ")) {
      const quoteLines: string[] = [];
      while (i < lines.length && lines[i]!.trimStart().startsWith("> ")) {
        quoteLines.push(lines[i]!.trimStart().slice(2));
        i++;
      }
      blocks.push(
        <blockquote key={k++} className="border-l-2 border-border pl-3 text-muted-foreground">
          {renderInline(quoteLines.join(" "))}
        </blockquote>,
      );
      continue;
    }

    // Bullet or numbered list (including nested sub-items)
    if (LIST_RE.test(line)) {
      const items: ListItem[] = [];
      while (i < lines.length) {
        const lm = LIST_RE.exec(lines[i]!);
        if (!lm) break;
        items.push({
          indent: lm[1]!.length,
          ordered: Boolean(lm[3]),
          text: lm[4]!,
        });
        i++;
      }
      blocks.push(renderList(items, `list-${k++}`));
      continue;
    }

    // Paragraph (consecutive plain lines)
    const para: string[] = [];
    while (
      i < lines.length &&
      lines[i]!.trim() !== "" &&
      !lines[i]!.trimStart().startsWith("```") &&
      !lines[i]!.trimStart().startsWith("> ") &&
      !HEADING_RE.test(lines[i]!) &&
      !LIST_RE.test(lines[i]!)
    ) {
      para.push(lines[i]!);
      i++;
    }
    blocks.push(
      <p key={k++} className="leading-relaxed">
        {renderInline(para.join(" "))}
      </p>,
    );
  }

  return (
    <div
      className={`grid gap-2.5 rounded-lg border bg-muted/20 p-4 text-sm text-foreground break-words ${className}`}
    >
      {blocks}
    </div>
  );
}
