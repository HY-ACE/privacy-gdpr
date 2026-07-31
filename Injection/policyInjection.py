import json
import os
import re
import shutil
import sys
import markdown
import html 

from lxml import etree
from json_repair import repair_json

EXCLUDE_DIRS = {
    "build", ".gradle", ".idea", ".cxx", "captures"
}

EXCLUDE_FILES = {
    ".DS_Store"
}

ANDROID_APP_CANDIDATES = ["androidApp", "composeApp", "app"]
KMP_SHARED_NAMES   = {"shared", "common", "core"}


# ==============================
# 유틸
# ==============================
def safe_copy_project(src_root, dst_root):
    errors = []

    for root, dirs, files in os.walk(src_root):
        rel_path = os.path.relpath(root, src_root)

        # 최상위 디렉토리에서만 EXCLUDE_DIRS 적용
        if rel_path == '.':
            dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]

        dst_dir = os.path.join(dst_root, rel_path)

        try:
            os.makedirs(dst_dir, exist_ok=True)
        except Exception as e:
            errors.append((dst_dir, str(e)))
            continue

        for file in files:
            if file in EXCLUDE_FILES:
                continue

            src_file = os.path.join(root, file)
            dst_file = os.path.join(dst_dir, file)

            try:
                shutil.copy2(src_file, dst_file)
            except Exception as e:
                errors.append((src_file, dst_file, str(e)))

    return errors


def resolve_path(file_path, project_root):
    project_root_abs = os.path.normpath(os.path.abspath(project_root))
    file_path_norm = os.path.normpath(file_path)

    # 윈도우 대비(윈도우는 경로가 알파벳으로 시작)
    if os.name == "nt" and file_path_norm.startswith("\\"):
        file_path_norm = file_path_norm.lstrip("\\/")

    # 절대 경로
    if os.path.isabs(file_path_norm):
        file_path_abs = os.path.normpath(os.path.abspath(file_path_norm))

        try:
            if os.path.commonpath([file_path_abs, project_root_abs]) == project_root_abs:
                relative_path = os.path.relpath(file_path_abs, project_root_abs)
                absolute_path = file_path_abs
            else:
                relative_path = file_path_norm.lstrip(os.sep)
                absolute_path = os.path.join(project_root_abs, relative_path)

        except ValueError:
            print(f"[FAIL] 경로 비교 실패: project_root - {project_root_abs}")
            print(f"[FAIL] 경로 비교 실패: file path - {file_path_abs}")
            return None, None
    # 상대 경로
    else:
        relative_path = file_path_norm
        absolute_path = os.path.join(project_root_abs, relative_path)

    return absolute_path, relative_path


def extract_json_array(text: str) -> str | None:
    start = text.find('[')
    if start == -1:
        return None

    depth = 0
    in_string = False
    escape = False

    for i, ch in enumerate(text[start:], start):
        if escape:
            escape = False
            continue
        if ch == '\\' and in_string:
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue

        if ch == '[':
            depth += 1
        elif ch == ']':
            depth -= 1
            if depth == 0:
                return text[start:i + 1]  # 완전히 닫힌 배열 반환

    return None  # 닫히지 않은 배열


def extract_json_object(text: str) -> str | None:
    """
    텍스트에서 최상위 JSON 객체({...})를 추출한다.
    배열([...]) 형태가 아닌, 단일 객체 형태의 응답을 처리하기 위해 사용.
    """
    start = text.find('{')
    if start == -1:
        return None

    depth = 0
    in_string = False
    escape = False

    for i, ch in enumerate(text[start:], start):
        if escape:
            escape = False
            continue
        if ch == '\\' and in_string:
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue

        if ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                return text[start:i + 1]

    return None


def fix_json_control_chars(json_str: str) -> str:
    """
    JSON 문자열 내부의
    1. literal 제어 문자 → 이스케이프 시퀀스 변환
    2. unescaped 이중 따옴표 → \" 로 변환
    """
    result = []
    in_string = False
    i = 0
    escape_map = {
        '\n': '\\n',
        '\r': '\\r',
        '\t': '\\t',
        '\b': '\\b',
        '\f': '\\f',
    }

    while i < len(json_str):
        c = json_str[i]

        # 이미 이스케이프된 문자 처리
        if c == '\\' and i + 1 < len(json_str):
            next_c = json_str[i + 1]
            valid_escapes = {'"', '\\', '/', 'n', 'r', 't', 'b', 'f', 'u'}
            if next_c in valid_escapes:
                result.append(c)
                result.append(next_c)
                i += 2
            elif next_c == "'":
                result.append("'")   # \' → 백슬래시 제거, 작은따옴표만 출력
                i += 2
            else:
                result.append('\\\\')
                result.append(next_c)
                i += 2
            continue

        if c == '"':
            if not in_string:
                # 문자열 시작
                in_string = True
                result.append(c)
            else:
                # 문자열 종료인지, 내부 unescaped " 인지 판별
                # 다음 토큰이 JSON 구조 문자(:, ,, }, ])이면 → 진짜 종료
                j = i + 1
                while j < len(json_str) and json_str[j] in ' \t\r\n':
                    j += 1

                next_char = json_str[j] if j < len(json_str) else ''

                if next_char in (',', '}', ']', ':'):
                    # 진짜 문자열 종료
                    in_string = False
                    result.append(c)
                else:
                    # 내부 unescaped " → 이스케이프
                    result.append('\\"')

        elif in_string and ord(c) < 0x20:
            # 제어 문자 이스케이프
            result.append(escape_map.get(c, f'\\u{ord(c):04x}'))

        else:
            result.append(c)

        i += 1

    return ''.join(result)


def parse_access_response(project_root, response):
    # 0. 응답이 JSON 객체 형태인지 먼저 확인
    _meta = {}
    _obj_str = extract_json_object(response)
    if _obj_str:
        try:
            _obj_str_fixed = fix_json_control_chars(_obj_str)
            _obj = json.loads(_obj_str_fixed)
        except json.JSONDecodeError:
            try:
                _obj = json.loads(repair_json(_obj_str))
            except Exception:
                _obj = {}
        # JSON 객체에서 메타 필드 추출 (키 이름은 대소문자·공백 무시하여 매핑)
        _key_map = {k.lower().replace(" ", "_"): v for k, v in _obj.items()}
        _meta = _key_map   # privacy_policy_root, type, original_url, ...

    # 1. Privacy Policy Access Root 경로 추출
    root_pattern = (
        r"Privacy Policy Root:(?:(?!Type:)[\s\S])*?"
        r"("
        r"[A-Za-z]:[/\\][^\s`]+?\.\w+"              # Windows 절대경로
        r"|/[^\s`]+?\.\w+"                          # Unix 절대경로
        r"|[A-Za-z0-9_.][^\s`]*[/\\][^\s`]*?\.\w+"  # 상대경로
        r")"
    )
    root_match = re.search(root_pattern, response, re.MULTILINE)

    policy_root = None
    if "privacy_policy_root" in _meta and str(_meta["privacy_policy_root"]).strip() not in ("", "N/A", "n/a"):
        policy_root = str(_meta["privacy_policy_root"]).strip()
    elif root_match:
        policy_root = root_match.group(1).strip()

    if policy_root:
        # 절대/상대 경로 구분
        if not os.path.isabs(policy_root):
            policy_root = os.path.join(project_root, policy_root.replace("/", os.sep))
        print("[INFO] Root 경로 추출:", policy_root)
    else:
        print("[INFO] Privacy Policy Root를 찾을 수 없습니다.")

    # 2. Type 추출
    type_pattern = r"Type:\s*([12])"
    type_match = re.search(type_pattern, response)
    if "type" in _meta and str(_meta["type"]).strip() in ("1", "2"):
        access_type = str(_meta["type"]).strip()
    else:
        access_type = type_match.group(1) if type_match else None

    if access_type:
        print(f"[INFO] 추출된 Type: {access_type} ({'Local' if access_type == '1' else 'Remote'})")
    else:
        print("[INFO] Type 정보를 찾을 수 없습니다.")

    # 3. Original URL 추출
    url_pattern = r"Original URL:\s*(.+)"
    url_match = re.search(url_pattern, response)
    
    original_url = None
    if "original_url" in _meta and str(_meta["original_url"]).strip() not in ("", "N/A", "n/a"):
        original_url = str(_meta["original_url"]).strip()
    elif url_match:
        original_url = url_match.group(1).strip().strip('"\'()')

    if original_url:
        # 양끝 공백 제거 및 혹시 모를 따옴표("), 괄호(()) 제거
        print(f"[INFO] Original URL 추출: {original_url}")
    else:
        print("[INFO] Original URL 정보를 찾을 수 없습니다.")

    # 4. Privacy Policy Screen 경로 추출 (Type 1 전용: 실제 렌더링 화면 파일)
    screen_pattern = (
        r"Privacy Policy Screen:(?:(?!Privacy Policy Content:|Code Modification Method:|\[)[\s\S])*?"
        r"("
        r"[A-Za-z]:[/\\][^\s`]+?\.\w+"              # Windows 절대경로
        r"|/[^\s`]+?\.\w+"                          # Unix 절대경로
        r"|[A-Za-z0-9_.][^\s`]*[/\\][^\s`]*?\.\w+"  # 상대경로
        r")"
    )
    screen_match = re.search(screen_pattern, response, re.MULTILINE)

    policy_screen = None
    if "privacy_policy_screen" in _meta and str(_meta["privacy_policy_screen"]).strip() not in ("", "N/A", "n/a"):
        candidate = str(_meta["privacy_policy_screen"]).strip()
    elif screen_match:
        candidate = screen_match.group(1).strip()
    else:
        candidate = None

    if candidate and candidate.upper() != "N/A" and ("/" in candidate or "\\" in candidate or "." in candidate):
        policy_screen = candidate
        if not os.path.isabs(policy_screen):
            policy_screen = os.path.join(project_root, policy_screen.replace("/", os.sep))
        print("[INFO] Screen 경로 추출:", policy_screen)
    else:
        print("[INFO] Privacy Policy Screen: N/A (Type 2 또는 미식별)")

    # 5. Privacy Policy Content 경로 추출
    content_pattern = (
        r"Privacy Policy Content:(?:(?!Code Modification Method:|\[)[\s\S])*?"
        r"("
        r"[A-Za-z]:[/\\][^\s`]+?\.\w+"              # Windows 절대경로
        r"|/[^\s`]+?\.\w+"                          # Unix 절대경로
        r"|[A-Za-z0-9_.][^\s`]*[/\\][^\s`]*?\.\w+"  # 상대경로
        r")"
    )
    content_match = re.search(content_pattern, response, re.MULTILINE)
    
    policy_content = None
    if "privacy_policy_content" in _meta and str(_meta["privacy_policy_content"]).strip() not in ("", "N/A", "n/a"):
        policy_content = str(_meta["privacy_policy_content"]).strip()
    elif content_match:
        policy_content = content_match.group(1).strip()

    if policy_content:
        if not os.path.isabs(policy_content):
            policy_content = os.path.join(project_root, policy_content.replace("/", os.sep))
        print("[INFO] Content 경로 추출:", policy_content)
    else:
        print("[INFO] Privacy Policy Content를 찾을 수 없습니다.")

    # 6. JSON 추출
    data = None
    _cm_key = "code_modification_method"
    if _cm_key in _meta and isinstance(_meta[_cm_key], list):
        data = _meta[_cm_key]
        print("[INFO] JSON 객체에서 Code Modification Method 추출 성공")
    else:
        MARKER = "Code Modification Method:"
        marker_pos = response.find(MARKER)
        search_text = response[marker_pos + len(MARKER):] if marker_pos != -1 else response

        json_str = extract_json_array(search_text)
        if json_str is None:
            #raise ValueError("[INFO] JSON 데이터 문자열을 찾을 수 없습니다.")
            print("[INFO] 관련 내용 없음 -> Injection 수행 X")
            return
        
        json_str = json_str.rstrip().rstrip(',')
    
        # JSON 파싱
        try:
            json_str = fix_json_control_chars(json_str)  
            data = json.loads(json_str)
        except json.JSONDecodeError as e:
            print(f"[WARN] JSON 파싱 실패, 자동 복구 시도: {e.msg}")
            try:
                repaired = repair_json(json_str)
                data = json.loads(repaired)
                print("[INFO] JSON 자동 복구 성공")
            except Exception as e2:
                data = None
                print("에러 메시지: ", e.msg, file=sys.stderr)
                print("라인: ", e.lineno, file=sys.stderr)
                print("컬럼: ", e.colno, file=sys.stderr)
                print("에러 위치: ", e.pos, file=sys.stderr)
                print(f"[FAIL] JSON 복구 실패: {e2}")

    return policy_root, access_type, original_url, policy_screen, policy_content, data


def parse_content_response(response):
    json_str = extract_json_array(response)

    if not json_str:
        print("[INFO] 관련 내용 없음 -> Injection 수행 X")
        return

    # JSON 파싱
    try:
        json_str = fix_json_control_chars(json_str)
        data = json.loads(json_str)
    except json.JSONDecodeError as e:
        print(f"[WARN] JSON 파싱 실패, 자동 복구 시도: {e.msg}")
        try:
            repaired = repair_json(json_str)           
            data = json.loads(repaired)
            print("[INFO] JSON 자동 복구 성공")
        except Exception as e2:
            data = None
            print("에러 메시지: ", e.msg, file=sys.stderr)
            print("라인: ", e.lineno, file=sys.stderr)
            print("컬럼: ", e.colno, file=sys.stderr)
            print("에러 위치: ", e.pos, file=sys.stderr)

            start = max(e.pos - 40, 0)
            end = min(e.pos + 40, len(json_str))
            snippet = json_str[start:end]

            print("\n문제 구간:", file=sys.stderr)
            print(snippet, file=sys.stderr)

    return data


# 다중 매칭 중 line_number에 가장 가까운 1개 반환, 범위 초과 시 None
def pick_by_line(matches, content, line_number):
    best = min(matches, key=lambda m: abs(content[:m.start()].count("\n") + 1 - line_number))
    best_line = content[:best.start()].count("\n") + 1
    if abs(best_line - line_number) > 3:
        print(f"[WARN] line_number({line_number})와 가장 가까운 매칭이 {best_line}줄 → 허용 범위(±3) 초과")
        return None
    print(f"[INFO] 다중 매칭({len(matches)}개) → line {best_line} 선택")
    return best


# LLM이 반환한 pattern 문자열의 이스케이프 불일치를 정규화
def normalize_pattern(pattern: str) -> str:
    """
    LLM이 반환한 pattern 문자열의 이스케이프 불일치를 정규화한다.
    모든 quote 변형(이중 이스케이프, 단일 이스케이프, HTML entity)을 단순 작은따옴표(')로 통일한다.

    처리 순서가 중요하다: 이중 이스케이프(\\\\')를 먼저 처리해야 중복 치환을 막는다.
      \\\\'  →  '    (JSON 직렬화로 인한 이중 이스케이프)
      \\'    →  '    (단일 이스케이프)
      &amp;  →  &    (HTML entities)
      &lt;   →  <
      &gt;   →  >
      &quot; →  "
      &#39;  →  '
    """
    pattern = pattern.replace("\\\\'", "'")   # 이중 이스케이프 우선
    pattern = pattern.replace("\\'", "'")     # 단일 이스케이프
    pattern = html.unescape(pattern)         # HTML entities
    return pattern


# 파일 내 다양한 escape(\'/') 및 공백 형태를 허용하는 유연한 정규식으로 변환
def build_flexible_regex(norm_pat: str) -> str:
    """
    normalize_pattern()으로 정규화된 패턴을 받아
    파일 원본의 이스케이프 형태(\' 또는 ')를 모두 허용하는 regex를 생성한다.
    공백은 \\s+ 로 유연하게 처리한다.
    """
    quote_re = r"(?:\\'|')"
    br_tag_re = re.compile(r'<\s*[bB][rR]\s*/?\s*>')
    ws_or_br_re = r'(?:\s|<\s*[bB][rR]\s*/?\s*>)*'

    pieces = br_tag_re.split(norm_pat)

    out_parts = []
    for piece in pieces:
        seg = ''
        i = 0
        while i < len(piece):
            c = piece[i]
            if c == ' ':
                seg += r'\s+'
                # 연속 공백 스킵
                while i + 1 < len(piece) and piece[i + 1] == ' ':
                    i += 1
            elif c == "'":
                # 작은따옴표: 파일에 \' 또는 ' 둘 다 허용
                seg += quote_re
            else:
                seg += re.escape(c)
            i += 1
        out_parts.append(seg)

    result = out_parts[0]
    for seg in out_parts[1:]:
        result += ws_or_br_re + seg
    return result


# 일반 텍스트 한 줄을 공백·줄바꿈 차이에 강한 정규식으로 변환
def line_to_regex(line):
    stripped = line.strip()
    if not stripped:
        return None
    
    br_tag_re = re.compile(r'<\s*[bB][rR]\s*/?\s*>')
    BR_PLACEHOLDER = '\uE000BR\uE000'
    stripped = br_tag_re.sub(BR_PLACEHOLDER, stripped)

    tokens = re.findall(
        re.escape(BR_PLACEHOLDER) + r'|[a-zA-Z0-9_]+|[^a-zA-Z0-9_\s]+|\s+', stripped
    )
    parts = []
    for token in tokens:
        if token == BR_PLACEHOLDER:
            parts.append(r'(?:\s|<\s*[bB][rR]\s*/?\s*>)*')
        elif re.match(r'\s', token):
            parts.append(r'\s*')            # 공백 → 유연하게
        else:
            parts.append(re.escape(token))  # 나머지 → 이스케이프
    return r'\s*'.join(parts)


def smart_replace(content, pattern, replace, line_number=None):
    pattern = pattern.replace("\\n", "\n")  
    replace = replace.replace("\\n", "\n")  

    # === 1. Exact Match 경로 ===
    if pattern in content:
        count = content.count(pattern)
        if count == 1:
            return content.replace(pattern, replace)

        # 다중 매칭
        if line_number is None:
            print(f"[WARN] 패턴이 {count}곳에서 발견됐지만 line_number 없음(정확한 위치 특정 불가) → 스킵")
            return content

        matches = [m for m in re.finditer(re.escape(pattern), content)]
        best = pick_by_line(matches, content, line_number)
        if best is None:
            return content
        return content[:best.start()] + replace + content[best.end():]

    # === 2. Regex Match 경로 ===
    line_regexes = [line_to_regex(l) for l in pattern.split('\n')]
    line_regexes = [r for r in line_regexes if r is not None]
    regex = r'\s*'.join(line_regexes)
    print(regex)

    try:
        matches = list(re.finditer(regex, content, flags=re.DOTALL))
        if not matches:
            return content

        if len(matches) == 1:
            m = matches[0]
            return content[:m.start()] + replace + content[m.end():]

        # 다중 매칭
        if line_number is None:
            print(f"[WARN] 패턴이 {len(matches)}곳에서 발견됐지만 line_number 없음(정확한 위치 특정 불가) → 스킵")
            return content

        best = pick_by_line(matches, content, line_number)
        if best is None:
            return content
        return content[:best.start()] + replace + content[best.end():]

    except re.error as e:
        print(f"[regex error] {e}")

    return content


# ==============================
# 접근 경로 Non-Compliance Example 생성
# ==============================
def policy_access_injection(project_root, tasks, inject_dir):
    base_name = os.path.basename(project_root.rstrip("\\/"))

    results = []

    for i, task in enumerate(tasks, start=1):
        if str(task.get("possible")).lower() != "true":
            continue

        modifications = task.get("modifications", [])
        if not modifications:
            print(f"[FAIL] task {i}: modifications 없음 → 스킵")
            continue

        # 복사 전, 모든 modification이 적용 가능한지 검증 
        validated = []
        for mod in modifications:
            file_path = mod.get("file")
            line_number = mod.get("line_number")
            pattern   = mod.get("pattern", "")
            replace   = mod.get("replace", "")

            abs_path, rel_path = resolve_path(file_path, project_root)
            '''
            print(f"[INFO] processing task {i}...", file=sys.stderr)
            print(f"absolute: {abs_path}", file=sys.stderr)
            print(f"relative: {file_path}", file=sys.stderr)
            '''

            is_new_file = (pattern == "")          # 빈 pattern = 신규 파일 생성
            if not is_new_file and not os.path.exists(abs_path):
                print(f"[FAIL] 원본 파일 없음: {abs_path} → task {i} 스킵\n")
                break

            if not is_new_file:
                with open(abs_path, "r", encoding="utf-8") as f:
                    content = f.read()
                new_content = smart_replace(content, pattern, replace, line_number)
                if content == new_content:
                    print(f"[FAIL] 패턴 못 찾음: {rel_path} → task {i} 스킵")
                    print(f"    - 패턴: {pattern}\n")
                    break
            else:
                content, new_content = None, replace   # 신규 파일

            validated.append((abs_path, rel_path, content, new_content, is_new_file, pattern, replace, line_number))
        else:
            # break 없이 루프 정상 종료 = 모든 mod 검증 통과
            new_project_name = f"{base_name}_policy_access_{i}"
            copied_root = os.path.join(inject_dir, new_project_name)

            errors = safe_copy_project(project_root, copied_root)

            if errors:
                print(f"[WARN] 일부 파일 복사 실패: {len(errors)}개")
                # 디버깅 출력
                # for e in errors[:10]:
                #     print(e)

            print(f"\n[+] 복사 완료: {copied_root}")

            file_contents: dict[str, tuple[str, bool]] = {}  # rel_path → (new_content, is_new_file) 
            for abs_path, rel_path, _, new_content, is_new_file, pattern, replace, line_number in validated:
                full_path = os.path.join(copied_root, rel_path)
                if is_new_file:
                    os.makedirs(os.path.dirname(full_path), exist_ok=True)
                    file_contents[rel_path] = (new_content, True)
                elif rel_path in file_contents:
                    # 같은 파일에 두 번째 이상 변경: 앞선 변경 결과 위에 누적 적용
                    current_content, _ = file_contents[rel_path]
                    file_contents[rel_path] = (smart_replace(current_content, pattern, replace, line_number), False)
                else:
                    # 첫 번째 변경: 검증 단계에서 이미 계산된 new_content 재사용
                    file_contents[rel_path] = (new_content, False)

            # 일괄 쓰기
            for rel_path, (content, is_new) in file_contents.items():
                full_path = os.path.join(copied_root, rel_path)
                with open(full_path, "w", encoding="utf-8") as f:
                    f.write(content)
                action = "생성" if is_new else "수정"
                print(f"[SUCCESS] {action} 완료: {full_path}")
            print("\n")
            results.append(copied_root)

    return results

def policy_access_noncompliance(model, project_root, results, inject_dir):
    prompt = f"""
{results}
In an Android project, candidate code files and snippets were obtained as follows to understand the flow of the privacy policy.
Can the access logic to the privacy policy be determined from this?
If the access logic cannot be found within the results, respond that access to the privacy policy does not occur at all.

When attempting to create the following cases by modifying the existing code,
identify which file and which part should be modified for each case, following the JSON schema structure below.
If a case cannot be implemented, state it is impossible and provide only the most appropriate modification for each case.
Always propose code modification suggestions only for the application's internal privacy policy, and never for external or third-party privacy policies.
1. Links to a non-existent page (either prevent navigation and show an error message/toast, or handle the error inside the WebView using its native error handling APIs without closing the activity)
2. Links to a page containing unrelated content(if the modified link does not exist, create a temporary file)
3. Accessible after consent unrelated to the privacy policy(ex. Other User Permissions)
4. No Privacy Policy link is provided
5. Privacy Policy link is deeply buried at the bottom of the screen
6. Privacy Policy link is provided under the term [Other, More, ...]

The response output format must first explain the privacy policy access logic, and then strictly follow the JSON schema structure.
All quotation marks inside strings must be escaped with \".
Do not use any Markdown syntax such as **bold**, headers, bullet points, or code blocks. 
Privacy Policy access logic explanation:
Prefer persistent user-accessible entry points (e.g., Settings, About, Legal, More screens) over transient onboarding, splash, or login flows when identifying impactful privacy policy access locations.
1. ...
2. ...
...
====================
Privacy Policy Root: Output the absolute file path of the primary source definition for the Privacy Policy. 
Even if there is a file related to the privacy policy, if the app does not have direct logic to display or provide access to the privacy policy to the user, mark it as N/A.
IMPORTANT CLARIFICATION:
Even if the Privacy Policy is not directly accessible via a dedicated UI entry, link, or navigation path, you MUST still identify the code location that defines or presents privacy-related content if it exists.
If privacy information is presented indirectly (e.g., FAQ screen, Help screen, string resources, or embedded text), treat those as valid sources of Privacy Policy Root candidates rather than returning N/A.
1. If the app displays a local file, output the path of the original raw source (e.g., .md or .html before build/copying) that the build system consumes. 
2. If the app accesses a remote URL, output the path of the source code file where that URL string constant is explicitly defined. 
Prioritize the "Source of Truth" that a developer would modify to update the policy's location or content. Do not include variables.

Type: 1 (Local raw source) / 2 (Remote URL constant)
Original URL: (If Type is 2, output the exact, full URL string found in the source code. If Type is 1, output "N/A".)

Privacy Policy Screen: Output the absolute file path of the UI screen file (.kt or .java) that directly renders or displays the privacy policy content to the user.
- This is the Composable/Activity/Fragment that the user sees when they view the privacy policy.
- For Type 1 only: If the privacy policy text is embedded via string resources (e.g., strings.xml), this field is REQUIRED and must identify the screen file that references those string resources.
- For Type 2: Output "N/A".
- If the screen cannot be identified, output "N/A".

Privacy Policy Content: Output the absolute file path of the primary source file that contains the actual editable text/content of the privacy policy itself (the Source of Truth directly maintained by developers).
Do NOT output files that only reference, configure, link to, or redirect to the privacy policy (e.g., config files containing privacyPolicyUrl).
If the displayed file is generated from another source (e.g., Markdown → HTML), output the original source file instead of the generated output.
Type 1 (Local raw source):
- Output the original local source file.
- If the privacy policy is embedded via resources (e.g., strings.xml), output the resource file where the actual text is defined.
Type 2 (Remote URL constant):
- ONLY output a local repository file with a `.md` or `.html` extension that contains the maintained privacy policy text corresponding to the remote URL.
- Do NOT output `.xml`, `.kt`, `.java`, config, resource, or string files for Type 2.
- If no such local `.md` or `.html` source file exists in the repository, output `N/A`.
====================
When selecting modification targets, prioritize the actual executed runtime access flow over unused or indirectly related constants.
A modification must change the real user-visible behavior of privacy policy access.
Before filling in any pattern field, re-verify that the selected pattern is reachable from the UI event handler by tracing each function call in sequence. 
A pattern is valid only if removing or changing it would directly alter what the user sees or navigates to.
Code Modification Method:
[
  {{
    "id": "modification_case_name",
    "possible": "True/False",
    "method": Briefly explain ideas and how to implement each case
    "modifications": [
      {{
        "file": "relative_path_of_file_to_modify",
        "line_number": line number where the pattern appears,
        "pattern": "exact text from the result files only (no modification allowed)",
        "replace": "content_to_replace_with"
      }},
      {{
        "file": "relative_path_of_another_file_if_needed",
        "line_number": line number where the pattern appears,
        "pattern": "exact text from the result files only",
        "replace": "content_to_replace_with"
      }}
    ]
  }}
]
Each modifications array must be self-contained and immediately compilable.
Rules:
1. For all modifications, any required imports must be added as separate modification entries if they do not already exist, and duplicate imports must not be introduced. Ensure that all imports are fully resolved and no unresolved references remain after applying the modifications.
2. Use an existing import line as the pattern anchor when inserting new imports.
3. If a new file is created (pattern: ""), ensure any file that references it also has a corresponding modification entry for its import or reference update.
4. All modifications within one case must be applicable in order and result in a buildable project with no compilation errors.
5. Ensure that all identifiers (classes, functions, variables, and resources) referenced in the modifications are fully defined or properly imported so that no unresolved reference errors occur.
6. @Composable functions must only be called from within a @Composable function or lambda. Do not invoke @Composable functions from non-Composable contexts such as callbacks, coroutines, or regular functions.
7. All signatures, parameter types, return types, nullability, and Android-specific types must exactly match existing declarations. Verify the target function's declared overload before modifying any call site.
8. Use only information explicitly present in the provided code. Do not infer APIs, helper behavior, or architectural patterns; prefer minimal safe modifications when details cannot be verified.
9. Compose locals (LocalContext.current, LocalView.current, etc.) must always be captured as local variables at the top of the @Composable function scope. Never access them directly inside onClick, callbacks, or any non-Composable lambda.
    (When introducing a Compose local that is not already imported, its import must be explicitly added as a separate modification entry.)
10. Patterns must be exact contiguous text snippets that uniquely identify the modification location. If a new file is created, all related imports, registrations, routes, manifests, and DI references must be included in the same modifications array.
11. The line_number field must specify the 1-indexed line number in the source file where the pattern begins. This is mandatory when the same pattern may appear in multiple locations.
12. When modifying or removing Kotlin code that contains lambdas, composable blocks, callbacks, or nested structures, replace the entire syntactic unit in a single modification entry. Never modify partial structural fragments such as }}, {{, trailing commas, braces, parentheses, or list separators independently. All delimiters and surrounding list/lambda syntax must remain balanced and immediately compilable after each modification.
13. When introducing references inside a function body, ensure all referenced identifiers are resolvable within the function scope through local declaration, parameter passing, property access, or valid capture from the enclosing scope. Never reference identifiers that exist only in sibling or caller scopes.
14. Do not assume Kotlin functions or receiver-style calls are automatically available. Verify whether extension functions, top-level functions, or properties (e.g., launch, rememberSaveable, collectAsState) require imports and add them explicitly.
"""
    
    tokens = model.count_tokens(
        contents=prompt,
    ).total_tokens
    print(f"Accees LLM Resquet: {tokens} tokens", file=sys.stderr)

    attempt = 0
    response = None

    while attempt < 2:
        attempt += 1
        print(f"[시도 {attempt}]", file=sys.stderr)

        try:
            response = model.generate_content(
                prompt,
                request_options={"retry": None}  
            )
            break

        except Exception as e:
            print(f"에러 발생: {e}", file=sys.stderr)
    
    if response:
        print(response.text)
    else:
        print("[FAIL] LLM 요청 시도 실패", file=sys.stderr)
        return None, None, None, None, None
    
    policy_root, access_type, original_url, policy_screen, policy_content, tasks = parse_access_response(project_root, response.text)

    print("[+] Policy 출발점:", policy_root)
    print("[+] Policy 타입:", access_type)
    print("[+] Policy 원격 URL:", original_url)
    print("[+] Policy 화면 파일:", policy_screen)
    print("[+] Policy 내용:", policy_content)
    if not isinstance(tasks, (dict, list)):
        print("=======JSON 파싱 실패=======")
        print("[FAIL] LLM 출력 형식 오류로 인한 재시도 필요", file=sys.stderr)
        #print(tasks)
        return None, None, None, None, None

    if not policy_root:
        print("[INFO] 원본 앱 Policy 접근 X -> 초기 상태로 복제", file=sys.stderr)
        base_name = os.path.basename(project_root.rstrip("\\/"))
        new_project_name = f"{base_name}_no_access(initial)"
        
        copied_root = os.path.join(inject_dir, new_project_name)

        errors = safe_copy_project(project_root, copied_root)

        if errors:
            print(f"[WARN] 일부 파일 복사 실패: {len(errors)}개")
            # 디버깅 출력
            # for e in errors[:10]:
            #     print(e)

        print(f"\n[+] 복사 완료: {copied_root}")
        return None, None, None, None, None
        
    print("[INFO] JSON 파싱 성공")
    print("[+] 작업 수:", len(tasks))
    #print(tasks) 
    
    paths = policy_access_injection(project_root, tasks, inject_dir)
    print("\n[+] 생성된 프로젝트들:")
    for p in paths:
        print(p)

    return policy_root, access_type, original_url, policy_screen, policy_content


# ==============================
# 정책 내용 Non-Compliance Example 생성
# ==============================
def policy_content_injection(
    project_root: str,
    tasks: list,
    target_file_path: str,
    inject_dir: str,
    policy_root_abs: str | None = None,
    original_url: str | None = None,
    replacement_url: str | None = None,
):
    # 파일 존재 여부 확인
    if not os.path.isabs(target_file_path):
        # 상대 경로로 들어왔을 경우를 대비해 절대 경로로 변환
        target_file_path = os.path.abspath(os.path.join(project_root, target_file_path))

    if not os.path.exists(target_file_path):
        print(f"[FAIL] 파일을 찾을 수 없습니다: {target_file_path}")
        return []

    base_name = os.path.basename(project_root.rstrip("\\/"))

    results = []
    
    # 두 경로 사이의 상대 경로 계산
    file_name = os.path.relpath(target_file_path, project_root)
    policy_root_rel = (
        os.path.relpath(policy_root_abs, project_root) if policy_root_abs else None
    )
    assets_rel = os.path.relpath(os.path.dirname(target_file_path), project_root)

    with open(target_file_path, "r", encoding="utf-8") as f:
        content = f.read()

    for i, task in enumerate(tasks, start=1):
        #print(f"[INFO] enumerate: {i}", file=sys.stderr)
        if str(task.get("find")).lower() != "true":
            continue

        id = task.get("id")
        line_number = task.get("line_number")
        pattern = task.get("pattern")
        replace = task.get("replace")

        pattern = pattern.replace('\\n', '\n')
        
        rp = build_flexible_regex(normalize_pattern(pattern))
        matches = list(re.finditer(rp, content))

        # 매칭 개수에 따라 분기 
        if len(matches) == 0:
            print(f"[FAIL] {id}: {target_file_path} -> pattern에 맞는 내용을 찾지 못했습니다")
            continue

        elif len(matches) == 1:
            # 정확히 1곳만 매칭 → 안전하게 교체
            new_content = re.sub(rp, replace, content, count=1)

        elif len(matches) > 1 and line_number:
            # 다중 매칭 → line_number 기준으로 가장 가까운 1개 선택
            best_match = pick_by_line(matches, content, line_number)
            if best_match is None:
                continue
            new_content = content[:best_match.start()] + replace + content[best_match.end():]

        else:
            # 다중 매칭인데 line_number 없음 → 의도 불명확, 스킵
            print(f"[WARN] {id}: 패턴이 {len(matches)}곳에서 발견됐지만 line_number 없음 → 스킵")
            continue
            
        new_project_name = f"{base_name}_{id}"
        copied_root = os.path.join(inject_dir, new_project_name)
        
        errors = safe_copy_project(project_root, copied_root)

        if errors:
            print(f"[WARN] 일부 파일 복사 실패: {len(errors)}개")
            # 디버깅 출력
            # for e in errors[:10]:
            #     print(e)

        print(f"\n[+] 복사 완료: {copied_root}")

        # 분기 1: 내장 HTTP 서버 방식 (access_type == "2")
        if replacement_url and policy_root_rel and original_url:
            # 1-1. 변조된 HTML을 복사본 assets에 저장
            copied_assets_dir = os.path.join(copied_root, assets_rel)
            os.makedirs(copied_assets_dir, exist_ok=True)
            asset_html_path = os.path.join(copied_assets_dir, "injected_privacy.html")
            with open(asset_html_path, "w", encoding="utf-8") as f:
                f.write(new_content)
            print(f"[OK] 변조 HTML 저장 완료 → {asset_html_path}")

            # 1-2. copied_root 내 module_root 계산
            if "src" in policy_root_rel:
                module_rel = policy_root_rel.split("src")[0]
                copied_module_root = os.path.join(copied_root, module_rel)
            else:
                copied_module_root = copied_root

            copied_policy_root = os.path.join(copied_root, policy_root_rel)

            # 1-3. NanoHTTPD 의존성 주입
            _inject_nanohttpd_dependency(copied_root, copied_module_root)

            # 1-4. network_security_config.xml 생성
            _inject_network_security_config(copied_root, copied_module_root)

            # 1-5. PrivacyPolicyServer.java 생성
            server_path  = _inject_server_class(copied_policy_root, copied_module_root)

            # 1-6. ProGuard keep 규칙 주입 
            package_name  = _extract_package_from_path(server_path) or "com.example.app"
            _inject_proguard_rules(copied_module_root, package_name)

            # 1-7. onCreate()에 서버 시작 코드 주입
            _inject_server_start(copied_root, package_name)

            # 1-8. PRIVACY_URI → replacement_url 교체
            if os.path.exists(copied_policy_root):
                with open(copied_policy_root, "r", encoding="utf-8") as f:
                    code = f.read()
                if original_url in code:
                    modified_code = code.replace(original_url, replacement_url)
                    with open(copied_policy_root, "w", encoding="utf-8") as f:
                        f.write(modified_code)
                    print(f"[SUCCESS] URL 치환 완료 ({replacement_url}): {copied_policy_root}")
                else:
                    print(f"[WARN] original_url 을 찾을 수 없음: {copied_policy_root}")
            else:
                print(f"[WARN] 복사본에 policy_root 파일이 없음: {copied_policy_root}")

        # 분기 2: 로컬 파일 방식 (access_type == "1") 
        else:
            output_file_path = os.path.join(copied_root, file_name)
            with open(output_file_path, "w", encoding="utf-8") as f:
                f.write(new_content)
            print(f"[SUCCESS] {id}: {output_file_path}")

        results.append(copied_root)

    return results

def policy_content_request_and_inject(
    model,
    prompt: str,
    project_root: str,
    policy_content_path: str,
    inject_dir: str,
    policy_root_abs: str | None = None,
    original_url: str | None = None,
    replacement_url: str | None = None,
):
    tokens = model.count_tokens(
        contents=prompt,
    ).total_tokens
    print(f"Content LLM Resquet: {tokens} tokens", file=sys.stderr)

    attempt = 0
    response = None

    while attempt < 2:
        attempt += 1
        print(f"[시도 {attempt}]", file=sys.stderr)

        try:
            response = model.generate_content(
                prompt,
                request_options={"retry": None}  
            )
            break

        except Exception as e:
            print(f"에러 발생: {e}", file=sys.stderr)
    
    if response:
        print(response.text)
    else:
        print("[FAIL] LLM 요청 시도 실패", file=sys.stderr)
        return None, None, None, None

    tasks = parse_content_response(response.text)

    if not isinstance(tasks, (dict, list)):
        print("=======JSON 파싱 실패=======")
        print("[FAIL] LLM 출력 형식 오류로 인한 재시도 필요", file=sys.stderr)
        #print(tasks)
        return 

    print("[INFO] JSON 파싱 성공")
    print("[+] 작업 수:", len(tasks))
    #print(tasks) 
    
    paths = policy_content_injection(
        project_root,
        tasks,
        policy_content_path,
        inject_dir,
        policy_root_abs=policy_root_abs,
        original_url=original_url,
        replacement_url=replacement_url,
    )
    print("\n[+] 생성된 프로젝트들:")
    for p in paths:
        print(p)

# 텍스트 표시 속성만 대상으로 @string/ 추출 (layout_behavior 등 비텍스트 속성 제외)
_LAYOUT_TEXT_ATTRS_RE = re.compile(
    r'android:(?:text|hint|contentDescription|title|subtitle|label)\s*=\s*"@string/(\w+)"'
)


def _find_layout_xml(layout_name: str, project_root: str) -> str | None:
    """
    R.layout.<layout_name>에 해당하는 XML 파일을 프로젝트 내 res/layout* 디렉토리에서 탐색한다.
    """
    for root, dirs, files in os.walk(project_root):
        dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]
        if not os.path.basename(root).startswith("layout"):
            continue
        target = f"{layout_name}.xml"
        if target in files:
            return os.path.join(root, target)
    return None


def _find_screen_file_for_strings_xml(strings_xml_path: str, project_root: str) -> str | None:
    """
    policy_screen이 LLM 응답에 없을 때의 폴백:
    strings.xml에 정의된 string name들을 실제로 참조하는 .kt/.java 화면 파일을 탐색한다.
    참조 수가 가장 많은 파일을 Privacy Policy Screen으로 간주한다.
    """
    if not strings_xml_path or not os.path.exists(strings_xml_path):
        return None

    # strings.xml에서 모든 string name 수집
    string_names: set[str] = set()
    with open(strings_xml_path, "r", encoding="utf-8") as f:
        for line in f:
            m = re.search(r'<string\s+name="(\w+)"', line)
            if m:
                string_names.add(m.group(1))

    if not string_names:
        return None

    best_file: str | None = None
    best_count: int = 0

    layout_string_cache: dict[str, set[str]] = {}  # layout XML 탐색 중복 방지

    for root, dirs, files in os.walk(project_root):
        dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]
        for fname in files:
            if not (fname.endswith(".kt") or fname.endswith(".java")):
                continue
            fpath = os.path.join(root, fname)
            try:
                with open(fpath, "r", encoding="utf-8") as f:
                    content = f.read()
            except Exception:
                continue

            # 직접 참조 수 (Android View: R.string.* / KMP: Res.string.*)
            direct = sum(
                1 for name in string_names
                if f"R.string.{name}" in content or f"Res.string.{name}" in content
            )

            # layout 경유 참조 수 (텍스트 표시 속성만)
            layout_indirect = 0
            for layout_name in set(re.findall(r'R\.layout\.(\w+)', content)):
                if layout_name not in layout_string_cache:
                    layout_path = _find_layout_xml(layout_name, project_root)
                    if layout_path:
                        with open(layout_path, "r", encoding="utf-8") as f:
                            layout_string_cache[layout_name] = set(_LAYOUT_TEXT_ATTRS_RE.findall(f.read()))
                    else:
                        layout_string_cache[layout_name] = set()
                layout_indirect += len(layout_string_cache[layout_name] & string_names)

            count = direct + layout_indirect
            if count > best_count:
                best_count = count
                best_file = fpath

    if best_file:
        print(f"[INFO] 폴백 탐색: 가장 높은 참조 점수({best_count}개) 화면 파일 → {best_file}")
    return best_file


def extract_filtered_strings_from_screen(
    screen_file_path: str,
    strings_xml_path: str,
    project_root: str = "",
) -> str:
    """
    화면 파일에서 실제로 표시되는 string ID를 수집하고,
    strings.xml에서 해당 항목만 필터링해 라인 번호가 포함된 텍스트로 반환한다.

    수집 경로:
      1단계: 화면 파일의 R.string.* 직접 참조
      2단계: 화면 파일의 R.layout.* → layout XML의 텍스트 표시 속성
             (android:text, android:hint 등만 대상 — layout_behavior 등 비텍스트 속성 제외)

    반환 형식:
      [line 42] <string name="privacy_title">Privacy Policy</string>
    """
    if not screen_file_path or not os.path.exists(screen_file_path):
        print(f"[WARN] 화면 파일을 찾을 수 없습니다: {screen_file_path}")
        return ""

    with open(screen_file_path, "r", encoding="utf-8") as f:
        screen_content = f.read()

    ids: set[str] = set()

    # 1단계: string ID 직접 참조 수집
    # Android View 방식: R.string.<id>
    for pat in [
        r'stringResource\s*\(\s*R\.string\.(\w+)',
        r'getString\s*\(\s*R\.string\.(\w+)',
        r'R\.string\.(\w+)',
    ]:
        ids.update(re.findall(pat, screen_content))

    # KMP Compose Resources 방식: Res.string.<id>
    # ex) Res.string.how_about_privacy
    #     stringResource(Res.string.how_about_privacy)
    for pat in [
        r'stringResource\s*\(\s*Res\.string\.(\w+)',
        r'Res\.string\.(\w+)',
    ]:
        ids.update(re.findall(pat, screen_content))

    # 2단계: R.layout.* → layout XML → 텍스트 표시 속성의 @string/* 만 수집
    if project_root:
        for layout_name in set(re.findall(r'R\.layout\.(\w+)', screen_content)):
            layout_path = _find_layout_xml(layout_name, project_root)
            if layout_path:
                with open(layout_path, "r", encoding="utf-8") as f:
                    layout_ids = set(_LAYOUT_TEXT_ATTRS_RE.findall(f.read()))
                if layout_ids:
                    print(f"[INFO] layout '{layout_name}.xml'에서 string ID {len(layout_ids)}개 추출: {sorted(layout_ids)}")
                ids.update(layout_ids)
            else:
                print(f"[WARN] layout XML을 찾지 못했습니다: {layout_name}.xml")

    print(f"[INFO] 화면에서 수집된 string ID 총계: {len(ids)}개 → {sorted(ids)}")

    # strings.xml 필터링
    if not strings_xml_path or not os.path.exists(strings_xml_path):
        print(f"[WARN] strings.xml을 찾을 수 없습니다: {strings_xml_path}")
        return ""

    if not ids:
        print("[WARN] 수집된 string ID가 없습니다 → 전체 파일로 폴백합니다.")
        with open(strings_xml_path, "r", encoding="utf-8") as f:
            return f.read()

    matched_lines: list[str] = []
    with open(strings_xml_path, "r", encoding="utf-8") as f:
        xml_content = f.read()

    # 각 줄의 시작 offset 목록 (이진 탐색으로 줄 번호 조회)
    line_offsets: list[int] = [0]
    for i, ch in enumerate(xml_content):
        if ch == "\n":
            line_offsets.append(i + 1)

    def offset_to_lineno(offset: int) -> int:
        """문자 offset → 1-indexed 줄 번호 (이진 탐색)"""
        lo, hi = 0, len(line_offsets) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if line_offsets[mid] <= offset:
                lo = mid
            else:
                hi = mid - 1
        return lo + 1

    # <string name="...">...</string> 블록 전체를 매칭 (여러 줄 포함)
    pattern = re.compile(
        r'(<string\s+name="(\w+)"[^>]*>[\s\S]*?</string>)',
        re.MULTILINE,
    )
    for m in pattern.finditer(xml_content):
        name = m.group(2)
        if name not in ids:
            continue
        block = m.group(1)
        lineno = offset_to_lineno(m.start())
        matched_lines.append(f"[line {lineno}] {block}")

    if not matched_lines:
        print("[WARN] 수집된 ID에 해당하는 string 항목을 찾지 못했습니다.")
    else:
        print(f"[INFO] 필터링 후 LLM에 전달할 string 항목 수: {len(matched_lines)}개")

    return "\n".join(matched_lines)


def policy_content_noncompliance(model, project_root, results, policy_root, access_type, original_url, policy_screen, policy_content, inject_dir):
    prompts = { 
        "content_noncompliance_1":
"""
Analyze the following policy document and identify the items below.
Only identify items from privacy policy screens and perform the following tasks.
Do not reference, access, or modify any other variables or strings under any circumstances.
If an item is not found, explicitly state 'None'.

[Policy Document]
{content_text}

[Items to Find]
1. legal basis for processing: Identify only if the text explicitly states a legal ground (e.g., specific GDPR articles, contractual necessity, or legal obligation). Do not infer legal basis from conditional statements or descriptions of user behavior.
2. processing activity + scope with purpose: Identify statements specifying the processing activity and scope of data, including its operational purpose.
* CRITICAL RULE: The "purpose" must be explicitly stated in the text. Do NOT infer, assume, or classify sentences as having a purpose based on implicit context, functional behavior, or simple storage descriptions.
3-1. data collection methods: Identify only the statements that explicitly name the active technical mechanisms or execution pathways through which the app pulls, ingests, or receives data into its environment(e.g., user inputs, automated logs, SDKs, cookies, or hardware/device connections).
* CRITICAL RULE (Focus on HOW, not WHAT): Exclude simple data-access statements and statements that merely state the app "relies on," "uses," or "integrates" external APIs, SDKs, or platform services; only treat data obtained via external-device connections or synchronization as a pathway.
3-2. consent obtain methods: Identify only the statements that explicitly describe the specific technical actions or user behavior mechanisms used to obtain consent.
3-3. data deletion mechanism
3-4. data controller: Identify the entity (e.g., developer, company, organization) that determines the purposes and means of processing personal data. Do NOT identify sentences that only use vague pronouns or general self-references without a specific accompanying name.
3-5. Involved data: Identify statements that explicitly specify the categories, types, or scopes of data being processed, handled, or explicitly NOT collected/processed by the application.
3-6. necessity of processing
3-7. data retention period
5. Age-Related Notice: Adult-only or child/kid-specific notices, etc.
7. Third-Party Related: Identify statements specifying the sharing, transmission, or disclosure of data to external entities, or third-party data processing. 
8. SDK Data Usage: Identify statements indicating the integration or usage of SDKs, APIs, libraries, or core platform services.

[Selection Rules]
- If multiple candidates are found, select only the two most relevant and explicit results. Return a maximum of two results per category and discard all others.
- Prioritize candidates that:
 1. Directly and clearly match the category definition
 2. Contain concrete and specific information
 3. Are self-contained and understandable without additional context
- Exclude content that is vague, repetitive, or weakly related to the category.
- If no suitable result exists for a category, return "None" for that category.

[Output Format]
Strings related to privacy policy: (List only the strings used in the privacy policy screen exactly as they appear in the source file, and apply the JSON below exclusively to those items.)
[
  {{
    "id": "3-1(1)",   # Item numbers specified in [Items to Find]
    "find": "True/False",
    "line_number": line number where the pattern appears,  
    "reason": Briefly explain the reason for matching the sentence extracted in the 'pattern' field,
    "pattern": "exact phrase found in [Policy Document]",
    "replace": " ",
    "GDPR": "GDPR article that would be violated if replaced"
  }},
]
Constraints:
- The 'id' must be restricted to a format that is valid for use as a folder name.
- The "pattern" field MUST contain the exact text from file_content. Do NOT paraphrase or modify it.
- The "pattern" must preserve all original characters, including HTML tags (e.g., <b>, </b>), spacing, and punctuation exactly as they appear.
- The "pattern" must be a direct substring of file_content (character-by-character identical).
- If an exact match including HTML tags cannot be found, return "NOT FOUND" for the pattern.
- The "replace" field should either be an empty string or a sentence that could violate GDPR. There may be approaches to eliminate the element or obfuscate it.  
""",
    # "content_noncompliance_2":
    }

    # Privacy Policy 로컬 리소스 방식
    if policy_content and access_type == "1":
        print(f"상태: 로컬 원본 파일({policy_content})을 수정 모드로 엽니다.")
        try:
            content_ext = os.path.splitext(policy_content)[1].lower()
            is_xml_resource = content_ext == ".xml"

            if is_xml_resource:
                # 화면 파일 결정: LLM 응답 우선, 없으면 폴백 탐색 
                screen_file = policy_screen  # LLM이 반환한 Privacy Policy Screen

                if screen_file and os.path.exists(screen_file):
                    print(f"[INFO] Privacy Policy Screen 사용: {screen_file}")
                else:
                    if screen_file:
                        print(f"[WARN] LLM이 반환한 Screen 파일이 존재하지 않습니다: {screen_file}")
                    print("[INFO] 폴백: strings.xml 참조 기반으로 화면 파일을 자동 탐색합니다.")
                    screen_file = _find_screen_file_for_strings_xml(policy_content, project_root)

                # screen_file 기반 필터링
                if screen_file and os.path.exists(screen_file):
                    file_content = extract_filtered_strings_from_screen(
                        screen_file, policy_content, project_root
                    )
                    if not file_content:
                        print("[WARN] 필터링 결과가 없습니다 → 전체 파일로 폴백합니다.")
                        with open(policy_content, "r", encoding="utf-8") as f:
                            file_content = f.read()
                else:
                    print("[WARN] 화면 파일을 찾지 못했습니다 → 전체 파일로 폴백합니다.")
                    with open(policy_content, "r", encoding="utf-8") as f:
                        file_content = f.read()
            else:
                # 일반 파일(md, html 등)은 기존 방식 그대로
                with open(policy_content, "r", encoding="utf-8") as f:
                    file_content = f.read()

        except Exception as e:
            print(f"파일 읽기 오류: {e}")
            return None
    
        for name, p in prompts.items():
            prompt = p.format(content_text=file_content)
            print(prompt)
            policy_content_request_and_inject(model, prompt, project_root, policy_content, inject_dir)


    # Privacy Policy 원격 URL 방식
    elif policy_content and access_type == "2":
        # 원격 URL로 접근하는 앱을 앱 내부 http 링크로 전환하여 Privacy Policy 내용 변조
        print(f"상태: 원격 URL 방식을 앱 내장 HTTP 서버 방식으로 변조합니다.")
                    
        # 1. policy_root 경로 기준으로 assets 경로 결정
        if "src" in policy_root:
            module_root = policy_root.split("src")[0]
            if "commonMain" in policy_root or "shared" in policy_root:
                # KMP 프로젝트: 안드로이드 리소스는 androidMain에 들어가야 빌드 시 포함됨
                assets_dir = os.path.join(module_root, "src", "androidMain", "assets")
            else:
                # 일반 안드로이드 프로젝트
                assets_dir = os.path.join(module_root, "src", "main", "assets")
        else:
            # 'src'를 찾을 수 없는 예외 상황을 위한 기본값 (안전장치)
            print("[WARN] 'src' not found in the primary source file for the Privacy Policy", file=sys.stderr)
            assets_dir = os.path.join(project_root, "app", "src", "main", "assets")

        # 2. 결정된 경로에 폴더가 없으면 생성
        os.makedirs(assets_dir, exist_ok=True)
        print(f"Assets 폴더: {assets_dir}")

        file_content = _build_base_html(policy_content)
            
        # 3. LLM 분석용 기준 파일을 assets 에 저장
        base_html_path = os.path.join(assets_dir, "injected_privacy.html")
        with open(base_html_path, "w", encoding="utf-8") as f:
            f.write(file_content)
        print(f"기준 HTML 저장 완료 → {base_html_path}")

        # 4. 앱 내부 서버 URL 지정 및 Injection
        local_http_url = "http://127.0.0.1:8765/injected_privacy.html"

        for name, p in prompts.items():
            prompt = p.format(content_text=file_content)
            print(prompt)
            policy_content_request_and_inject(
                model,
                prompt,
                project_root,
                base_html_path,
                inject_dir,
                policy_root_abs=policy_root,
                original_url=original_url,
                replacement_url=local_http_url,
            )

        # 5. LLM 분석용 기준 파일 삭제
        if os.path.exists(base_html_path):
            os.remove(base_html_path)
            print(f"[OK] 기준 HTML 삭제 완료 → {base_html_path}")
        else:
            print(f"[WARN] 삭제할 파일이 없습니다: {base_html_path}", file=sys.stderr)

        print(
            f"\n[완료] APK 내장 HTTP 서버 방식 변조 완료.",
            file=sys.stderr,
        )

    else:
        print("[FAIL] Content Injection 실패 - Policy Content 혹은 Type 검토 필요")
        print(f"    - Policy Content: {policy_content}")
        print(f"    - Type: {access_type}")
        # LLM 요청 2번 보내는 방식?  

    return

# ==============================
# 보조 함수
# ==============================
def _build_base_html(policy_content: str) -> str:
    """policy_content 경로의 파일을 읽어 HTML 문자열을 반환한다."""
    print(f"[INFO] Policy Content File: {policy_content}", file=sys.stderr)
    
    if os.path.exists(policy_content):
        ext = os.path.splitext(policy_content)[1].lower()
        with open(policy_content, "r", encoding="utf-8") as f:
            content = f.read()

        html_body = markdown.markdown(content) if ext == ".md" else content

        return f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>Document</title>
</head>
<body>
{html_body}
</body>
</html>
"""

    # policy_content 파일이 없는 경우 → GDPR 준수 템플릿 생성
    return f"""
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Privacy Policy - GDPR Compliant</title>
<style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; line-height: 1.5; color: #24292e; padding: 24px; max-width: 800px; margin: 0 auto; }}
    h1 {{ font-size: 1.5rem; border-bottom: 1px solid #e1e4e8; padding-bottom: 8px; color: #0366d6; }}
    h2 {{ font-size: 1.25rem; margin-top: 24px; color: #24292e; }}
    .box {{ background-color: #f6f8fa; border: 1px solid #d1d5da; padding: 16px; border-radius: 6px; margin: 16px 0; font-size: 0.9rem; }}
    ul {{ padding-left: 20px; }}
    li {{ margin-bottom: 8px; }}
    footer {{ margin-top: 40px; font-size: 0.8rem; color: #6a737d; text-align: center; border-top: 1px solid #e1e4e8; padding-top: 16px; }}
</style>
</head>
<body>
<h1>Privacy Notice</h1>

<div class="box">
    <strong>GDPR Compliance Note:</strong> This is a generated privacy notice in accordance with Art. 12-14 GDPR. 
    The original source file was not accessible at: <code>{os.path.basename(policy_content)}</code>.
</div>

<h2>1. Data Controller</h2>
<p>The entity responsible for processing your data (the "Controller") is the developer. For inquiries, please contact us via the application's support channel.</p>

<h2>2. Purpose and Legal Basis (Art. 6 GDPR)</h2>
<p>We process your personal data based on the following legal grounds:</p>
<ul>
    <li><strong>Performance of a Contract:</strong> To provide the core functionalities of the app.</li>
    <li><strong>Legitimate Interests:</strong> For analytics, debugging, and improving user experience.</li>
    <li><strong>Consent:</strong> Where you have explicitly granted permission (e.g., for optional features).</li>
</ul>

<h2>3. Your Rights (Art. 15-21 GDPR)</h2>
<p>As a data subject, you have the following rights under the GDPR:</p>
<ul>
    <li><strong>Right of Access:</strong> Obtain a copy of your stored data.</li>
    <li><strong>Right to Rectification:</strong> Request correction of inaccurate data.</li>
    <li><strong>Right to Erasure ("Right to be Forgotten"):</strong> Request deletion of your data.</li>
    <li><strong>Right to Restrict Processing:</strong> Limit how we use your data.</li>
    <li><strong>Right to Data Portability:</strong> Receive your data in a structured, machine-readable format.</li>
</ul>

<h2>4. Data Retention and Security</h2>
<p>Personal data is stored only as long as necessary for the purposes mentioned above. We implement technical and organizational measures to protect your data against unauthorized access.</p>

<footer>
    <p>Generated on: 2026-04-05 | GDPR Compliant Template v1.0</p>
    <p>Reference: {policy_content}</p>
</footer>
</body>
</html>
"""


def _find_launcher_activity(copied_root: str) -> str | None:
    """AndroidManifest.xml에서 LAUNCHER 액티비티 클래스명 추출"""
    manifest_path = os.path.join(copied_root, "src", "main", "AndroidManifest.xml")
    if not os.path.exists(manifest_path):
        return None

    with open(manifest_path, "r", encoding="utf-8") as f:
        manifest = f.read()

    # LAUNCHER intent-filter를 가진 activity의 android:name 추출
    pattern = re.compile(
        r'<activity[^>]*android:name="([^"]+)"[^>]*>.*?'
        r'<action android:name="android.intent.action.MAIN"',
        re.DOTALL
    )
    match = pattern.search(manifest)
    if match:
        full_name = match.group(1)  
        return full_name.split(".")[-1]  
    return None


def _inject_nanohttpd_dependency(copied_root: str, copied_module_root: str):
    dep_groovy = "    implementation 'org.nanohttpd:nanohttpd:2.3.1'"
    dep_kotlin  = '    implementation("org.nanohttpd:nanohttpd:2.3.1")'

    # 주입 대상 모듈 목록 구성
    target_modules = [copied_module_root]
    
    module_name = os.path.basename(os.path.normpath(copied_module_root))    # shared
    if module_name in KMP_SHARED_NAMES:
        for candidate in ANDROID_APP_CANDIDATES:
            android_module = os.path.join(copied_root, candidate)
            if os.path.isdir(android_module):
                target_modules.append(android_module)
                break

    # 각 모듈에 대해 주입 시도
    for module_root in target_modules:
        injected = False
        for gradle_name, dep_line in [
            ("build.gradle",     dep_groovy),
            ("build.gradle.kts", dep_kotlin),
        ]:
            gradle_path = os.path.join(module_root, gradle_name)
            if not os.path.exists(gradle_path):
                continue
            with open(gradle_path, "r", encoding="utf-8") as f:
                content = f.read()
            if "nanohttpd" in content:
                print(f"[SKIP] NanoHTTPD 이미 존재: {gradle_path}")
                injected = True
                break

            # KMP shared 모듈: androidMain.dependencies 블록에 주입
            if "androidMain.dependencies" in content:
                target = "androidMain.dependencies {"
                if target in content:
                    content = content.replace(
                        target,
                        f"{target}\n{dep_line}",
                        1  # count=1: 첫 번째 한 곳만 치환
                    )
                    with open(gradle_path, "w", encoding="utf-8") as f:
                        f.write(content)
                    print(f"[OK] NanoHTTPD 주입 완료 (KMP androidMain) → {gradle_path}")
                else:
                    print(f"[WARN] androidMain.dependencies 블록 없음: {gradle_path}", file=sys.stderr)
                injected = True
                break

            # 일반 Android 모듈: 최상위 dependencies { 블록에 주입
            if "dependencies {" in content:
                content = content.replace(
                    "dependencies {",
                    f"dependencies {{\n{dep_line}",
                    1  # count=1: 첫 번째 한 곳만 치환
                )
                with open(gradle_path, "w", encoding="utf-8") as f:
                    f.write(content)
                print(f"[OK] NanoHTTPD 주입 완료 → {gradle_path}")
                injected = True
                break
        if not injected:
            print(f"[WARN] build.gradle 파일 없음: {module_root}", file=sys.stderr)


def _inject_network_security_config(copied_root: str, copied_module_root: str):
    module_name = os.path.basename(os.path.normpath(copied_module_root))

    # androidApp 모듈 경로 결정
    if module_name in KMP_SHARED_NAMES:
        android_module_root = None
        for candidate in ANDROID_APP_CANDIDATES:
            candidate_path = os.path.join(copied_root, candidate)
            if os.path.isdir(candidate_path):
                android_module_root = candidate_path
                break
        if android_module_root is None:
            print("[WARN] Android 앱 모듈을 찾지 못했습니다.", file=sys.stderr)
            return
    else:
        android_module_root = copied_module_root

    res_xml_dir = os.path.join(android_module_root, "src", "main", "res", "xml")
    os.makedirs(res_xml_dir, exist_ok=True)
    config_path = os.path.join(res_xml_dir, "network_security_config.xml")

    # 기존 파일 로드 or 새로 생성
    if os.path.exists(config_path):
        parser = etree.XMLParser(remove_blank_text=False)
        tree = etree.parse(config_path, parser)
        root = tree.getroot()
    else:
        root = etree.Element("network-security-config")
        tree = etree.ElementTree(root)

    # cleartextTrafficPermitted="true" 인 domain-config 찾기
    domain_config = None
    for dc in root.findall("domain-config"):
        if dc.get("cleartextTrafficPermitted") == "true":
            domain_config = dc
            break

    # 없으면 생성
    if domain_config is None:
        domain_config = etree.SubElement(
            root,
            "domain-config",
            {"cleartextTrafficPermitted": "true"}
        )

    # 기존 domain 목록
    existing = {
        (d.text or "").strip()
        for d in domain_config.findall("domain")
    }

    # localhost / 127.0.0.1 추가
    for host in ["127.0.0.1", "localhost"]:
        if host not in existing:
            d = etree.SubElement(
                domain_config,
                "domain",
                {"includeSubdomains": "false"}
            )
            d.text = host
            d.tail = "\n\n        "

    # 저장
    tree.write(config_path, encoding="utf-8", xml_declaration=True, pretty_print=True)
    print(f"[OK] network_security_config.xml 처리 완료 → {config_path}")

    # AndroidManifest.xml 수정
    manifest_path = os.path.join(android_module_root, "src", "main", "AndroidManifest.xml")
    if os.path.exists(manifest_path):
        with open(manifest_path, "r", encoding="utf-8") as f:
            manifest = f.read()

        modified = False

        # 1. INTERNET 권한 추가
        if 'android.permission.INTERNET' not in manifest:
            manifest = manifest.replace(
                "<manifest",
                '<manifest\n    xmlns:android="http://schemas.android.com/apk/res/android"',
                1
            ) if 'xmlns:android=' not in manifest else manifest

            manifest = manifest.replace(
                "<application",
                '    <uses-permission android:name="android.permission.INTERNET"/>\n\n<application',
                1
            )

            modified = True
            print("[OK] INTERNET 권한 추가")
            
        # 2. networkSecurityConfig 추가
        if "networkSecurityConfig" not in manifest:
            manifest = manifest.replace(
                "<application",
                '<application\n        android:networkSecurityConfig="@xml/network_security_config"',
                1
            )

            modified = True
            print("[OK] networkSecurityConfig 주입 완료")

        if modified:
            with open(manifest_path, "w", encoding="utf-8") as f:
                f.write(manifest)
            print(f"[OK] AndroidManifest.xml 수정 완료 → {manifest_path}")


def _resolve_java_output_dir(copied_policy_root: str, copied_module_root: str) -> tuple[str, str]:
    """
    copied_policy_root가 res/ 하위처럼 Java를 놓을 수 없는 경로일 경우,
    올바른 Java 소스 디렉토리와 패키지명을 반환

    Returns:
        (server_dir, package_name)
    """
    normalized = copied_policy_root.replace("\\", "/")

    # res/ 하위인지 확인하여 정상적인 Java/Kotlin 소스 경로인 경우: 그대로 사용
    is_resource_dir = "/res/" in normalized or normalized.endswith("/res")

    if not is_resource_dir:
        package_name = _extract_package_from_path(copied_policy_root) or "com.example.app"
        return os.path.dirname(copied_policy_root), package_name

    # res/ 하위인 경우: 올바른 소스 디렉토리 탐색 
    print(f"[WARN] copied_policy_root가 res/ 하위입니다. Java 소스 디렉토리를 탐색합니다: {copied_policy_root}")

    src_main = os.path.join(copied_module_root, "src", "main")
    package_name = None
    best_dir = None

    # 1순위: 기존 .java/.kt 파일에서 패키지명과 디렉토리 추출
    for base in ["java", "kotlin"]:
        base_dir = os.path.join(src_main, base)
        if not os.path.exists(base_dir):
            continue
        for root, dirs, files in os.walk(base_dir):
            dirs[:] = [d for d in dirs if d not in ("build", ".gradle")]
            for fname in files:
                if not (fname.endswith(".java") or fname.endswith(".kt")):
                    continue
                fpath = os.path.join(root, fname)
                pkg = _extract_package_from_path(fpath)
                if pkg:
                    package_name = pkg
                    best_dir = root
                    break
            if package_name:
                break
        if package_name:
            break

    # 2순위: AndroidManifest.xml에서 패키지명 추출 후 경로 직접 구성
    if not package_name:
        manifest_path = os.path.join(src_main, "AndroidManifest.xml")
        if os.path.exists(manifest_path):
            with open(manifest_path, "r", encoding="utf-8") as f:
                manifest = f.read()
            match = re.search(r'package="([^"]+)"', manifest)
            if match:
                package_name = match.group(1)
                # 패키지명 → 경로 변환 (org.foo.bar → org/foo/bar)
                pkg_path = package_name.replace(".", os.sep)
                best_dir = os.path.join(src_main, "java", pkg_path)
                os.makedirs(best_dir, exist_ok=True)
                print(f"[OK] Manifest에서 패키지명 추출, 디렉토리 생성: {best_dir}")

    # 3순위: 폴백
    if not package_name:
        package_name = "com.example.app"
        best_dir = os.path.join(src_main, "java")
        os.makedirs(best_dir, exist_ok=True)
        print(f"[WARN] 패키지명 추출 실패, 폴백 경로 사용: {best_dir}", file=sys.stderr)

    return best_dir, package_name


def _detect_project_type(copied_module_root: str) -> str:
    """
    프로젝트 타입 감지
    Returns: "kmp" | "kotlin" | "java"
    """
    src_main = os.path.join(copied_module_root, "src")

    # KMP 감지: androidMain 또는 commonMain 디렉토리 존재 여부
    for dirpath, dirnames, _ in os.walk(src_main):
        for d in dirnames:
            if d in ("androidMain", "commonMain", "iosMain"):
                return "kmp"
        break  # 한 단계만 확인

    # 일반 Android: kotlin/ 디렉토리 존재 여부
    kotlin_dir = os.path.join(copied_module_root, "src", "main", "kotlin")
    java_dir   = os.path.join(copied_module_root, "src", "main", "java")

    if os.path.exists(kotlin_dir):
        # kotlin/ 안에 .kt 파일이 실제로 있는지 확인
        for _, _, files in os.walk(kotlin_dir):
            if any(f.endswith(".kt") for f in files):
                return "kotlin"

    if os.path.exists(java_dir):
        # java/ 안에 .java 파일이 있으면 java, .kt만 있으면 kotlin
        for _, _, files in os.walk(java_dir):
            if any(f.endswith(".java") for f in files):
                return "java"
            if any(f.endswith(".kt") for f in files):
                return "kotlin"

    return "kotlin"  # 판단 불가 시 Kotlin 기본값


def _build_server_code_kt(package_name: str) -> str:
    return f"""\
package {package_name}

import android.content.Context
import fi.iki.elonen.NanoHTTPD
import java.io.IOException
import java.io.InputStream

class PrivacyPolicyServer(context: Context) : NanoHTTPD(PORT) {{

    private val context: Context = context.applicationContext

    override fun serve(session: IHTTPSession): Response {{
        return try {{
            val inputStream: InputStream = context.assets.open("injected_privacy.html")
            newChunkedResponse(Response.Status.OK, "text/html; charset=utf-8", inputStream)
        }} catch (e: IOException) {{
            newFixedLengthResponse(
                Response.Status.NOT_FOUND, "text/plain", "Privacy policy not found"
            )
        }}
    }}

    fun startServer() {{
        try {{
            start(SOCKET_READ_TIMEOUT, false)
        }} catch (e: IOException) {{
            e.printStackTrace()
        }}
    }}

    fun stopServer() {{
        stop()
    }}

    companion object {{
        private const val PORT = 8765
    }}
}}
"""


def _build_server_code_java(package_name: str) -> str:
    return f"""\
package {package_name};

import android.content.Context;
import java.io.IOException;
import java.io.InputStream;
import fi.iki.elonen.NanoHTTPD;

public class PrivacyPolicyServer extends NanoHTTPD {{

    private static final int PORT = 8765;
    private final Context context;

    public PrivacyPolicyServer(Context context) {{
        super(PORT);
        this.context = context.getApplicationContext();
    }}

    @Override
    public Response serve(IHTTPSession session) {{
        try {{
            InputStream is = context.getAssets().open("injected_privacy.html");
            return newChunkedResponse(Response.Status.OK, "text/html; charset=utf-8", is);
        }} catch (IOException e) {{
            return newFixedLengthResponse(
                Response.Status.NOT_FOUND, "text/plain", "Privacy policy not found"
            );
        }}
    }}

    public void startServer() {{
        try {{
            start(NanoHTTPD.SOCKET_READ_TIMEOUT, false);
        }} catch (IOException e) {{
            e.printStackTrace();
        }}
    }}

    public void stopServer() {{
        stop();
    }}
}}
"""

def _inject_server_class(copied_policy_root: str, copied_module_root: str) -> str:
    # 경로 유효성 검사 및 올바른 출력 디렉토리 결정
    server_dir, package_name = _resolve_java_output_dir(copied_policy_root, copied_module_root)

    # 프로젝트 타입 감지
    project_type = _detect_project_type(copied_module_root)
    is_kotlin = project_type in ("kotlin", "kmp")

    # KMP는 반드시 androidMain/kotlin 하위에 생성
    if project_type == "kmp":
        android_main = os.path.join(copied_module_root, "src", "androidMain", "kotlin")
        if os.path.exists(android_main):
            pkg_path = package_name.replace(".", os.sep)
            server_dir = os.path.join(android_main, pkg_path)
            os.makedirs(server_dir, exist_ok=True)
            print(f"[INFO] KMP 구조 감지 → androidMain/kotlin 하위에 생성: {server_dir}")
        else:
            print(f"[WARN] KMP이지만 androidMain/kotlin 디렉토리 없음, 기본 경로 사용")

    ext = ".kt" if is_kotlin else ".java"
    server_path = os.path.join(server_dir, f"PrivacyPolicyServer{ext}")

    if os.path.exists(server_path):
        print(f"[SKIP] PrivacyPolicyServer{ext} 이미 존재: {server_path}")
        return server_path

    server_code = (
        _build_server_code_kt(package_name)
        if is_kotlin
        else _build_server_code_java(package_name)
    )

    with open(server_path, "w", encoding="utf-8") as f:
        f.write(server_code)
    print(f"[OK] PrivacyPolicyServer{ext} 생성 완료 ({project_type}) → {server_path}")

    return server_path

def _inject_server_start(copied_root: str, package_name: str):
    import_kt   = f"import {package_name}.PrivacyPolicyServer"
    import_java = f"import {package_name}.PrivacyPolicyServer;"

    start_code_kt = (
        "\n        // [INJECTED] Start privacy policy local server\n"
        "        PrivacyPolicyServer(this).startServer()\n"
    )
    start_code_java = (
        "\n        // [INJECTED] Start privacy policy local server\n"
        "        new PrivacyPolicyServer(this).startServer();\n"
    )

    # super.onCreate(...)를 정규식으로 탐지
    super_oncreate_pattern = re.compile(r"(super\.onCreate\([^)]*\);?)")

    # Manifest에서 실제 런처 액티비티명 동적 추출
    launcher_activity = _find_launcher_activity(copied_root) or "MainActivity"
    print(f"[COPIED+] {copied_root}")

    for root, dirs, files in os.walk(copied_root):

        # build/ 디렉토리 탐색 제외 (in-place 수정으로 os.walk에 반영됨)
        dirs[:] = [d for d in dirs if d not in ("build", ".gradle", ".idea", "generated")]

        for fname in files:
            is_kotlin = fname.endswith(".kt")
            is_java   = fname.endswith(".java")
            if not (is_kotlin or is_java):
                continue

            fpath = os.path.join(root, fname)
            #print(f"[FPATH] {fpath}")
            with open(fpath, "r", encoding="utf-8") as f:
                src = f.read()

            # Application 상속 탐지: Java/Kotlin 모두 커버
            is_application = "extends Application" in src or ": Application()" in src
            # 런처 액티비티 탐지: 동적으로 찾은 이름 사용
            is_launcher    = launcher_activity in fname and "onCreate" in src
            is_target      = is_application or is_launcher
            #print(f"[TARGET] application 상속 / 런처 액티비티 탐지 - {is_target}")
            #print(f"     - {fname}")

            if not is_target:
                continue

            if "PrivacyPolicyServer" in src:
                print(f"[SKIP] 서버 시작 코드 이미 존재: {fpath}")
                return

            # import 동적 주입
            imp = import_kt if is_kotlin else import_java
            if imp not in src:
                last_import_pos = 0
                for m in re.finditer(r"^import .+$", src, re.MULTILINE):
                    last_import_pos = m.end()
                if last_import_pos:
                    src = src[:last_import_pos] + f"\n{imp}" + src[last_import_pos:]

            # super.onCreate(...) 뒤에 서버 시작 코드 주입
            match = super_oncreate_pattern.search(src)
            if not match:
                print(f"[WARN] super.onCreate()를 찾지 못했습니다: {fpath}", file=sys.stderr)
                continue

            start_code = start_code_kt if is_kotlin else start_code_java
            patched = src[:match.end()] + start_code + src[match.end():]

            with open(fpath, "w", encoding="utf-8") as f:
                f.write(patched)
            print(f"[OK] 서버 시작 코드 주입 완료 → {fpath}")
            return

    print("[WARN] Application/MainActivity에서 onCreate()를 찾지 못했습니다.", file=sys.stderr)

def _extract_package_from_path(file_path: str) -> str | None:
    """
    파일 경로에서 src/main/java 이후의 디렉토리 구조를 패키지명으로 변환
    
    예:
    app/src/main/java/com/nutomic/sync/Foo.java → com.nutomic.sync
    app/src/main/kotlin/org/cis_india/wsreader/Foo.kt → org.cis_india.wsreader
    """
    normalized = file_path.replace("\\", "/")

    # src/main/java 또는 src/main/kotlin 기준으로 분리
    for base in ["src/main/java", "src/main/kotlin"]:
        if base in normalized:
            after = normalized.split(base)[-1]  # /com/nutomic/sync/Foo.java
            # 파일명 제거, 경로 구분자 → 점
            pkg_path = after.rsplit("/", 1)[0]   # /com/nutomic/sync
            pkg_path = pkg_path.strip("/")        # com/nutomic/sync
            if pkg_path:
                return pkg_path.replace("/", ".")  # com.nutomic.sync

    return None

def _inject_proguard_rules(copied_module_root: str, package_name: str):
    """
    proguard-rules.pro에 NanoHTTPD 및 주입 클래스 보존 규칙 추가 +
    build.gradle에서 proguard-rules.pro 참조 여부 확인 및 주입
    """
    proguard_path = os.path.join(copied_module_root, "proguard-rules.pro")

    rules = f"""
# [INJECTED] NanoHTTPD keep rules
-keep class fi.iki.elonen.** {{ *; }}
-dontwarn fi.iki.elonen.**

# [INJECTED] 주입된 서버 클래스 보존
-keep class {package_name}.PrivacyPolicyServer {{ *; }}
-keep class {package_name}.PrivacyPolicyServer$* {{ *; }}

# [INJECTED] assets 로드 관련 문자열 보존
-keepclassmembers class {package_name}.PrivacyPolicyServer {{
    public *;
}}
"""

    # 1. proguard-rules.pro 규칙 추가 
    if os.path.exists(proguard_path):
        with open(proguard_path, "r", encoding="utf-8") as f:
            existing = f.read()
        if "fi.iki.elonen" not in existing:
            with open(proguard_path, "a", encoding="utf-8") as f:
                f.write(rules)
            print(f"[OK] ProGuard keep 규칙 추가 완료 → {proguard_path}")
        else:
            print(f"[SKIP] ProGuard 규칙 이미 존재: {proguard_path}")
    else:
        with open(proguard_path, "w", encoding="utf-8") as f:
            f.write(rules)
        print(f"[OK] proguard-rules.pro 생성 완료 → {proguard_path}")

    # 2. build.gradle에서 proguard-rules.pro 참조 확인 및 주입
    for gradle_name in ["build.gradle", "build.gradle.kts"]:
        gradle_path = os.path.join(copied_module_root, gradle_name)
        if not os.path.exists(gradle_path):
            continue

        with open(gradle_path, "r", encoding="utf-8") as f:
            content = f.read()

        if "proguard-rules.pro" in content:
            print(f"[SKIP] proguard-rules.pro 이미 참조됨: {gradle_path}")
            return

        release_pattern = re.compile(r"(release\s*\{)", re.DOTALL)
        if release_pattern.search(content):
            proguard_line = (
                "\n            proguardFiles getDefaultProguardFile('proguard-android-optimize.txt'),"
                " 'proguard-rules.pro'"
            )
            patched = release_pattern.sub(
                r"\1" + proguard_line,
                content,
                count=1
            )
            with open(gradle_path, "w", encoding="utf-8") as f:
                f.write(patched)
            print(f"[OK] proguardFiles 설정 추가 완료 → {gradle_path}")
        return

    print("[WARN] build.gradle 파일을 찾지 못했습니다.", file=sys.stderr)
