import re
import csv
import json
import time
import random
from typing import Optional
from urllib.parse import urljoin
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
from bs4 import BeautifulSoup
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.support.ui import WebDriverWait, Select


BASE = "https://www.enforcementtracker.com/"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}


# -----------------------------------------
# Save screenshots of rendered pages to verify crawling results
# -----------------------------------------
def take_screenshot(driver, path: str, full_page: bool = True) -> None:
    try:
        if full_page:
            total_width = driver.execute_script("return document.body.scrollWidth")
            total_height = driver.execute_script("return Math.max(document.body.scrollHeight, document.documentElement.scrollHeight)")
            
            total_width = min(total_width or 1280, 4000)
            total_height = min(total_height or 2000, 12000)
            driver.set_window_size(total_width, total_height)
        driver.save_screenshot(path)
    except Exception as e:
        print(f"[WARN] Screenshot failed: {e}")

# -----------------------------------------
# Extract GDPR enforcement cases from a page table
# -----------------------------------------
def extract_cases_from_page(driver) -> list:
    rows_data = []

    table = driver.find_element(By.CSS_SELECTOR, "table")
    trs = table.find_elements(By.CSS_SELECTOR, "tbody tr")

    for i, tr in enumerate(trs, start=1):
        # No results found after filtering(<-"No fines match your filters.")
        row_text = (tr.get_attribute("textContent") or "").strip()
        if "No fines match" in row_text:
            continue

        try:
            etid_link = tr.find_element(By.CSS_SELECTOR, "td:nth-child(1) a")
            etid_text = (etid_link.get_attribute("textContent") or "").strip()  
            etid_match = re.search(r"ETid-(\d+)", etid_text)
            if not etid_match:
                continue
            etid = int(etid_match.group(1))

            country_elem = tr.find_element(By.CSS_SELECTOR, "td:nth-child(2) span")
            country = (country_elem.get_attribute("textContent") or "").strip()

            authority = (tr.find_element(By.CSS_SELECTOR, "td:nth-child(3)").get_attribute("textContent") or "").strip()
            date = (tr.find_element(By.CSS_SELECTOR, "td:nth-child(4)").get_attribute("textContent") or "").strip()

            fine_raw = (tr.find_element(By.CSS_SELECTOR, "td:nth-child(5)").get_attribute("textContent") or "").strip()
            fine_digits = re.sub(r"[^\d]", "", fine_raw)
            fine_int = int(fine_digits) if fine_digits else None

            controller = (tr.find_element(By.CSS_SELECTOR, "td:nth-child(6)").get_attribute("textContent") or "").strip()
            sector = (tr.find_element(By.CSS_SELECTOR, "td:nth-child(7)").get_attribute("textContent") or "").strip()
            quoted = (tr.find_element(By.CSS_SELECTOR, "td:nth-child(8)").get_attribute("textContent") or "").strip()

            rows_data.append({
                "ETid": etid,
                "Country": country,
                "Authority": authority,
                "Date of Decision": date,
                "Fine (€) (raw)": fine_raw,
                "Fine (€) (int)": fine_int,
                "Controller/Processor": controller,
                "Quoted Art.": quoted,
                "Source": [],       # by enrich_cases_with_original_sources()
                "Sector": sector,
            })

        except Exception:
            print(f"[WARN] Failed to parse row {i}")

    return rows_data

# -----------------------------------------
# Fetch original source links from an ETid detail page
# -----------------------------------------
def fetch_original_source_links(detail_url: str, session: requests.Session, timeout: int = 15) -> list:
    try:
        resp = session.get(detail_url, headers=HEADERS, timeout=timeout)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        links = soup.find_all("a", class_="et-source-link")
        hrefs = [a.get("href") for a in links if a.get("href")]
        return hrefs
    except Exception as e:
        print(f"[WARN] Failed to fetch original source links ({detail_url}): {e}")
        return []

# -----------------------------------------
# Add original source links to collected cases
# -----------------------------------------
def enrich_cases_with_original_sources(cases: list, max_workers: int = 5) -> list:
    if not cases:
        return cases

    session = requests.Session()
    total = len(cases)
    print(f"[INFO] Starting original source collection from {total} detail pages (concurrent workers: {max_workers})")

    def _job(case):
        time.sleep(random.uniform(0.05, 0.2))
        detail_url = urljoin(BASE, f"/ETid-{case['ETid']}")
        links = fetch_original_source_links(detail_url, session)
        return case, links

    done = 0
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = [executor.submit(_job, c) for c in cases]
        for future in as_completed(futures):
            case, links = future.result()
            case["Source"] = links
            done += 1
            if done % 100 == 0 or done == total:
                print(f"[INFO] Original source collection progress: {done}/{total}")

    session.close()
    return cases

# -----------------------------------------
# Select a country from the Country dropdown
# -----------------------------------------
def select_country(driver, country_name: str) -> bool:
    try:
        select_el = driver.find_element(
            By.XPATH, "//label[.//span[normalize-space(text())='Country']]/select"
        )
        Select(select_el).select_by_value(country_name.strip().upper())
        return True
    except Exception as e:
        print(f"[WARN] Failed to select country ('{country_name}'): {e}")
        return False

# -----------------------------------------
# Extract and log the match count from the filter bar
# -----------------------------------------
def log_match_count(driver) -> None:
    try:
        body_text = driver.find_element(By.TAG_NAME, "body").text
        m = re.search(r"([\d,]+)\s+of\s+([\d,]+)\s+fines match", body_text)
        if m:
            print(f"[INFO] Filter result: {m.group(1)} of {m.group(2)} fines match")
    except Exception as e:
        print(f"[WARN] Failed log_match_count : {e}")

# -----------------------------------------
# Click the "Load more" button until all rows are loaded
# -----------------------------------------
def click_load_more_until_done(driver, stall_limit: int = 3) -> None:
    prev_row_count = -1
    stall_count = 0

    while True:
        try:
            btn = driver.find_element(By.XPATH, "//button[contains(., 'Load more')]")
        except Exception:
            break  # Button element not found

        if not btn.is_displayed():
            break   # x-show="hasMore" is false → no more rows to load

        driver.execute_script("arguments[0].click();", btn)
        time.sleep(0.3)  # Wait for page load

        current_row_count = len(driver.find_elements(By.CSS_SELECTOR, "table tbody tr"))
        if current_row_count <= prev_row_count:
            stall_count += 1
            if stall_count >= stall_limit:
                print(
                    f"[WARN] Stopped because the row count did not increase "
                    f"after {stall_limit} consecutive 'Load more' clicks "
                    f"(current rows: {current_row_count})"
                )
                break
        else:
            stall_count = 0
        prev_row_count = current_row_count





# -----------------------------------------
# 1. Apply country filter + Save screenshot if enabled
# 2. Load all cases 
# 3. Extract case information
# -----------------------------------------
def collect_cases_for_country(country_id: str, 
                              screenshot_path: Optional[str] = None,
                              search_query: str = ""):
    country_id = (country_id or "").strip()
    all_cases = []

    chrome_opts = ChromeOptions()
    chrome_opts.add_argument("--headless=new")
    chrome_opts.add_argument("--window-size=1280,1000")
    driver = webdriver.Chrome(options=chrome_opts)
    wait = WebDriverWait(driver, 20)

    try:
        driver.get(BASE)

        # Wait initial table rendering
        wait.until(lambda d: len(d.find_elements(By.CSS_SELECTOR, "table tbody tr td a")) > 0
                              or "No fines match" in d.page_source)

        # Apply country filter
        if country_id.lower() not in ("", "all_countries", "all"):
            select_country(driver, country_id)
            time.sleep(0.3)

        # Enter search query 
        if search_query:
            search_box = driver.find_element(
                By.CSS_SELECTOR, "input[type='search']"
            )
            search_box.clear()
            search_box.send_keys(search_query)
            time.sleep(0.5)

        # Check the number of matched cases after applying filters
        log_match_count(driver)

        if screenshot_path:
            take_screenshot(driver, screenshot_path, full_page=True)
            print(f"[INFO] Screenshot saved: {screenshot_path}")

        # Click "Load more" until all filtered results are loaded
        click_load_more_until_done(driver)

        all_cases = extract_cases_from_page(driver)

    finally:
        driver.quit()

    # Collect original source links from static detail pages
    if all_cases:
        all_cases = enrich_cases_with_original_sources(all_cases)

    print(f"[DONE] {len(all_cases)} rows collected for {country_id}")
    return all_cases





def write_cases_to_csv(out_name, cases, include_sector=False):
    cols = ["ETid", "Country", "Authority", "Date of Decision", "Fine", "Controller/Processor", "Quoted Art.", "Source"]
    if include_sector:
        cols.append("Sector")

    with open(out_name, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()

        for row in cases:
            links = row.get("Source", [])
            if isinstance(links, list):
                links_str = json.dumps(links, ensure_ascii=False)
            else:
                links_str = json.dumps([links], ensure_ascii=False) if links else "[]"

            row_dict = {
                "ETid": row.get("ETid", ""),
                "Country": row.get("Country", ""),
                "Authority": row.get("Authority", ""),
                "Date of Decision": row.get("Date of Decision", ""),
                "Fine": row.get("Fine (€) (raw)", ""),
                "Controller/Processor": row.get("Controller/Processor", ""),
                "Quoted Art.": row.get("Quoted Art.", ""),
                "Source": links_str,
            }

            if include_sector:
                row_dict["Sector"] = row.get("Sector", "")

            w.writerow(row_dict)

    print(f"[DONE] {len(cases)} rows written → {out_name}")