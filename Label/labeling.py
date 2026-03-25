from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple
import pandas as pd


# -----------------------------
# 타입 정의
# -----------------------------

# (link_id, case_id, sentence_id, 시작단어번호, 끝단어번호, highlight_id)
Span = Tuple[int, int, int, int, int, int]

# [<[1]>], [</[1]>] 같은 마커를 찾는 정규식
MARK_RE = re.compile(r"\[(</?\[\d+\]>)\]")  

# 문장 분리 정규식: '. ! ? ; 뒤 공백' + ': 영어대문자'
# 약어(abbreviation) 뒤의 마침표는 문장 끝으로 보지 않음
ABBREVS = ["no", "art", "sec", "para", "par", "let", "reg", "vol", "fig", "e.g", "i.e", "Mr", "Ms"]
# .이 포함된 약어를 정규식 안전하게 처리
ABBREV_RE = re.compile(
    r"\b(" + "|".join(map(re.escape, ABBREVS)) + r")\.",
    re.IGNORECASE
)

SENT_SPLIT_RE = re.compile(
    r"(?:[.!?;](?=\s+)|:(?=\s+[A-Z]))"
)


# -----------------------------
# 문장 분리
# -----------------------------
def split_sentences(text: str) -> List[str]:
    text = " ".join(text.strip().split())
    if not text:
        return []
    
    # 1. 약어의 .만 <DOT>으로 치환
    protected = ABBREV_RE.sub(r"\1<DOT>", text)

    # 2. 문장 분리
    parts = SENT_SPLIT_RE.split(protected)

    # 3. 복원
    return [
        p.replace("<DOT>", ".").strip()
        for p in parts
        if p.strip()
    ]


# -----------------------------
# 토큰화 + 하이라이트 인식
# -----------------------------
def tokenize_with_highlight(sentence: str) -> Tuple[List[str], List[int]]:
    """
    문장을 공백 기준으로 토큰화하면서,
    [<[1]>], [</[1]>], [<[2]>], [</[2]>] ... 형태의 하이라이트 마커를 인식한다.

    반환:
    - tokens: 마커 제거된 토큰 리스트
    - highlight_ids: 각 토큰이 속한 하이라이트 ID
        0  : 하이라이트 아님
        1+ : 해당 하이라이트 그룹 번호(가장 안쪽/마지막 활성 ID)
    """
    raw_tokens = sentence.split()
    tokens: List[str] = []
    highlight_ids: List[int] = []

    active_ids: List[int] = []  # 현재 열려있는 하이라이트 ID들(스택)

    for tok in raw_tokens:
        # 토큰 안의 모든 마커 추출
        markers = MARK_RE.findall(tok)

        # 마커 제거
        clean = MARK_RE.sub("", tok)

        # 마커들 처리
        for m in markers:
            num = int(re.search(r"\d+", m).group())
            if m.startswith("</"):
                # 종료 마커: 해당 num 제거
                if num in active_ids:
                    active_ids.remove(num)
            else:
                # 시작 마커: 스택에 추가
                active_ids.append(num)

        # 실제 단어가 남아있을 때만 토큰으로 추가
        if clean:
            tokens.append(clean)
            highlight_ids.append(active_ids[-1] if active_ids else 0)

    return tokens, highlight_ids


# -----------------------------
# 문장별 label + span 생성
# -----------------------------
def sentence_labels_and_spans(
    paragraph: str,
    link_id: int,
    case_id: int
) -> Tuple[List[List[int]], List[Span]]:
    """
    하나의 case paragraph에서
    - 문장별 highlight_id 리스트
    - 하이라이트 span 리스트 생성 (highlight_id 포함)
    """
    sentences = split_sentences(paragraph)
    labels: List[List[int]] = []
    spans: List[Span] = []

    for sent_idx, sent in enumerate(sentences, start=1):
        tokens, hids = tokenize_with_highlight(sent)

        sent_highlight_id = next((hid for hid in hids if hid != 0), 0)
        sent_highlight_ids = [sent_highlight_id]
        labels.append(sent_highlight_ids)

        # span 추출 (연속 구간 + highlight_id 유지)
        start = None
        cur_id = 0

        for word_idx, hid in enumerate(hids, start=1):
            if start is None:
                if hid != 0:
                    start = word_idx
                    cur_id = hid
            else:
                if hid != cur_id:
                    spans.append(
                        (link_id, case_id, sent_idx, start, word_idx, cur_id)
                    )
                    if hid != 0:
                        start = word_idx
                        cur_id = hid
                    else:
                        start = None
                        cur_id = 0

        if start is not None and cur_id != 0:
            spans.append(
                (link_id, case_id, sent_idx, start, len(tokens), cur_id)
            )

    return labels, spans


# -----------------------------
# case 파싱
# -----------------------------
def parse_cases(raw_text: str) -> List[Dict[str, Any]]:
    """
    case 블록 파싱 규칙
    1) ... 2) ... 형태로 case를 나눔

    paragraph 추출 우선순위
    1) 'Paragraph Excerpt:' 또는 'Full paragraph with related text:'가 있으면 그 뒤를 사용
    2) 둘 다 없으면, case 블록의 '첫 줄(1) ...)' 다음부터 끝까지'를 paragraph로 사용

    추가 옵션
    - paragraph 내부에 'Non-compliance explanation:'가 있으면 그 뒤는 잘라냄

    반환:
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

        m_para = re.search(
            r"(Paragraph Excerpt:|Full paragraph with related text:)\s*(.*)",
            block,
            flags=re.S
        )
        if m_para:
            paragraph = m_para.group(2).strip()
        else:
            # 키가 없으면: 첫 줄(케이스 제목) 제거 후 나머지를 paragraph로
            lines = block.splitlines()
            # 첫 줄은 "1) ..." 제목이므로 버리고, 나머지 합치기
            paragraph = "\n".join(lines[1:]).strip()

        # Non-compliance explanation: 이 있으면 그 이전까지만 사용
        cut_key = "Non-compliance explanation:"
        if cut_key in paragraph:
            paragraph = paragraph.split(cut_key, 1)[0].strip()

        # paragraph가 비어있으면 skip
        if not paragraph:
            continue

        cases.append({"case_id": case_id, "paragraph": paragraph})

    return cases


# -----------------------------
# 단일 llm_summary 처리
# -----------------------------
def build_outputs(raw_text: str, link_id: int) -> Tuple[Dict[int, List[List[int]]], List[Span]]:
    """
    하나의 llm_summary 문자열에서
    - case별 문장 label 리스트
    - 전체 span 리스트
    생성
    """
    cases = parse_cases(raw_text)
    labels_by_case: Dict[int, List[int]] = {}
    all_spans: List[Span] = []

    for case in cases:
        case_id = case["case_id"]
        paragraph = case["paragraph"]

        #print(paragraph)

        labels, spans = sentence_labels_and_spans(
            paragraph=paragraph,
            link_id=link_id,
            case_id=case_id
        )

        labels_by_case[case_id] = labels
        all_spans.extend(spans)

    return labels_by_case, all_spans


# -----------------------------
# DataFrame 전체 처리
# -----------------------------
def build_from_df(df: pd.DataFrame, text_col: str = "llm_summary"):
    """
    df[text_col]의 모든 행을 순회하면서
    - 공백/NaN 제외
    - 각 행을 하나의 link로 간주 (link_id = 행번호 + 1)
    - labels, highlight_spans 생성

    반환:
    - labels: List[List[int]]  (case 단위로 누적)
    - highlight_spans: List[Span]
    """
    labels: List[List[int]] = []
    highlight_spans: List[Span] = []

    for row_idx, text in enumerate(df[text_col]):
        if not isinstance(text, str):
            continue
        if text.strip() == "":
            continue

        link_id = row_idx + 1  # row_idx는 0부터 시작됨

        labels_by_case, spans = build_outputs(
            raw_text=text,
            link_id=link_id
        )

        # case 번호 순서대로 labels 추가
        for case_id in sorted(labels_by_case.keys()):
            labels.append(labels_by_case[case_id])

        # span은 전부 누적
        highlight_spans.extend(spans)

    return labels, highlight_spans


# -----------------------------
# 실행 예시
# -----------------------------
if __name__ == "__main__":
    # expert 1
    df = pd.read_excel("./Case/labeled/6_expert1.xlsx")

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
    df = pd.read_excel("./Case/labeled/6_expert2.xlsx")

    labels, highlight_spans = build_from_df(df)

    print("non-compliance_labels:")
    print(labels)

    len_sen = sum(
        len(sentence_mark)
        for case in labels
        for sentence_mark in case
    )
    print(len_sen)

    '''
    flat_label = [
        num
        for case in labels
        for sentence_mark in case
        for num in sentence_mark
    ]
    print(flat_label)
    print(len(flat_label))


    print("\nhighlight_spans:")
    print(highlight_spans)
    '''
