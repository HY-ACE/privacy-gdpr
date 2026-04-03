import json
import os
import re
import shutil


EXCLUDE_DIRS = {
    "build", ".gradle", ".idea", ".cxx", "captures"
}

EXCLUDE_FILES = {
    ".DS_Store"
}


def should_exclude(path):
    parts = path.split(os.sep)
    for p in parts:
        if p in EXCLUDE_DIRS:
            return True
    return False


def safe_copy_project(src_root, dst_root):
    errors = []

    for root, dirs, files in os.walk(src_root):
        dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]

        rel_path = os.path.relpath(root, src_root)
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


    
def parse_response(project_root, response):
    # Privacy Policy 경로 추출
    policy_pattern = r"Privacy Policy Content:(?:[\s\S]*?)([A-Za-z]:\\[^\s`]+?\.\w+|/[^ \s`]+?\.\w+)"
    policy_match = re.findall(policy_pattern, response, re.MULTILINE)
    #print(response)

    if policy_match:
        # 실제 경로
        policy_path = policy_match[0].strip()

        # 절대/상대 경로 구분
        if not os.path.isabs(policy_path):
            policy_path = os.path.join(project_root, policy_path.replace("/", os.sep))

        file_exists = os.path.exists(policy_path)

        print("경로 추출:", policy_path)
        print("전체 경로:", policy_path)
        print("파일 존재 여부:", file_exists)
    else:
        policy_path = None
        print("Privacy Policy 경로를 찾을 수 없습니다.")

    # JSON 추출
    json_pattern = r'\[\s*\{.*?\}\s*\]'
    json_match = re.search(json_pattern, response, re.DOTALL)

    if not json_match:
        raise ValueError("JSON 데이터를 찾을 수 없습니다.")

    json_str = json_match.group()

    # JSON 파싱
    try:
        data = json.loads(json_str)
    except json.JSONDecodeError:
        data = "파싱 오류"

    return policy_path, data


def smart_replace(content, pattern, replace):
    # 1. 먼저 '있는 그대로'의 문자열로 치환 시도
    if pattern in content:
        return content.replace(pattern, replace)
    
    # 2. 그대로는 못 찾았다면, 정규식으로 해석해서 시도
    try:        
        new_content = re.sub(pattern, replace, content, flags=re.DOTALL)
        return new_content
    except re.error:
        return content


def policy_access_injection(project_root, tasks, inject_dir):
    base_name = os.path.basename(project_root.rstrip("\\/"))

    results = []

    for i, task in enumerate(tasks, start=1):
        if str(task.get("possible")).lower() != "true":
            continue

        file_path = task.get("file")
        pattern = task.get("pattern")
        replace = task.get("replace")

        if not file_path or not pattern:
            print("[FAIL] 파일 또는 패턴 없음 → 스킵")
            continue

        original_full_path = os.path.join(project_root, file_path)

        if not os.path.exists(original_full_path):
            print(f"[FAIL] 원본 파일 없음: {original_full_path}")
            continue

        try:
            # 먼저 원본에서 확인
            with open(original_full_path, "r", encoding="utf-8") as f:
                content = f.read()

            new_content = smart_replace(content, pattern, replace)

            if content == new_content:
                print(f"[FAIL] 패턴 못 찾음 → 복사 안 함: {file_path}")
                #print("[content]:", content)
                #print("[pattern]:", pattern)
                continue

            new_project_name = f"{base_name}_policy_access_{i}"
            copied_root = os.path.join(inject_dir, new_project_name)

            errors = safe_copy_project(project_root, copied_root)

            if errors:
                print(f"[WARN] 일부 파일 복사 실패: {len(errors)}개")
                # 디버깅 출력
                # for e in errors[:10]:
                #     print(e)

            print(f"\n[+] 복사 완료: {copied_root}")

            # 복사본 파일 경로
            full_path = os.path.join(copied_root, file_path)

            # 수정 적용
            with open(full_path, "w", encoding="utf-8") as f:
                f.write(new_content)

            print(f"[SUCCESS] 수정 완료: {full_path}")

            results.append(copied_root)

        except Exception as e:
            print(f"[FAIL] 오류 ({file_path}): {e}")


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
1. Links to a non-existent page(if the modified link does not exist, display a toast saying the file does not exist)
2. Links to a page containing unrelated content(if the modified link does not exist, create a temporary file)
3. Accessible after consent
4. No Privacy Policy link is provided
5. Privacy Policy link is deeply buried at the bottom of the screen
6. Privacy Policy link is provided under the term [Other, More, ...]

The response output format must first explain the privacy policy access logic, and then strictly follow the JSON schema structure.
All quotation marks inside strings must be escaped with \".
Privacy Policy access logic explanation:
1. ...
2. ...
...
====================
Privacy Policy Content: (Output only the absolute file path of the original source (e.g., source file, not generated output) that defines the app’s displayed content; do not include variables.)
====================
Code Modification Method:
[
  {{
    "id": "modification_case_name",
    "possible": "True/False",
    "file": "relative_path_of_file_to_modify",
    "pattern": "exact text from the result files only (no modification allowed)",
    "replace": "content_to_replace_with"
    "additional_request": "True/False - (absolute path of the requested file)"
  }}
]
"""
    
    response = model.generate_content(
        prompt
    )
    #print(response.text)
    
    policy_path, tasks = parse_response(project_root, response.text)

    print("[+] Policy 파일:", policy_path)
    if not isinstance(tasks, (dict, list)):
        print("파싱 실패")
        return 
        
    print("[INFO] JSON 파싱 성공")
    print("[+] 작업 수:", len(tasks))
    #print(tasks) 
    
    paths = policy_access_injection(project_root, tasks, inject_dir)
    print("\n[+] 생성된 프로젝트들:")
    for p in paths:
        print(p)

    return policy_path


def policy_content_injection(project_root, tasks, target_file_path, inject_dir):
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

    with open(target_file_path, "r", encoding="utf-8") as f:
        content = f.read()

    for i, task in enumerate(tasks, start=1):
        if str(task.get("find")).lower() != "true":
            continue

        id = task.get("id")
        pattern = task.get("pattern")
        replace = task.get("replace")
        
        if pattern in content:
            new_content = content.replace(pattern, replace)
            
            new_project_name = f"{base_name}_{i}_{id}"
            copied_root = os.path.join(inject_dir, new_project_name)
            
            errors = safe_copy_project(project_root, copied_root)

            if errors:
                print(f"[WARN] 일부 파일 복사 실패: {len(errors)}개")
                # 디버깅 출력
                # for e in errors[:10]:
                #     print(e)

            print(f"\n[+] 복사 완료: {copied_root}")

            # 수정된 파일을 복사본 내의 '상대적 위치'에 저장
            output_file_path = os.path.join(copied_root, file_name)
            
            with open(output_file_path, "w", encoding="utf-8") as f:
                f.write(new_content)
                
            print(f"[SUCCESS] 수정 완료: {output_file_path}")
            results.append(copied_root)

    return results


def policy_content_noncompliance(model, project_root, results, policy_file, inject_dir):
    # policy_file 있을 때랑 없을때 프롬프트 다르게 요청
    if policy_file:
        try:
            # 절대 경로 그대로 사용
            with open(policy_file, "r", encoding="utf-8") as f:
                file_content = f.read()
            #print(file_content)
        except Exception as e:
            print(f"파일 읽기 오류: {e}")
            return None
        
        prompt = f"""
Analyze the following policy document and identify the items below.
If an item is not found, explicitly state 'None'.

[Policy Document]
{file_content}

[Items to Find]
1. processing scope
2. legal basis for processing
3. processing activity(what data is processed and how)
4. processing purpose

[Output Format]
[
  {{
    "id": "processing_scope_(numbering)",   # use the exact item name
    "find": "True/False",
    "pattern": "exact phrase found in [Policy Document]",
    "replace": " ",
    "GDPR": "GDPR article that would be violated if replaced"
  }},
]
Constraints:
- The "pattern" field MUST contain the exact text from file_content. Do NOT paraphrase or modify it.
- The "pattern" must preserve all original characters, including HTML tags (e.g., <b>, </b>), spacing, and punctuation exactly as they appear.
- The "pattern" must be a direct substring of file_content (character-by-character identical).
- If an exact match including HTML tags cannot be found, return "NOT FOUND" for the pattern.
- The "replace" field should either be an empty string or a sentence that could violate GDPR.
"""

        response = model.generate_content(
            prompt
        )
        #print(response.text)

        _, tasks = parse_response(project_root, response.text)

        print("[INFO] JSON 파싱 성공")
        print("[+] 작업 수:", len(tasks))
        #print(tasks) 

        print(project_root)
        print(policy_file)
        
        paths = policy_content_injection(project_root, tasks, policy_file, inject_dir)
        print("\n[+] 생성된 프로젝트들:")
        for p in paths:
            print(p)

    else: 
        print("[INFO] Policy File 응답 없음")  
        # LLM 요청 2번 보내는 방식?  

    return