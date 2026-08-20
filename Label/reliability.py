from __future__ import annotations

from typing import Iterable, List, Literal, Sequence, Set, Tuple, Union, Dict, Any

import krippendorff
import numpy as np
import pandas as pd
from sklearn.metrics import cohen_kappa_score

from labeling import build_from_df


LabelNested = Sequence[Union[int, "LabelNested"]]  

# (link_id, case_id, sentence_id, start_word_no, end_word_no, highlight_id)
Span = Tuple[int, int, int, int, int, int] 


def flatten_labels(labels: LabelNested) -> List[int]:
    """
    Flatten nested labels into a single list of integers
    """
    out: List[int] = []

    def _walk(x: Any) -> None:
        if isinstance(x, (list, tuple)):
            for v in x:
                _walk(v)
        else:
            out.append(int(x))

    _walk(labels)
    return out

def spans_to_word_set(
    spans: Iterable[Span],
    *,
    mode: Literal["binary", "multiclass"] = "multiclass",
) -> Set[Tuple]:
    """
    Convert highlight spans to word-level coordinate sets.
        - binary: (link, case, sentence, word)
        - multiclass: (link, case, sentence, word, highlight_id)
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


# ----------------------------------------- 
# Calculate IoU
#   - binary: compare compliance vs. non-compliance only
#   - multiclass: compare exact provision labels
# -----------------------------------------
def word_level_iou(
    e1_spans: Iterable[Span],
    e2_spans: Iterable[Span],
    mode: Literal["binary", "multiclass"],
) -> Dict[str, float]:
    """
    Word-level IOU by expanding spans into word-coordinate sets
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





if __name__ == "__main__":
    # expert 1
    df_1 = pd.read_excel("./Case/labeled/all_expert1.xlsx")
    labels_1, highlight_spans_1 = build_from_df(df_1)
    flat_label_1 = [
        num
        for case in labels_1
        for sentence_mark in case
        for num in sentence_mark
    ]
    
    # expert 2
    df_2 = pd.read_excel("./Case/labeled/all_expert2.xlsx")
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
    print("\n")

    # IOU
    highlight_iou = word_level_iou(highlight_spans_1, highlight_spans_2, mode="binary")
    label_iou = word_level_iou(highlight_spans_1, highlight_spans_2, mode="multiclass")
    print("Highlight IOU: ", highlight_iou["iou"])
    print("Label IOU: ", label_iou["iou"])
    print("\n")
