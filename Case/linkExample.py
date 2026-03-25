from io import BytesIO
import ast
import random
import time
from typing import Optional

from PyPDF2 import PdfReader
import requests
import pandas as pd
from bs4 import BeautifulSoup


# ===========================================
# Article별 link 모음 csv 열고 전처리
# ===========================================
def filter_quoted_art_before_unknown(
        df: pd.DataFrame, 
        stop_article: str = "Unknown",
) -> pd.DataFrame:
    col = "Quoted Art."
    series = df[col].astype(str) 
    
    # 1) ')' 포함 여부
    paren_char = ")"
    mask_paren = series.str.contains(paren_char, regex=False, na=False)

    # 2) 'Unknown' 처음 등장 인덱스 찾기
    unknown_idx_series = df.index[series.str.contains(stop_article, na=False)]

    if len(unknown_idx_series) > 0:
        first_unknown_idx = unknown_idx_series[0]
        # df.index < first_unknown_idx에 따라 True/False 반환 
        mask_before_unknown = df.index < first_unknown_idx
    else:
        # Unknown이 없다면 전체를 대상으로 )
        mask_before_unknown = pd.Series(True, index=df.index)

    # 3) 두 조건 모두 만족하는 행만
    filtered_df = df[mask_paren & mask_before_unknown].copy()
    '''
    # Unknown 위 모든 조항에 대해 수행하고 싶을 때
    filtered_df = df[mask_before_unknown].copy()
    '''
    return filtered_df

# ===========================================
# Quoted Art. 값이 targets 중 하나인 행만 선택
# ===========================================
def filter_quoted_art(
    df: pd.DataFrame,
    targets: list[str],
) -> pd.DataFrame:
    col = "Quoted Art."
    series = df[col].astype(str)
    
    mask = series.isin(targets)
    return df[mask].copy()

# ===========================================
# 문자열로 된 link 리스트를 진짜 리스트로 변경
# ===========================================
def parse_source_to_list(df):
    df = df.copy()
    df["Source"] = df["Source"].apply(
        lambda x: ast.literal_eval(x) if isinstance(x, str) and x.startswith("[") else x
    )
    return df

# ===========================================
# 각 링크 타입 검사 
# ===========================================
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
        # 먼저 HEAD 요청 시도
        # timeout 파라미터 할? 말?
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
                print("PDF 파싱 실패:", e)
                page_text = "PDF 파싱 실패"
        elif "html" in content_type:
            type = "HTML"
            try:
                soup = BeautifulSoup(response.text, "html.parser")
                # page_title = soup.title.string.strip() if soup.title else "제목 없음"
                for tag in soup(["script", "style", "nav", "footer", "header", "aside"]):
                    tag.decompose()        
                page_text = soup.get_text(separator="\n")
                
                page_text = page_text.replace("\t", " ")
                #page_text = re.sub(r"\s+", " ", page_text)
                raw_lines = page_text.splitlines()
                clean_lines= [line.strip() for line in raw_lines if line.strip()]  # 빈 줄 제거]
                page_text = "\n".join(clean_lines)

                request_success = 1
            except Exception as e:
                print(f"[HTML 처리 오류] {url} : {e}")
                page_text = "HTML 처리 오류"
        elif content_type:
            type = f"Other ({content_type})"
            page_text = f"지원하지 않는 콘텐츠 타입: {content_type}"
        else:
            type = "Unknown"
            page_text = "콘텐츠 타입을 알 수 없음"
        return type, page_text, request_success
    except requests.exceptions.RequestException:
        return "Link Request Failed", None, request_success

# ===========================================
# Source의 모든 링크에서 랜덤 k개 링크 선택
# max_chars를 넘지 않는 링크로 선택
# ===========================================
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

        # 요청 실패/텍스트 없음이면 제외
        if success == 0 or not isinstance(page_text, str) or not page_text.strip():
            continue

        L = len(page_text)

        # 너무 길면 제외(=교체)
        if L > max_chars:
            continue

        # 영어 번역 요청
        prompt = f"""
        Translate the following text into clear, natural English.
        Preserve the original meaning exactly.
        Do not add explanations.

        {page_text}
        """

        try:
            print(f"[번역] row {idx} 처리 중: {url}")
            response = model.generate_content(prompt)
            translated = response.text

            picked.append((idx, url, link_type, translated, success))
        except Exception as e:
            print("LLM 호출 실패:", e)

            # RPD(일일 최대 요청 수) 도달 시 쿼리 요청 중단
            err_msg = str(e)
            TARGET_QUOTA_ID = "GenerateRequestsPerDayPerProjectPerModel-FreeTier"

            if TARGET_QUOTA_ID in err_msg:  
                break

        if len(picked) >= k:
            break

    return picked

# ===========================================
# 기능: LLM 사례 추출 요청
# ===========================================
def llm_request_with_links(
    df: pd.DataFrame,                   # GDPR Enforcement Tracker 조항별 통계
    targets: list,
    model,
    out_path,
    random_pick=False,
    k=10,
    excel_path: Optional[str] = None,   # 무작위 랜덤 링크 번역본 파일이 있을 경우
):
    if excel_path:
        filtered_df = pd.read_excel(excel_path)
    else:
        # 1. 조항 필터링 + Source 파싱
        filtered = filter_quoted_art(df, targets)
        filtered = parse_source_to_list(filtered)

        #print(filtered["Source"].apply(type).value_counts())  # Source 타입 확인
        #print(filtered)

        # 2. Source explode (1행 = 1링크)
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
            print("LLM 요청 한도로 수행한 번역 없음")
            return 

        filtered = filtered.explode("tmp").reset_index(drop=True)
        filtered[["Select Source", "Source", "link_type", "page_text", "success"]] = filtered["tmp"].apply(pd.Series)
        filtered_df = filtered.drop(columns="tmp")

        # 1부터 시작하는 인덱스
        filtered_df["Select Source"] += 1  
        
        filtered_df.to_excel("./Case/output/translated.xlsx", index=False)
        print("[DONE] 번역 파일 저장")

    '''
    # =================================================
    # 중복 Source + 다중 조항 묶기
    # 링크 동일할 때, 단일 조항 vs. 다중 조항 응답 차이 비교하기 위한 코드
    grouped_df = (
        filtered_df.groupby("Source", as_index=False)
        .agg(
            Quoted_Art=("Quoted Art.", lambda x: ", ".join(sorted(set(x)))),
            Quoted_Art_Count=("Quoted Art.", lambda x: len(set(x)))
        )
    )

    grouped_filtered = grouped_df[grouped_df["Quoted_Art_Count"] >= 2]
    grouped_filtered = grouped_filtered.rename(
        columns={"Quoted_Art": "Quoted Art."}
    )

    grouped_filtered = grouped_filtered[["Source", "Quoted Art."]]
    grouped_filtered = grouped_filtered.reindex(columns=filtered_df.columns)

    filtered_df = pd.concat(
        [filtered_df, grouped_filtered],
        ignore_index=True
    )
    # =================================================
    '''

    #print(filtered_df)

    total = len(filtered_df)
    print(f"총 {total}개 링크 타입 검사 시작")

    # 3. 링크별 요청 (LLM 호출)
    start = time.time()

    llm_texts = []

    stop = 0
    for i, (idx, row) in enumerate(filtered_df.iterrows(), start=1):
        #'''
        # 초기 1개 응답만 확인
        if i > 1:   
            break
        #'''
        url = row["Source"]
        article = row["Quoted Art."]
        page_text = row["page_text"]
        success = row["success"]

        print(f"[{i}/{total}] row {idx} 처리 중: {url}")

        if success == 0:
            llm_text = " "
        else:
            try:
                prompt = build_prompt(article, page_text)
                #print(prompt)
                llm_response = model.generate_content(prompt)
                llm_text = getattr(llm_response, "text", None)
            except Exception as e:
                #print("LLM 호출 실패!")
                print("LLM 호출 실패:", e)
                time.sleep(60)

                # RPD(일일 최대 요청 수) 도달 시 쿼리 요청 중단
                err_msg = str(e)
                TARGET_QUOTA_ID = "GenerateRequestsPerDayPerProjectPerModel-FreeTier"

                if TARGET_QUOTA_ID in err_msg:  
                    stop = 1
                    llm_text = f"LLM 호출 실패: RPD(일일 최대 요청 수) 초과"
                else:
                    llm_text = "LLM 호출 실패 - RPM(분당 최대 요청 수), TPM(분당 최대 입력 토큰 수) 혹은 기타 오류"

        llm_texts.append(llm_text)

        if stop == 1:
            print("일일 요청 한도 초과!")
            break

    # 4. 결과 반영
    n = len(llm_texts)
    filtered_df.loc[filtered_df.index[:n], "llm_summary"] = llm_texts

    end = time.time()
    print(f"전체 실행 시간: {end - start:.2f}초")

    # 5. 저장
    filtered_df.to_excel(out_path, index=False)
    print(f"[DONE] {out_path} 파일 생성")

    return 

# ===========================================
# 프롬프트 설정
# ===========================================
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
    
    MAX_CHARS = 17000
    safe_prompt = prompt[:MAX_CHARS]

    return prompt