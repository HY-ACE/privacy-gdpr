from io import BytesIO
import ast
import random
import time
from typing import Optional

from PyPDF2 import PdfReader
import requests
import pandas as pd
from bs4 import BeautifulSoup


# -----------------------------------------
# Filter GDPR provision entries by extracting detailed clauses before the first Unknown entry
# -----------------------------------------
def filter_quoted_art_before_unknown(
        df: pd.DataFrame, 
        stop_article: str = "Unknown",
) -> pd.DataFrame:
    col = "Quoted Art."
    series = df[col].astype(str) 
    
    # 1) Select detailed provisions rather than article-level entries
    paren_char = ")"
    mask_paren = series.str.contains(paren_char, regex=False, na=False)

    # 2) Find the index of the first 'Unknown' entry
    unknown_idx_series = df.index[series.str.contains(stop_article, na=False)]

    if len(unknown_idx_series) > 0:
        first_unknown_idx = unknown_idx_series[0]

        # Keep only rows before the first Unknown entry
        mask_before_unknown = df.index < first_unknown_idx
    else:
        # If no Unknown entry exists, include all rows
        mask_before_unknown = pd.Series(True, index=df.index)

    # 3) Filter rows that satisfy both conditions
    filtered_df = df[mask_paren & mask_before_unknown].copy()
    '''
    # Include all provisions before Unknown
    filtered_df = df[mask_before_unknown].copy()
    '''
    return filtered_df

# -----------------------------------------
# # Filter GDPR provision entries based on target provisions
# -----------------------------------------
def filter_quoted_art(
    df: pd.DataFrame,
    targets: list[str],
) -> pd.DataFrame:
    col = "Quoted Art."
    series = df[col].astype(str)
    
    mask = series.isin(targets)
    return df[mask].copy()

# -----------------------------------------
# Convert source strings into list format
# -----------------------------------------
def parse_source_to_list(df):
    df = df.copy()
    df["Source"] = df["Source"].apply(
        lambda x: ast.literal_eval(x) if isinstance(x, str) and x.startswith("[") else x
    )
    return df

# -----------------------------------------
# Extract link contents by detecting URL content types
# -----------------------------------------
def get_link_type(url):
    request_success = 0

    if pd.isna(url):        
        return "unknown", None, request_success
    if not url.startswith(("http://", "https://")):
        return "Not a URL", None, request_success

    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        }
        response = requests.get(url, allow_redirects=True, stream=True, headers=headers)

        response.raise_for_status()
        
        content_type = response.headers.get("Content-Type", "").lower()

        if "pdf" in content_type:
            type = "PDF"

            try:
                pdf_data = BytesIO(response.content)
                reader = PdfReader(pdf_data)
                page_text = ""
                for page in reader.pages:
                    page_text += page.extract_text() + "\n"
                    request_success = 1
            except Exception as e:
                print("[PDF parsing error]", e)
                page_text = "PDF parsing error"
        elif "html" in content_type:
            type = "HTML"
            try:
                soup = BeautifulSoup(response.text, "html.parser")
                # Remove unnecessary HTML elements
                for tag in soup(["script", "style", "nav", "footer", "header", "aside"]):
                    tag.decompose()        
                # page_title = soup.title.string.strip() if soup.title else "No Title"
                page_text = soup.get_text(separator="\n")
                
                page_text = page_text.replace("\t", " ")
                #page_text = re.sub(r"\s+", " ", page_text)
                raw_lines = page_text.splitlines()
                clean_lines= [line.strip() for line in raw_lines if line.strip()]  
                page_text = "\n".join(clean_lines)

                request_success = 1
            except Exception as e:
                print(f"[HTML processing error] {url} : {e}")
                page_text = "HTML processing error"
        elif content_type:
            type = f"Other ({content_type})"
            page_text = f"Unsupported content type: {content_type}"
        else:
            type = "Unknown"
            page_text = "Unknown content type"
        return type, page_text, request_success
    except requests.exceptions.RequestException:
        return "Link Request Failed", None, request_success

# -----------------------------------------
# 1. Select valid source links within character limits
# 2. Translate their contents
# -----------------------------------------
def select_with_index(
    src, 
    random_select, 
    k,
    model,
    max_chars,
):
    indexed = list(enumerate(src))
    
    if random_select:
        random.shuffle(indexed)
    
    picked = []
    max_trials = len(indexed)
    tried = 0

    for idx, url in indexed:
        if tried >= max_trials:
            break
        tried += 1

        link_type, page_text, success = get_link_type(url)

        # Exclude failed requests or empty text
        if success == 0 or not isinstance(page_text, str) or not page_text.strip():
            continue

        L = len(page_text)

        # Exclude contents exceeding the character limit
        if L > max_chars:
            continue

        # Request English translation
        prompt = f"""
        Translate the following text into clear, natural English.
        Preserve the original meaning exactly.
        Do not add explanations.

        {page_text}
        """

        try:
            print(f"[INFO] Translating row {idx}: {url}")
            response = model.generate_content(prompt)
            translated = response.text

            picked.append((idx, url, link_type, translated, success))
        except Exception as e:
            print("[FAIL] LLM request failed:", e)

            # Stop requesting when the daily quota limit is reached
            err_msg = str(e)
            TARGET_QUOTA_ID = "GenerateRequestsPerDayPerProjectPerModel-FreeTier"

            if TARGET_QUOTA_ID in err_msg:  
                break

        if len(picked) >= k:
            break

    return picked





# -----------------------------------------
# Extract GDPR non-compliance cases by requesting LLM analysis on selected links
# -----------------------------------------
def llm_request_with_links(
    df: pd.DataFrame,                   # GDPR Enforcement Tracker statistics by provision
    targets: list,
    model,
    out_path,
    random_pick=False,
    k=1,
    excel_path: Optional[str] = None,   # Existing translated link file path
):
    if excel_path:
        filtered_df = pd.read_excel(excel_path)
    else:
        # 1. Filter GDPR provisions + Parse source links
        filtered = filter_quoted_art(df, targets)
        filtered = parse_source_to_list(filtered)

        #print(filtered["Source"].apply(type).value_counts())  
        #print(filtered)

        # 2. Explode Source links (1 row = 1 link)
        filtered["tmp"] = filtered["Source"].apply(
            lambda x: select_with_index(
                x, 
                random_select=random_pick, 
                k=k,
                model=model,
                max_chars=200000,
            )
        )

        print(filtered["tmp"])
        print(filtered["tmp"].isna().all())
        if filtered["tmp"].apply(lambda x: isinstance(x, list) and len(x) == 0).any():
            print("[INFO] No translations generated due to LLM request limit")
            return 

        filtered = filtered.explode("tmp").reset_index(drop=True)
        filtered[["Select Source", "Source", "link_type", "page_text", "success"]] = filtered["tmp"].apply(pd.Series)
        filtered_df = filtered.drop(columns="tmp")

        filtered_df["Select Source"] += 1  
        
        filtered_df.to_excel("./Case/output/translated.xlsx", index=False)
        print("[DONE] Saved translated link file")

    #print(filtered_df)

    total = len(filtered_df)
    print(f"[INFO] Checking link types for {total} links")

    # 3. Request LLM analysis for each link
    start = time.time()

    llm_texts = []

    stop = 0
    for i, (idx, row) in enumerate(filtered_df.iterrows(), start=1):
        url = row["Source"]
        article = row["Quoted Art."]
        page_text = row["page_text"]
        success = row["success"]

        print(f"[{i}/{total}] Processing row {idx}: {url}")

        if success == 0:
            llm_text = " "
        else:
            try:
                prompt = build_prompt(article, page_text)
                #print(prompt)
                llm_response = model.generate_content(prompt)
                llm_text = getattr(llm_response, "text", None)
            except Exception as e:
                # print("LLM request failed!")
                print("[ERROR] LLM request failed:", e)
                time.sleep(60)

                # Stop the request when the daily quota limit is reached
                err_msg = str(e)
                TARGET_QUOTA_ID = "GenerateRequestsPerDayPerProjectPerModel-FreeTier"

                if TARGET_QUOTA_ID in err_msg:  
                    stop = 1
                    llm_text = "LLM request failed: Daily request quota exceeded"
                else:
                    llm_text = "LLM request failed: RPM, TPM, or other error"

        llm_texts.append(llm_text)

        if stop == 1:
            print("[WARNING] Daily request quota exceeded")
            break

    # 4. Update results
    n = len(llm_texts)
    filtered_df.loc[filtered_df.index[:n], "llm_summary"] = llm_texts

    end = time.time()
    print(f"[INFO] Total runtime: {end - start:.2f}s")

    # 5. Save results
    filtered_df.to_excel(out_path, index=False)
    print(f"[DONE] Created output file: {out_path}")

    return 


def build_prompt(article, page_text):
    prompt = f"""
    Summary format rules:
    1) (Short phrase summarizing the violation)
    Related GDPR: Art. x, Art. x, ...
    Full paragraph with related text: ...
    Non-compliance explanation: (Briefly explain in one or two lines)
        
    2) ...

    (Number the items according to the number of explicit non-compliance examples)
    (Do not repeat the same paragraph. Combine all clauses related to that paragraph)
    (Output the full paragraph in its entirety without using ellipses (...))
    (Even if the clause is the same, distinguish and list them separately by number when they belong to different paragraphs)

    Based on the PDF/HTML text below, summarize in explicit non-compliance examples related to GDPR Art. 5 (1) a), Art. 5 (1) c), Art. 6, Art. 6(1), Art. 13.

    ==== Text ====
    {page_text}

    """
    
    # MAX_CHARS = 17000
    # safe_prompt = prompt[:MAX_CHARS]

    return prompt