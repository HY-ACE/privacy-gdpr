from datetime import datetime
import sys
import os
from policyFlow import run_scan, print_results
from policyInjection import policy_access_noncompliance, policy_content_noncompliance

from dotenv import load_dotenv
import google.generativeai as genai

def main():
    if len(sys.argv) < 2:
        print("사용법: python main.py <프로젝트_경로>")
        sys.exit(1)

    project_root = sys.argv[1]

    if not os.path.exists(project_root):
        print(f"경로가 존재하지 않습니다: {project_root}")
        sys.exit(1)

    # 1) 프로젝트 스캔
    results = run_scan(project_root)
    unique_snippet, all_file_contents = print_results(results, project_root)
    '''
    with open("contents.txt", "w", encoding="utf-8") as f:
        f.write(all_file_contents)
    '''
    
    # 2) Policy - LLM 요청 
    load_dotenv("./.env")  
    api_key = os.getenv("GOOGLE_API_KEY")

    genai.configure(api_key=api_key)

    model_name = "gemini-2.5-flash"
    model = genai.GenerativeModel(f"models/{model_name}")

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")    
    inject_dir = os.path.join(os.path.dirname(project_root), f"injection_{timestamp}")
    os.makedirs(inject_dir, exist_ok=True)

    print(f"\n[OUTPUT] {inject_dir}\n", file=sys.stderr)

    # LLM 응답 기록용
    output_path = os.path.join(inject_dir, f"llm_{timestamp}.txt")
    sys.stdout = open(output_path, "w", encoding="utf-8")

    policy_root, access_type, original_url, policy_screen, policy_content = policy_access_noncompliance(                      # 접근 경로 관련
        model, project_root, all_file_contents, inject_dir
    )    
    if not policy_root:
        print("[INFO] Privacy Policy 접근 포인트 찾지 못함", file=sys.stderr)
        return 
    if not policy_content:
        print("[INFO] Privacy Policy 원본 내용 파일 없음", file=sys.stderr)
        return 
    print("[INFO] Policy Content Injection 수행!", file=sys.stderr)
    policy_content_noncompliance(                                   # policy 내용 관련
        model, project_root, results, policy_root, access_type, original_url, policy_screen, policy_content, inject_dir
    )                 


if __name__ == "__main__":
    main()