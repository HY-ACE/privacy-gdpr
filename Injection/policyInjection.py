from datetime import datetime
import json
import os
import re
import shutil


EXCLUDE_DIRS = {
    "build", ".gradle", ".idea", ".git", ".cxx", "captures"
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


    
def parse_response(response):
    # Privacy Policy 경로 추출
    policy_pattern = r'Privacy Policy 내용:\s*`([^`]+)`'
    policy_match = re.search(policy_pattern, response)

    policy_path = policy_match.group(1) if policy_match else None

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


def policy_access_injection(project_root, tasks):
    base_name = os.path.basename(project_root.rstrip("\\/"))
    parent_dir = os.path.dirname(project_root)

    results = []

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    inject_dir = os.path.join(parent_dir, f"injection_{timestamp}")
    os.makedirs(inject_dir, exist_ok=True)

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

def policy_access_noncompliance(model, project_root, results):
    prompt = f"""
{results}
안드로이드 프로젝트에서 privacy policy를 흐름을 알기 위한 후보 코드 파일과 스니펫을 다음과 같이 얻었다.
이를 통해 privacy policy 접근 로직을 알 수 있는가? 저 결과 안에서 접근 로직을 찾을 수 없으면, 애초에 privacy policy로의 접근이 이루어지지 않다고 답변해줘

또한 기존의 코드에서 코드 변경을 통해 아래와 같은 사항들을 만들어보고 싶을 때,
각각 어느 파일의 어느부분을 어떻게 고쳐야할지 Before-After 형식으로 파악하기 JSON 스키마 구조형식을 따라.
구현하지 못하는 사항은 불가능하다고 말하고, 각각에 해당하는 가장 적절한 변형 방법 1가지만.
1. Links to a non-existent page(변경된 링크 없으면 파일이 없다는 토스트 띄우기)
2. Links to a page containing unrelated content(변경된 링크 없으면 임시 파일 만들기)
3. Accessible after consent
4. No Privacy Policy link is provided
5. Privacy Policy link is deeply buried at the bottom of the screen
6. Privacy Policy link is provided under the term [Other, More, ...]

응답 출력 형식은 privacy policy 접근 로직을 설명한 후, JSON 스키마 구조 형식을 무조건 따른 응답으로 해줘.
문자열 내부의 따옴표는 반드시 \"로 이스케이프해라.
Privacy Policy 접근 로직 설명:
1. ...
2. ...
...
====================
Privacy Policy 내용: (앱에 표시되는 부분을 있는 파일명)
====================
코드 변경 방법:
[
  {{
    "id": "변형_케이스_이름",
    "possible": "True/False",
    "file": "수정할_파일의_상대_경로",
    "pattern": "찾을_부분_또는_정규표현식(최대한 result 파일 안에서 찾을 것)",
    "replace": "변경할_내용"
  }}
]
"""
    
    response = model.generate_content(
        prompt
    )
    #print(response.text)
    
    policy_path, tasks = parse_response(response.text)

    print("[+] Policy 파일:", policy_path)
    if not isinstance(tasks, (dict, list)):
        print("파싱 실패")
        return 
        
    print("[INFO] JSON 파싱 성공")
    print("[+] 작업 수:", len(tasks))
    #print(tasks) 
    
    paths = policy_access_injection(project_root, tasks)
    print("\n[+] 생성된 프로젝트들:")
    for p in paths:
        print(p)

    return policy_path, paths
        