from datetime import datetime
from dotenv import load_dotenv

import os
import time
import requests

from tqdm import tqdm

load_dotenv("./.env")
TOKEN = os.getenv("GITHUB_TOKEN")
HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "Accept": "application/vnd.github+json"
}

SEARCH_URL = "https://api.github.com/search/repositories"
REPO_URL = "https://api.github.com/repos"

# Set the target app creation date(created_at)
START_YEAR = 2021
START_MONTH = 1
END_YEAR = 2026
END_MONTH = 3

LANGUAGE = "java"


def generate_months(start_y, start_m, end_y, end_m):
    months = []
    y, m = start_y, start_m
    while (y < end_y) or (y == end_y and m <= end_m):
        months.append(f"{y}-{m:02d}")
        m += 1
        if m == 13:
            m = 1
            y += 1
    return months

def search_repos(year_month, pages=10):
    repos = set()

    for page in range(1, pages + 1):
        params = {
            "q": f"pushed:{year_month} topic:android language:{LANGUAGE}",
            "per_page": 100,
            "page": page
        }

        resp = requests.get(SEARCH_URL, headers=HEADERS, params=params)

        if resp.status_code == 403:
            print(f"[blocked] {year_month} page {page}")
            break

        resp.raise_for_status()
        items = resp.json().get("items", [])

        if not items:
            break

        for repo in items:
            repos.add(repo["full_name"])

        print(f"[search] {year_month} page {page} ({len(repos)})")
        time.sleep(2)  

    return repos

def has_policy_html(repo):
    """
    repo: 'owner/name'
    """
    candidate_paths = [
        "policy.html",
        "privacy.html",
        "privacy-policy.html",
        "policy.md",
        "privacy.md",
        "privacy-policy.md",
        "docs/privacy.html",
        "docs/privacy.md",
        "legal/privacy.html",
        "legal/privacy-policy.md",
        "legal/PRIVACY-POLICY.md",
    ]

    for path in candidate_paths:
        #print(repo)
        url = f"https://api.github.com/repos/{repo}/contents/{path}"
        resp = requests.get(url, headers=HEADERS)

        if resp.status_code == 200:
            return True

        if resp.status_code not in (404, 403):
            print(f"  ⚠ Unexpected status {resp.status_code} for {repo}/{path}")

        time.sleep(0.5) 

    return False

def save_month_result(filename, month, repos):    
    with open(filename, "a", encoding="utf-8") as f:
        f.write(f"### {month}\n")
        
        if not repos:
            return
    
        for repo in repos:
            f.write(repo + "\n")
        f.write("\n")
        f.flush()


def main():
    run_ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_file = f"./Injection/output/{LANGUAGE}_policy_repos_{run_ts}.txt"

    os.makedirs(os.path.dirname(output_file), exist_ok=True)

    with open(output_file, "a", encoding="utf-8") as f:
        f.write(f"# Run started at {datetime.now().isoformat()}\n\n")

    months = generate_months(
        START_YEAR, START_MONTH,
        END_YEAR, END_MONTH
    )

    total_count = 0

    try:
        for ym in months:
            matched_this_month = []

            print(f"\n=== Searching {ym} ===")
            repos = search_repos(year_month=ym, pages=10)

            for repo in tqdm(
                repos,
                desc=f"{ym} checking policy.html",
                unit="repo"
            ):
                try:
                    if has_policy_html(repo):
                        matched_this_month.append(repo)
                        total_count += 1
                        tqdm.write(f"  ✔ policy.html found: {repo}")

                    time.sleep(1)

                except Exception as e:
                    tqdm.write(f" ⚠ Error {repo}: {e}")

            # Perform an intermediate save each month
            save_month_result(output_file, ym,matched_this_month)
            print(f"[SAVE] Saved {len(matched_this_month)} repos for {ym}")

    except KeyboardInterrupt:
        print("\n ⚠ KeyboardInterrupt detected.")
        save_month_result(output_file, ym,matched_this_month)
        print(f"[SAVE] Saving progress and exiting: {len(matched_this_month)} repos for {ym}")

    print("\n============================")
    print(f"[END] Total repos with policy.html: {total_count}")
    print(f"[END] Output file: {output_file}")


if __name__ == "__main__":
    main()