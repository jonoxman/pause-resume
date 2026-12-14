"""Shared LaTeX-to-plain-text cleaning utilities."""

from __future__ import annotations

import re

_HREF_LABEL_RE = re.compile(r"\\href\{[^{}]*\}\{([^{}]*)\}")

_LATEX_ESCAPES: tuple[tuple[str, str], ...] = (
    (r"\&", "&"),
    (r"\%", "%"),
    (r"\$", "$"),
    (r"\#", "#"),
    (r"\_", "_"),
    (r"\{", "{"),
    (r"\}", "}"),
    (r"$\cdot$", " | "),
    (r"\cdot", "|"),
    (r"~", " "),
)


def strip_latex_comments(text: str) -> str:
    """Removes unescaped LaTeX `%` comments line by line while preserving `\\%`."""
    cleaned_lines: list[str] = []
    for line in text.splitlines():
        # Match an unescaped % (not preceded by an odd number of backslashes)
        m = re.search(r"(?<!\\)(?:\\\\)*%", line)
        if m:
            kept = line[: m.start()]
            # Drop lines that were purely comments (even with leading spaces)
            if not kept.strip():
                continue
            cleaned_lines.append(kept)
        else:
            cleaned_lines.append(line)
    return "\n".join(cleaned_lines)


def unescape_latex(text: str, *, include_tilde: bool = False) -> str:
    """Unescapes common LaTeX special characters."""
    out = text
    for src, dst in _LATEX_ESCAPES:
        if src == r"~" and not include_tilde:
            continue
        out = out.replace(src, dst)
    return out


def clean_latex_inline(text: str) -> str:
    """Strips LaTeX formatting commands inline while preserving readable text."""
    if not isinstance(text, str) or not text.strip():
        return ""
    out = re.sub(r"\\\\(?:\[[^\]]*\])?", " ", text)
    out = _HREF_LABEL_RE.sub(r"\1", out)
    out = re.sub(
        r"\\(?:documentclass|usepackage|setlist|pagestyle|raggedright|newcommand|renewcommand|def|hfill|vspace|hspace|begin|end)(?:\[[^\]]*\])?(?:\{[^}]*\})*",
        " ",
        out,
    )
    out = re.sub(
        r"\\(?:Huge|LARGE|Large|large|huge|normalsize|small|scshape|textsc|bfseries|textbf|textit|emph|underline|item|cdot)\b",
        " ",
        out,
    )
    out = out.replace("{", " ").replace("}", " ").replace("&", " ")
    out = unescape_latex(out, include_tilde=True)
    return re.sub(r"\s+", " ", out).strip()


def clean_latex_resume(tex_text: str, *, include_comments: bool = False) -> str:
    """Converts a tailored LaTeX resume into clean, readable plain text for LLM grounding."""
    if not isinstance(tex_text, str) or not tex_text.strip():
        return ""

    text = tex_text.replace("\r\n", "\n").replace("\r", "\n")
    if include_comments:
        # Unwrap %-commented project blocks while preserving \% literal percent signs.
        text = "\n".join(re.sub(r"^\s*%+\s?", "", ln) for ln in text.splitlines())
    else:
        text = strip_latex_comments(text)

    # Extract body between \begin{document} and \end{document} if present
    begin_match = re.search(r"\\begin\{document\}", text)
    if begin_match:
        text = text[begin_match.end() :]
    end_match = re.search(r"\\end\{document\}", text)
    if end_match:
        text = text[: end_match.start()]

    # Convert common formatting macros before \href so nested macros like \href{url}{\textbf{Title}} unwrap cleanly
    for macro in ("textbf", "textit", "textsc", "emph", "underline", "text", "mathrm"):
        pattern = re.compile(rf"\\{macro}\{{([^{{}}]*)\}}")
        while pattern.search(text):
            text = pattern.sub(r"\1", text)

    # Convert links and section headers before generic command stripping
    text = re.sub(r"\\href\{([^{}]*)\}\{([^{}]*)\}", r"\2 (\1)", text)
    text = re.sub(r"\\header\{([^{}]*)\}", r"\n=== \1 ===\n", text)
    text = re.sub(r"\\section\*?\{([^{}]*)\}", r"\n=== \1 ===\n", text)
    text = re.sub(r"\\subsection\*?\{([^{}]*)\}", r"\n--- \1 ---\n", text)

    # Unescape common LaTeX characters
    text = unescape_latex(text, include_tilde=False)

    # Structural formatting replacements
    text = re.sub(r"\\item\b", "\n- ", text)
    text = re.sub(r"\\\\(?:\[[^\]]*\])?", "\n", text)
    text = re.sub(r"\\(?:begin|end)\{[^}]+\}(?:\[[^\]]*\])?(?:\{[^}]*\})?", "\n", text)
    text = re.sub(r"\\(?:vspace|hspace)\*?\{[^}]*\}", " ", text)
    text = re.sub(r"\\(?:hfill|lineunder|pagestyle\{[^}]*\}|raggedright|scshape|Huge|large|small)\b", " ", text)

    # Unwrap any remaining simple \command{arg} and remove bare \commands
    text = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?\{([^{}]*)\}", r"\1", text)
    text = re.sub(r"\\[a-zA-Z]+\*?", " ", text)

    # Strip remaining braces, dollar signs from inline math, and tabular column separators
    text = text.replace("$", "")
    text = text.replace("{", "").replace("}", "")
    text = re.sub(r"\s*&\s*", " ", text)

    # Clean whitespace per line and collapse excess blank lines
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    compact = "\n".join(ln for ln in lines if ln)
    return compact.strip()
