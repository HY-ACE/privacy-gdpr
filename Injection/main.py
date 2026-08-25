from datetime import datetime
import sys
import os

from dotenv import load_dotenv
import google.generativeai as genai

from policyFlow import run_scan, print_results
from policyInjection import policy_access_noncompliance, policy_content_noncompliance


def main():
    if len(sys.argv) < 2:
        print("[INFO] Invalid execution method - Usage: python main.py <project_path>")
        sys.exit(1)

    project_root = sys.argv[1]
    if not os.path.exists(project_root):
        print(f"[INFO] Project path does not exist: {project_root}")
        sys.exit(1)


    # 1) Scan Project
    results = run_scan(project_root)
    unique_snippet, all_file_contents = print_results(results, project_root)
    '''
    with open("contents.txt", "w", encoding="utf-8") as f:
        f.write(all_file_contents)
    '''

    
    # 2) Policy - Generate and Apply Mutation Patches via LLM Request 
    load_dotenv("./.env")  
    api_key = os.getenv("GOOGLE_API_KEY")
    genai.configure(api_key=api_key)

    model_name = "gemini-2.5-flash"
    model = genai.GenerativeModel(f"models/{model_name}")

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")    
    inject_dir = os.path.join(os.path.dirname(project_root), f"injection_{timestamp}")
    os.makedirs(inject_dir, exist_ok=True)
    print(f"\n[OUTPUT] {inject_dir}\n", file=sys.stderr)

    # LLM Response File
    output_path = os.path.join(inject_dir, f"llm_{timestamp}.txt")
    sys.stdout = open(output_path, "w", encoding="utf-8")

    # (1) Policy Accessibility 
    policy_root, access_type, original_url, policy_screen, policy_content = policy_access_noncompliance(                      
        model, project_root, all_file_contents, inject_dir
    )    
    if not policy_root:
        print("[INFO] Could not find the Privacy Policy access point.", file=sys.stderr)
        return 
    if not policy_content:
        print("[INFO] Could not find the original Privacy Policy content file.", file=sys.stderr)
        return 
    print("[INFO] Performing Policy Content Injection!", file=sys.stderr)
    # (2) Policy Content
    policy_content_noncompliance(                                   
        model, project_root, results, policy_root, access_type, original_url, policy_screen, policy_content, inject_dir
    )                 





if __name__ == "__main__":
    main()