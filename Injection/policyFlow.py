import os
import re
import sys

# ==============================
# 초기 설정 및 입력 처리
# ==============================

# CLI 인자에서 프로젝트 경로 받기
if len(sys.argv) < 2:
    print("사용법: python scan_privacy.py <프로젝트_경로>")
    sys.exit(1)

PROJECT_ROOT = sys.argv[1]

# 경로 존재 여부 확인
if not os.path.exists(PROJECT_ROOT):
    print(f"경로가 존재하지 않습니다: {PROJECT_ROOT}")
    sys.exit(1)

# 결과 저장 구조
results = {
    "xml_intents": [],   # XML 기반 진입점
    "activities": [],    # Activity 관련
    "file_loads": [],    # HTML 로딩 코드
    "gradle": [],        # gradle 처리
    "docs": []           # 문서 파일
}

# 탐지 키워드
KEYWORDS = ["privacy", "policy", "legal", "gdpr"]

# 스캔 제외 디렉토리
SKIP_DIRS = ["build", ".git", ".gradle", ".idea"]


# ==============================
# 파일 탐색 관련 함수
# ==============================

def should_skip_dir(root):
    """불필요한 디렉토리 제외"""
    parts = root.split(os.path.sep)
    return any(d in parts for d in SKIP_DIRS)


def is_allowed_path(root, file):
    """
    app/src/main 중심으로 스캔 범위 제한
    """
    root_norm = root.replace("\\", "/")
    in_app = "/app/" in root_norm or root_norm.endswith("/app")

    if in_app:
        if file.endswith(".gradle"):
            return True
        if "/app/src/main/" in root_norm:
            return True
        return False

    return True


def walk_files():
    """
    프로젝트 전체 파일 순회
    - values-* 폴더 제거
    - skip dirs 제거
    - allowed path 필터 적용
    """
    for root, dirs, files in os.walk(PROJECT_ROOT):

        root_norm = root.replace("\\", "/")

        # values-* 폴더 제외 -> values/ 한 버전만 검사 
        if "/values-" in root_norm:
            continue

        # 불필요 디렉토리 제거
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]

        if should_skip_dir(root):
            continue

        for f in files:
            if not is_allowed_path(root, f):
                continue

            yield root, f


def extract_snippet(content, keyword, context_lines=2):
    """
    keyword가 포함된 라인 기준으로 위아래 N줄 추출
    """
    lines = content.splitlines()

    for i, line in enumerate(lines):
        if keyword.lower() in line.lower():
            start = max(0, i - context_lines)
            end = min(len(lines), i + context_lines + 1)

            snippet = "\n".join(lines[start:end])
            return snippet.strip()

    return ""


# ==============================
# 파일 읽기
# ==============================

def read_file(path):
    """파일 안전하게 읽기"""
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            return f.read()
    except:
        return ""


# ==============================
# 탐지 로직
# ==============================

def scan_xml_intents():
    """
    XML에서 privacy 관련 진입점 탐지
    - intent 기반 Activity 연결
    - menu item 기반 UI 진입
    """
    for root, f in walk_files():
        if not f.endswith(".xml"):
            continue

        path = os.path.join(root, f)
        content = read_file(path)
        content_lower = content.lower()

        matched_keywords = [k for k in KEYWORDS if k in content_lower]
        if not matched_keywords:
            continue

        found = False
        reason = None

        # intent 기반 탐지
        if "<intent" in content_lower:
            found = True
            reason = "Intent-filter related to privacy/legal"

        # menu 기반 탐지
        if "<item" in content_lower:
            found = True
            reason = "Menu item related to privacy/legal"

        if found:
            for k in matched_keywords:  # 키워드별로 저장
                results["xml_intents"].append({
                    "path": path,
                    "reason": f"{reason} (keyword: {k})",
                    "snippet": extract_snippet(content, k)
                })


def scan_activities():
    """
    Privacy 관련 Activity 클래스 탐지
    (클래스 이름 기준)
    """
    for root, f in walk_files():
        if f.endswith((".java", ".kt")):
            path = os.path.join(root, f)
            content = read_file(path)

            pattern = r'(class|object|data\s+class)\s+(\w*(?:' + '|'.join(KEYWORDS) + ')\w*)'

            matches = re.findall(pattern, content, re.IGNORECASE)

            for match in matches:
                class_name = match[1]  # 실제 클래스 이름

                results["activities"].append({
                    "path": path,
                    "reason": f"Class/Object '{class_name}' contains privacy-related keyword",
                    "snippet": extract_snippet(content, class_name)
                })


def scan_activity_navigation():
    """
    Privacy 관련 화면 이동 코드 탐지
    (Intent 기반)
    """
    for root, f in walk_files():
        if not f.endswith((".java", ".kt")):
            continue

        path = os.path.join(root, f)
        content = read_file(path)
        content_lower = content.lower()

        # A Activity 코드에서 privacy 관련된 거 있는지 확인
        if any(k in content_lower for k in ["legal", "privacy"]):

            # Intent로 이동하는 B Activity 추출
            matches = re.findall(
                r'new\s+Intent\s*\(.*?,\s*(\w+)\.class',
                content
            )

            for target in matches:
                # B Activity 파일 찾기
                for root2, f2 in walk_files():
                    if f2.endswith((".java", ".kt")) and target in f2:

                        b_path = os.path.join(root2, f2)
                        b_content = read_file(b_path)
                        b_lower = b_content.lower()

                        if any(k in b_lower for k in ["legal", "privacy"]):
                            # A 경로 저장
                            results["activities"].append({
                                "path": path,  
                                "reason": f"Navigated to privacy-related Activity ({b_path})",
                                "snippet": "\t(Activity Navigation)"  # extract_snippet(b_content, "legal") or extract_snippet(b_content, "privacy")
                            })

                            # B 경로 저장
                            results["activities"].append({
                                "path": b_path,  
                                "reason": f"Navigated from privacy-related Activity ({path})",
                                "snippet": "\t(Activity Navigation)"  # extract_snippet(b_content, "legal") or extract_snippet(b_content, "privacy")
                            })


def scan_file_loading():
    """
    HTML 파일 로딩 코드 탐지
    (WebView, openFile, loadUrl 등)
    """
    for root, f in walk_files():
        if f.endswith((".java", ".kt")):
            path = os.path.join(root, f)
            content = read_file(path)

            if any(x in content for x in [".html", "openFile", "loadUrl"]):
                if "privacy" in content.lower():
                    results["file_loads"].append({
                        "path": path,
                        "reason": "HTML loading with privacy keyword",
                        "snippet": extract_snippet(content, "privacy")
                    })


def scan_gradle():
    """
    Gradle에서 markdown → html 변환 로직 탐지
    """
    for root, f in walk_files():
        if f.endswith(".gradle"):
            path = os.path.join(root, f)
            content = read_file(path)

            if "markdown" in content.lower() or "html" in content.lower():
                keyword = "markdown" if "markdown" in content.lower() else "html"

                results["gradle"].append({
                    "path": path,
                    "reason": f"{keyword} usage in gradle",
                    "snippet": extract_snippet(content, keyword)
                })


def scan_docs():
    """
    실제 privacy 문서 파일 탐지
    (.md, .html, .txt)
    """
    for root, f in walk_files():
        if f.lower().endswith((".md", ".html", ".txt")):
            if "privacy" in f.lower():
                results["docs"].append({
                    "path": os.path.join(root, f),
                    "reason": "privacy keyword in filename",
                    "snippet": "\t(File Name Matching)"
                })


def scan_layout_strings():
    """
    XML에서 string 기반 privacy 표현 탐지
    (fallback 용)
    """
    for root, f in walk_files():
        if f.endswith(".xml"):
            path = os.path.join(root, f)
            content = read_file(path)

            if "@string" in content:
                for k in KEYWORDS:
                    if k in content.lower():
                        results["docs"].append({
                            "path": path,
                            "reason": f"XML string with keyword '{k}'",
                            "snippet": extract_snippet(content, k)
                        })


def scan_string_references():
    """
    layout → strings.xml 참조 추적
    """
    # layout → string 매핑 저장
    layout_to_strings = {}
    layout_contents = {}

    for root, f in walk_files():
        if f.endswith(".xml"):

            path = os.path.join(root, f)
            content = read_file(path)

            # @string/xxx 추출
            strings = re.findall(r'@string/(\w+)', content)

            if strings:
                layout_to_strings[path] = set(strings)
                layout_contents[path] = content

    # strings.xml 분석
    for root, f in walk_files():
        if f == "strings.xml":

            string_xml_path = os.path.join(root, f)
            content = read_file(string_xml_path)

            for layout_path, string_names in layout_to_strings.items():

                for name in string_names:
                    #print("[string_name]: ", name)

                    # string 정의 찾기
                    match = re.search(
                        rf'<string[^>]*name="{name}"[^>]*>(.*?)</string>',
                        content,
                        re.DOTALL
                    )
                    #print("[match]", match)

                    if not match:
                        continue

                    block = match.group(0)
                    block_lower = block.lower()

                    # 키워드 검사
                    for k in KEYWORDS:
                        if k in block_lower:

                            # strings.xml 기준 결과
                            results["docs"].append({
                                "path": string_xml_path,  # layout 기준 저장
                                "reason": f"String '{name}' containing '{k}'",
                                "snippet": extract_snippet(block, k)
                            })

                            # layout 기준 결과 
                            results["docs"].append({
                                "path": layout_path,
                                "reason": f"Layout uses @string '{name}' which contains keyword '{k}'",
                                "snippet": extract_snippet(layout_contents[layout_path], name)
                            })


def scan_kotlin_variable_keywords():
    """
    Kotlin 파일에서 아래를 탐지 
    1) val/var 문자열
    2) 함수 파라미터 문자열
    3) 식별자 기반 
    """

    seen = set()  # 중복 제거

    for root, f in walk_files():
        if f.endswith(".kt"):
            path = os.path.join(root, f)
            content = read_file(path)

            # 정규식: val/var 변수 선언 중 문자열 할당
            # 예: val pp = "Privacy Policy 내용"
            # 정규식을 통해 4가지 경우를 동시에 처리(""" """, ''' ''', " ", ' ')
            pattern_1 = r'\b(val|var)\s+(\w+)\s*=\s*(?:"""(.*?)"""|\'\'\'(.*?)\'\'\'|"(.*?)"|\'(.*?)\')'    
            matches_1 = re.findall(pattern_1, content, re.DOTALL | re.IGNORECASE)

            for match in matches_1:
                var_type = match[0]
                var_name = match[1]

                var_value = next((g for g in match[2:] if g), "")

                # 변수 값에 키워드 포함 여부 확인
                matched_keywords = [k for k in KEYWORDS if k.lower() in var_value.lower()]
                if not matched_keywords:
                    continue

                key = (path, var_name, tuple(matched_keywords))
                if key in seen:
                    continue
                seen.add(key)

                results["activities"].append({
                    "path": path,
                    "reason": f"{var_type} '{var_name}' contains keywords {matched_keywords}",
                    "snippet": extract_snippet(content, var_name)
                })
            
            # 함수 파라미터 문자열
            # 예: title = "Privacy Policy"
            pattern_2 = r'(\w+)\s*=\s*["\'](.*?)["\']'
            matches_2 = re.findall(pattern_2, content, re.DOTALL | re.IGNORECASE)

            for param_name, param_value in matches_2:
                matched_keywords = [k for k in KEYWORDS if k.lower() in param_value.lower()]

                if not matched_keywords:
                    continue

                key = (path, param_name, tuple(matched_keywords))
                if key in seen:
                    continue
                seen.add(key)

                results["activities"].append({
                    "path": path,
                    "reason": f"Parameter '{param_name}' contains keywords {matched_keywords}",
                    "snippet": extract_snippet(content, param_value)
                })

            # 식별자
            # 예: SettingAction.PrivacyPolicyClick
            content_no_strings = re.sub(
                r'(""".*?"""|\'\'\'.*?\'\'\'|".*?"|\'.*?\')',
                '',
                content,
                flags=re.DOTALL
            )
            pattern_3 = r'\b[A-Za-z_]\w*\b'
            matches_3 = re.findall(pattern_3, content_no_strings, re.IGNORECASE)

            
            for match in matches_3:
                matched_keywords = [k for k in KEYWORDS if k.lower() in match.lower()]

                if not matched_keywords:
                    continue

                key = (path, match, tuple(matched_keywords))
                if key in seen:
                    continue
                seen.add(key)

                results["activities"].append({
                    "path": path,
                    "reason": f"Identifier '{match}' contains keywords {matched_keywords}",
                    "snippet": extract_snippet(content, match)
                })               


# ==============================
# 판단 로직
# ==============================

def is_html_based():
    """HTML 기반 privacy 정책 여부 판단"""
    return len(results["file_loads"]) > 0


# ==============================
# 실행
# ==============================

# 자바
scan_xml_intents()
scan_activities()
scan_file_loading()
scan_gradle()
scan_docs()
# 코틀린
scan_kotlin_variable_keywords()

# HTML 기반이면 fallback 스캔 생략
if is_html_based():
    print("\n[INFO] HTML 기반 privacy 탐지됨 → 추가 스캔 생략")
else:
    scan_activity_navigation()
    scan_layout_strings()
    scan_string_references()


# ==============================
# 결과 출력
# ==============================

print(f"\n=== Privacy Policy 탐지 결과 ({PROJECT_ROOT}) ===\n")

seen = set()
unique_results = []

for key in results:
    for item in results[key]:
        identifier = (item["path"], item["reason"], item["snippet"])

        if identifier not in seen:
            seen.add(identifier)
            unique_results.append((key, item))

for key, item in unique_results:
    print(f" - {item['path']}")
    print(f"   → type:{key}")
    print(f"   → reason: {item['reason']}")
    print("   → snippet: ")
    print(item['snippet'])
    print("\n")

print("\n=== Path 기준 중복 제거 결과 ===\n")

unique_paths = set()

for key, item in unique_results:
    unique_paths.add(item["path"])

for path in sorted(unique_paths):
    print(" -", path)