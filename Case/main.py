
import os
from pathlib import Path
import sys
import argparse
from datetime import datetime

from dotenv import load_dotenv
import google.generativeai as genai

from linkExample import llm_request_with_links
from analyseCase import read_csv_with_encodings, run_article_analysis
from crawlEnforcement import collect_cases_for_country, write_cases_to_csv

# -----------------------------------------
# Step 0. Set Crawling and Statistical Conditions
# -----------------------------------------
model_name = "gemini-2.5-flash"
search_query = "app consent"
sector = False  # Sector별 구분도 확인 필요 시
random_opt = True
random_link = 10

# 원하는 조항으로 변경
targets = [
    "Art. 6",
    "Art. 6 (1)",
    "Art. 6 (1) a)",
    "Art. 7", 
]


# -----------------------------------------
# Step 1. Crawl from GDPR Enforcement Tracker
# -----------------------------------------
ap = argparse.ArgumentParser()
ap.add_argument("--country", default="all_countries", help="국가명 (미지정 시 모든 국가 조회))")
ap.add_argument("--screenshot", type=str, default="", help="스크린샷 저장 경로 (미지정 시 캡처하지 않음)")
args = ap.parse_args()

# 스크린샷 경로 기본값 자동 생성
if args.screenshot.strip() == "auto":
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    screenshot_path = f"screenshot_{args.country.strip().upper().replace(' ','_')}_{ts}.png"
else:
    screenshot_path = args.screenshot if args.screenshot.strip() else None

enforcement_cases = collect_cases_for_country(
    args.country, screenshot_path, search_query
)

if len(enforcement_cases) == 0:
    print("No cases matching the conditions!")
    sys.exit("종료")
else:
    out_name = f"{args.country.strip().upper().replace(' ', '_')}_{search_query}.csv"
    write_cases_to_csv(out_name, cases=enforcement_cases, include_sector=sector)

# -----------------------------------------
# Step 2. Statistics by article
# -----------------------------------------
df = read_csv_with_encodings(out_name)

print("\n집계 모드를 선택하세요:")
print("1) 조항별")
#print("2) 나라 + 조항별")
print("2) 분야 + 조항별")
print("3) 년도 + 조항별")
print("4) 금액 범위 + 조항별")
print("5) 나라 + 년도 + 조항별")
print("6) 조항별 링크")
mode = input("번호 입력: ").strip() or "1"

enforcement_statics_df, enforcement_statics_path = run_article_analysis(df, mode, sector)

if (mode != "6"):
    sys.exit("종료")

# -----------------------------------------
# Step 3. Request for concrete cases from LLM
# -----------------------------------------
load_dotenv("./Case/.env")  
api_key = os.getenv("GOOGLE_API_KEY")

genai.configure(api_key=api_key)

model = genai.GenerativeModel(f"models/{model_name}")

date_str = datetime.now().strftime("%Y%m%d-%H%M%S")

out_path = Path(f"./Case/{model_name}_{date_str}_app consent.xlsx")

llm_request_with_links(
    enforcement_statics_df, 
    targets, 
    model, 
    out_path, 
    random_pick=random_opt, 
    k=random_link,
)
