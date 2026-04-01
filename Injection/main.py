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
    #print_results(results, project_root)

    # 2) Policy - LLM 요청 
    load_dotenv("./.env")  
    api_key = os.getenv("GOOGLE_API_KEY")

    genai.configure(api_key=api_key)

    model_name = "gemini-2.5-flash"
    model = genai.GenerativeModel(f"models/{model_name}")

    policy_file, access_path = policy_access_noncompliance(model, project_root, results)    # 접근 경로 관련
    policy_content_noncompliance(model, project_root, results, policy_file)                 # policy 내용 관련


if __name__ == "__main__":
    main()