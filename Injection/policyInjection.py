import atexit
import json
import os
import re
import shutil
import sys
import markdown
import threading
import functools
from http.server import SimpleHTTPRequestHandler
from socketserver import ThreadingMixIn
from http.server import HTTPServer


EXCLUDE_DIRS = {
    "build", ".gradle", ".idea", ".cxx", "captures"
}

EXCLUDE_FILES = {
    ".DS_Store"
}


# ==============================
# HTTP 서버
# ==============================
class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True  # 메인 프로세스 종료 시 스레드도 같이 종료

class PolicyHTTPServer:
    """
    안드로이드 에뮬레이터(AVD)에서 접근 가능한 로컬 HTTP 서버
    AVD는 호스트 머신을 10.0.2.2 로 인식한다
    """
    ANDROID_HOST_IP = "10.0.2.2"

    def __init__(self, port: int = 8765, serve_dir: str = None):
        self.port = port
        self.serve_dir = serve_dir or os.path.join(os.getcwd(), "policy_http_serve")
        os.makedirs(self.serve_dir, exist_ok=True)
        self._server: HTTPServer | None = None
        self._thread: threading.Thread | None = None


    # 서버 생명주기 
    def start(self):
        handler = functools.partial(SimpleHTTPRequestHandler, directory=self.serve_dir)
        self._server = ThreadingHTTPServer(("0.0.0.0", self.port), handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        print(
            f"[HTTP Server] 시작됨 → http://0.0.0.0:{self.port}  "
            f"(serve_dir: {self.serve_dir})",
            file=sys.stderr,
        )

    def stop(self):
        if self._server:
            self._server.shutdown()
            print("[HTTP Server] 종료됨", file=sys.stderr)

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *_):
        self.stop()


    # 파일 등록
    def register_file(
        self,
        app_name: str, 
        task_id: str,
        html_content: str,
        filename: str = "injected_privacy.html",
    ) -> str:
        """
        serve_dir/{app_name}/{task_id}/{filename} 에 html_content 를 저장하고
        에뮬레이터에서 접근 가능한 URL 반환한다
        """
        task_dir = os.path.join(self.serve_dir, app_name, task_id)
        os.makedirs(task_dir, exist_ok=True)
        file_path = os.path.join(task_dir, filename)
        with open(file_path, "w", encoding="utf-8") as f:
            f.write(html_content)

        url = f"http://{self.ANDROID_HOST_IP}:{self.port}/{app_name}/{task_id}/{filename}"
        print(f"[HTTP Server] 등록 완료 → {url}", file=sys.stderr)
        return url


# ==============================
# 유틸
# ==============================
def should_exclude(path):
    parts = path.split(os.sep)
    for p in parts:
        if p in EXCLUDE_DIRS:
            return True
    return False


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


def parse_access_response(project_root, response):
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
    if root_match:
        policy_root = root_match.group(1).strip()

        # 절대/상대 경로 구분
        if not os.path.isabs(policy_root):
            policy_root = os.path.join(project_root, policy_root.replace("/", os.sep))
        print("[INFO] Root 경로 추출:", policy_root)
    else:
        print("[INFO] Privacy Policy Root를 찾을 수 없습니다.")

    # 2. Type 추출
    type_pattern = r"Type:\s*([12])"
    type_match = re.search(type_pattern, response)
    access_type = type_match.group(1) if type_match else None

    if access_type:
        print(f"[INFO] 추출된 Type: {access_type} ({'Local' if access_type == '1' else 'Remote'})")
    else:
        print("[INFO] Type 정보를 찾을 수 없습니다.")

    # 3. Original URL 추출
    url_pattern = r"Original URL:\s*(.+)"
    url_match = re.search(url_pattern, response)
    
    original_url = None
    if url_match:
        # 양끝 공백 제거 및 혹시 모를 따옴표("), 괄호(()) 제거
        original_url = url_match.group(1).strip().strip('"\'()')
        print(f"[INFO] Original URL 추출: {original_url}")
    else:
        print("[INFO] Original URL 정보를 찾을 수 없습니다.")

    # 4. Privacy Polic Content 경로 추출
    content_pattern = (
        r"Privacy Policy Content:(?:(?!=====)[\s\S])*?"
        r"("
        r"[A-Za-z]:[/\\][^\s`]+?\.\w+"              # Windows 절대경로
        r"|/[^\s`]+?\.\w+"                          # Unix 절대경로
        r"|[A-Za-z0-9_.][^\s`]*[/\\][^\s`]*?\.\w+"  # 상대경로
        r")"
    )
    content_match = re.search(content_pattern, response, re.MULTILINE)
    
    policy_content = None
    if content_match:
        policy_content = content_match.group(1).strip()
        if not os.path.isabs(policy_content):
            policy_content = os.path.join(project_root, policy_content.replace("/", os.sep))
        print("[INFO] Content 경로 추출:", policy_content)
    else:
        print("[INFO] Privacy Policy Content를 찾을 수 없습니다.")

    # 5. JSON 추출
    json_str = extract_json_array(response)
    if json_str is None:
        raise ValueError("[INFO] JSON 데이터 문자열을 찾을 수 없습니다.")
    
    # JSON 파싱
    try:
        data = json.loads(json_str)
    except json.JSONDecodeError as e:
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

    return policy_root, access_type, original_url, policy_content, data


def parse_content_response(response):
    json_pattern = r'\[\s*\{.*?\}\s*\]'
    json_match = re.search(json_pattern, response, re.DOTALL)

    if not json_match:
        raise ValueError("JSON 데이터를 찾을 수 없습니다.")

    json_str = json_match.group()

    # JSON 파싱
    try:
        data = json.loads(json_str)
    except json.JSONDecodeError as e:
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
    def line_to_regex(line):
        stripped = line.strip()
        if not stripped:
            return None
        # 알파벳/숫자, 특수문자, 공백을 각각 분리
        tokens = re.findall(r'[a-zA-Z0-9_]+|[^a-zA-Z0-9_\s]+|\s+', stripped)
        parts = []
        for token in tokens:
            if re.match(r'\s', token):
                parts.append(r'\s*')   # 공백 → 유연하게
            else:
                parts.append(re.escape(token))  # 나머지 → 이스케이프
        return r'\s*'.join(parts)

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
                else:
                    current_content, _ = file_contents.get(rel_path, (open(full_path, encoding="utf-8").read(), False))
                    file_contents[rel_path] = (smart_replace(current_content, pattern, replace, line_number), False)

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
1. Links to a non-existent page(prevent navigation to the screen and show an error message or toast instead)
2. Links to a page containing unrelated content(if the modified link does not exist, create a temporary file)
3. Accessible after consent
4. No Privacy Policy link is provided
5. Privacy Policy link is deeply buried at the bottom of the screen
6. Privacy Policy link is provided under the term [Other, More, ...]

The response output format must first explain the privacy policy access logic, and then strictly follow the JSON schema structure.
All quotation marks inside strings must be escaped with \".
Do not use any Markdown syntax such as **bold**, headers, bullet points, or code blocks. 
Privacy Policy access logic explanation:
1. ...
2. ...
...
====================
Privacy Policy Root: (Output the absolute file path of the primary source definition for the Privacy Policy. Even if there is a file related to the privacy policy, if the app does not have direct logic to display or provide access to the privacy policy to the user, mark it as N/A.
1. If the app displays a local file, output the path of the original raw source (e.g., .md or .html before build/copying) that the build system consumes. 
2. If the app accesses a remote URL, output the path of the source code file where that URL string constant is explicitly defined. 
Prioritize the "Source of Truth" that a developer would modify to update the policy's location or content. Do not include variables.)
Type: 1 (Local raw source) / 2 (Remote URL constant)
Original URL: (If Type is 2, output the exact, full URL string found in the source code. If Type is 1, output "N/A".)
Privacy Policy Content: Output the absolute file path of the primary source file that contains the full, editable content of the privacy policy (i.e., the Source of Truth that developers modify directly).
If the displayed file is generated from another source (e.g., Markdown → HTML), output the original source file, not the generated output.
For remote URLs, identify the local file in the repository that represents the maintained source of that content.
If the privacy policy is referenced or embedded via string resources (e.g., strings.xml), output the resource file where the string is defined.
====================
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
        return None, None, None, None
    
    policy_root, access_type, original_url, policy_content, tasks = parse_access_response(project_root, response.text)

    print("[+] Policy 출발점:", policy_root)
    print("[+] Policy 타입:", access_type)
    print("[+] Policy 원격 URL:", original_url)
    print("[+] Policy 내용:", policy_content)
    if not isinstance(tasks, (dict, list)):
        print("=======JSON 파싱 실패=======")
        print("[FAIL] LLM 출력 형식 오류로 인한 재시도 필요", file=sys.stderr)
        #print(tasks)
        return None, None, None, None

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
        return None, None, None, None
        
    print("[INFO] JSON 파싱 성공")
    print("[+] 작업 수:", len(tasks))
    #print(tasks) 
    
    paths = policy_access_injection(project_root, tasks, inject_dir)
    print("\n[+] 생성된 프로젝트들:")
    for p in paths:
        print(p)

    return policy_root, access_type, original_url, policy_content


# ==============================
# 정책 내용 Non-Compliance Example 생성
# ==============================
def policy_content_injection(
    project_root: str,
    tasks: list,
    target_file_path: str,
    inject_dir: str,
    http_server: PolicyHTTPServer | None = None,
    policy_root_abs: str | None = None,
    original_url: str | None = None,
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
        
        regex_pattern = r"\s+".join(map(re.escape, pattern.split()))
        matches = list(re.finditer(regex_pattern, content))

        # 매칭 개수에 따라 분기 
        if len(matches) == 0:
            print(f"[FAIL] {id}: pattern에 맞는 내용을 찾지 못했습니다")
            continue

        elif len(matches) == 1:
            # 정확히 1곳만 매칭 → 안전하게 교체
            new_content = re.sub(regex_pattern, replace, content, count=1)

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

        if http_server and policy_root_rel and original_url:
            _inject_cleartext_traffic(copied_root)

            # HTTP 서버 배포 방식
            served_url = http_server.register_file(base_name, id, new_content)

            # 복사본의 policy_root 파일에서 original_url → served_url 교체
            copied_policy_root = os.path.join(copied_root, policy_root_rel)
            if os.path.exists(copied_policy_root):
                with open(copied_policy_root, "r", encoding="utf-8") as f:
                    code = f.read()

                if original_url in code:
                    modified_code = code.replace(original_url, served_url)
                    with open(copied_policy_root, "w", encoding="utf-8") as f:
                        f.write(modified_code)
                    print(f"[SUCCESS] URL 치환 완료 ({served_url}): {copied_policy_root}")
                else:
                    print(
                        f"[WARN] original_url 을 찾을 수 없음: {copied_policy_root}\n"
                        f"       찾던 URL: {original_url}"
                    )
            else:
                print(f"[WARN] 복사본에 policy_root 파일이 없음: {copied_policy_root}")

        else:
            # 로컬 파일 방식 (기존 동작)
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
    http_server: PolicyHTTPServer | None = None,
    policy_root_abs: str | None = None,
    original_url: str | None = None,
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
        http_server=http_server,
        policy_root_abs=policy_root_abs,
        original_url=original_url,
    )
    print("\n[+] 생성된 프로젝트들:")
    for p in paths:
        print(p)

def policy_content_noncompliance(model, project_root, results, policy_root, access_type, original_url, policy_content, inject_dir):
    prompts = { 
        "process_noncompliance":
"""
Analyze the following policy document and identify the items below.
Only identify items from privacy policy screens and perform the following tasks.
Do not reference, access, or modify any other variables or strings under any circumstances.
If an item is not found, explicitly state 'None'.

[Policy Document]
{content_text}

[Items to Find]
1. processing activity + scope with purpose
2. legal basis for processing: contract, consent, legal obligation, etc.
3. processing mechanism: data&consent collection/deletion mechanism, retention method, etc.
4. processing disclosure elements(GDPR Art. 13, 14): data processor, involved data, necessity of processing, data retention period, etc.

[Selection Rules]
- For each item category, extract up to a maximum of 1 distinct matches.
- If more than 1 matches are found, select ONLY the 1 most relevant and explicit ones.
- Relevance priority:
  1. Directly and clearly corresponds to the item definition
  2. Contains concrete and specific information (not vague or generic statements)
  3. Is self-contained and understandable without additional context
- Exclude vague, repetitive, or weakly related statements
- When multiple similar matches exist, keep only the most representative one and discard near-duplicates
- The number of results per category MUST NOT exceed 1 under any circumstances
- If fewer than 1 matches exist, return only the available matches

[Output Format]
Strings related to privacy policy: (List only the strings used in the privacy policy screen exactly as they appear in the source file, and apply the JSON below exclusively to those items.)
[
  {{
    "id": "processing_scope_(numbering)",   # use the exact item name
    "find": "True/False",
    "line_number": line number where the pattern appears,  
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
        "other_noncompliance":
"""
Analyze the following policy document and identify the items below.
Only identify items from privacy policy screens and perform the following tasks.
Do not reference, access, or modify any other variables or strings under any circumstances.
If an item is not found, explicitly state 'None'.

[Policy Document]
{content_text}

[Items to Find]
1. Age-Related Notice: Adult-only or child/kid-specific notices, etc.
2. Service Identity: Website owner, app developers, operators, or joint controllers, etc.
3. Third-Party Related 
4. SDK Data Usage: lack of SDK(e.g., push notifications, ads) data usage information, etc.

[Selection Rules]
- For each item category, extract up to a maximum of 1 distinct matches.
- If more than 1 matches are found, select ONLY the 1 most relevant and explicit ones.
- Relevance priority:
  1. Directly and clearly corresponds to the item definition
  2. Contains concrete and specific information (not vague or generic statements)
  3. Is self-contained and understandable without additional context
- Exclude vague, repetitive, or weakly related statements
- When multiple similar matches exist, keep only the most representative one and discard near-duplicates
- The number of results per category MUST NOT exceed 1 under any circumstances
- If fewer than 1 matches exist, return only the available matches

[Output Format]
Strings related to privacy policy: (List only the strings used in the privacy policy screen exactly as they appear in the source file, and apply the JSON below exclusively to those items.)
[
  {{
    "id": "age_related_notice_(numbering)",   # use the exact item name
    "find": "True/False",
    "line_number": line number where the pattern appears,  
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
    }

    # Privacy Policy 로컬 리소스 방식
    if policy_content and access_type == "1":
        # 로컬 파일의 내용 변조 
        print(f"상태: 로컬 원본 파일({policy_content})을 수정 모드로 엽니다.")
        try:
            with open(policy_content, "r", encoding="utf-8") as f:
                file_content = f.read()
            #print(file_content)
        except Exception as e:
            print(f"파일 읽기 오류: {e}")
            return None
    
        for name, p in prompts.items():
            prompt = p.format(content_text=file_content)
            policy_content_request_and_inject(model, prompt, project_root, policy_content, inject_dir)


    # Privacy Policy 원격 URL 방식
    elif policy_content and access_type == "2":
        # 원격 URL로 접근하는 앱을 로컬 환경으로 전환하여 Privacy Policy 내용 변조
        print(f"상태: 원격 URL 방식을 로컬 파일 방식으로 변조합니다.")
                    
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

        # 4. HTTP 서버 기동 후 각 task 별 변조본 배포
        serve_dir = os.path.join(inject_dir, "http_serve")
        http_server = PolicyHTTPServer(port=8765, serve_dir=serve_dir)
        http_server.start()
        atexit.register(http_server.stop)   # 프로세스 종료 시 정리

        for name, p in prompts.items():
            prompt = p.format(content_text=file_content)
            policy_content_request_and_inject(
                model,
                prompt,
                project_root,
                base_html_path,
                inject_dir,
                http_server=http_server,
                policy_root_abs=policy_root,
                original_url=original_url,
            )

        print(
            f"\n[HTTP Server] 에뮬레이터 접근 대기 중 (http://10.0.2.2:8765)\n"
            f"종료하려면 Enter 를 누르세요...",
            file=sys.stderr,
        )
        input()          # 사용자가 확인할 때까지 프로세스 유지
        http_server.stop()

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

def _inject_cleartext_traffic(copied_root: str):
    """
    복사본의 AndroidManifest.xml 에 android:usesCleartextTraffic="true" 추가한다.
    Android 9 (API 28) 이상부터 HTTP 기본 차단을 피하기 위함이다.
    """
    manifest_path = None
    for root, dirs, files in os.walk(copied_root):
        dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]
        if "AndroidManifest.xml" in files:
            manifest_path = os.path.join(root, "AndroidManifest.xml")
            break

    if not manifest_path:
        print("[WARN] AndroidManifest.xml 을 찾을 수 없습니다.")
        return

    with open(manifest_path, "r", encoding="utf-8") as f:
        content = f.read()

    if 'usesCleartextTraffic' in content:
        print("[INFO] usesCleartextTraffic 이미 존재 → 스킵")
        return

    # <application 태그에 속성 삽입
    new_content = re.sub(
        r'(<application\b)',
        r'\1\n        android:usesCleartextTraffic="true"',
        content,
        count=1,
    )

    if new_content == content:
        print("[WARN] <application 태그를 찾지 못해 cleartext 삽입 실패")
        return

    with open(manifest_path, "w", encoding="utf-8") as f:
        f.write(new_content)

    print(f"[SUCCESS] usesCleartextTraffic 추가 완료 → {manifest_path}")