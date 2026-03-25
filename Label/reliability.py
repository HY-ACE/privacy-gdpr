from __future__ import annotations

from typing import Iterable, List, Literal, Sequence, Set, Tuple, Union, Dict, Any, Optional
from collections import defaultdict

import krippendorff
import numpy as np
import pandas as pd
from sklearn.metrics import cohen_kappa_score

from labeling import build_from_df

# -------------------------
# Types
# -------------------------
# recursive-ish type alias
# 라벨이 여러 단계로 중첩된 구조일 수 있음을 명시하기 위한 타입 정의
LabelNested = Sequence[Union[int, "LabelNested"]]  

# (link_id, case_id, sent_id, start_word, end_word, highlight_id)
Span = Tuple[int, int, int, int, int, int] 

# -------------------------
# Flatten helpers
# 중첩 구조를 전부 순회해서 숫자만 평탄화
# -------------------------
def flatten_labels(labels: LabelNested) -> List[int]:
    out: List[int] = []

    def _walk(x: Any) -> None:
        if isinstance(x, (list, tuple)):
            for v in x:
                _walk(v)
        else:
            out.append(int(x))

    _walk(labels)
    return out

# -------------------------
# 다중클래스 라벨(예: [1,4,0,4])을 이진 라벨(예: [1,1,0,1])로 변환
# 0: GDPR 준수
# 1: GDPR 미준수
# -------------------------
def to_binary_from_multiclass(labels_mc: LabelNested) -> List[int]:
    y = flatten_labels(labels_mc)
    return [0 if v == 0 else 1 for v in y]

# -------------------------
# Cohen's kappa (general / multi-class)
# 
# label은 가능한 라벨 집합으로, None이면 annotator1_labels ∪ annotator2_labels에서 자동 추출
# chance="marginals": standard Cohen's kappa using annotators' marginal label proportions.
# chance="fixed_uniform": non-standard baseline assuming uniform random labels over `labels`.
#
# Returns dict with kappa, Po, Pe, accuracy(Po), N.
# -------------------------
def cohens_kappa(
    annotator1_labels: Sequence[int],
    annotator2_labels: Sequence[int],
    *,
    labels: Optional[Sequence[int]] = None,
    chance: str = "marginals",   # "marginals" (standard) or "fixed_uniform"
) -> Dict[str, float]:
    if len(annotator1_labels) != len(annotator2_labels):
        raise ValueError(f"Length mismatch: len(annotator1_labels)={len(annotator1_labels)} vs len(annotator2_labels)={len(annotator2_labels)}")

    n = len(annotator1_labels)
    po = sum(1 for a, b in zip(annotator1_labels, annotator2_labels) if a == b) / n if n else float("nan")    # Accuracy

    # label set
    if labels is None:
        label_set: List[int] = sorted(set(annotator1_labels) | set(annotator2_labels))
    else:
        label_set = list(labels)
    #print(label_set)

    if chance == "marginals":
        # Pe = sum_c p1(c)*p2(c)
        c1 = defaultdict(int)
        c2 = defaultdict(int)
        for a in annotator1_labels:
            c1[a] += 1
        for b in annotator2_labels:
            c2[b] += 1
        pe = 0.0
        for c in label_set:
            pe += (c1[c] / n) * (c2[c] / n)
    elif chance == "fixed_uniform":
        # uniform random over labels
        k = len(label_set)
        pe = 1.0 / k if k else float("nan")
    else:
        raise ValueError("chance must be 'marginals' or 'fixed_uniform'")

    denom = 1.0 - pe
    kappa = (po - pe) / denom if denom != 0 else float("nan")

    return {
        "kappa": float(kappa), 
        "Po": float(po), 
        "Pe": float(pe), 
        "accuracy": float(po), 
        "N": float(n),
    }

# -------------------------
# span을 단어 좌표+클래스 set으로 확장
# -------------------------
def spans_to_word_set(
    spans: Iterable[Span],
    *,
    mode: Literal["binary", "multiclass"] = "multiclass",
) -> Set[Tuple]:
    """
    span을 단어 단위 좌표 집합으로 확장
    [start_word, end_word] 포함

    mode 설명
    - "binary":
        highlight_id를 완전히 무시하고,
        (link, case, sent, word) 기준으로만 좌표 생성
    - "multiclass":
        highlight_id까지 포함하여,
        (link, case, sent, word, highlight_id) 기준으로 좌표 생성
    """
    s: Set[Tuple] = set()

    for (link_id, case_id, sent_id, start, end, hid) in spans:
        if end < start:
            raise ValueError(
                f"Span end < start: {(link_id, case_id, sent_id, start, end, hid)}"
            )

        for w_idx in range(start, end + 1):
            if mode == "multiclass":
                s.add((link_id, case_id, sent_id, w_idx, hid))
            else:   # binary 
                s.add((link_id, case_id, sent_id, w_idx))

    return s

# -------------------------
# IOU 계산
# 
# mode=binary: 하이라이트 여부 즉, 준수/미준수 예시 여부로만 판단
# mode=multiclass: 정확한 조항 일치 여부까지 판단
# -------------------------
def word_level_iou(
    e1_spans: Iterable[Span],
    e2_spans: Iterable[Span],
    mode: Literal["binary", "multiclass"],
) -> Dict[str, float]:
    """
    Word-level IOU by expanding spans into word-coordinate sets.
    IOU = |intersection| / |union|
    """
    s1 = spans_to_word_set(e1_spans, mode=mode)
    s2 = spans_to_word_set(e2_spans, mode=mode)

    inter = len(s1 & s2)    
    union = len(s1 | s2)
    
    iou = inter / union if union != 0 else float("nan")

    return {
        "iou": float(iou), 
        "intersection": float(inter), 
        "union": float(union), 
        "E1_size": float(len(s1)), 
        "E2_size": float(len(s2)),
    }



# -------------------------
# Main
# -------------------------
if __name__ == "__main__":
    # expert 1
    df_1 = pd.read_excel("./Case/labeled/6_expert1.xlsx")

    labels_1, highlight_spans_1 = build_from_df(df_1)

    flat_label_1 = [
        num
        for case in labels_1
        for sentence_mark in case
        for num in sentence_mark
    ]
    
    # expert 2
    df_2 = pd.read_excel("./Case/labeled/6_expert2.xlsx")

    labels_2, highlight_spans_2 = build_from_df(df_2)

    flat_label_2 = [
        num
        for case in labels_2
        for sentence_mark in case
        for num in sentence_mark
    ]

    article_label =  np.array([
        flat_label_1,
        flat_label_2
    ])
    
    kappa = cohen_kappa_score(article_label[0], article_label[1])
    alpha = krippendorff.alpha(article_label, level_of_measurement='nominal')

    print(f"Cohen's kappa: {kappa:.10f}")
    print(f"Krippendorff's alpha: {alpha:.10f}")


    # cohen's kappa
    print("\n")
    k = cohens_kappa(flat_label_1, flat_label_2, chance="marginals")
    print("Multi-class Accuracy: ", k["accuracy"])
    print("Multi-class Cohen's kappa(standard): ", k["kappa"])

    k = cohens_kappa(flat_label_1, flat_label_2, labels=[0, 1, 2, 3, 4], chance="fixed_uniform")
    print("Multi-class Accuracy: ", k["accuracy"])
    print("Multi-class Cohen's kappa(random): ", k["kappa"])

    print("\n")

    # IOU
    highlight_iou = word_level_iou(highlight_spans_1, highlight_spans_2, mode="binary")
    print("Highlight IOU: ", highlight_iou["iou"])

    label_iou = word_level_iou(highlight_spans_1, highlight_spans_2, mode="multiclass")
    print("Label IOU: ", label_iou["iou"])

    print("\n")
