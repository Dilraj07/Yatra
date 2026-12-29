import React from 'react';
import katex from 'katex';

/**
 * LatexText renders text with embedded LaTeX formulas ($...$ for inline, $$...$$ for block).
 * It also parses markdown bold (**text**) and line breaks cleanly.
 */
export default function LatexText({ text, className = '' }) {
  if (!text) return null;

  // Match $$...$$, \[...\], \(...\), or $...$
  const mathRegex = /(\$\$[\s\S]*?\$\$|\\\[[\s\S]*?\\\]|\\\([\s\S]*?\\\)|\$[^\$\n]+?\$)/g;

  const parts = [];
  let lastIndex = 0;
  let match;

  while ((match = mathRegex.exec(text)) !== null) {
    if (match.index > lastIndex) {
      parts.push({
        type: 'text',
        content: text.slice(lastIndex, match.index),
      });
    }

    const raw = match[0];
    if ((raw.startsWith('$$') && raw.endsWith('$$')) || (raw.startsWith('\\[') && raw.endsWith('\\]'))) {
      parts.push({
        type: 'block-math',
        content: raw.slice(2, -2).trim(),
      });
    } else if (raw.startsWith('\\(') && raw.endsWith('\\)')) {
      parts.push({
        type: 'inline-math',
        content: raw.slice(2, -2).trim(),
      });
    } else if (raw.startsWith('$') && raw.endsWith('$')) {
      parts.push({
        type: 'inline-math',
        content: raw.slice(1, -1).trim(),
      });
    }

    lastIndex = match.index + raw.length;
  }

  if (lastIndex < text.length) {
    parts.push({
      type: 'text',
      content: text.slice(lastIndex),
    });
  }

  const renderTextSegment = (str, keyPrefix) => {
    const tokenRegex = /(\*\*.*?\*\*|`[^`]+`)/g;
    const subParts = str.split(tokenRegex);

    return subParts.map((sub, i) => {
      if (sub.startsWith('**') && sub.endsWith('**') && sub.length > 4) {
        return (
          <strong key={`${keyPrefix}-${i}`} className="font-bold text-black">
            {sub.slice(2, -2)}
          </strong>
        );
      }
      if (sub.startsWith('`') && sub.endsWith('`') && sub.length > 2) {
        return (
          <code
            key={`${keyPrefix}-${i}`}
            className="px-1.5 py-0.5 rounded bg-black/5 border border-hairline font-mono text-[0.88em] text-black"
          >
            {sub.slice(1, -1)}
          </code>
        );
      }
      return <span key={`${keyPrefix}-${i}`}>{sub}</span>;
    });
  };

  return (
    <div className={`latex-container leading-relaxed text-black/90 ${className || 'text-xs'}`}>
      {parts.map((p, idx) => {
        if (p.type === 'block-math') {
          let html = '';
          try {
            html = katex.renderToString(p.content, {
              displayMode: true,
              throwOnError: false,
            });
          } catch (err) {
            html = `<span class="text-rose-600 font-mono">${p.content}</span>`;
          }
          return (
            <div
              key={idx}
              className="my-2 py-2 px-3 bg-white border border-hairline rounded-xl overflow-x-auto text-center"
              dangerouslySetInnerHTML={{ __html: html }}
            />
          );
        }

        if (p.type === 'inline-math') {
          let html = '';
          try {
            html = katex.renderToString(p.content, {
              displayMode: false,
              throwOnError: false,
            });
          } catch (err) {
            html = `<span class="text-rose-600 font-mono">${p.content}</span>`;
          }
          return (
            <span
              key={idx}
              className="inline-block px-1 align-baseline"
              dangerouslySetInnerHTML={{ __html: html }}
            />
          );
        }

        const lines = p.content.split('\n');
        return (
          <div key={idx} className="whitespace-pre-wrap">
            {lines.map((line, lIdx) => (
              <React.Fragment key={lIdx}>
                {renderTextSegment(line.replace(/^\s*[-*] /, '• '), `p-${idx}-${lIdx}`)}
                {lIdx < lines.length - 1 && <br />}
              </React.Fragment>
            ))}
          </div>
        );
      })}
    </div>
  );
}
