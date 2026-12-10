"""Pure-Python LaTeX resume parser and BM25 + skill-overlap scorer."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

from resume_agent.core import resume_bank

_HREF_RE = re.compile(r"\\href\{[^}]*\}\{([^}]*)\}")
_DECORATIVE_COMMENT_RE = re.compile(r"^\s*%+\s*={3,}.*={3,}\s*%*\s*$")
_HEADER_RE = re.compile(r"\\header\{([^}]+)\}", re.IGNORECASE)
_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[+#._/-][a-z0-9]+)*|[a-z0-9]+[+#]*")

_PHD_RE = re.compile(
    r"\b(?:ph\.?\s*d\.?|doctor\s+of\s+philosophy|doctorate|d\.?\s*phil)\b",
    re.IGNORECASE,
)
_MASTER_RE = re.compile(
    r"\b(?:master(?:'s)?|m\.?\s*s\.?|m\.?\s*sc\.?|m\.?\s*eng\.?|m\.?\s*a\.?|m\.?\s*b\.?\s*a\.?|m\.?\s*tech)\b",
    re.IGNORECASE,
)
_BACHELOR_RE = re.compile(
    r"\b(?:bachelor(?:'s)?|b\.?\s*s\.?|b\.?\s*sc\.?|b\.?\s*eng\.?|b\.?\s*a\.?|b\.?\s*tech|undergraduate)\b",
    re.IGNORECASE,
)

_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has", "have",
    "in", "into", "is", "it", "its", "of", "on", "or", "our", "out", "over", "per",
    "that", "the", "their", "this", "to", "under", "up", "using", "via", "was",
    "were", "will", "with", "within", "without", "you", "your",
    "across", "after", "all", "also", "am", "among", "any", "based", "been",
    "being", "between", "both", "but", "can", "could", "did", "do", "does",
    "during", "each", "either", "etc", "every", "few", "first", "had", "having",
    "he", "her", "here", "him", "his", "how", "if", "include", "including",
    "many", "may", "more", "most", "much", "must", "my", "need", "new", "no",
    "not", "now", "only", "other", "same", "she", "should", "so", "some", "such",
    "than", "then", "there", "these", "they", "those", "through", "time", "two",
    "used", "very", "we", "well", "what", "when", "where", "which", "while",
    "who", "why", "work", "working", "would", "year", "years",
})

_SINGLE_CHAR_KEEP = frozenset({"c", "r"})


@dataclass
class ParsedResume:
    """Structured representation of a parsed LaTeX base resume."""

    skills: frozenset[str] = field(default_factory=frozenset)
    highest_degree: str = "unknown"
    corpus_tokens: tuple[str, ...] = field(default_factory=tuple)
    documents: tuple[tuple[str, ...], ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not isinstance(self.skills, frozenset):
            object.__setattr__(self, "skills", frozenset(self.skills))
        if not isinstance(self.corpus_tokens, tuple):
            object.__setattr__(self, "corpus_tokens", tuple(self.corpus_tokens))
        if not self.documents and self.corpus_tokens:
            object.__setattr__(self, "documents", (self.corpus_tokens,))
        elif not isinstance(self.documents, tuple):
            object.__setattr__(self, "documents", tuple(tuple(d) for d in self.documents))


def _uncomment_project_lines(tex_text: str) -> str:
    """Uncomments `%`-prefixed lines in the document body so commented projects are included."""
    out_lines: list[str] = []
    for line in tex_text.splitlines():
        if _DECORATIVE_COMMENT_RE.match(line):
            continue
        stripped = line.lstrip()
        if stripped.startswith("%"):
            uncommented = re.sub(r"^\s*%+", "", line)
            out_lines.append(uncommented)
        else:
            # Strip trailing inline unescaped % comments
            out_lines.append(re.sub(r"(?<!\\)%.*$", "", line))
    return "\n".join(out_lines)


def _unescape_latex(text: str) -> str:
    replacements = (
        (r"\&", "&"),
        (r"\%", "%"),
        (r"\_", "_"),
        (r"\#", "#"),
        (r"\$", "$"),
        ("~", " "),
    )
    out = text
    for src, dst in replacements:
        out = out.replace(src, dst)
    return out


def _clean_latex_inline(text: str) -> str:
    """Strips LaTeX formatting commands while preserving readable text."""
    out = re.sub(r"\\\\(?:\[[^\]]*\])?", " ", text)
    out = _HREF_RE.sub(r"\1", out)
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
    out = _unescape_latex(out)
    return re.sub(r"\s+", " ", out).strip()


def tokenize_text(text: str) -> list[str]:
    """Tokenizes text into normalized lowercase terms, preserving tech tokens and sub-tokens."""
    if not text:
        return []
    tokens: list[str] = []
    for raw in _TOKEN_RE.findall(text.lower()):
        cleaned = raw.strip("._-/")
        if not cleaned:
            continue
        if cleaned in _STOPWORDS:
            continue
        if len(cleaned) == 1 and cleaned not in _SINGLE_CHAR_KEEP:
            continue
        tokens.append(cleaned)
        # Also emit sub-tokens for hyphenated/slashed terms (e.g. "scikit-learn", "ci/cd")
        if any(sep in cleaned for sep in ("-", "/", "_")):
            for part in re.split(r"[-/_]+", cleaned):
                if part and part not in _STOPWORDS and (len(part) > 1 or part in _SINGLE_CHAR_KEEP):
                    if part != cleaned:
                        tokens.append(part)
    return tokens


def _split_sections(body_text: str) -> dict[str, str]:
    """Splits LaTeX document body by `\\header{...}` sections."""
    matches = list(_HEADER_RE.finditer(body_text))
    sections: dict[str, str] = {}
    for idx, match in enumerate(matches):
        name = match.group(1).strip().lower()
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(body_text)
        # Stop before \end{document} if present
        chunk = body_text[start:end]
        end_doc = re.search(r"\\end\{document\}", chunk, re.IGNORECASE)
        if end_doc:
            chunk = chunk[: end_doc.start()]
        if name in sections:
            sections[name] += "\n" + chunk
        else:
            sections[name] = chunk
    return sections


def _parse_highest_degree(education_raw: str) -> str:
    """Determines highest degree ('phd', 'master', 'bachelor', 'unknown') from Education text."""
    if not education_raw:
        return "unknown"
    cleaned = _clean_latex_inline(education_raw)
    if _PHD_RE.search(cleaned):
        return "phd"
    if _MASTER_RE.search(cleaned):
        return "master"
    if _BACHELOR_RE.search(cleaned):
        return "bachelor"
    return "unknown"


def _extract_skills(skills_raw: str, bullet_texts: Sequence[str]) -> frozenset[str]:
    """Extracts normalized skill & tool terms from Skills section and bullet items."""
    skills: set[str] = set()

    if skills_raw:
        # Remove tabular wrappers
        cleaned_skills = re.sub(r"\\begin\{tabular\}\{[^}]*\}|\\end\{tabular\}", "", skills_raw)
        for line in re.split(r"\\\\|\n", cleaned_skills):
            clean_line = _clean_latex_inline(line)
            if not clean_line:
                continue
            # Strip category label like "Languages:" or "AI & ML:"
            if ":" in clean_line:
                _, _, clean_line = clean_line.partition(":")
            for item in re.split(r"[,;|]", clean_line):
                term = item.strip().lower()
                if not term or term in _STOPWORDS:
                    continue
                if len(term) == 1 and term not in _SINGLE_CHAR_KEEP:
                    continue
                skills.add(term)
                if "/" in term:
                    for sub in term.split("/"):
                        sub_clean = sub.strip()
                        if sub_clean and sub_clean not in _STOPWORDS and len(sub_clean) > 1:
                            skills.add(sub_clean)

    # Also include non-stopword tokens from bullet items (e.g., tools mentioned in bullets)
    for bullet in bullet_texts:
        for tok in tokenize_text(bullet):
            if not tok.isdigit() and len(tok) >= 2:
                skills.add(tok)

    return frozenset(skills)


def _extract_blocks(section_raw: str) -> list[str]:
    """Splits an Experience/Projects section into individual entry blocks."""
    if not section_raw.strip():
        return []
    blocks = re.split(r"\\end\{itemize\}", section_raw, flags=re.IGNORECASE)
    cleaned_blocks: list[str] = []
    for blk in blocks:
        text = _clean_latex_inline(blk)
        if text:
            cleaned_blocks.append(text)
    return cleaned_blocks


def parse_resume_text(tex_text: str) -> ParsedResume:
    """
    Parses LaTeX resume source (including `%`-commented project blocks) into a `ParsedResume`.
    """
    if not tex_text or not tex_text.strip():
        return ParsedResume()

    doc_match = re.search(r"\\begin\{document\}", tex_text, re.IGNORECASE)
    body = tex_text[doc_match.end() :] if doc_match else tex_text
    uncommented = _uncomment_project_lines(body)
    sections = _split_sections(uncommented)

    education_raw = ""
    skills_raw = ""
    exp_proj_raws: list[str] = []

    for sec_name, content in sections.items():
        if "education" in sec_name:
            education_raw += "\n" + content
        elif "skill" in sec_name or "technical" in sec_name:
            skills_raw += "\n" + content
        elif any(k in sec_name for k in ("experience", "project", "research", "publication")):
            exp_proj_raws.append(content)

    # Fallback if no \header{...} sections matched
    if not sections:
        exp_proj_raws.append(uncommented)

    highest_degree = _parse_highest_degree(education_raw)

    bullet_texts: list[str] = []
    documents: list[tuple[str, ...]] = []
    corpus_tokens: list[str] = []

    for raw_sec in exp_proj_raws:
        for match in re.finditer(r"\\item\b([^\n\\]*(?:\n(?!\s*\\item\b|\s*\\end\{itemize\})[^\n]*)*)", raw_sec):
            cleaned_bullet = _clean_latex_inline(match.group(1))
            if cleaned_bullet:
                bullet_texts.append(cleaned_bullet)

        for block_text in _extract_blocks(raw_sec):
            toks = tokenize_text(block_text)
            if toks:
                documents.append(tuple(toks))
                corpus_tokens.extend(toks)

    if skills_raw:
        skills_toks = tokenize_text(_clean_latex_inline(skills_raw))
        if skills_toks:
            documents.append(tuple(skills_toks))
            corpus_tokens.extend(skills_toks)

    skills = _extract_skills(skills_raw, bullet_texts)

    return ParsedResume(
        skills=skills,
        highest_degree=highest_degree,
        corpus_tokens=tuple(corpus_tokens),
        documents=tuple(documents),
    )


def parse_resume_bank_obj(bank: resume_bank.ResumeBank) -> ParsedResume:
    """Converts a loaded `ResumeBank` into a `ParsedResume` for BM25 + skill-overlap scoring."""
    edu_texts = [
        " ".join(
            p
            for p in (
                resume_bank.clean_latex_inline(ed.degree),
                resume_bank.clean_latex_inline(ed.field),
                resume_bank.clean_latex_inline(ed.institution),
            )
            if p
        )
        for ed in bank.educations
    ]
    highest_degree = _parse_highest_degree("\n".join(edu_texts))

    documents: list[tuple[str, ...]] = []
    corpus_tokens: list[str] = []
    bullet_texts: list[str] = []

    for exp in bank.experiences:
        block_parts = [
            resume_bank.clean_latex_inline(exp.company),
            resume_bank.clean_latex_inline(exp.title),
        ]
        for b in exp.bullets:
            bt = resume_bank.clean_latex_inline(b.text)
            if bt:
                bullet_texts.append(bt)
                block_parts.append(bt)
        toks = tokenize_text(" ".join(block_parts))
        if toks:
            documents.append(tuple(toks))
            corpus_tokens.extend(toks)

    for proj in bank.projects:
        block_parts = [resume_bank.clean_latex_inline(proj.name)]
        for b in proj.bullets:
            bt = resume_bank.clean_latex_inline(b.text)
            if bt:
                bullet_texts.append(bt)
                block_parts.append(bt)
        toks = tokenize_text(" ".join(block_parts))
        if toks:
            documents.append(tuple(toks))
            corpus_tokens.extend(toks)

    for pub in bank.publications:
        pub_parts = [
            resume_bank.clean_latex_inline(pub.title),
            resume_bank.clean_latex_inline(pub.authors),
            resume_bank.clean_latex_inline(pub.venue),
            resume_bank.clean_latex_inline(pub.format),
            resume_bank.clean_latex_inline(pub.notes),
        ]
        toks = tokenize_text(" ".join(p for p in pub_parts if p))
        if toks:
            documents.append(tuple(toks))
            corpus_tokens.extend(toks)

    skills: set[str] = set()
    skill_tokens: list[str] = []
    for sk in bank.skills:
        for raw_term in (resume_bank.clean_latex_inline(sk.name), *sk.aliases):
            term = raw_term.strip().lower()
            if not term or term in _STOPWORDS:
                continue
            if len(term) == 1 and term not in _SINGLE_CHAR_KEEP:
                continue
            skills.add(term)
            if "/" in term:
                for sub in term.split("/"):
                    sub_clean = sub.strip()
                    if sub_clean and sub_clean not in _STOPWORDS and len(sub_clean) > 1:
                        skills.add(sub_clean)
        skill_tokens.extend(tokenize_text(resume_bank.clean_latex_inline(sk.name)))
    for cw_ed in bank.educations:
        for cw in cw_ed.coursework:
            skill_tokens.extend(tokenize_text(resume_bank.clean_latex_inline(cw.name)))

    if skill_tokens:
        documents.append(tuple(skill_tokens))
        corpus_tokens.extend(skill_tokens)

    for bullet in bullet_texts:
        for tok in tokenize_text(bullet):
            if not tok.isdigit() and len(tok) >= 2:
                skills.add(tok)

    return ParsedResume(
        skills=frozenset(skills),
        highest_degree=highest_degree,
        corpus_tokens=tuple(corpus_tokens),
        documents=tuple(documents),
    )


def parse_resume_bank(bank_dir: Path | str) -> ParsedResume:
    """Loads a modular `resume_bank/` directory and parses it into a `ParsedResume`."""
    bank = resume_bank.load_resume_bank(bank_dir, validate_latex=False)
    return parse_resume_bank_obj(bank)


def _skill_present_in_text(skill: str, job_text_lower: str, job_tokens_set: set[str]) -> bool:
    if " " in skill or "/" in skill or "+" in skill or "#" in skill or "." in skill:
        escaped = re.escape(skill)
        prefix = r"(?<![a-z0-9])" if skill[0].isalnum() else ""
        suffix = r"(?![a-z0-9])" if skill[-1].isalnum() else ""
        return bool(re.search(f"{prefix}{escaped}{suffix}", job_text_lower))
    return skill in job_tokens_set


def compute_resume_match_breakdown(job_text: str, parsed_resume: ParsedResume) -> dict[str, object]:
    """
    Computes deterministic BM25 + skill-overlap score in [0.0, 1.0] along with
    component breakdown (`score`, `bm25_norm`, `skill_norm`, `matched_skills`, `skill_target`).
    """
    if not job_text or not parsed_resume.corpus_tokens:
        return {
            "score": 0.0,
            "bm25_norm": 0.0,
            "skill_norm": 0.0,
            "matched_skills": [],
            "skill_target": 0,
        }

    job_tokens = tokenize_text(job_text)
    if not job_tokens:
        return {
            "score": 0.0,
            "bm25_norm": 0.0,
            "skill_norm": 0.0,
            "matched_skills": [],
            "skill_target": 0,
        }

    query_terms = list(dict.fromkeys(job_tokens))
    docs = parsed_resume.documents or (parsed_resume.corpus_tokens,)
    num_docs = len(docs)
    avgdl = sum(len(d) for d in docs) / max(1, num_docs)

    df: dict[str, int] = {}
    doc_tfs: list[dict[str, int]] = []
    for doc in docs:
        counts: dict[str, int] = {}
        for tok in doc:
            counts[tok] = counts.get(tok, 0) + 1
        doc_tfs.append(counts)
        for tok in counts:
            df[tok] = df.get(tok, 0) + 1

    k1 = 1.5
    b = 0.75
    best_bm25 = 0.0

    for idx, doc in enumerate(docs):
        dl = len(doc)
        if dl == 0:
            continue
        tf_map = doc_tfs[idx]
        score = 0.0
        for q in query_terms:
            tf = tf_map.get(q, 0)
            if tf == 0:
                continue
            n_q = df.get(q, 0)
            idf = math.log((num_docs - n_q + 0.5) / (n_q + 0.5) + 1.0)
            denom = tf + k1 * (1.0 - b + b * (dl / max(1.0, avgdl)))
            score += idf * (tf * (k1 + 1.0)) / denom
        if score > best_bm25:
            best_bm25 = score

    bm25_norm = best_bm25 / (best_bm25 + 6.0) if best_bm25 > 0.0 else 0.0

    job_text_lower = job_text.lower()
    job_tokens_set = set(job_tokens)
    matched_skills: list[str] = []
    target_denom = 0
    if parsed_resume.skills:
        matched_skills = sorted(
            skill
            for skill in parsed_resume.skills
            if _skill_present_in_text(skill, job_text_lower, job_tokens_set)
        )
        target_denom = max(1, min(len(parsed_resume.skills), 8))
        skill_norm = min(1.0, len(matched_skills) / target_denom)
    else:
        skill_norm = 0.0

    combined = 0.65 * bm25_norm + 0.35 * skill_norm
    final_score = round(min(1.0, max(0.0, combined)), 6)
    return {
        "score": final_score,
        "bm25_norm": round(bm25_norm, 4),
        "skill_norm": round(skill_norm, 4),
        "matched_skills": matched_skills,
        "skill_target": target_denom,
    }


def compute_resume_match_score(job_text: str, parsed_resume: ParsedResume) -> float:
    """
    Computes a deterministic pure-Python BM25 + normalized skill-overlap score in [0.0, 1.0].
    """
    return float(compute_resume_match_breakdown(job_text, parsed_resume)["score"])
