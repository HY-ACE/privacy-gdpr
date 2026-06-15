import os
import re

# ==============================
# 초기 설정 및 상수 
# ==============================

PROJECT_ROOT = ""  # 스캔할 프로젝트 경로 (run_scan에서 설정)

# 결과 저장 구조
results = {
    "xml_intents": [],   # XML 기반 진입점
    "activities": [],    # Activity 관련
    "file_loads": [],    # HTML 로딩 코드
    "gradle": [],        # gradle 처리
    "docs": []           # 문서 파일
}

KEYWORDS = ["privacy", "policy", "gdpr"]            # 탐지 키워드
SKIP_DIRS = ["build", ".git", ".gradle", ".idea"]   # 스캔 제외 디렉토리


# ==============================
# 파일 탐색 관련 함수
# ==============================

def should_skip_dir(root):
    """불필요한 디렉토리 제외"""
    parts = root.split(os.path.sep)
    return any(d in parts for d in SKIP_DIRS)


def is_allowed_path(root, file):
    """
    스캔 대상 제한

    정책:
    - app 밖 파일은 전부 허용
    - app 내부는 실제 source set 만 허용
    - build/generated 제외
    """

    path = os.path.join(root, file).replace("\\", "/")

    # 분석 대상 확장자
    if not file.endswith((
        ".java",
        ".kt",
        ".xml",
        ".gradle",
        ".gradle.kts",
        ".kts",
        ".md",
        ".html"
    )):
        return False

    # build/generated 제거
    skip_keywords = [
        "/build/",
        "/generated/",
        "/intermediates/",
        "/externalNativeBuild/",
        "/.gradle/",
        "/.kotlin/",
        "/node_modules/",
    ]

    if any(k in path for k in skip_keywords):
        return False

    # gradle 파일은 항상 허용
    if file.endswith((".gradle", ".gradle.kts", ".kts")):
        return True

    # app 밖은 전부 허용
    if "/app/" not in path:
        return True

    # app 내부는 실제 source set 만 허용
    allowed_keywords = [
        "/src/main/",
        "/src/commonMain/",
        "/src/androidMain/",
        "/src/iosMain/",
    ]

    return any(k in path for k in allowed_keywords)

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
            #print("[SKIP DIR]", root)
            continue

        for f in files:
            if not is_allowed_path(root, f):
                continue

            yield root, f


# ==============================
# 유틸 함수 (파일 종류 무관)
# ==============================

def read_file(path):
    """파일 안전하게 읽기"""
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            return f.read()
    except:
        return ""


def extract_snippet_index(content, index, context_lines=5):
    """
    keyword가 포함된 인덱스을 파라미터로 받아서 위아래 N줄 추출
    """
    lines = content.splitlines(keepends=True)
    current_pos = 0

    for i, line in enumerate(lines):
        line_len = len(line)
        
        if current_pos <= index < current_pos + line_len:
            start = max(0, i - context_lines)
            end = min(len(lines), i + context_lines + 1)
            return "".join(lines[start:end]).strip()

        current_pos += line_len

    return ""


def is_excluded_line(content, index):
    """import / package 라인 제외"""
    line_start = content.rfind("\n", 0, index) + 1
    line_end = content.find("\n", index)

    if line_end == -1:
        line_end = len(content)

    line = content[line_start:line_end].strip()

    return (
        line.startswith("import ") or
        line.startswith("package ")
    )


# ==============================
# 코드 / 문자열 파싱 유틸
# ==============================
def extract_class_name(content):
    # Java / Kotlin class
    m = re.search(r'\bclass\s+(\w+)', content)
    if m:
        return m.group(1)

    # Kotlin object 
    m = re.search(r'\bobject\s+(\w+)', content)
    if m:
        return m.group(1)

    return "Unknown"


def build_global_var_map():
    """
    문자열 변수 수집
    """
    var_map = {}

    for root, f in walk_files():
        if not f.endswith((".java", ".kt")):
            continue

        path = os.path.join(root, f)
        content = read_file(path)

        class_name = extract_class_name(content)

        for m in re.finditer(
            r'\bString\s+(\w+)\s*=\s*["\'](.*?)["\']',
            content
        ):
            var_name = m.group(1)
            value = m.group(2)

            key = f"{class_name}.{var_name}"
            var_map[key] = {
                "value": value,
                "path": path
            }

    return var_map

def build_local_var_map(content):
    var_map = {}

    # Java 로컬/필드 변수
    pattern_java = r'\b(?:String|Uri|URL|CharSequence)\s+(\w+)\s*=\s*"([^"]*)"'
    for m in re.finditer(pattern_java, content):
        name, value = m.group(1), m.group(2)
        if name not in var_map:  # 첫 선언 우선 (재할당 무시)
            var_map[name] = {
                "value": value,
                "path": None,   # 호출자가 path를 채운다
                "index": m.start()
            }

    # Kotlin val/var 
    pattern_kt = r'\b(?:val|var)\s+(\w+)\s*(?::\s*[\w<>?,\s]+)?\s*=\s*"([^"]*)"'
    for m in re.finditer(pattern_kt, content):
        name, value = m.group(1), m.group(2)
        if name not in var_map:
            var_map[name] = {
                "value": value,
                "path": None,
                "index": m.start()
            }

    return var_map


def extract_blocks(content):
    blocks = []
    pattern = re.finditer(r'(tasks\.register\s*\(|task\s+\w+\s*\{)', content)

    for m in pattern:
        start = m.start()
        brace_count = 0
        i = content.find('{', start)

        if i == -1:
            continue

        for j in range(i, len(content)):
            if content[j] == '{':
                brace_count += 1
            elif content[j] == '}':
                brace_count -= 1
                if brace_count == 0:
                    blocks.append(content[start:j+1])
                    break

    return blocks


def extract_args(content, start_idx):
    """
    '(' 위치부터 시작해서 대응되는 ')'까지 정확히 추출
    (중첩 괄호, 문자열 리터럴 대응)
    """
    stack = 0
    i = start_idx
    length = len(content)

    args = []
    in_string = False
    string_char = None
    escape = False

    while i < length:
        c = content[i]

        # 문자열 처리
        if in_string:
            args.append(c)
            if escape:
                escape = False
            elif c == '\\':
                escape = True
            elif c == string_char:
                in_string = False
            i += 1
            continue

        # 문자열 시작
        if c in ('"', "'"):
            in_string = True
            string_char = c
            args.append(c)
            i += 1
            continue

        # 괄호 처리
        if c == '(':
            stack += 1
            if stack > 1:
                args.append(c)

        elif c == ')':
            stack -= 1
            if stack == 0:
                break
            args.append(c)

        else:
            if stack >= 1:
                args.append(c)

        i += 1

    return ''.join(args)


def split_args(arg_str):
    args = []
    current = []
    stack = 0
    in_string = False
    string_char = None
    escape = False

    for c in arg_str:
        if in_string:
            current.append(c)
            if escape:
                escape = False
            elif c == '\\':
                escape = True
            elif c == string_char:
                in_string = False
            continue

        if c in ('"', "'"):
            in_string = True
            string_char = c
            current.append(c)
            continue

        if c == '(':
            stack += 1
        elif c == ')':
            stack -= 1

        if c == ',' and stack == 0:
            args.append(''.join(current).strip())
            current = []
        else:
            current.append(c)

    if current:
        args.append(''.join(current).strip())

    return args


def is_string_resource_file(content):
    return bool(
        re.search(r'<resources', content) and
        re.search(r'<string\s', content)
    )


# ==============================
# 탐지 로직
# ==============================

# 1) XML 관련
def scan_xml_intents():
    """
    XML에서 privacy 관련 진입점 탐지
    - intent 기반 Activity 연결
    - menu/preference item 기반 UI 진입
    """
    for root, f in walk_files():
        if not f.endswith(".xml"):
            continue

        path = os.path.join(root, f)
        content = read_file(path)

        # intent / item 위치 먼저 확보
        intent_matches = list(re.finditer(r'<intent[^>]*>', content, re.IGNORECASE))
        item_matches = list(re.finditer(r'<item[^>]*>', content, re.IGNORECASE))

        # keyword 위치 확보
        matched_keywords = []
        for k in KEYWORDS:
            for m in re.finditer(re.escape(k), content, re.IGNORECASE):
                matched_keywords.append((k, m.start()))

        # 결과 저장용 (중복 제거 + keyword 통합)
        intent_map = {}
        item_map = {}

        DIST = 200

        # proximity 기반 매칭
        for k, k_index in matched_keywords:

            # intent 근처인지 확인
            for im in intent_matches:
                if abs(im.start() - k_index) < DIST:  # 거리 기준 (조절 가능)

                    key = (path, im.start())

                    if key not in intent_map:
                        intent_map[key] = {
                            "keywords": set(),
                            "index": k_index
                        }

                    intent_map[key]["keywords"].add(k)
            # item 근처인지 확인
            for im in item_matches:
                if abs(im.start() - k_index) < DIST:
                    key = (path, im.start())

                    if key not in item_map:
                        item_map[key] = {
                            "keywords": set(),
                            "index": k_index
                        }

                    item_map[key]["keywords"].add(k)

        # ===== 결과 저장 =====
        # intent 결과
        for (path_key, pos), data in intent_map.items():
            results["xml_intents"].append({
                "path": path_key,
                "reason": f"Intent near keywords {list(data['keywords'])}",
                "snippet": extract_snippet_index(content, data["index"])
            })
        # item 결과
        for (path_key, pos), data in item_map.items():
            results["xml_intents"].append({
                "path": path_key,
                "reason": f"Menu/Preference near keywords {list(data['keywords'])}",
                "snippet": extract_snippet_index(content, data["index"])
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
            content_lower = content.lower()

            # keyword 없으면 skip (파일 단위 필터)
            if not any(k in content_lower for k in KEYWORDS):
                continue

            # @string 사용 위치 찾기
            matches = re.finditer(r'@string/[\w_]+', content)

            for m in matches:
                index = m.start()
                match_str = m.group()

                # 해당 string 이름에 keyword 포함되는지 확인 (스트링 단위 필터)
                if not any(k in match_str.lower() for k in KEYWORDS):
                    continue

                results["docs"].append({
                    "path": path,
                    "reason": f"XML string reference '{match_str}' contains keyword",
                    "snippet": extract_snippet_index(content, index)
                })

# scan_string_references_layout() 보조 함수
def process_strings_xml_and_refs_layout(xml_path, xml_content, string_names, layout_path, layout_content, seen):
    """
    strings.xml과 layout @string 참조 처리
    """
    for name in string_names:
        pattern = rf'<string[^>]*name="{name}"[^>]*>(.*?)</string>'
        for m in re.finditer(pattern, xml_content, re.DOTALL):
            block = m.group(0)
            index = m.start()
            block_lower = block.lower()
            matched_keywords = [k for k in KEYWORDS if k.lower() in block_lower]
            if not matched_keywords:
                continue

            # strings.xml 결과
            key_xml = (xml_path, name, index)
            if key_xml not in seen:
                seen.add(key_xml)
                results["docs"].append({
                    "path": xml_path,
                    "reason": f"String '{name}' contains keywords {matched_keywords}",
                    "snippet": block
                })

            # layout 결과
            for lm in re.finditer(rf'@string/{name}', layout_content):
                layout_index = lm.start()
                key_layout = (layout_path, name, layout_index)
                if key_layout in seen:
                    continue
                seen.add(key_layout)
                results["docs"].append({
                    "path": layout_path,
                    "reason": f"Layout uses @string '{name}' containing keywords {matched_keywords}",
                    "snippet": extract_snippet_index(layout_content, layout_index)
                })

# scan_string_references_code() 보조 함수
def process_strings_xml_and_refs_code(xml_path, xml_content, string_names, code_path, seen):
    """
    strings.xml과 Code R.string 참조 처리
    """
    for name in string_names:
        pattern = rf'<string[^>]*name="{name}"[^>]*>(.*?)</string>'
        for m in re.finditer(pattern, xml_content, re.DOTALL):
            block = m.group(0)
            index = m.start()
            block_lower = block.lower()
            matched_keywords = [k for k in KEYWORDS if k.lower() in block_lower]
            if not matched_keywords:
                continue

            # strings.xml 결과
            key_xml = (xml_path, name, index)
            if key_xml not in seen:
                seen.add(key_xml)
                results["docs"].append({
                    "path": xml_path,
                    "reason": f"String '{name}' contains keywords {matched_keywords}",
                    "snippet": block
                })

            # Code 결과
            code_content = read_file(code_path)
            for cm in re.finditer(rf'\bR\.string\.{name}\b', code_content):
                code_index = cm.start()
                key_code = (code_path, name, code_index)
                if key_code in seen:
                    continue
                seen.add(key_code)
                results["docs"].append({
                    "path": code_path,
                    "reason": f"Code references R.string.{name} containing keywords {matched_keywords}",
                    "snippet": extract_snippet_index(code_content, code_index)
                })

def scan_string_references_layout():
    """
    layout → strings.xml 참조 추적
    """
    layout_to_strings = {}
    layout_contents = {}

    seen = set()

    for root, f in walk_files():
        # layout에서 @string 수집
        if f.endswith(".xml"):
            path = os.path.join(root, f)
            content = read_file(path)

            matches = list(re.finditer(r'@string/(\w+)', content))

            if matches:
                layout_to_strings[path] = set(m.group(1) for m in matches)
                layout_contents[path] = content

    # strings.xml 분석
    for root, f in walk_files():
        if not f.endswith(".xml"):
            continue
        path = os.path.join(root, f)
        content = read_file(path)

        if not is_string_resource_file(content):
            continue

        # layout 참조 처리
        for layout_path, string_names in layout_to_strings.items():
            process_strings_xml_and_refs_layout(
                path, content, string_names, layout_path,
                layout_contents[layout_path], seen
            )

def scan_string_references_code():
    """
    .kt/.java → strings.xml 참조 추적
    """
    code_to_strings = {}

    seen = set()

    for root, f in walk_files():
        # Code에서 R.string.xxx 수집
        if f.endswith((".java", ".kt")):
            path = os.path.join(root, f)
            content = read_file(path)

            matches = list(re.finditer(r'(?:R|Res)\.string\.(\w+)', content))

            if matches:
                code_to_strings[path] = set(m.group(1) for m in matches)

    # strings.xml 분석
    for root, f in walk_files():
        if not f.endswith(".xml"):
            continue
        path = os.path.join(root, f)
        content = read_file(path)
        if not is_string_resource_file(content):
            continue

        for code_path, string_names in code_to_strings.items():
            process_strings_xml_and_refs_code(
                path, content, string_names, code_path, seen
            )

# 2) Activity 관련
def scan_activities():
    """
    Privacy 관련 Activity 클래스 탐지
    (클래스 이름 기준)
    """
    for root, f in walk_files():
        if f.endswith((".java", ".kt")):
            path = os.path.join(root, f)
            content = read_file(path)

            pattern = (
                r'(class|object|data\s+class)\s+(\w*(?:'
                + '|'.join(KEYWORDS) +
                r')\w*)'
            )

            matches = re.finditer(pattern, content, re.IGNORECASE)

            for m in matches:
                class_name = m.group(2)     # 실제 클래스 이름
                index = m.start(2)          # 클래스 이름 위치

                results["activities"].append({
                    "path": path,
                    "reason": f"Class/Object '{class_name}' contains privacy-related keyword",
                    "snippet": extract_snippet_index(content, index)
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
            matches = re.finditer(
                r'new\s+Intent\s*\(.*?,\s*(\w+)\.class',
                content
            )

            for m in matches:
                target = m.group(1)
                index = m.start()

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
                                "snippet": "\t(Activity Navigation)"  # extract_snippet_index(content, index)
                            })

                            # B 경로 저장
                            results["activities"].append({
                                "path": b_path,  
                                "reason": f"Navigated from privacy-related Activity ({path})",
                                "snippet": "\t(Activity Navigation)"  
                            })

def scan_variable_keywords():
    seen = set()  # 중복 제거

    for root, f in walk_files():
        if f.endswith((".kt", ".java")):
            path = os.path.join(root, f)
            content = read_file(path)

            is_java = f.endswith(".java")  # 언어 구분 플래그

            # Java 전용 패턴 
            if is_java:
                # String url = "...";  (람다/메서드 내부 로컬 변수 포함)
                pattern_java = r'\b(?:String|Uri|URL|CharSequence)\s+(\w+)\s*=\s*"([^"]*)"'
                for m in re.finditer(pattern_java, content, re.IGNORECASE):
                    var_name  = m.group(1)
                    var_value = m.group(2)
                    index     = m.start()

                    matched_keywords = [k for k in KEYWORDS if k.lower() in var_value.lower()]
                    if not matched_keywords:
                        continue

                    key = (path, var_name, index)
                    if key in seen:
                        continue
                    seen.add(key)

                    results["activities"].append({
                        "path": path,
                        "reason": f"Java String '{var_name}' contains keywords {matched_keywords}",
                        "snippet": extract_snippet_index(content, index)
                    })
                continue

            # 정규식: val/var 변수 선언 중 문자열 할당
            # 예: val pp = "Privacy Policy 내용"
            # 정규식을 통해 4가지 경우를 동시에 처리(""" """, ''' ''', " ", ' ')
            pattern_1 = re.compile(
                r'\b(?:override\s+|private\s+|public\s+|internal\s+|protected\s+|const\s+)*(val|var)\s+(\w+)\s*(?::\s*[^=]+)?\s*=\s*(?:"""(.*?)"""|\'\'\'(.*?)\'\'\'|"(.*?)"|\'(.*?)\')',
                re.DOTALL | re.IGNORECASE
            )
            matches_1 = pattern_1.finditer(content)

            for m in matches_1:
                var_type = m.group(1)
                var_name = m.group(2)

                var_value = next((g for g in m.groups()[2:] if g), "")

                index = m.start()

                # 변수 값에 키워드 포함 여부 확인
                matched_keywords = [k for k in KEYWORDS if k.lower() in var_value.lower()]
                if not matched_keywords:
                    continue

                key = (path, var_name, index)
                if key in seen:
                    continue
                seen.add(key)

                results["activities"].append({
                    "path": path,
                    "reason": f"{var_type} '{var_name}' contains keywords {matched_keywords}",
                    "snippet": extract_snippet_index(content, index)
                })
            
            # 함수 파라미터 문자열(val/var 변수 선언 제외)
            # 예: title = "Privacy Policy"
            pattern_2 = r'(?<!\bval\s)(?<!\bvar\s)(\w+)\s*=\s*(?:"(.*?)"|\'(.*?)\')'
            matches_2 = re.finditer(pattern_2, content, re.DOTALL | re.IGNORECASE)

            for m in matches_2:
                param_name = m.group(1)
                param_value = m.group(2)

                if not param_value:
                    continue
                
                index = m.start()
                
                matched_keywords = [k for k in KEYWORDS if k.lower() in param_value.lower()]
                if not matched_keywords:
                    continue

                key = (path, param_name, index)
                if key in seen:
                    continue
                seen.add(key)

                results["activities"].append({
                    "path": path,
                    "reason": f"Parameter '{param_name}' contains keywords {matched_keywords}",
                    "snippet": extract_snippet_index(content, index)
                })

            # 식별자
            # 예: SettingAction.PrivacyPolicyClick
            content_no_strings = re.sub(
                r'(""".*?"""|\'\'\'.*?\'\'\'|".*?"|\'.*?\')',
                lambda m: ' ' * len(m.group()),
                content,
                flags=re.DOTALL
            )   # 문자열 공백 치환 

            pattern_3 = r'\b[A-Za-z_]\w*\b'
            matches_3 = re.finditer(pattern_3, content_no_strings, re.IGNORECASE)
            
            for m in matches_3:
                match = m.group()

                index = m.start()
                
                if is_excluded_line(content, index):
                    continue

                matched_keywords = [k for k in KEYWORDS if k.lower() in match.lower()]
                if not matched_keywords:
                    continue

                key = (path, match, index)
                if key in seen:
                    continue
                seen.add(key)

                results["activities"].append({
                    "path": path,
                    "reason": f"Identifier '{match}' contains keywords {matched_keywords}",
                    "snippet": extract_snippet_index(content, index)
                })               

# 3) HTML / 파일 로딩
def scan_file_loading():
    """
    HTML 파일 로딩 코드 탐지
    (WebView, openFile, loadUrl 등)
    """
    global_var_map = build_global_var_map()

    wrapper_pattern = re.compile(
        r'(\b(\w+)\.(loadUrl|openFile|view|openUri|launchUrl)\s*\()|(Intent\s*\([^)]*ACTION_VIEW)',
        re.IGNORECASE
    )

    uri_parse_pattern = re.compile(
        r'Uri\.parse\s*\(\s*([^)]+?)\s*\)',
        re.IGNORECASE
    )

    for root, f in walk_files():
        if not f.endswith((".java", ".kt")):
            continue

        path = os.path.join(root, f)
        content = read_file(path)

        local_var_map = build_local_var_map(content)
        for entry in local_var_map.values():
            entry["path"] = path          # path 주입
        merged_var_map = {**global_var_map, **local_var_map}

        for m in wrapper_pattern.finditer(content):
            obj = m.group(1)
            func = m.group(2)

            # 괄호 기반 arg 추출
            start = m.end() - 1
            arg = extract_args(content, start)

            args_list = split_args(arg)

            values_to_check = []

            for a in args_list:
                value_to_check = None
                value_source = None

                # 1. 문자열 직접 전달
                # ex) loadUrl("privacy.html")
                str_match = re.match(r'["\'](.*?)["\']', a)
                if str_match:
                    value_path = path
                    value_to_check = str_match.group(1)
                    value_source = a

                # 2. 단순 변수
                # ex) String PRIVACY_URI = "privacy.html";
                #     loadUrl(PRIVACY_URI);
                elif a in merged_var_map:
                    value_path = merged_var_map[a]["path"]
                    value_to_check = merged_var_map[a]["value"]
                    value_source = a

                # 3. 클래스 변수
                # ex) public static final String PRIVACY_URI = "privacy.html";
                #     loadUrl(Const.PRIVACY_URI);
                else:
                    member_match = re.match(r'(\w+)\.(\w+)', a)
                    if member_match:
                        var_name = member_match.group(2)
                        if var_name in merged_var_map:
                            value_path = merged_var_map[var_name]["path"]
                            value_to_check = merged_var_map[var_name]["value"]
                            value_source = a

                # 4. Uri.parse(...)
                # ex) Helper.view(ctx, Uri.parse(Const.PRIVACY_URI), false)
                #     loadUrl(Uri.parse(...))
                uri_match = re.search(r'Uri\.parse\(\s*([^)]+)\s*\)', a)

                if uri_match:
                    inner = uri_match.group(1).strip()

                    # ex) Uri.parse("privacy.html")
                    str_match = re.match(r'["\'](.*?)["\']', inner)
                    if str_match:
                        value_path = path
                        value_to_check = str_match.group(1)
                        value_source = inner

                    # ex) Uri.parse(PRIVACY_URI)
                    elif inner in merged_var_map:
                        value_path = merged_var_map[inner]["path"]
                        value_to_check = merged_var_map[inner]["value"]
                        value_source = inner

                    # ex) Uri.parse(Const.PRIVACY_URI)
                    else:
                        member_match = re.match(r'(\w+)\.(\w+)', inner)
                        if member_match:
                            var_name = member_match.group(2)
                            if var_name in merged_var_map:
                                value_path = merged_var_map[var_name]["path"]
                                value_to_check = merged_var_map[var_name]["value"]
                                value_source = inner

                if value_to_check:
                    values_to_check.append((value_path, value_source, value_to_check))

            # 최종 필터
            for path, src, v in values_to_check:
                v_lower = v.lower()

                if "privacy" in v_lower and (
                    v_lower.startswith("http") or ".html" in v_lower or "/" in v_lower
                ):
                    results["file_loads"].append({
                        "path": path,
                        "reason": f"{func} -> {path} - {src} ({v})",
                        "snippet": extract_snippet_index(content, m.start())
                    })

        for m in uri_parse_pattern.finditer(content):
            arg = m.group(1).strip()
            value_to_check = None
            value_path = path

            # 케이스 1: 문자열 리터럴
            # Uri.parse("https://briarproject.org/privacy-policy/")
            str_match = re.match(r'["\']([^"\']*)["\']', arg)
            if str_match:
                value_to_check = str_match.group(1)

            # 케이스 2: 단순 변수 (로컬 변수 포함)
            # Uri.parse(url)  ← 람다 안의 String url = "..."
            elif arg in merged_var_map:
                value_path = merged_var_map[arg]["path"] or path
                value_to_check = merged_var_map[arg]["value"]

            # 케이스 3: 클래스.변수
            # Uri.parse(Const.PRIVACY_URL)
            else:
                member_match = re.match(r'(\w+)\.(\w+)', arg)
                if member_match:
                    var_name = member_match.group(2)
                    if var_name in merged_var_map:
                        value_path = merged_var_map[var_name]["path"] or path
                        value_to_check = merged_var_map[var_name]["value"]

            if not value_to_check:
                continue

            v_lower = value_to_check.lower()
            if "privacy" in v_lower and (
                v_lower.startswith("http") or ".html" in v_lower or "/" in v_lower
            ):
                # 기존 결과와 중복 방지 (같은 path+value 조합)
                already = any(
                    r["path"] == value_path and value_to_check in r["reason"]
                    for r in results["file_loads"]
                )
                if not already:
                    results["file_loads"].append({
                        "path": value_path,
                        "reason": f"Uri.parse → {value_to_check}",
                        "snippet": extract_snippet_index(content, m.start())
                    })

# 4) Gradle
def remove_comments_safe(content):
    # 1. 문자열 먼저 추출 (", ', """ 등)
    string_pattern = r'(\".*?\"|\'.*?\')'
    strings = []

    def save_string(m):
        strings.append(m.group())
        return f"__STR{len(strings)-1}__"

    content_tmp = re.sub(string_pattern, save_string, content, flags=re.DOTALL)

    # 2. 주석 제거
    comment_pattern = r'(//.*?$|/\*.*?\*/)'
    content_tmp = re.sub(
        comment_pattern,
        lambda m: ' ' * len(m.group()),
        content_tmp,
        flags=re.MULTILINE | re.DOTALL
    )

    # 3. 문자열 복원
    def restore_string(m):
        idx = int(m.group(1))
        return strings[idx]

    content_clean = re.sub(r'__STR(\d+)__', restore_string, content_tmp)

    return content_clean

def scan_gradle():
    """
    1. 앱 코드에서 사용할 상수 값 buildConfigField에서 관련 변수 탐지
    2. Gradle에서 markdown → html 변환 로직 탐지
    """
    for root, f in walk_files():
        if not f.endswith(".gradle"):
            continue

        path = os.path.join(root, f)
        content = read_file(path)

        content_clean = remove_comments_safe(content)

        seen = set()

        # 1.
        lines = content_clean.splitlines(keepends=True)
        for i, line in enumerate(lines):
            line_lower = line.lower()
            if "buildconfigfield" in line_lower and ("privacy" in line_lower or "policy" in line_lower):
                index = sum(len(l) for l in lines[:i])  
                snippet = extract_snippet_index(content, index, context_lines=2)
                '''
                print("==== snippet ====")
                print(snippet)
                print("=================")
                '''
                results["gradle"].append({
                    "path": path,
                    "reason": "Build config: privacy policy or markdown url",
                    "snippet": snippet
                })

        # 2.
        blocks = extract_blocks(content_clean)

        for block in blocks:
            block_lower = block.lower()

            # dependency 제거
            if re.search(r'\b(implementation|api|compile|classpath)\b', block_lower):
                continue

            # 핵심 조건
            if (
                ("markdown" in block_lower or re.search(r'\.md\b', block_lower))
                and
                ("html" in block_lower or re.search(r'\.html\b', block_lower))
            ):
                snippet = block

                if snippet in seen:
                    continue

                seen.add(snippet)

                results["gradle"].append({
                    "path": path,
                    "reason": "markdown → html transformation",
                    "snippet": snippet
                })

# 5) 문서 파일 
def scan_docs():
    """
    실제 privacy 문서 파일 탐지
    (.md, .html, .txt)
    """
    for root, f in walk_files():
        if f.lower().endswith((".md", ".html", ".txt")):
            if any(k in f.lower() for k in KEYWORDS):
                results["docs"].append({
                    "path": os.path.join(root, f),
                    "reason": "privacy keyword in filename",
                    "snippet": "\t(File Name Matching)"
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

def run_scan(project_root):
    global PROJECT_ROOT
    PROJECT_ROOT = project_root

    # 초기화
    for k in results:
        results[k] = []

    scan_xml_intents()
    scan_activities()
    scan_file_loading()
    scan_gradle()
    scan_docs()

    scan_variable_keywords()

    scan_string_references_code()

    # HTML 기반이면 fallback 스캔 생략
    if is_html_based():
        print("\n[INFO] HTML 기반 privacy 탐지됨 → 추가 스캔 생략")
    else:
        scan_activity_navigation()
        scan_layout_strings()
        scan_string_references_layout()

    return results


# ==============================
# 결과 출력
# ==============================

def print_results(results, project_root):
    seen = set()
    unique_results = []

    for key in results:
        for item in results[key]:
            identifier = (item["path"], item["reason"], item["snippet"])
            if identifier not in seen:
                seen.add(identifier)
                unique_results.append((key, item))
    '''
    print(f"\n=== Privacy Policy Detection Result ({project_root}) ===\n")

    for key, item in unique_results:
        print(f" - {item['path']}")
        print(f"   → type:{key}")
        print(f"   → reason: {item['reason']}")
        print("   → snippet: ")
        print(item['snippet'])
        print("\n")
    '''

    unique_paths = set(item["path"] for _, item in unique_results)
    #'''
    print(f"\n=== Path-Based Deduplication Result({len(unique_paths)} files) ===\n")

    for path in sorted(unique_paths):
        print(" -", path)
    #'''
    
    contents = []

    for path in unique_paths:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.readlines()
        width = len(str(len(lines)))
        numbered = "".join(
            f"{str(i).zfill(width)} | {line}"
            for i, line in enumerate(lines, start=1)
        )
        contents.append(f"\n===== FILE: {path} =====\n")
        contents.append(numbered)

    all_file_contents = "".join(contents)

    return unique_results, all_file_contents
