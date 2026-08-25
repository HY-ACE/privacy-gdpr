import pandas as pd
import re
import json
from pathlib import Path


def read_csv_with_encodings(path):
    encodings = ["utf-8", "utf-8-sig", "cp949", "latin-1"]
    for enc in encodings:
        try:
            return pd.read_csv(path, encoding=enc)
        except Exception:
            continue
    raise UnicodeDecodeError("Failed to read the CSV file. Please check the encoding.")





def _remove_gdpr(text: str) -> str:
    return re.sub(r'GDPR', '', text, flags=re.IGNORECASE)

# -----------------------------------------
# Split multiple GDPR article references in a single cell into a list
# -----------------------------------------
def _art_chunks(cell: str):
    cell = cell.strip()
    # Split at semicolons, line breaks, or occurrences of ', Art.' / ', Article'
    parts = re.split(r'(?:;|\n|(?:,\s*)(?=Art\.|Article\s))', cell)
    return [p.strip() for p in parts if p and p.strip()]

# -----------------------------------------
# Expand each article into a standardized format
# -----------------------------------------
def expand_article(text: str) -> list:
    text = text.strip()
    if not text:
        return []

    # 1) Detect article-specific GDPR regime suffix and remove redundant GDPR strings
    # * Handles cases such as "Art. 32 (1), (2) UK GDPR"
    regime_suffix = ""
    m_suffix = re.search(r'\b([A-Z]{2,}|[A-Z]{2,}\s*\([^)]+\))\s*GDPR\b', text, flags=re.IGNORECASE)
    if m_suffix:
        regime_suffix = " " + m_suffix.group(1).strip()
        # * Handles cases such as "Art. 6 (3) b) GDPR GDPR"
        if m_suffix.group(1).strip().upper() == "GDPR":
            regime_suffix = ""
    cleaned = _remove_gdpr(str(text))

    # 2) Split multiple GDPR article
    chunks = _art_chunks(cleaned)

    results = []
    for chunk in chunks:
        if not chunk:
            continue

        # 3) Separate the 'Art. N' header from the remaining content
        m = re.match(r'^(Art\.\s*\d+)\s*(.*)$', chunk, flags=re.IGNORECASE)
        if not m:
            # If no 'Art.' pattern exists (e.g., 'Unknown'), preserve the original value
            results.append((chunk + regime_suffix).strip())
            continue

        art_head, rest = m.group(1).strip(), m.group(2).strip()
        if not rest:
            # Case where only the article number is provided
            results.append((art_head + regime_suffix).strip())
            continue

        # 4) Tokenize the remaining content by commas and process sequentially
        tokens = [t.strip() for t in rest.split(',') if t.strip()]

        current_par = None  
        for tok in tokens:
            tok = re.sub(r'\)\s*[A-Za-z]+$', ')', tok)
            if not tok:
                continue

            # Paragraph + sub-condition: '(3) b)', '(VII) b)'
            m_par_letter = re.match(r'^\((.+?)\)\s*([a-zA-Z])\)$', tok) 
            if m_par_letter and tok.count(')') == 2:
                current_par = f"({m_par_letter.group(1)})"
                letter = m_par_letter.group(2).lower()
                results.append(f"{art_head} {current_par} {letter}){regime_suffix}".strip())
                continue

            # Paragraph: '(2)'
            m_par = re.match(r'^\((\d+)\)$', tok)
            if m_par:
                current_par = f"({m_par.group(1)})"
                results.append(f"{art_head} {current_par}{regime_suffix}".strip())
                continue

            # Sub-condition: 'e)' → inherit the most recent paragraph
            m_letter = re.match(r'^([a-z])\)$', tok, flags=re.IGNORECASE)
            if m_letter and current_par:
                letter = m_letter.group(1).lower()
                results.append(f"{art_head} {current_par} {letter}){regime_suffix}".strip())
                continue

            # Preserve uncommon formats while combining with the article header
            if re.match(r'^\d+\b', tok):  
                # ex) "5 (1) f)" -> "Art. 5 (1) f)..."
                results.append(f"Art. {tok}{regime_suffix}".strip())
            else:
                results.append(f"{art_head} {tok}{regime_suffix}".strip())

    return results

# -----------------------------------------
# Convert JSON string values into cleaned source lists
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
# Merge source lists and remove duplicate entries
# -----------------------------------------
def _merge_source_series(series: pd.Series) -> str:
    seen = []
    for item in series:
        for src in _parse_source_json(item):
            if src not in seen:
                seen.append(src)
    return json.dumps(seen, ensure_ascii=False)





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

    tmp_df = pd.DataFrame(rows, columns=subset_cols)

    if source_col:
        # Merge source information
        out_df = (
            tmp_df
            .groupby([art_col] + group_cols, as_index=False)
            .agg({source_col: _merge_source_series})
        )
        # Add link count (link_num)
        out_df["link_num"] = out_df[source_col].apply(
            lambda s: len(json.loads(s)) if s else 0
        )
        
        # Calculate occurrence count
        counts = (
            tmp_df
            .groupby([art_col] + group_cols)
            .size()
            .reset_index(name="Count")
        )
        out_df = out_df.merge(counts, on=group_cols + [art_col])   
    else:
        # Calculate occurrence count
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


def fine_str_to_int(x):
    s = str(x).strip()

    numeric_candidate = s.replace(",", "")
    if re.fullmatch(r"-?\d+", numeric_candidate):
        return int(numeric_candidate)
    else:
        return s

# -----------------------------------------
# Generate article statistics by fine range
# -----------------------------------------
def summarize_by_fine_range(df, art_col, fine_col, output_path, step = 10000) -> pd.DataFrame:
    subset_cols = [fine_col, art_col]
    subset = df[subset_cols].copy()

    subset["Penalty"] = subset["Fine"].map(fine_str_to_int)

    # Separate numeric and non-numeric fine values
    numeric_df = subset[subset["Penalty"].apply(lambda v: isinstance(v, int))].copy()
    string_df = subset[~subset["Penalty"].apply(lambda v: isinstance(v, int))].copy()
    '''
    print(numeric_df.head(10))
    print("\n================\n")
    print(string_df.head(10))
    '''

    # Process numeric fine ranges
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

        # Fine Range × Quoted Art. count aggregation
        df_num = (
            pd.DataFrame(rows, columns=["Fine Range", "Quoted Art."])
            .groupby(["Fine Range", "Quoted Art."])
            .size()
            .reset_index(name="Count")
        )

        '''
        # Fine Range count aggregation
        df_num = (
            df_num.groupby("Fine Range", as_index=False)
            .agg({
                "Quoted Art.": lambda s: ", ".join(sorted(set(s))),
                "Count": "sum",
            })
            .rename(columns={"Count": "Counts"})
        )
        '''

        # Fix Fine Range ordering
        df_num["Fine Range"] = pd.Categorical(
            df_num["Fine Range"],
            categories=labels,
            ordered=True
        )
        df_num = df_num.sort_values("Fine Range").reset_index(drop=True)    
    else:
        df_num = pd.DataFrame(columns=["Fine Range", "Quoted Art.", "Count"])

    # Process string-based fine values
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
            # Fine Range count aggregation
            df_str = (
                df_str.groupby("Fine Range", as_index=False)
                .agg({
                    "Quoted Art.": lambda s: ", ".join(sorted(set(s))),
                    "Count": "sum",
                })
                .rename(columns={"Count": "Counts"})
            )
            '''

            # Concatenate string fine results below numeric results
            out_df = pd.concat([df_num, df_str], ignore_index=True)
        else:
            out_df = df_num
    else:
        out_df = df_num

    out_df.to_csv(output_path, index=False, encoding="utf-8-sig")
    return out_df





def run_article_analysis(
    df,
    mode: str,
    include_sector,
):
    out_dir  = Path("./Case/output"); out_dir.mkdir(parents=True, exist_ok=True)

    art_col = "Quoted Art."

    if mode == "1":
        out_path = out_dir / "counts_art.csv"
        counts_df = count_by_multi_group(
            df, art_col, out_path, group_cols=[]
        )
    elif mode == "2":
        out_path = out_dir / "counts_country.csv" 
        country_col = "Country" 
        counts_df = count_by_multi_group(
            df, art_col, out_path, group_cols=[country_col]
        ) 
        '''
        out_path = out_dir / "counts_sector.csv"
        sector_col = "Sector"

        counts_df = count_by_multi_group(
            df, art_col, out_path, group_cols=[sector_col]
        )
        ''' 
    elif mode == "3":
        out_path = out_dir / "counts_year_art.csv"
        date_col = "Date of Decision"

        df = df.copy()
        df["Year"] = extract_year_series(df[date_col])

        counts_df = count_by_multi_group(
            df, art_col, out_path, group_cols=["Year"]
        )
    elif mode == "4":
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
        raise ValueError(f"[INFO] Unsupported mode: {mode}")

    print(f"\n[DONE] Saved results: {out_path}\n")
    #print(counts_df.head(10))

    return counts_df, out_path