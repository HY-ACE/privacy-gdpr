from __future__ import annotations

import re
import warnings
from typing import Any, Dict, List, Tuple
import pandas as pd


# (link_id, case_id, sentence_id, start_word_no, end_word_no, highlight_id)
Span = Tuple[int, int, int, int, int, int]

SENT_SPLIT_RE = re.compile(
    r"(?:[.!?;](?=\s+)|:(?=\s+[A-Z]))"
)
PARA_KEY_RE = re.compile(
    r"(?:Paragraph\s+Excerpts?|Full\s+paragraphs?\s+with\s+related\s+text)\s*:\s*(.*)",
    flags=re.S | re.I,
)
CUT_KEY_RE = re.compile(r"Non-compliance\s+explanation\s*:", flags=re.I)

MARK_RE = re.compile(r"\[(</?)\[(\d+)\]>\]")        # label_marker
ABBREVS = [
    "no", "art", "sec", "para", "par", "let", "reg", "vol", "fig",
    "e.g", "i.e", "Mr", "Ms",
    "l", "n", "cfr", "cit", "cap", "lett", "co", "prot",  # 추가
]
# Check if the text before the split candidate is an abbreviation
ABBREV_RE = re.compile(
    r"(?:^|[\s(\[])(" + "|".join(map(re.escape, ABBREVS)) + r")$",
    re.IGNORECASE,
)


# -----------------------------------------
# 1) Separate markers first to prevent marker positions from affecting sentence splitting
# -----------------------------------------  
def strip_markers(text):
    """
    Normalize whitespace, remove markers, 
    and return the positions each marker occupied in the marker-free string

    return: (clean_text, [(pos, '<' or '</', highlight_id), ...])
    """
    text = " ".join(text.strip().split())
    out, marks, pos, last = [], [], 0, 0
    for m in MARK_RE.finditer(text):
        chunk = text[last:m.start()]
        out.append(chunk); pos += len(chunk)
        marks.append((pos, m.group(1), int(m.group(2))))
        last = m.end()
    out.append(text[last:])
    return "".join(out), marks

def active_at(marks: List[Tuple[int, str, int]], offset: int) -> int:
    """
    return: the innermost overlapping highlight ID, or 0 if none
    """
    stack: List[int] = []
    for pos, kind, hid in marks:
        if pos > offset:
            break
        if kind == "</":
            if hid in stack:
                stack.remove(hid)
        else:
            stack.append(hid)
    return stack[-1] if stack else 0
 
def check_markers(marks, where: str) -> None:
    """Warning for unmatched marker"""
    stack: List[int] = []
    stray_close = 0
    for _, kind, hid in marks:
        if kind == "</":
            if hid in stack:
                stack.remove(hid)
            else:
                stray_close += 1
        else:
            stack.append(hid)
    if stack:
        warnings.warn(f"{where}: unclosed markers {stack}")
    if stray_close:
        warnings.warn(f"{where}: {stray_close} unmatched closing markers")


# -----------------------------------------
# 2) Split the sentence
# ----------------------------------------- 
def sentence_bounds(clean: str) -> List[Tuple[int, int]]:
    """
    return: sentence boundaries as (start, end) offsets in clean
    """
    bounds: List[Tuple[int, int]] = []
    start = 0
    for m in SENT_SPLIT_RE.finditer(clean):
        if clean[m.start()] == "." and ABBREV_RE.search(clean[:m.start()]):
            continue 
        bounds.append((start, m.start()))
        start = m.end()
    bounds.append((start, len(clean)))
    return [(s, e) for s, e in bounds if clean[s:e].strip()]


# ----------------------------------------- 
# 3) Assign labels
# - Prioritize the label with the longest span
# - Choose the first one if tied
# ----------------------------------------- 
def sentence_label(hids: List[int]) -> int:
    if not any(hids):
        return 0
    total: Dict[int, int] = {}
    first: Dict[int, int] = {}
    for i, h in enumerate(hids):
        if h:
            total[h] = total.get(h, 0) + 1
            first.setdefault(h, i)
    return max(total, key=lambda k: (total[k], -first[k]))
 
 
def runs_of(hids: List[int]) -> List[Tuple[int, int, int]]:
    """
    Extract contiguous highlight spans

    return: [(highlight_id, start_pos, end_pos), ...]
    """
    out: List[Tuple[int, int, int]] = []
    prev, start = None, 0
    for i, x in enumerate(hids):
        if x != prev:
            if prev not in (None, 0):
                out.append((prev, start + 1, i))
            prev, start = x, i
    if prev not in (None, 0):
        out.append((prev, start + 1, len(hids)))
    return out


# ----------------------------------------- 
# 4) Process each case within a link
# ----------------------------------------- 
def parse_cases(raw_text: str, link_id: int | None = None) -> List[Dict[str, Any]]:
    """
    1. Split cases by 1) ... 2) ...
    2. Extract paragraphs using PARA_KEY_RE, or use the entire case block if not found
    3. Ignore everything after CUT_KEY_RE if it appears in the paragraph

    return:
    [
      {"case_id": 1, "paragraph": "..."},
      {"case_id": 2, "paragraph": "..."},
      ...
    ]
    """
    blocks = re.split(r"\n(?=\d+\)\s*)", raw_text.strip())
    cases: List[Dict[str, Any]] = []

    for block in blocks:
        m = re.match(r"(\d+)\)\s*", block)
        if not m:
            continue
        case_id = int(m.group(1))

        m_para = PARA_KEY_RE.search(block)
        if m_para:
            paragraph = m_para.group(1).strip()
        else:
            where = f"link {link_id} case {case_id}" if link_id is not None else f"case {case_id}"
            #warnings.warn(f"{where}: missing paragraph header(PARA_KEY_RE)")
            paragraph = "\n".join(block.splitlines()[1:]).strip()
 
        m_cut = CUT_KEY_RE.search(paragraph)
        if m_cut:
            paragraph = paragraph[: m_cut.start()].strip()
 
        if not paragraph:
            continue
        cases.append({"case_id": case_id, "paragraph": paragraph})

    return cases

def sentence_labels_and_spans(
    paragraph: str,
    link_id: int,
    case_id: int
) -> Tuple[List[List[int]], List[Span]]:
    """
    Split the paragraph into sentences and extract labels/highlight spans

    return: (sentence labels, highlight spans)
    """
    clean, marks = strip_markers(paragraph)
    check_markers(marks, f"link {link_id} case {case_id}")

    labels: List[List[int]] = []
    spans: List[Span] = []

    for sent_idx, (s0, s1) in enumerate(sentence_bounds(clean), start=1):
        tokens: List[str] = []
        hids: List[int] = []
        for tm in re.finditer(r"\S+", clean[s0:s1]):
            tokens.append(tm.group())
            hids.append(active_at(marks, s0 + tm.start()))
 
        labels.append([sentence_label(hids)])
        for hid, start_pos, end_pos in runs_of(hids):
            spans.append((link_id, case_id, sent_idx, start_pos, end_pos, hid))
 
    return labels, spans


# ----------------------------------------- 
# 5) Process each link
# ----------------------------------------- 
def build_outputs(raw_text: str, link_id: int) -> Tuple[Dict[int, List[List[int]]], List[Span]]:
    """
    Process all cases in a link and collect sentence labels and highlight spans

    return: (sentence labels by case, all highlight spans)
    """
    cases = parse_cases(raw_text, link_id)
    labels_by_case: Dict[int, List[int]] = {}
    all_spans: List[Span] = []

    for case in cases:
        labels, spans = sentence_labels_and_spans(
            paragraph=case["paragraph"],
            link_id=link_id,
            case_id=case["case_id"]
        )

        labels_by_case[case["case_id"]] = labels
        all_spans.extend(spans)

    return labels_by_case, all_spans


# ----------------------------------------- 
# 6) Process the entire DataFrame
# -----------------------------------------
def build_from_df(df: pd.DataFrame, text_col: str = "llm_summary"):
    """
    Process each link in the DataFrame and collect sentence labels/highlight spans

    Returns: (all sentence labels, all highlight spans)
    """
    labels: List[List[int]] = []
    highlight_spans: List[Span] = []

    for row_idx, text in enumerate(df[text_col]):
        if not isinstance(text, str):
            continue
        if text.strip() == "":
            continue

        link_id = row_idx + 1  

        labels_by_case, spans = build_outputs(
            raw_text=text,
            link_id=link_id
        )

        # Add labels in case ID order
        for case_id in sorted(labels_by_case.keys()):
            labels.append(labels_by_case[case_id])

        # Accumulate all highlight spans
        highlight_spans.extend(spans)

    return labels, highlight_spans





if __name__ == "__main__":
    # expert 1
    df = pd.read_excel("./Case/labeled/all_expert1.xlsx")

    labels, highlight_spans = build_from_df(df)

    print("non-compliance_labels:")
    print(labels)

    len_sen = sum(
        len(sentence_mark)
        for case in labels
        for sentence_mark in case
    )
    print(len_sen)

    # expert 2
    df = pd.read_excel("./Case/labeled/all_expert2.xlsx")

    labels, highlight_spans = build_from_df(df)

    print("non-compliance_labels:")
    print(labels)

    len_sen = sum(
        len(sentence_mark)
        for case in labels
        for sentence_mark in case
    )
    print(len_sen)
