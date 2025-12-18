"""
Enforcement Tracker: 국가 필터 활성화 → 메인 목록 스크린샷(선택) → ETid 수집 → CSV 저장
(상세 페이지 크롤/통계 없음, 최소 기능)
"""
import re
import csv
import json
import time
from typing import Optional
from urllib.parse import urljoin

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

BASE = "https://www.enforcementtracker.com/"

# -----------------------------------------
# 함수: take_screenshot
# 기능: 현재까지 브라우저에 렌더링된 화면을 PNG로 저장
# -----------------------------------------
def take_screenshot(driver, path: str, full_page: bool = True) -> None:
    try:
        if full_page:
            total_width = driver.execute_script("return document.body.scrollWidth")
            total_height = driver.execute_script("return Math.max(document.body.scrollHeight, document.documentElement.scrollHeight)")
            # 크기 제한
            total_width = min(total_width or 1280, 4000)
            total_height = min(total_height or 2000, 12000)
            driver.set_window_size(total_width, total_height)
        driver.save_screenshot(path)
    except Exception as e:
        print(f"[WARN] Screenshot failed: {e}")

# -----------------------------------------
# 함수: extract_cases_from_page
# 기능: 현재 페이지의 표(<table>)에서 각 행(row)을 파싱하여
#       ETid, Country, Date of Decision, Fine, Quoted Art. 등을 수집
# -----------------------------------------
def extract_cases_from_page(driver) -> list:
    rows_data = []

    tbodys = driver.find_element(By.CSS_SELECTOR, "#penalties > tbody")
    trs = tbodys.find_elements(By.CSS_SELECTOR, "tr")
    # print(f"[INFO] 현재 페이지에서 {len(trs)}개의 <tr> 행을 발견했습니다.")

    for i, tr in enumerate(trs, start=1):
        try:
            # Sector 탐색
            sector_elem = tr.find_element(By.CSS_SELECTOR, "td:nth-child(8)")
            sector = (sector_elem.get_attribute("textContent") or "").strip()
            # print(sector)

            '''
            # 원하는 Sector만 필터링
            # 현재 코드는 Media, Telecoms and Broadcasting 분야만 필터링
            if sector != "Media, Telecoms and Broadcasting":
                continue
            '''

            # 각 열을 명시적으로 지정
            etid_elem = tr.find_element(By.CSS_SELECTOR, f"td.sorting_1 > a")
            country_elem = tr.find_element(By.CSS_SELECTOR, f"td:nth-child(3)")
            date_elem = tr.find_element(By.CSS_SELECTOR, f"td:nth-child(5)")
            fine_elem = tr.find_element(By.CSS_SELECTOR, f"td:nth-child(6)")
            quoted_elem = tr.find_element(By.CSS_SELECTOR, f"td:nth-child(9)")

            links = tr.find_elements(By.CSS_SELECTOR, f"td:nth-child(12) > a")
            hrefs = []
            for a in links:
                href = a.get_attribute("href")
                if href:
                    hrefs.append(href)

            # 값 추출
            etid_href = etid_elem.get_attribute("href")
            etid_match = re.search(r"/ETid-(\d+)", etid_href or "")
            etid = int(etid_match.group(1)) if etid_match else None

            country = (country_elem.text or "").strip().replace('"', '')
            date = (date_elem.text or "").strip()
            fine_raw = (fine_elem.text or "").strip()
            fine_digits = re.sub(r"[^\d]", "", fine_raw)
            fine_int = int(fine_digits) if fine_digits else None
            quoted = (quoted_elem.text or "").strip()

            rows_data.append({
                "ETid": etid,
                "Country": country,
                "Date of Decision": date,
                "Fine (€) (raw)": fine_raw,
                "Fine (€) (int)": fine_int,
                "Quoted Art.": quoted,
                "Source": hrefs,
                "Sector": sector,
            })

        except Exception as e:
            #print(f"[WARN] {i}번째 행 파싱 중 오류 발생: {e}")
            print(f"[WARN] {i}번째 행 파싱 중 오류 발생")

    return rows_data

# -----------------------------------------
# 함수: collect_cases_for_country
# 기능: Selenium으로 사이트를 열고 국가 필터를 활성화한 뒤
#       (옵션) 스크린샷 저장 → 모든 페이지에서 ETid 수집하여 반환
# -----------------------------------------
def collect_cases_for_country(country_id: str, 
                              screenshot_path: Optional[str] = None,
                              search_query: str = ""):
    country_id = country_id.strip().upper()
    all_cases = []

    chrome_opts = ChromeOptions()
    chrome_opts.add_argument("--headless=new")
    chrome_opts.add_argument("--window-size=1280,1000")
    driver = webdriver.Chrome(options=chrome_opts)
    wait = WebDriverWait(driver, 20)

    try:
        driver.get(BASE)

        # 국기 앵커 로드 대기
        wait.until(EC.presence_of_all_elements_located((By.CSS_SELECTOR, "a.country_selector")))

        # (방법1) JS 함수 직접 호출
        try:
            driver.execute_script(f"if (window.draw_Countries) draw_Countries('{country_id}');")
        except Exception:
            pass
        # (방법2) 클릭을 통한 필터 적용 (방법1 실패 대비)
        try:
            elem = driver.find_element(By.XPATH, f"//a[@class='country_selector' and @id='{country_id}']")
            driver.execute_script("arguments[0].click();", elem)
        except Exception:
            elems = driver.find_elements(By.CSS_SELECTOR, "a.country_selector")
            match = next((e for e in elems if (e.get_attribute('id') or '').strip().upper() == country_id), None)
            if not match:
                raise RuntimeError(f"국가 id='{country_id}' 버튼을 찾지 못했습니다.")
            driver.execute_script("arguments[0].click();", match)

        # 첫 데이터 로드 대기
        wait.until(lambda d: any("ETid-" in (a.get_attribute("href") or "") for a in d.find_elements(By.TAG_NAME, "a")))

        # Search 박스에 "app" 입력
        search_box = driver.find_element(
            By.CSS_SELECTOR, "#penalties_filter input[type='search']"
        )
        search_box.clear()
        search_box.send_keys(search_query)

        # 테이블이 필터링될 시간을 조금 기다림
        time.sleep(2)

        # ---- 스크린샷 옵션 활성화 시 저장(필터가 적용된 상태) ----
        if screenshot_path:
            take_screenshot(driver, screenshot_path, full_page=True)
            print(f"[INFO] Screenshot saved: {screenshot_path}")

        # 페이지 순회 시작
        page_num = 1
        while True:
            page_cases = extract_cases_from_page(driver)
            '''
            if not page_cases:
                print(f"[PAGE {page_num}] No rows found.")
                break
            '''
            all_cases.extend(page_cases)
            print(f"[PAGE {page_num}] {len(page_cases)} rows collected (Total: {len(all_cases)})")

            # NEXT 버튼 찾기
            try:
                next_btn = driver.find_element(By.XPATH, "//a[contains(text(),'Next') and not(contains(@class,'disabled'))]")
            except:
                print("[INFO] 마지막 페이지 도달")
                break

            driver.execute_script("arguments[0].click();", next_btn)
            page_num += 1

            wait.until(lambda d: any("ETid-" in (a.get_attribute("href") or "") for a in d.find_elements(By.TAG_NAME, "a")))

    finally:
        driver.quit()

    print(f"[DONE] {len(all_cases)} rows collected for {country_id}")
    return all_cases

# -----------------------------------------
# 함수: write_cases_to_csv
# 기능: 수집한 처벌 사례를 CSV로 저장
# -----------------------------------------
def write_cases_to_csv(out_name, cases, include_sector=False):
    cols = ["ETid", "Country", "Date of Decision", "Fine", "Quoted Art.", "Source"]
    
    if include_sector:
        cols.insert(-1, "Sector")

    with open(out_name, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()

        for row in cases:
            # Source(링크) 전처리
            links = row.get("Source", [])
            if isinstance(links, list):
                links_str = json.dumps(links, ensure_ascii=False)
            else:
                links_str = json.dumps([links], ensure_ascii=False) if links else "[]"

            row_dict = {
                "ETid": row.get("ETid", ""),
                "Country": row.get("Country", ""),
                "Date of Decision": row.get("Date of Decision", ""),
                "Fine": row.get("Fine (€) (raw)", ""),
                "Quoted Art.": row.get("Quoted Art.", ""),
                "Source": links_str,
            }

            if include_sector:
                row_dict["Sector"] = row.get("Sector", "")

            w.writerow(row_dict)

    print(f"[DONE] {len(cases)} rows written → {out_name}")