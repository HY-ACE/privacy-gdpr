import sys
import pandas as pd
import re
import json
from pathlib import Path

# -----------------------------------------
# 함수: read_csv_with_encodings
# 기능: 여러 인코딩을 시도하여 CSV 파일을 안정적으로 읽어옴
# -----------------------------------------
def read_csv_with_encodings(path):
    encodings = ["utf-8", "utf-8-sig", "cp949", "latin-1"]
    for enc in encodings:
        try:
            return pd.read_csv(path, encoding=enc)
        except Exception:
            continue
    raise UnicodeDecodeError("CSV 파일을 읽을 수 없습니다. 인코딩을 확인하세요.")


# -----------------------------------------
# 함수: _remove_gdpr
# 기능: 문자열 속 'GDPR'를 감지/제거
# -----------------------------------------
def _remove_gdpr(text: str) -> str:
    return re.sub(r'GDPR', '', text, flags=re.IGNORECASE)

# -----------------------------------------
# 함수: _art_chunks
# 기능: 한 셀 안에 여러 'Art.' 그룹이 있을 때 분리
# -----------------------------------------
def _art_chunks(cell: str):
    cell = cell.strip()
    # ; 또는 줄바꿈, ', Art.', ', Article'이 나오는 지점에서 분할
    parts = re.split(r'(?:;|\n|(?:,\s*)(?=Art\.|Article\s))', cell)
    return [p.strip() for p in parts if p and p.strip()]

# -----------------------------------------
# 함수: expand_article
# 기능: 각 조항을 통일된 양식으로 확장
# -----------------------------------------
def expand_article(text: str) -> list:
    text = text.strip()
    if not text:
        return []

    # 1) 조항 상세 국가 감지 및 GDPR 문자열 제거
    # Art. 32 (1), (2) UK GDPR 이런 경우 대비
    regime_suffix = ""
    m_suffix = re.search(r'\b([A-Z]{2,}|[A-Z]{2,}\s*\([^)]+\))\s*GDPR\b', text, flags=re.IGNORECASE)
    if m_suffix:
        regime_suffix = " " + m_suffix.group(1).strip()
        # 만약 그게 GDPR이면 무효화
        # Art. 6 (3) b) GDPR GDPR 이런 경우 대비
        if m_suffix.group(1).strip().upper() == "GDPR":
            regime_suffix = ""
    cleaned = _remove_gdpr(str(text))

    # 2) 한 셀 내 여러 'Art.' 그룹 분할
    chunks = _art_chunks(cleaned)

    results = []
    for chunk in chunks:
        if not chunk:
            continue

        # 3) 'Art. N' 헤더와 나머지 부분 분리
        m = re.match(r'^(Art\.\s*\d+)\s*(.*)$', chunk, flags=re.IGNORECASE)
        if not m:
            # 'Art.' 패턴(ex. Unknown)이 없으면 원형 유지
            results.append((chunk + regime_suffix).strip())
            continue

        art_head, rest = m.group(1).strip(), m.group(2).strip()
        if not rest:
            # 제[]조만 있는 경우
            results.append((art_head + regime_suffix).strip())
            continue

        # 4) 나머지를 콤마로 토큰화하여 순차 처리
        tokens = [t.strip() for t in rest.split(',') if t.strip()]

        current_par = None  # 현재 항 유지용
        for tok in tokens:
            # 마지막 ')' 뒤에 나오는 문자(공백 포함) 제거
            tok = re.sub(r'\)\s*[A-Za-z]+$', ')', tok)
            if not tok:
                continue

            # 항+세부조건: '(3) b)', '(VII) b)'
            m_par_letter = re.match(r'^\((.+?)\)\s*([a-zA-Z])\)$', tok) 
            if m_par_letter and tok.count(')') == 2:
                current_par = f"({m_par_letter.group(1)})"
                letter = m_par_letter.group(2).lower()
                results.append(f"{art_head} {current_par} {letter}){regime_suffix}".strip())
                continue

            # 항: '(2)'
            m_par = re.match(r'^\((\d+)\)$', tok)
            if m_par:
                current_par = f"({m_par.group(1)})"
                results.append(f"{art_head} {current_par}{regime_suffix}".strip())
                continue

            # 세부조건: 'e)' → 최근 항 상속
            m_letter = re.match(r'^([a-z])\)$', tok, flags=re.IGNORECASE)
            if m_letter and current_par:
                letter = m_letter.group(1).lower()
                results.append(f"{art_head} {current_par} {letter}){regime_suffix}".strip())
                continue

            # 예외 포맷: 원형 보존하되 헤더 결합
            if re.match(r'^\d+\b', tok):  
                # ex) "5 (1) f)" -> "Art. 5 (1) f)..."
                results.append(f"Art. {tok}{regime_suffix}".strip())
            else:
                results.append(f"{art_head} {tok}{regime_suffix}".strip())

    return results

# -----------------------------------------
# 함수: _parse_source_json
# 기능: JSON 배열 파싱하여 리스트로 변환
# -----------------------------------------
def _parse_source_json(val: str):
    if not isinstance(val, str) or not val.strip():
        return []
    try:
        data = json.loads(val)
        return [str(x).strip() for x in data if str(x).strip()] if isinstance(data, list) else []
    except json.JSONDecodeError:
        return []
    
# -----------------------------------------
# 함수: _merge_source_series
# 기능: JSON 배열 파싱하여 리스트로 변환
# -----------------------------------------
def _merge_source_series(series: pd.Series) -> str:
    seen = []
    for item in series:
        for src in _parse_source_json(item):
            if src not in seen:
                seen.append(src)
    # 병합 결과는 다시 JSON 문자열로
    return json.dumps(seen, ensure_ascii=False)


# -----------------------------------------
# 함수: count_by_multi_group
# 기능: 모드별 집계
# -----------------------------------------
def count_by_multi_group(df, art_col, output_path, group_cols=None, source_col=None):
    subset_cols = [art_col] + group_cols
    if source_col:
        subset_cols.append(source_col)
    subset = df[subset_cols].copy()

    rows = []
    for _, row in subset.iterrows():
        base_vals = [(str(row[c]).strip() if pd.notna(row[c]) else "Unknown") for c in group_cols]
        src_val = row[source_col] if source_col and pd.notna(row[source_col]) else "[]"
        arts = expand_article(str(row[art_col]))
        for art in arts:
            art = str(art).strip()
            if not art:
                continue
            if source_col:
                rows.append(tuple([art] + base_vals + [src_val]))
            else:
                rows.append(tuple([art] + base_vals))

    # 군집화
    tmp_df = pd.DataFrame(rows, columns=subset_cols)

    if source_col:
        # Source 병합
        out_df = (
            tmp_df
            .groupby([art_col] + group_cols, as_index=False)
            .agg({source_col: _merge_source_series})
        )
        # 링크 개수(link_num) 추가
        out_df["link_num"] = out_df[source_col].apply(
            lambda s: len(json.loads(s)) if s else 0
        )
        
        # Count 계산
        counts = (
            tmp_df
            .groupby([art_col] + group_cols)
            .size()
            .reset_index(name="Count")
        )
        out_df = out_df.merge(counts, on=group_cols + [art_col])   
    else:
        # Count 계산
        out_df = (
            tmp_df
            .groupby([art_col] + group_cols)
            .size()
            .reset_index(name="Count")
        )

    out_df = out_df.sort_values(
        ["Count"] + group_cols + [art_col],
        ascending=[False] + [False]*len(group_cols) + [True]
    ).reset_index(drop=True)

    out_df.to_csv(output_path, index=False, encoding="utf-8-sig")
    return out_df


# -----------------------------------------
# 함수: extract_year_series
# 기능: Date od Decision에서 년도만 따로 저장
#       2018이 가장 오래된 년도이므로, 20xx로 매칭
# -----------------------------------------
def extract_year_series(series) -> pd.Series:
    s = series.astype(str).str.strip()

    years = []
    for val in s:
        if val.lower() == "unknown":
            years.append("Unknown")
        else:
            m = re.match(r"^(20)\d{2}", val)
            if m:
                years.append(m.group(0))
            else:
                years.append("Unknown")  # 혹시 다른 값 있으면 Unknown 처리
    return pd.Series(years, index=series.index)

# -----------------------------------------
# 함수: fine_str_to_int
# 기능: 벌금 문자열을 정수값으로 변환
# -----------------------------------------
def fine_str_to_int(x):
    s = str(x).strip()

    # 쉼표 제거 후 숫자만 남는지 검사
    numeric_candidate = s.replace(",", "")
    if re.fullmatch(r"-?\d+", numeric_candidate):
        return int(numeric_candidate)
    else:
        return s

# -----------------------------------------
# 함수: summarize_by_fine_range
# 기능: 벌금 범위별 조항 통계
# -----------------------------------------
def summarize_by_fine_range(df, art_col, fine_col, output_path, step = 10000) -> pd.DataFrame:
    subset_cols = [fine_col, art_col]
    subset = df[subset_cols].copy()

    # Fine은 스트링으로만 이루어져 있음
    subset["Penalty"] = subset["Fine"].map(fine_str_to_int)

    # 정수와 문자 벌금 처벌 분리
    numeric_df = subset[subset["Penalty"].apply(lambda v: isinstance(v, int))].copy()
    string_df = subset[~subset["Penalty"].apply(lambda v: isinstance(v, int))].copy()
    '''
    print(numeric_df.head(10))
    print("\n================\n")
    print(string_df.head(10))
    '''

    # 정수 금액 구간 처리
    if not numeric_df.empty:
        max_val = int(numeric_df["Penalty"].max())
        last_edge = (max_val // step + 1) * step
        bins = list(range(0, last_edge + step, step))
        labels = [f"0~{step:,}"] + [
            f"{bins[i]:,}~{bins[i+1]:,}" for i in range(1, len(bins) - 1)
        ]

        numeric_df["Fine Range"] = pd.cut(
            numeric_df["Penalty"],
            bins=bins,
            labels=labels,
            right=False,
            include_lowest=True,
        )

        rows = []
        for _, row in numeric_df.iterrows():
            arts = expand_article(str(row[art_col]))  
            for art in arts:
                art = str(art).strip()
                if art:
                    rows.append((row["Fine Range"], art))

        # Fine Range × Quoted Art.별 카운트 집계
        df_num = (
            pd.DataFrame(rows, columns=["Fine Range", "Quoted Art."])
            .groupby(["Fine Range", "Quoted Art."])
            .size()
            .reset_index(name="Count")
        )

        '''
        # Fine Range별로 조항 병합 및 합계
        df_num = (
            df_num.groupby("Fine Range", as_index=False)
            .agg({
                "Quoted Art.": lambda s: ", ".join(sorted(set(s))),
                "Count": "sum",
            })
            .rename(columns={"Count": "Counts"})
        )
        '''

        # Fine Range 순서 고정
        df_num["Fine Range"] = pd.Categorical(
            df_num["Fine Range"],
            categories=labels,
            ordered=True
        )
        df_num = df_num.sort_values("Fine Range").reset_index(drop=True)    
    else:
        df_num = pd.DataFrame(columns=["Fine Range", "Quoted Art.", "Count"])

    # 문자열 금액 처리
    if not string_df.empty:
        rows_str = []
        for _, row in string_df.iterrows():
            arts = expand_article(str(row[art_col]))
            for art in arts:
                art = str(art).strip()
                if art:
                    rows_str.append((row["Penalty"].strip(), art))

        if rows_str:
            df_str = (
                pd.DataFrame(rows_str, columns=["Fine Range", "Quoted Art."])
                .groupby(["Fine Range", "Quoted Art."])
                .size()
                .reset_index(name="Count")
            )

            '''
            # Fine Range별 조항 병합 및 합계
            df_str = (
                df_str.groupby("Fine Range", as_index=False)
                .agg({
                    "Quoted Art.": lambda s: ", ".join(sorted(set(s))),
                    "Count": "sum",
                })
                .rename(columns={"Count": "Counts"})
            )
            '''

            # numeric 결과 밑에 concat
            out_df = pd.concat([df_num, df_str], ignore_index=True)
        else:
            out_df = df_num
    else:
        out_df = df_num

    # 저장 및 반환
    out_df.to_csv(output_path, index=False, encoding="utf-8-sig")
    return out_df

# -----------------------------------------
# 함수: run_article_analysis
# 기능: mode별로 조항(Quoted Art.) 기준 분석을 수행하고 결과를 CSV로 저장
# -----------------------------------------
def run_article_analysis(
    df,
    mode: str,
    include_sector,
):
    out_dir  = Path("./Case"); out_dir.mkdir(parents=True, exist_ok=True)

    art_col = "Quoted Art."

    if mode == "1":
        # 조항별
        out_path = out_dir / "counts_art.csv"
        counts_df = count_by_multi_group(
            df, art_col, out_path, group_cols=[]
        )
    elif mode == "2":
        ''' 
        # 나라 + 조항별 
        out_path = out_dir / "counts_country.csv" 
        country_col = "Country" 
        counts_df = count_by_multi_group(
            df, art_col, out_path, group_cols=[country_col]
        ) 
        '''
        # 분야 + 조항별
        out_path = out_dir / "counts_sector.csv"
        sector_col = "Sector"

        counts_df = count_by_multi_group(
            df, art_col, out_path, group_cols=[sector_col]
        )
    elif mode == "3":
        # 년도 + 조항별
        out_path = out_dir / "counts_year_art.csv"
        date_col = "Date of Decision"

        df = df.copy()
        df["Year"] = extract_year_series(df[date_col])

        counts_df = count_by_multi_group(
            df, art_col, out_path, group_cols=["Year"]
        )
    elif mode == "4":
        # 금액 범위 + 조항별
        out_path = out_dir / "counts_fine_art.csv"
        fine_col = "Fine"

        counts_df = summarize_by_fine_range(
            df,
            art_col,
            fine_col,
            step=100000,
            output_path=str(out_path)
        )
    elif mode == "5":
        # 나라 + 년도 + 조항별
        out_path = out_dir / "counts_country_year_art.csv"
        country_col = "Country"

        df = df.copy()
        df["Year"] = extract_year_series(df["Date of Decision"])

        counts_df = count_by_multi_group(
            df,
            art_col,
            out_path,
            group_cols=[country_col, "Year"]
        )

    elif mode == "6":
        # 조항별 링크
        out_path = out_dir / "article_links.csv"
        if include_sector:
            group = ["Sector"]
        else: 
            group = [] 
        link_col = "Source"

        counts_df = count_by_multi_group(
            df,
            art_col,
            out_path,
            group_cols=group,
            source_col=link_col
        )

    else:
        raise ValueError(f"지원하지 않는 mode: {mode}")

    print(f"\n[DONE] 결과 저장 완료: {out_path}\n")
    #print(counts_df.head(10))

    return counts_df, out_path