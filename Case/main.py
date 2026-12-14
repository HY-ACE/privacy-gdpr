import os
from pathlib import Path
import sys
import argparse
from datetime import datetime

from dotenv import load_dotenv
from google import genai

from linkExample import llm_request_with_links
from analyseCase import read_csv_with_encodings, run_article_analysis
from crawlEnforcement import collect_cases_for_country, write_cases_to_csv


# -----------------------------------------
# Gemini model wrapper (google.genai)
# -----------------------------------------
class GeminiModel:
    """
    Wraps the new google.genai client so code written for the old
    google.generativeai GenerativeModel (model.generate_content(...))
    keeps working without changes.
    """

    def __init__(self, client: genai.Client, model_name: str):
        self.client = client
        self.model_name = model_name

    def generate_content(self, contents, generation_config=None, **kwargs):
        config = kwargs.pop("config", None) or generation_config
        return self.client.models.generate_content(
            model=self.model_name,
            contents=contents,
            config=config,
        )


# -----------------------------------------
# Step 0. Set Crawling and Statistical Conditions
# -----------------------------------------
model_name = "gemini-2.5-flash"
search_query = ""
sector = False  
random_opt = True
random_link = 10

targets = [
    "Art. 6",
    "Art. 13",
    "Art. 5 (1) a)",
    "Art. 5 (1) c)",
    "Art. 6 (1)",
]


# -----------------------------------------
# Step 1. Crawl from GDPR Enforcement Tracker
# -----------------------------------------
ap = argparse.ArgumentParser()
ap.add_argument("--country", default="all_countries")
ap.add_argument("--screenshot", type=str, default="")
args = ap.parse_args()

# Generate the default screenshot path
if args.screenshot.strip() == "auto":
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    screenshot_path = f"screenshot_{args.country.strip().upper().replace(' ','_')}_{ts}.png"
else:
    screenshot_path = args.screenshot if args.screenshot.strip() else None

enforcement_cases = collect_cases_for_country(
    args.country, screenshot_path, search_query
)

if len(enforcement_cases) == 0:
    sys.exit("[EXIT] No matching cases found")
else:
    out_name = f"{args.country.strip().upper().replace(' ', '_')}_{search_query}.csv"
    out_path = f"./Case/output/{out_name}"
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    write_cases_to_csv(out_path, cases=enforcement_cases, include_sector=sector)


# -----------------------------------------
# Step 2. Statistics by article
# -----------------------------------------
df = read_csv_with_encodings(out_path)

print("\nSelect an aggregation mode:")
print("1) GDPR article")
print("2) GDPR article + Country")
#print("2) GDPR article + Sector")
print("3) GDPR article + Year")
print("4) GDPR article + Fine")
print("5) GDPR article + Country + Year")
print("6) GDPR article links")
mode = input("Enter option number: ").strip() or "1"

enforcement_statics_df, enforcement_statics_path = run_article_analysis(df, mode, sector)

if (mode != "6"):
    sys.exit("[EXIT] Analysis completed - Skipping LLM case analysis")


# -----------------------------------------
# Step 3. Request for concrete cases from LLM
# -----------------------------------------
load_dotenv("./.env")  
api_key = os.getenv("GOOGLE_API_KEY")
if not api_key:
    sys.exit("[EXIT] GOOGLE_API_KEY is not set in ./.env")

client = genai.Client(api_key=api_key)

model = GeminiModel(client, model_name)

date_str = datetime.now().strftime("%Y%m%d-%H%M%S")

out_path = Path(f"./Case/output/{model_name}_{date_str}_app consent.xlsx")

llm_request_with_links(
    enforcement_statics_df, 
    targets, 
    model, 
    out_path, 
    random_pick=random_opt, 
    k=random_link,
)
