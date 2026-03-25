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
    "build_config": [],  # 상수/경로 정의
    "gradle": [],        # gradle 처리
    "docs": []           # 문서 파일
}

# 탐지 키워드
KEYWORDS = ["privacy", "policy", "legal", "terms", "gdpr"]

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

        found = False

        # intent 기반 탐지
        if "<intent" in content and "privacy" in content_lower:
            found = True

        # menu 기반 탐지
        if "<item" in content and any(k in content_lower for k in ["legal", "privacy"]):
            found = True

        if found:
            results["xml_intents"].append(path)


def scan_activities():
    """
    Privacy 관련 Activity 클래스 탐지
    (클래스 이름 기준)
    """
    for root, f in walk_files():
        if f.endswith((".java", ".kt")):
            path = os.path.join(root, f)
            content = read_file(path)

            if re.search(r'class\s+.*Privacy', content, re.IGNORECASE):
                results["activities"].append(path)


def scan_activity_navigation():
    """
    Privacy 관련 화면 이동 코드 탐지
    (Intent 기반)
    """
    for root, f in walk_files():
        if f.endswith((".java", ".kt")):
            path = os.path.join(root, f)
            content = read_file(path)

            if any(k in content.lower() for k in ["legal", "privacy"]):
                results["activities"].append(path)

                # 연결된 Activity 이름 추출
                activity_names = re.findall(
                    r'new\s+Intent\s*\(.*?,\s*(\w+)\.class',
                    content
                )

                for name in activity_names:
                    results["activities"].append(path)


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
                    results["file_loads"].append(path)


def scan_build_config():
    """
    BuildConfig 또는 상수 정의 탐지
    (경로, privacy 관련 상수)
    """
    for root, f in walk_files():
        if f.endswith((".gradle", ".java", ".kt")):
            path = os.path.join(root, f)
            content = read_file(path)

            if "DOCS_DIR" in content or "PRIVACY" in content:
                results["build_config"].append(path)


def scan_gradle():
    """
    Gradle에서 markdown → html 변환 로직 탐지
    """
    for root, f in walk_files():
        if f.endswith(".gradle"):
            path = os.path.join(root, f)
            content = read_file(path)

            if "markdown" in content.lower() or "html" in content.lower():
                results["gradle"].append(path)


def scan_docs():
    """
    실제 privacy 문서 파일 탐지
    (.md, .html, .txt)
    """
    for root, f in walk_files():
        if f.lower().endswith((".md", ".html", ".txt")):
            if "privacy" in f.lower():
                results["docs"].append(os.path.join(root, f))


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
                if any(k in content.lower() for k in KEYWORDS):
                    results["docs"].append(path)


def scan_string_references():
    """
    layout → strings.xml 참조 추적
    """
    string_names = set()

    # layout에서 string 이름 추출
    for root, f in walk_files():
        if f.endswith(".xml"):
            path = os.path.join(root, f)
            content = read_file(path)

            if "legal" in content.lower():
                string_names.update(re.findall(r'@string/(\w+)', content))

    # strings.xml에서 실제 정의 찾기
    for root, f in walk_files():
        if f == "strings.xml":
            path = os.path.join(root, f)
            content = read_file(path)

            for name in string_names:
                if f'name="{name}"' in content:
                    results["docs"].append(path)


def scan_layout_connections():
    """
    Java/Kotlin → layout XML 연결 추적
    """
    layout_names = []

    for root, f in walk_files():
        if f.endswith((".java", ".kt")):
            path = os.path.join(root, f)
            content = read_file(path)

            if "legal" in content.lower():
                layout_names += re.findall(r'R\.layout\.(\w+)', content)

    for root, f in walk_files():
        if f.endswith(".xml"):
            for name in layout_names:
                if name in f:
                    results["docs"].append(os.path.join(root, f))


# ==============================
# 판단 로직
# ==============================

def is_html_based():
    """HTML 기반 privacy 정책 여부 판단"""
    return len(results["file_loads"]) > 0


# ==============================
# 실행
# ==============================

scan_xml_intents()
scan_activities()
scan_file_loading()
scan_build_config()
scan_gradle()
scan_docs()

# HTML 기반이면 fallback 스캔 생략
if is_html_based():
    print("\n[INFO] HTML 기반 privacy 탐지됨 → 추가 스캔 생략")
else:
    scan_activity_navigation()
    scan_layout_strings()
    scan_string_references()
    scan_layout_connections()


# ==============================
# 결과 출력
# ==============================

'''
print(f"\n=== Privacy Policy 탐지 결과 ({PROJECT_ROOT}) ===\n")

for key, value in results.items():
    print(f"\n[{key}]")
    for v in value:
        print(" -", v)
'''

print("\n=== 중복 제거 결과 ===\n")

all_values = set()

for value in results.values():
    all_values.update(value)

for v in sorted(all_values):
    print(" -", v)