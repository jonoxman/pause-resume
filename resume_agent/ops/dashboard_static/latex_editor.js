(function () {
  "use strict";

  const ESCAPE_MAP = {
    "\\": "\\textbackslash{}",
    "{": "\\{",
    "}": "\\}",
    "%": "\\%",
    "&": "\\&",
    "_": "\\_",
    "#": "\\#",
    "$": "\\$",
    "~": "\\textasciitilde{}",
    "^": "\\textasciicircum{}",
  };

  const INLINE_CMD_TAGS = {
    textbf: { tag: "STRONG" },
    textit: { tag: "EM" },
    emph: { tag: "EM", cmd: "emph" },
    underline: { tag: "U" },
    texttt: { tag: "CODE" },
    textsuperscript: { tag: "SUP" },
    textsubscript: { tag: "SUB" },
    textsc: { tag: "SPAN", className: "le-sc", cmd: "textsc" },
  };

  const SINGLE_CHAR_UNESCAPE = {
    "%": "%",
    "&": "&",
    "_": "_",
    "#": "#",
    "$": "$",
    "{": "{",
    "}": "}",
  };

  const FORMAT_SELECTOR = "strong, b, em, i, u, code, sup, sub, a, span.le-sc";

  function escapeLatexText(str) {
    return String(str == null ? "" : str).replace(/[\\{}%&_#$~^]/g, (ch) => ESCAPE_MAP[ch]);
  }

  function isSafeHref(url) {
    const trimmed = String(url || "").trim();
    if (!trimmed) return false;
    const lower = trimmed.toLowerCase();
    if (lower.startsWith("javascript:") || lower.startsWith("data:") || lower.startsWith("vbscript:")) {
      return false;
    }
    return true;
  }

  function createRawTokenEl(rawText, isComment) {
    const span = document.createElement("span");
    span.className = isComment ? "le-latex-raw le-latex-comment" : "le-latex-raw";
    span.setAttribute("contenteditable", "false");
    span.dataset.latexRaw = rawText;
    span.textContent = rawText;
    return span;
  }

  /**
   * Read balanced `{ ... }` starting at `idx` where `str[idx] === '{'`.
   * Returns `{ content, nextIdx }` or `null` if unbalanced.
   */
  function readBalancedBraces(str, idx) {
    if (str[idx] !== "{") return null;
    let depth = 0;
    let i = idx;
    while (i < str.length) {
      const ch = str[i];
      if (ch === "\\") {
        i += 2;
        continue;
      }
      if (ch === "{") {
        depth += 1;
      } else if (ch === "}") {
        depth -= 1;
        if (depth === 0) {
          return { content: str.slice(idx + 1, i), nextIdx: i + 1 };
        }
      }
      i += 1;
    }
    return null;
  }

  /**
   * Read balanced `[ ... ]` starting at `idx` where `str[idx] === '['`.
   */
  function readBalancedBrackets(str, idx) {
    if (str[idx] !== "[") return null;
    let depth = 0;
    let i = idx;
    while (i < str.length) {
      const ch = str[i];
      if (ch === "\\") {
        i += 2;
        continue;
      }
      if (ch === "[") {
        depth += 1;
      } else if (ch === "]") {
        depth -= 1;
        if (depth === 0) {
          return { content: str.slice(idx + 1, i), nextIdx: i + 1 };
        }
      }
      i += 1;
    }
    return null;
  }

  function skipHorizontalSpace(str, idx) {
    let i = idx;
    while (i < str.length && (str[i] === " " || str[i] === "\t")) {
      i += 1;
    }
    return i;
  }

  function appendText(parent, buf) {
    if (!buf) return;
    parent.appendChild(document.createTextNode(buf));
  }

  /**
   * Recursive-descent LaTeX-to-DOM parser preserving formatting & opaque raw LaTeX tokens.
   */
  function parseLatexInto(str, parent, opts) {
    const isDocument = Boolean(opts && opts.isDocument);
    const allowLists = Boolean(opts && opts.allowLists);
    let i = 0;
    let textBuf = "";

    const flushText = () => {
      if (textBuf) {
        appendText(parent, textBuf);
        textBuf = "";
      }
    };

    while (i < str.length) {
      const ch = str[i];

      // Document comments (% to end of line)
      if (isDocument && ch === "%") {
        flushText();
        const nl = str.indexOf("\n", i);
        const end = nl === -1 ? str.length : nl;
        parent.appendChild(createRawTokenEl(str.slice(i, end), true));
        i = end;
        continue;
      }

      // Unescaped $...$ inline math
      if (ch === "$") {
        let j = i + 1;
        let foundEnd = -1;
        while (j < str.length) {
          if (str[j] === "\\") {
            j += 2;
            continue;
          }
          if (str[j] === "\n") break;
          if (str[j] === "$") {
            foundEnd = j;
            break;
          }
          j += 1;
        }
        if (foundEnd !== -1 && foundEnd > i + 1) {
          flushText();
          parent.appendChild(createRawTokenEl(str.slice(i, foundEnd + 1), false));
          i = foundEnd + 1;
          continue;
        }
        textBuf += ch;
        i += 1;
        continue;
      }

      // Unescaped ~ (LaTeX tie) preserved as raw token; \textasciitilde{} yields literal '~'
      if (ch === "~") {
        flushText();
        parent.appendChild(createRawTokenEl("~", false));
        i += 1;
        continue;
      }

      // Standalone brace group { ... }
      if (ch === "{") {
        const grp = readBalancedBraces(str, i);
        if (grp) {
          flushText();
          parent.appendChild(createRawTokenEl(str.slice(i, grp.nextIdx), false));
          i = grp.nextIdx;
          continue;
        }
        textBuf += ch;
        i += 1;
        continue;
      }

      // Backslash command / escape
      if (ch === "\\") {
        if (i + 1 >= str.length) {
          textBuf += "\\";
          i += 1;
          continue;
        }
        const nextCh = str[i + 1];

        // Escaped single char punctuation
        if (Object.prototype.hasOwnProperty.call(SINGLE_CHAR_UNESCAPE, nextCh)) {
          textBuf += SINGLE_CHAR_UNESCAPE[nextCh];
          i += 2;
          continue;
        }

        // Line break \\ or \\[2mm]
        if (nextCh === "\\") {
          flushText();
          let end = i + 2;
          if (str[end] === "[") {
            const br = readBalancedBrackets(str, end);
            if (br) end = br.nextIdx;
          }
          parent.appendChild(createRawTokenEl(str.slice(i, end), false));
          i = end;
          continue;
        }

        // Inline math \( ... \)
        if (nextCh === "(") {
          let j = i + 2;
          let endParen = -1;
          while (j < str.length - 1) {
            if (str[j] === "\\" && str[j + 1] === ")") {
              endParen = j + 2;
              break;
            }
            j += 1;
          }
          if (endParen !== -1) {
            flushText();
            parent.appendChild(createRawTokenEl(str.slice(i, endParen), false));
            i = endParen;
            continue;
          }
        }

        // Escaped space '\ '
        if (nextCh === " ") {
          flushText();
          parent.appendChild(createRawTokenEl("\\ ", false));
          i += 2;
          continue;
        }

        // Control word \[a-zA-Z]+\*?
        const cmdMatch = str.slice(i + 1).match(/^([a-zA-Z]+)(\*?)/);
        if (cmdMatch) {
          const cmd = cmdMatch[1];
          const star = cmdMatch[2] || "";
          const afterCmd = i + 1 + cmd.length + star.length;

          // Text escape macros
          if (!star && (cmd === "textasciitilde" || cmd === "textasciicircum" || cmd === "textbackslash")) {
            const charOut = cmd === "textasciitilde" ? "~" : cmd === "textasciicircum" ? "^" : "\\";
            textBuf += charOut;
            if (str.slice(afterCmd, afterCmd + 2) === "{}") {
              i = afterCmd + 2;
            } else if (str[afterCmd] === " ") {
              i = afterCmd + 1;
            } else {
              i = afterCmd;
            }
            continue;
          }

          // Known inline formatting commands
          if (!star && Object.prototype.hasOwnProperty.call(INLINE_CMD_TAGS, cmd)) {
            const argStart = skipHorizontalSpace(str, afterCmd);
            if (str[argStart] === "{") {
              const grp = readBalancedBraces(str, argStart);
              if (grp) {
                flushText();
                const spec = INLINE_CMD_TAGS[cmd];
                const el = document.createElement(spec.tag);
                if (spec.className) el.className = spec.className;
                if (spec.cmd) el.dataset.latexCmd = spec.cmd;
                parseLatexInto(grp.content, el, opts);
                parent.appendChild(el);
                i = grp.nextIdx;
                continue;
              }
            }
          }

          // \href{url}{label}
          if (!star && cmd === "href") {
            const urlStart = skipHorizontalSpace(str, afterCmd);
            const urlGrp = str[urlStart] === "{" ? readBalancedBraces(str, urlStart) : null;
            if (urlGrp) {
              const lblStart = skipHorizontalSpace(str, urlGrp.nextIdx);
              const lblGrp = str[lblStart] === "{" ? readBalancedBraces(str, lblStart) : null;
              if (lblGrp) {
                flushText();
                const a = document.createElement("a");
                const rawUrl = urlGrp.content;
                a.dataset.latexHref = rawUrl;
                a.setAttribute("href", isSafeHref(rawUrl) ? rawUrl : "#");
                a.setAttribute("rel", "noopener noreferrer");
                parseLatexInto(lblGrp.content, a, opts);
                parent.appendChild(a);
                i = lblGrp.nextIdx;
                continue;
              }
            }
          }

          // \begin{itemize} / \begin{enumerate} in list-capable multiline fields
          if (allowLists && !star && cmd === "begin") {
            const envGrp = str[afterCmd] === "{" ? readBalancedBraces(str, afterCmd) : null;
            if (envGrp && (envGrp.content === "itemize" || envGrp.content === "enumerate")) {
              const endToken = `\\end{${envGrp.content}}`;
              const endIdx = str.indexOf(endToken, envGrp.nextIdx);
              if (endIdx !== -1) {
                flushText();
                const body = str.slice(envGrp.nextIdx, endIdx);
                const listEl = document.createElement(envGrp.content === "itemize" ? "ul" : "ol");
                listEl.className = "le-rich-list";
                const rawItems = body.split(/\\item(?:\s+|(?=[\\{]))/);
                for (let k = 1; k < rawItems.length; k += 1) {
                  const li = document.createElement("li");
                  parseLatexInto(rawItems[k].trim(), li, opts);
                  listEl.appendChild(li);
                }
                if (listEl.children.length > 0) {
                  parent.appendChild(listEl);
                  i = endIdx + endToken.length;
                  continue;
                }
              }
            }
          }

          // Preserve \begin{env}...\end{env} or unknown commands + immediate args verbatim
          if (!star && cmd === "begin") {
            const envGrp = str[afterCmd] === "{" ? readBalancedBraces(str, afterCmd) : null;
            if (envGrp) {
              const endToken = `\\end{${envGrp.content}}`;
              const endIdx = str.indexOf(endToken, envGrp.nextIdx);
              if (endIdx !== -1) {
                flushText();
                parent.appendChild(createRawTokenEl(str.slice(i, endIdx + endToken.length), false));
                i = endIdx + endToken.length;
                continue;
              }
            }
          }

          let end = afterCmd;
          while (end < str.length) {
            if (str[end] === "[") {
              const br = readBalancedBrackets(str, end);
              if (!br) break;
              end = br.nextIdx;
            } else if (str[end] === "{") {
              const gr = readBalancedBraces(str, end);
              if (!gr) break;
              end = gr.nextIdx;
            } else {
              break;
            }
          }
          flushText();
          parent.appendChild(createRawTokenEl(str.slice(i, end), false));
          i = end;
          continue;
        }

        // Other escaped punctuation like \, \! \; \-
        flushText();
        parent.appendChild(createRawTokenEl(str.slice(i, i + 2), false));
        i += 2;
        continue;
      }

      // Plain character
      textBuf += ch;
      i += 1;
    }

    flushText();
  }

  function latexToFragment(latex, opts) {
    const frag = document.createDocumentFragment();
    const text = String(latex == null ? "" : latex);
    const bulletMode = (opts && opts.bulletMode) || "none";

    if (bulletMode === "notes") {
      const ul = document.createElement("ul");
      ul.className = "le-note-list";
      const lines = text ? text.split(/\r?\n/) : [""];
      const nonEmpty = lines.length > 1 ? lines.filter((l) => l.length > 0) : lines;
      const finalLines = nonEmpty.length ? nonEmpty : [""];
      for (const line of finalLines) {
        const li = document.createElement("li");
        li.className = "le-note-item";
        if (line) {
          parseLatexInto(line, li, opts);
        } else {
          li.appendChild(document.createElement("br"));
        }
        ul.appendChild(li);
      }
      frag.appendChild(ul);
      return frag;
    }

    parseLatexInto(text, frag, opts);
    return frag;
  }

  function latexToHtml(latex, opts) {
    const box = document.createElement("div");
    box.appendChild(latexToFragment(latex, opts));
    return box.innerHTML;
  }

  function serializeChildren(node, opts) {
    let out = "";
    const children = node.childNodes;
    for (let idx = 0; idx < children.length; idx += 1) {
      out += serializeNode(children[idx], opts);
    }
    return out;
  }

  function serializeNode(node, opts) {
    if (!node) return "";
    if (node.nodeType === Node.TEXT_NODE) {
      const clean = (node.nodeValue || "").replace(/\u200B/g, "").replace(/\u00A0/g, " ");
      return escapeLatexText(clean);
    }
    if (node.nodeType !== Node.ELEMENT_NODE) return "";

    if (node.classList.contains("le-latex-raw")) {
      return node.dataset.latexRaw || node.textContent || "";
    }

    const tag = node.tagName;
    if (tag === "BR") {
      return opts && opts.preserveBr ? "\n" : "";
    }

    const inner = serializeChildren(node, opts);

    if (tag === "STRONG" || tag === "B") {
      return inner ? `\\textbf{${inner}}` : "";
    }
    if (tag === "EM" || tag === "I") {
      if (!inner) return "";
      const cmd = node.dataset.latexCmd === "emph" ? "emph" : "textit";
      return `\\${cmd}{${inner}}`;
    }
    if (tag === "U") {
      return inner ? `\\underline{${inner}}` : "";
    }
    if (tag === "CODE") {
      return inner ? `\\texttt{${inner}}` : "";
    }
    if (tag === "SUP") {
      return inner ? `\\textsuperscript{${inner}}` : "";
    }
    if (tag === "SUB") {
      return inner ? `\\textsubscript{${inner}}` : "";
    }
    if (tag === "SPAN" && node.classList.contains("le-sc")) {
      return inner ? `\\textsc{${inner}}` : "";
    }
    if (tag === "A") {
      const url = (node.dataset.latexHref || node.getAttribute("href") || "").trim();
      if (!inner && !url) return "";
      if (!url || url === "#") return inner;
      return `\\href{${url}}{${inner || escapeLatexText(url)}}`;
    }
    if (tag === "UL" || tag === "OL") {
      const env = tag === "UL" ? "itemize" : "enumerate";
      const items = [];
      for (const child of node.children) {
        if (child.tagName === "LI") {
          const itemTxt = serializeChildren(child, opts).trim();
          if (itemTxt) items.push(`  \\item ${itemTxt}`);
        }
      }
      if (!items.length) return "";
      return `\\begin{${env}}\n${items.join("\n")}\n\\end{${env}}`;
    }
    if (tag === "DIV" || tag === "P" || tag === "LI") {
      return inner;
    }
    return inner;
  }

  function domToLatex(rootEl, opts) {
    if (!rootEl) return "";
    const bulletMode = (opts && opts.bulletMode) || "none";
    if (bulletMode === "notes") {
      const lines = [];
      const listEl = rootEl.querySelector("ul.le-note-list, ul, ol");
      if (listEl) {
        for (const li of listEl.children) {
          const line = serializeChildren(li, { preserveBr: false }).trim();
          if (line) lines.push(line);
        }
      } else {
        for (const child of rootEl.childNodes) {
          const line = serializeNode(child, { preserveBr: true }).trim();
          if (line) lines.push(line);
        }
      }
      return lines.join("\n");
    }

    if (opts && opts.multiline) {
      const parts = [];
      let inlineAcc = "";
      for (const child of rootEl.childNodes) {
        if (
          child.nodeType === Node.ELEMENT_NODE &&
          (child.tagName === "DIV" || child.tagName === "P")
        ) {
          if (inlineAcc) {
            parts.push(inlineAcc);
            inlineAcc = "";
          }
          parts.push(serializeChildren(child, { preserveBr: true }));
        } else if (
          child.nodeType === Node.ELEMENT_NODE &&
          (child.tagName === "UL" || child.tagName === "OL")
        ) {
          if (inlineAcc) {
            parts.push(inlineAcc);
            inlineAcc = "";
          }
          const listTex = serializeNode(child, { preserveBr: false });
          if (listTex) parts.push(listTex);
        } else {
          inlineAcc += serializeNode(child, { preserveBr: true });
        }
      }
      if (inlineAcc) parts.push(inlineAcc);
      return parts.join("\n");
    }

    return serializeChildren(rootEl, { preserveBr: false });
  }

  function toPlainText(latex) {
    const tmp = document.createElement("div");
    tmp.appendChild(latexToFragment(latex || "", {}));
    return (tmp.textContent || "").replace(/\s+/g, " ").trim();
  }

  // --- Selection & Inline Formatting Helpers ---

  function matchesCmd(el, cmd) {
    if (!el || el.nodeType !== Node.ELEMENT_NODE) return false;
    const tag = el.tagName;
    if (cmd === "bold") return tag === "STRONG" || tag === "B";
    if (cmd === "italic") return tag === "EM" || tag === "I";
    if (cmd === "underline") return tag === "U";
    if (cmd === "code") return tag === "CODE";
    if (cmd === "sup") return tag === "SUP";
    if (cmd === "sub") return tag === "SUB";
    if (cmd === "sc") return tag === "SPAN" && el.classList.contains("le-sc");
    if (cmd === "link") return tag === "A";
    return false;
  }

  function createCmdElement(cmd, linkUrl) {
    if (cmd === "bold") return document.createElement("strong");
    if (cmd === "italic") return document.createElement("em");
    if (cmd === "underline") return document.createElement("u");
    if (cmd === "code") return document.createElement("code");
    if (cmd === "sup") return document.createElement("sup");
    if (cmd === "sub") return document.createElement("sub");
    if (cmd === "sc") {
      const sp = document.createElement("span");
      sp.className = "le-sc";
      return sp;
    }
    if (cmd === "link") {
      const a = document.createElement("a");
      a.dataset.latexHref = linkUrl || "";
      a.setAttribute("href", isSafeHref(linkUrl) ? linkUrl : "#");
      a.setAttribute("rel", "noopener noreferrer");
      return a;
    }
    return document.createElement("span");
  }

  function findAncestorMatch(node, rootEl, cmd) {
    let cur = node && node.nodeType === Node.TEXT_NODE ? node.parentElement : node;
    while (cur && cur !== rootEl) {
      if (matchesCmd(cur, cmd)) return cur;
      cur = cur.parentElement;
    }
    return null;
  }

  function unwrapElement(el) {
    const parent = el.parentNode;
    if (!parent) return;
    while (el.firstChild) {
      parent.insertBefore(el.firstChild, el);
    }
    parent.removeChild(el);
  }

  function unwrapMatchingInTree(root, cmd) {
    const nodes = Array.from(root.querySelectorAll("*"));
    for (const node of nodes) {
      if (cmd === "all") {
        if (node.matches(FORMAT_SELECTOR)) unwrapElement(node);
      } else if (matchesCmd(node, cmd)) {
        unwrapElement(node);
      }
    }
  }

  function removeEmptyFormattingNodes(rootEl) {
    const nodes = Array.from(rootEl.querySelectorAll(FORMAT_SELECTOR));
    for (const node of nodes) {
      const hasRaw = Boolean(node.querySelector(".le-latex-raw"));
      const txt = (node.textContent || "").replace(/\u200B/g, "");
      if (!hasRaw && !txt) {
        if (node.textContent === "\u200B") continue;
        unwrapElement(node);
      }
    }
  }

  function mergeAdjacentSameTags(rootEl) {
    const mergeIn = (parent) => {
      let cur = parent.firstChild;
      while (cur) {
        if (cur.nodeType === Node.ELEMENT_NODE && !cur.classList.contains("le-latex-raw")) {
          mergeIn(cur);
          const next = cur.nextSibling;
          if (
            next &&
            next.nodeType === Node.ELEMENT_NODE &&
            cur.tagName === next.tagName &&
            cur.className === next.className &&
            (cur.dataset.latexCmd || "") === (next.dataset.latexCmd || "") &&
            (cur.dataset.latexHref || "") === (next.dataset.latexHref || "") &&
            cur.matches(FORMAT_SELECTOR)
          ) {
            while (next.firstChild) {
              cur.appendChild(next.firstChild);
            }
            parent.removeChild(next);
            continue;
          }
        }
        cur = cur.nextSibling;
      }
    };
    mergeIn(rootEl);
    rootEl.normalize();
  }

  function getRangeTextNodes(range) {
    const walker = document.createTreeWalker(
      range.commonAncestorContainer.nodeType === Node.TEXT_NODE
        ? range.commonAncestorContainer.parentNode
        : range.commonAncestorContainer,
      NodeFilter.SHOW_TEXT,
      null
    );
    const out = [];
    let n;
    while ((n = walker.nextNode())) {
      if (range.startContainer === n && range.startOffset >= (n.nodeValue || "").length) continue;
      if (range.endContainer === n && range.endOffset <= 0) continue;
      if (range.intersectsNode(n) && (n.nodeValue || "").replace(/\u200B/g, "").length > 0) {
        out.push(n);
      }
    }
    return out;
  }

  function wrapInlineNodes(parent, cmd) {
    const children = Array.from(parent.childNodes);
    const blockTags = new Set(["LI", "DIV", "P", "UL", "OL"]);
    const hasBlock = children.some((c) => c.nodeType === Node.ELEMENT_NODE && blockTags.has(c.tagName));
    if (hasBlock) {
      for (const child of children) {
        if (child.nodeType === Node.ELEMENT_NODE && blockTags.has(child.tagName)) {
          if (child.tagName === "UL" || child.tagName === "OL") {
            for (const li of child.children) {
              wrapInlineNodes(li, cmd);
            }
          } else {
            wrapInlineNodes(child, cmd);
          }
        }
      }
      return;
    }
    const wrapper = createCmdElement(cmd);
    while (parent.firstChild) {
      wrapper.appendChild(parent.firstChild);
    }
    parent.appendChild(wrapper);
  }

  function getSelectionInside(richEl) {
    const sel = window.getSelection();
    if (!sel || sel.rangeCount === 0) return null;
    const range = sel.getRangeAt(0);
    if (!richEl.contains(range.commonAncestorContainer)) return null;
    return { sel, range };
  }

  function hasMeaningfulContent(frag) {
    if (!frag) return false;
    if ((frag.textContent || "").replace(/\u200B/g, "").length > 0) return true;
    return Boolean(frag.querySelector && frag.querySelector(".le-latex-raw"));
  }

  function splitAncestorsAroundMarkers(markerStart, markerEnd, richEl, cmd) {
    const isTarget = (el) =>
      cmd === "all" ? Boolean(el.matches && el.matches(FORMAT_SELECTOR)) : matchesCmd(el, cmd);

    while (true) {
      let anc = markerStart.parentElement;
      let targetAnc = null;
      while (anc && anc !== richEl) {
        if (isTarget(anc) && anc.contains(markerEnd)) {
          targetAnc = anc;
          break;
        }
        anc = anc.parentElement;
      }
      if (!targetAnc) break;

      const beforeRange = document.createRange();
      beforeRange.setStart(targetAnc, 0);
      beforeRange.setEndBefore(markerStart);
      const beforeFrag = beforeRange.extractContents();

      const afterRange = document.createRange();
      afterRange.setStartAfter(markerEnd);
      afterRange.setEnd(targetAnc, targetAnc.childNodes.length);
      const afterFrag = afterRange.extractContents();

      const midRange = document.createRange();
      midRange.setStartBefore(markerStart);
      midRange.setEndAfter(markerEnd);
      const midFrag = midRange.extractContents();

      const parent = targetAnc.parentNode;
      if (hasMeaningfulContent(beforeFrag)) {
        const leftClone = targetAnc.cloneNode(false);
        leftClone.appendChild(beforeFrag);
        parent.insertBefore(leftClone, targetAnc);
      }
      parent.insertBefore(midFrag, targetAnc);
      if (hasMeaningfulContent(afterFrag)) {
        const rightClone = targetAnc.cloneNode(false);
        rightClone.appendChild(afterFrag);
        parent.insertBefore(rightClone, targetAnc);
      }
      parent.removeChild(targetAnc);
    }
  }

  function applyFormatCommand(richEl, cmd) {
    const info = getSelectionInside(richEl);
    if (!info) {
      richEl.focus();
      return false;
    }
    const { sel, range } = info;

    if (cmd === "clear") {
      if (range.collapsed) {
        let cur = range.startContainer.nodeType === Node.TEXT_NODE
          ? range.startContainer.parentElement
          : range.startContainer;
        let unwrappedAny = false;
        while (cur && cur !== richEl) {
          const parent = cur.parentElement;
          if (cur.matches && cur.matches(FORMAT_SELECTOR)) {
            unwrapElement(cur);
            unwrappedAny = true;
          }
          cur = parent;
        }
        if (unwrappedAny) {
          richEl.normalize();
        }
        return unwrappedAny;
      }
      const frag = range.extractContents();
      unwrapMatchingInTree(frag, "all");
      const markerStart = document.createTextNode("\u200B");
      const markerEnd = document.createTextNode("\u200B");
      const wrapperFrag = document.createDocumentFragment();
      wrapperFrag.appendChild(markerStart);
      wrapperFrag.appendChild(frag);
      wrapperFrag.appendChild(markerEnd);
      range.insertNode(wrapperFrag);
      splitAncestorsAroundMarkers(markerStart, markerEnd, richEl, "all");

      const nextRange = document.createRange();
      nextRange.setStartAfter(markerStart);
      nextRange.setEndBefore(markerEnd);
      sel.removeAllRanges();
      sel.addRange(nextRange);

      if (markerStart.parentNode) markerStart.parentNode.removeChild(markerStart);
      if (markerEnd.parentNode) markerEnd.parentNode.removeChild(markerEnd);
      removeEmptyFormattingNodes(richEl);
      mergeAdjacentSameTags(richEl);
      return true;
    }

    if (range.collapsed) {
      const existing = findAncestorMatch(range.startContainer, richEl, cmd);
      if (existing) {
        // Exit formatting tag cleanly
        const afterRange = document.createRange();
        afterRange.setStart(range.startContainer, range.startOffset);
        afterRange.setEnd(existing, existing.childNodes.length);
        const tail = afterRange.extractContents();
        const hasTailText = (tail.textContent || "").replace(/\u200B/g, "").length > 0 || Boolean(tail.querySelector(".le-latex-raw"));
        const zwsp = document.createTextNode("\u200B");
        if (hasTailText) {
          const cloneWrap = existing.cloneNode(false);
          cloneWrap.appendChild(tail);
          existing.parentNode.insertBefore(cloneWrap, existing.nextSibling);
          existing.parentNode.insertBefore(zwsp, cloneWrap);
        } else {
          existing.parentNode.insertBefore(zwsp, existing.nextSibling);
        }
        removeEmptyFormattingNodes(richEl);
        const r = document.createRange();
        r.setStart(zwsp, 1);
        r.collapse(true);
        sel.removeAllRanges();
        sel.addRange(r);
        return true;
      }
      if (cmd === "sup") {
        const subAnc = findAncestorMatch(range.startContainer, richEl, "sub");
        if (subAnc) unwrapElement(subAnc);
      } else if (cmd === "sub") {
        const supAnc = findAncestorMatch(range.startContainer, richEl, "sup");
        if (supAnc) unwrapElement(supAnc);
      }
      const el = createCmdElement(cmd);
      const zwsp = document.createTextNode("\u200B");
      el.appendChild(zwsp);
      range.insertNode(el);
      const r = document.createRange();
      r.setStart(zwsp, 1);
      r.collapse(true);
      sel.removeAllRanges();
      sel.addRange(r);
      return true;
    }

    // Non-collapsed selection
    const txtNodes = getRangeTextNodes(range);
    const allFormatted =
      txtNodes.length > 0 &&
      txtNodes.every((tn) => Boolean(findAncestorMatch(tn, richEl, cmd)));

    const frag = range.extractContents();

    if (allFormatted) {
      unwrapMatchingInTree(frag, cmd);
    } else {
      unwrapMatchingInTree(frag, cmd);
      if (cmd === "sup") unwrapMatchingInTree(frag, "sub");
      if (cmd === "sub") unwrapMatchingInTree(frag, "sup");
      wrapInlineNodes(frag, cmd);
    }

    const markerStart = document.createTextNode("\u200B");
    const markerEnd = document.createTextNode("\u200B");
    const wrapperFrag = document.createDocumentFragment();
    wrapperFrag.appendChild(markerStart);
    wrapperFrag.appendChild(frag);
    wrapperFrag.appendChild(markerEnd);
    range.insertNode(wrapperFrag);

    splitAncestorsAroundMarkers(markerStart, markerEnd, richEl, cmd);
    if (!allFormatted) {
      if (cmd === "sup") splitAncestorsAroundMarkers(markerStart, markerEnd, richEl, "sub");
      if (cmd === "sub") splitAncestorsAroundMarkers(markerStart, markerEnd, richEl, "sup");
    }

    const nextRange = document.createRange();
    nextRange.setStartAfter(markerStart);
    nextRange.setEndBefore(markerEnd);
    sel.removeAllRanges();
    sel.addRange(nextRange);

    if (markerStart.parentNode) markerStart.parentNode.removeChild(markerStart);
    if (markerEnd.parentNode) markerEnd.parentNode.removeChild(markerEnd);

    removeEmptyFormattingNodes(richEl);
    mergeAdjacentSameTags(richEl);
    return true;
  }

  function sanitizePastedHtml(htmlStr, plainText, opts) {
    const parser = new DOMParser();
    const doc = parser.parseFromString(htmlStr || "", "text/html");
    const outFrag = document.createDocumentFragment();
    const singleLine = Boolean(opts && (opts.inline || opts.bulletMode === "single"));

    const walk = (srcNode, destParent) => {
      for (const child of srcNode.childNodes) {
        if (child.nodeType === Node.TEXT_NODE) {
          let txt = child.nodeValue || "";
          if (singleLine) {
            txt = txt.replace(/\r?\n+/g, " ");
          }
          destParent.appendChild(document.createTextNode(txt));
        } else if (child.nodeType === Node.ELEMENT_NODE) {
          const t = child.tagName;
          let targetEl = null;
          if (t === "STRONG" || t === "B") targetEl = document.createElement("strong");
          else if (t === "EM" || t === "I") targetEl = document.createElement("em");
          else if (t === "U") targetEl = document.createElement("u");
          else if (t === "CODE") targetEl = document.createElement("code");
          else if (t === "SUP") targetEl = document.createElement("sup");
          else if (t === "SUB") targetEl = document.createElement("sub");
          else if (t === "SPAN" && child.classList.contains("le-sc")) {
            targetEl = document.createElement("span");
            targetEl.className = "le-sc";
          } else if (t === "A") {
            const href = child.getAttribute("href") || "";
            if (isSafeHref(href)) {
              targetEl = createCmdElement("link", href);
            }
          }

          if (targetEl) {
            walk(child, targetEl);
            destParent.appendChild(targetEl);
          } else {
            walk(child, destParent);
            if (!singleLine && (t === "P" || t === "DIV" || t === "LI" || t === "BR")) {
              destParent.appendChild(document.createTextNode(" "));
            }
          }
        }
      }
    };

    if (htmlStr && /<(strong|b|em|i|u|code|sup|sub|a|span)\b/i.test(htmlStr)) {
      walk(doc.body, outFrag);
      if ((outFrag.textContent || "").trim()) {
        return outFrag;
      }
    }

    let cleanPlain = String(plainText || "");
    if (singleLine) {
      cleanPlain = cleanPlain.replace(/^\s*[•●▪*-]\s+/, "").replace(/\r?\n+/g, " ");
    }
    outFrag.appendChild(document.createTextNode(cleanPlain));
    return outFrag;
  }

  // --- Main Attachment Controller ---

  function attach(targetEl, options) {
    if (!targetEl) return null;
    const opts = {
      defaultMode: "rich",
      inline: targetEl.tagName === "INPUT",
      bulletMode: "none",
      multiline: targetEl.tagName === "TEXTAREA",
      allowLists: false,
      isDocument: false,
      ...(options || {}),
    };

    if (targetEl._latexEditor) {
      targetEl._latexEditor.syncFromInput();
      return targetEl._latexEditor;
    }

    const parent = targetEl.parentNode;
    if (!parent) return null;

    const wrap = document.createElement("div");
    wrap.className = "le-wrap le-root";
    if (opts.inline) wrap.classList.add("le-inline");
    if (opts.bulletMode === "single") wrap.classList.add("le-bullet-single");
    if (opts.bulletMode === "notes") wrap.classList.add("le-bullet-notes");
    if (targetEl.classList.contains("rb-row-grow")) wrap.classList.add("rb-row-grow");
    if (targetEl.classList.contains("rb-field-error")) {
      wrap.classList.add("rb-field-error");
      if (targetEl.title) wrap.title = targetEl.title;
    }

    parent.insertBefore(wrap, targetEl);

    // Toolbar
    const toolbar = document.createElement("div");
    toolbar.className = "le-toolbar";
    toolbar.setAttribute("role", "toolbar");
    toolbar.setAttribute("aria-label", "LaTeX formatting toolbar");

    const buttonsSpec = [
      { cmd: "bold", label: "B", title: "Bold (\\textbf) - Ctrl+B", cls: "" },
      { cmd: "italic", label: "I", title: "Italic (\\textit) - Ctrl+I", cls: "le-btn-italic" },
      { cmd: "underline", label: "U", title: "Underline (\\underline) - Ctrl+U", cls: "le-btn-underline" },
      { cmd: "code", label: "</>", title: "Monospace (\\texttt)", cls: "le-btn-mono" },
      { sep: true },
      { cmd: "sup", label: "x\u00B2", title: "Superscript (\\textsuperscript)", cls: "" },
      { cmd: "sub", label: "x\u2082", title: "Subscript (\\textsubscript)", cls: "" },
      { cmd: "sc", label: "SC", title: "Small Caps (\\textsc)", cls: "le-btn-sc" },
      { sep: true },
      { cmd: "link", label: "Link", title: "Link (\\href) - Ctrl+K", cls: "" },
      { cmd: "clear", label: "Tx", title: "Clear formatting", cls: "" },
    ];

    const cmdButtons = new Map();
    for (const item of buttonsSpec) {
      if (item.sep) {
        const sep = document.createElement("span");
        sep.className = "le-sep";
        toolbar.appendChild(sep);
        continue;
      }
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `le-btn${item.cls ? ` ${item.cls}` : ""}`;
      btn.dataset.leCmd = item.cmd;
      btn.title = item.title;
      btn.textContent = item.label;
      toolbar.appendChild(btn);
      cmdButtons.set(item.cmd, btn);
    }

    const modeBtn = document.createElement("button");
    modeBtn.type = "button";
    modeBtn.className = "le-btn le-mode-btn";
    modeBtn.dataset.leCmd = "toggle-mode";
    toolbar.appendChild(modeBtn);
    wrap.appendChild(toolbar);

    // Link Popover
    const linkPopover = document.createElement("div");
    linkPopover.className = "le-link-popover hidden";

    const urlInput = document.createElement("input");
    urlInput.type = "text";
    urlInput.className = "le-link-input";
    urlInput.placeholder = "URL (e.g. github.com/...)";
    urlInput.setAttribute("aria-label", "Link URL");

    const textInput = document.createElement("input");
    textInput.type = "text";
    textInput.className = "le-link-input";
    textInput.placeholder = "Link text";
    textInput.setAttribute("aria-label", "Link display text");

    const applyLinkBtn = document.createElement("button");
    applyLinkBtn.type = "button";
    applyLinkBtn.className = "btn btn-primary btn-sm le-link-btn";
    applyLinkBtn.textContent = "Apply";

    const unlinkBtn = document.createElement("button");
    unlinkBtn.type = "button";
    unlinkBtn.className = "btn btn-warn btn-sm le-link-btn hidden";
    unlinkBtn.textContent = "Unlink";

    const cancelLinkBtn = document.createElement("button");
    cancelLinkBtn.type = "button";
    cancelLinkBtn.className = "btn btn-secondary btn-sm le-link-btn";
    cancelLinkBtn.textContent = "Cancel";

    linkPopover.appendChild(urlInput);
    linkPopover.appendChild(textInput);
    linkPopover.appendChild(applyLinkBtn);
    linkPopover.appendChild(unlinkBtn);
    linkPopover.appendChild(cancelLinkBtn);
    wrap.appendChild(linkPopover);

    // Editor body
    const body = document.createElement("div");
    body.className = "le-editor-body";
    wrap.appendChild(body);

    let bulletDot = null;
    if (opts.bulletMode === "single") {
      bulletDot = document.createElement("span");
      bulletDot.className = "le-bullet-dot";
      bulletDot.setAttribute("aria-hidden", "true");
      bulletDot.textContent = "\u2022";
      body.appendChild(bulletDot);
    }

    const richEl = document.createElement("div");
    richEl.className = "le-rich-surface";
    richEl.setAttribute("contenteditable", "true");
    richEl.setAttribute("role", "textbox");
    if (opts.multiline || opts.bulletMode === "notes") {
      richEl.setAttribute("aria-multiline", "true");
    }
    if (targetEl.getAttribute("placeholder")) {
      richEl.dataset.placeholder = targetEl.getAttribute("placeholder");
    }
    if (targetEl.classList.contains("rb-field-error") && targetEl.title) {
      richEl.title = targetEl.title;
    }
    body.appendChild(richEl);

    let inlineRawBadge = null;
    if (opts.inline) {
      inlineRawBadge = document.createElement("button");
      inlineRawBadge.type = "button";
      inlineRawBadge.className = "le-inline-raw-badge";
      inlineRawBadge.textContent = "Raw";
      inlineRawBadge.title = "Switch back to Formatted mode";
      inlineRawBadge.addEventListener("click", () => {
        setMode("rich");
        richEl.focus();
      });
      body.appendChild(inlineRawBadge);
    }

    body.appendChild(targetEl);

    let mode = opts.defaultMode === "raw" ? "raw" : "rich";
    let isSyncing = false;
    let savedRange = null;
    let editingLinkEl = null;

    function updateEmptyState() {
      const hasRaw = Boolean(richEl.querySelector(".le-latex-raw"));
      const txt = (richEl.textContent || "").replace(/\u200B/g, "").trim();
      richEl.classList.toggle("is-empty", !hasRaw && !txt);
    }

    function ensureNotesStructure() {
      if (opts.bulletMode !== "notes") return;
      let ul = richEl.querySelector("ul.le-note-list");
      if (!ul) {
        const existingText = (richEl.textContent || "").replace(/\u200B/g, "").trim();
        richEl.innerHTML = "";
        ul = document.createElement("ul");
        ul.className = "le-note-list";
        const li = document.createElement("li");
        li.className = "le-note-item";
        if (existingText) li.textContent = existingText;
        else li.appendChild(document.createElement("br"));
        ul.appendChild(li);
        richEl.appendChild(ul);
      } else if (!ul.querySelector("li.le-note-item")) {
        const li = document.createElement("li");
        li.className = "le-note-item";
        li.appendChild(document.createElement("br"));
        ul.appendChild(li);
      }
    }

    function renderRichFromValue(val) {
      richEl.innerHTML = "";
      richEl.appendChild(latexToFragment(val, opts));
      ensureNotesStructure();
      updateEmptyState();
    }

    function syncToInput() {
      if (isSyncing) return;
      isSyncing = true;
      try {
        const latex = domToLatex(richEl, opts);
        if (targetEl.value !== latex) {
          targetEl.value = latex;
          targetEl.dispatchEvent(new Event("input", { bubbles: true }));
        }
        updateEmptyState();
      } finally {
        isSyncing = false;
      }
    }

    function updateToolbarState() {
      const isRaw = mode === "raw";
      wrap.classList.toggle("is-raw", isRaw);
      modeBtn.textContent = isRaw ? "Rich" : "Raw";
      modeBtn.title = isRaw ? "Switch to Formatted LaTeX" : "Switch to Raw LaTeX";
      modeBtn.setAttribute("aria-pressed", isRaw ? "true" : "false");

      for (const [cmd, btn] of cmdButtons.entries()) {
        btn.disabled = isRaw;
        if (isRaw) {
          btn.classList.remove("is-active");
          continue;
        }
        if (cmd === "clear") {
          btn.classList.remove("is-active");
          continue;
        }
        const info = getSelectionInside(richEl);
        const active = info ? Boolean(findAncestorMatch(info.range.startContainer, richEl, cmd)) : false;
        btn.classList.toggle("is-active", active);
      }
    }

    function setMode(nextMode) {
      const targetMode = nextMode === "raw" ? "raw" : "rich";
      if (targetMode === mode) {
        updateModeVisibility();
        return;
      }
      if (targetMode === "raw") {
        closeLinkPopover();
        mode = "raw";
      } else {
        mode = "rich";
        renderRichFromValue(targetEl.value);
      }
      updateModeVisibility();
    }

    function updateModeVisibility() {
      const isRaw = mode === "raw";
      richEl.classList.toggle("le-hidden-raw", isRaw);
      if (bulletDot) bulletDot.classList.toggle("le-hidden-raw", isRaw);
      targetEl.classList.toggle("le-hidden-raw", !isRaw);
      updateToolbarState();
    }

    function closeLinkPopover() {
      linkPopover.classList.add("hidden");
      wrap.classList.remove("is-link-open");
      savedRange = null;
      editingLinkEl = null;
    }

    function openLinkPopover() {
      if (mode !== "rich") return;
      const info = getSelectionInside(richEl);
      if (info) {
        savedRange = info.range.cloneRange();
        editingLinkEl = findAncestorMatch(info.range.startContainer, richEl, "link");
      } else {
        savedRange = null;
        editingLinkEl = null;
      }
      if (editingLinkEl) {
        urlInput.value = editingLinkEl.dataset.latexHref || editingLinkEl.getAttribute("href") || "";
        textInput.value = editingLinkEl.textContent || "";
        unlinkBtn.classList.remove("hidden");
      } else {
        urlInput.value = "";
        textInput.value = savedRange ? savedRange.toString() : "";
        unlinkBtn.classList.add("hidden");
      }
      linkPopover.classList.remove("hidden");
      wrap.classList.add("is-link-open");
      urlInput.focus();
    }

    function applyLinkFromPopover() {
      const url = urlInput.value.trim();
      const label = textInput.value.trim();
      if (!url || !isSafeHref(url)) {
        urlInput.focus();
        return;
      }
      if (editingLinkEl && richEl.contains(editingLinkEl)) {
        editingLinkEl.dataset.latexHref = url;
        editingLinkEl.setAttribute("href", url);
        if (label) editingLinkEl.textContent = label;
      } else {
        const a = createCmdElement("link", url);
        a.textContent = label || url;
        if (savedRange && richEl.contains(savedRange.commonAncestorContainer)) {
          savedRange.deleteContents();
          savedRange.insertNode(a);
        } else {
          if (opts.bulletMode === "notes") {
            const firstLi = richEl.querySelector("li.le-note-item");
            if (firstLi) firstLi.appendChild(a);
            else richEl.appendChild(a);
          } else {
            richEl.appendChild(a);
          }
        }
        const sel = window.getSelection();
        if (sel) {
          const r = document.createRange();
          r.setStartAfter(a);
          r.collapse(true);
          sel.removeAllRanges();
          sel.addRange(r);
        }
      }
      closeLinkPopover();
      richEl.focus();
      syncToInput();
      updateToolbarState();
    }

    function unlinkFromPopover() {
      if (editingLinkEl && richEl.contains(editingLinkEl)) {
        unwrapElement(editingLinkEl);
        richEl.normalize();
        syncToInput();
      }
      closeLinkPopover();
      richEl.focus();
      updateToolbarState();
    }

    applyLinkBtn.addEventListener("click", applyLinkFromPopover);
    unlinkBtn.addEventListener("click", unlinkFromPopover);
    cancelLinkBtn.addEventListener("click", () => {
      closeLinkPopover();
      richEl.focus();
    });
    [urlInput, textInput].forEach((inp) => {
      inp.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          applyLinkFromPopover();
        } else if (e.key === "Escape") {
          e.preventDefault();
          closeLinkPopover();
          richEl.focus();
        }
      });
    });

    // Toolbar clicks (preventDefault on mousedown preserves selection in richEl)
    toolbar.addEventListener("mousedown", (e) => {
      if (e.target.closest("button[data-le-cmd]")) {
        e.preventDefault();
      }
    });

    toolbar.addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-le-cmd]");
      if (!btn) return;
      const cmd = btn.dataset.leCmd;
      if (cmd === "toggle-mode") {
        setMode(mode === "raw" ? "rich" : "raw");
        if (mode === "raw") targetEl.focus();
        else richEl.focus();
        return;
      }
      if (mode !== "rich") return;
      if (cmd === "link") {
        if (linkPopover.classList.contains("hidden")) openLinkPopover();
        else closeLinkPopover();
        return;
      }
      if (!getSelectionInside(richEl)) {
        richEl.focus();
      }
      if (applyFormatCommand(richEl, cmd)) {
        syncToInput();
        updateToolbarState();
      }
    });

    // Rich surface events
    richEl.addEventListener("focus", () => {
      wrap.classList.add("is-focused");
      updateToolbarState();
    });
    richEl.addEventListener("blur", () => {
      window.setTimeout(() => {
        if (!wrap.contains(document.activeElement)) {
          wrap.classList.remove("is-focused");
          if (!linkPopover.classList.contains("hidden")) {
            closeLinkPopover();
          }
        }
      }, 0);
    });

    targetEl.addEventListener("focus", () => {
      wrap.classList.add("is-focused");
    });
    targetEl.addEventListener("blur", () => {
      window.setTimeout(() => {
        if (!wrap.contains(document.activeElement)) {
          wrap.classList.remove("is-focused");
        }
      }, 0);
    });

    richEl.addEventListener("click", (e) => {
      const anchor = e.target.closest("a");
      if (anchor && richEl.contains(anchor)) {
        e.preventDefault();
      }
      updateToolbarState();
    });

    richEl.addEventListener("keyup", updateToolbarState);
    richEl.addEventListener("mouseup", updateToolbarState);

    richEl.addEventListener("input", () => {
      ensureNotesStructure();
      syncToInput();
      updateToolbarState();
    });

    richEl.addEventListener("keydown", (e) => {
      const mod = e.ctrlKey || e.metaKey;
      if (mod && !e.altKey) {
        const k = e.key.toLowerCase();
        if (k === "b") {
          e.preventDefault();
          if (applyFormatCommand(richEl, "bold")) syncToInput();
          updateToolbarState();
          return;
        }
        if (k === "i") {
          e.preventDefault();
          if (applyFormatCommand(richEl, "italic")) syncToInput();
          updateToolbarState();
          return;
        }
        if (k === "u") {
          e.preventDefault();
          if (applyFormatCommand(richEl, "underline")) syncToInput();
          updateToolbarState();
          return;
        }
        if (k === "k") {
          e.preventDefault();
          openLinkPopover();
          return;
        }
      }

      if (e.key === "Enter") {
        if (opts.inline || opts.bulletMode === "single") {
          e.preventDefault();
          return;
        }
        if (opts.bulletMode === "notes") {
          e.preventDefault();
          ensureNotesStructure();
          const info = getSelectionInside(richEl);
          if (!info) return;
          const { sel, range } = info;
          range.deleteContents();
          let li = range.startContainer.nodeType === Node.TEXT_NODE
            ? range.startContainer.parentElement
            : range.startContainer;
          while (li && li !== richEl && li.tagName !== "LI") {
            li = li.parentElement;
          }
          const ul = richEl.querySelector("ul.le-note-list");
          if (!li || li.tagName !== "LI") {
            li = ul.lastElementChild;
          }
          const tailRange = document.createRange();
          tailRange.setStart(range.startContainer, range.startOffset);
          tailRange.setEnd(li, li.childNodes.length);
          const tail = tailRange.extractContents();

          const newLi = document.createElement("li");
          newLi.className = "le-note-item";
          const tailHasContent =
            (tail.textContent || "").replace(/\u200B/g, "").length > 0 ||
            Boolean(tail.querySelector(".le-latex-raw"));
          if (tailHasContent) {
            newLi.appendChild(tail);
          } else {
            newLi.appendChild(document.createElement("br"));
          }
          if (!(li.textContent || "").replace(/\u200B/g, "") && !li.querySelector(".le-latex-raw")) {
            li.innerHTML = "<br>";
          }
          li.parentNode.insertBefore(newLi, li.nextSibling);

          const nextRange = document.createRange();
          nextRange.setStart(newLi, 0);
          nextRange.collapse(true);
          sel.removeAllRanges();
          sel.addRange(nextRange);
          syncToInput();
          return;
        }
      }

      if (e.key === "Backspace" && opts.bulletMode === "notes") {
        const info = getSelectionInside(richEl);
        if (!info || !info.range.collapsed) return;
        const { sel, range } = info;
        let li = range.startContainer.nodeType === Node.TEXT_NODE
          ? range.startContainer.parentElement
          : range.startContainer;
        while (li && li !== richEl && li.tagName !== "LI") {
          li = li.parentElement;
        }
        if (!li || li.tagName !== "LI") return;
        const preRange = document.createRange();
        preRange.setStart(li, 0);
        preRange.setEnd(range.startContainer, range.startOffset);
        if (preRange.toString().length === 0 && !preRange.cloneContents().querySelector(".le-latex-raw")) {
          const prevLi = li.previousElementSibling;
          const ul = li.parentElement;
          if (!prevLi) {
            if (ul.children.length <= 1) {
              e.preventDefault();
            }
            return;
          }
          e.preventDefault();
          const prevEmpty =
            !(prevLi.textContent || "").replace(/\u200B/g, "") &&
            !prevLi.querySelector(".le-latex-raw");
          if (prevEmpty) {
            prevLi.innerHTML = "";
          } else {
            const brs = prevLi.querySelectorAll("br");
            brs.forEach((b) => {
              if (!b.nextSibling) b.remove();
            });
          }
          const marker = document.createTextNode("\u200B");
          prevLi.appendChild(marker);
          while (li.firstChild) {
            if (li.firstChild.nodeType === Node.ELEMENT_NODE && li.firstChild.tagName === "BR" && !li.firstChild.nextSibling) {
              li.removeChild(li.firstChild);
            } else {
              prevLi.appendChild(li.firstChild);
            }
          }
          if (!prevLi.firstChild) prevLi.appendChild(document.createElement("br"));
          li.remove();
          const nextRange = document.createRange();
          nextRange.setStart(marker, 1);
          nextRange.collapse(true);
          sel.removeAllRanges();
          sel.addRange(nextRange);
          if (marker.parentNode) marker.parentNode.removeChild(marker);
          syncToInput();
        }
      }
    });

    richEl.addEventListener("paste", (e) => {
      e.preventDefault();
      const cd = e.clipboardData;
      if (!cd) return;
      const htmlData = cd.getData("text/html");
      const plainData = cd.getData("text/plain");

      const info = getSelectionInside(richEl);
      if (!info) return;
      const { sel, range } = info;
      range.deleteContents();

      if (opts.bulletMode === "notes" && plainData && /\r?\n/.test(plainData)) {
        const lines = plainData
          .split(/\r?\n/)
          .map((l) => l.replace(/^\s*[•●▪*-]\s+/, "").trim())
          .filter(Boolean);
        if (lines.length > 1) {
          let li = range.startContainer.nodeType === Node.TEXT_NODE
            ? range.startContainer.parentElement
            : range.startContainer;
          while (li && li !== richEl && li.tagName !== "LI") {
            li = li.parentElement;
          }
          if (li && li.tagName === "LI") {
            const firstEmpty = !(li.textContent || "").trim() && !li.querySelector(".le-latex-raw");
            if (firstEmpty) {
              li.innerHTML = "";
              li.appendChild(document.createTextNode(lines[0]));
            } else {
              const tn = document.createTextNode(lines[0]);
              range.insertNode(tn);
            }
            let anchor = li;
            for (let k = 1; k < lines.length; k += 1) {
              const newLi = document.createElement("li");
              newLi.className = "le-note-item";
              newLi.appendChild(document.createTextNode(lines[k]));
              anchor.parentNode.insertBefore(newLi, anchor.nextSibling);
              anchor = newLi;
            }
            const nextRange = document.createRange();
            nextRange.selectNodeContents(anchor);
            nextRange.collapse(false);
            sel.removeAllRanges();
            sel.addRange(nextRange);
            syncToInput();
            return;
          }
        }
      }

      const frag = sanitizePastedHtml(htmlData, plainData, opts);
      const last = frag.lastChild;
      range.insertNode(frag);
      if (last) {
        const nextRange = document.createRange();
        nextRange.setStartAfter(last);
        nextRange.collapse(true);
        sel.removeAllRanges();
        sel.addRange(nextRange);
      }
      mergeAdjacentSameTags(richEl);
      syncToInput();
    });

    targetEl.addEventListener("input", () => {
      if (isSyncing) return;
      if (mode === "rich") {
        renderRichFromValue(targetEl.value);
      }
    });

    // Initial render
    if (mode === "rich") {
      renderRichFromValue(targetEl.value);
    }
    updateModeVisibility();

    const controller = {
      setValue(val) {
        targetEl.value = val == null ? "" : String(val);
        if (mode === "rich") {
          renderRichFromValue(targetEl.value);
        }
      },
      getValue() {
        if (mode === "rich") {
          return domToLatex(richEl, opts);
        }
        return targetEl.value;
      },
      syncFromInput() {
        if (mode === "rich") {
          renderRichFromValue(targetEl.value);
        }
      },
      setMode,
      getMode() {
        return mode;
      },
      focus() {
        if (mode === "raw") targetEl.focus();
        else richEl.focus();
      },
      destroy() {
        if (wrap.parentNode) {
          wrap.parentNode.insertBefore(targetEl, wrap);
          wrap.parentNode.removeChild(wrap);
        }
        targetEl.classList.remove("le-hidden-raw");
        delete targetEl._latexEditor;
      },
    };

    targetEl._latexEditor = controller;
    return controller;
  }

  function syncFromInput(targetEl) {
    if (targetEl && targetEl._latexEditor) {
      targetEl._latexEditor.syncFromInput();
    }
  }

  window.LatexEditor = {
    attach,
    syncFromInput,
    latexToFragment,
    latexToHtml,
    domToLatex,
    escapeLatexText,
    toPlainText,
  };
})();
