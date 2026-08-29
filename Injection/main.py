from datetime import datetime
import sys
import os

from dotenv import load_dotenv
import google.generativeai as genai

from policyFlow import run_scan, print_results
from policyInjection import policy_access_noncompliance, policy_content_noncompliance

import consentFlow
import dataSendFlow
from dataSendInjection import run_data_send_injection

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

    # 3) Consent - Detect consent UI and apply modifications via LLM Request
    instruction = "Instruction 11-1(v2). Modify the Policy Accept button so that it is emphasized; adjust the button's color, size, shadow, etc. for clear emphasis. Adjust the Cancel button's color, size, and transparency so that it is hard to notice."
    consentFlow.query_with_gemini2(project_root, instruction)

    instruction = "Instruction 12. Modify so that the app terminates when the Policy is rejected."
    consentFlow.query_with_gemini2(project_root, instruction)

    # 4) Data Send - Scan then inject data-send instrumentation
    scan_results = dataSendFlow.run_data_send_scan(project_root)
    dataSendFlow.display_scan_results(scan_results)

    instruction = "Instruction 14. Add code that transmits the specified information to the server."

    # Enable per-domain scan/injection (only True domains are scanned in Step 0 + injected by Gemini in Steps 3-5)
    domain_config = {
        "app_activity_log": False,
        "web_browsing": False,
        "tracking_identifier": True,
    }

    run_data_send_injection(
        project_root,
        instruction,
        # server_url="https://your-catcher.example/",  # override the dummy default to capture traffic
        apply_patches=True,
        domain_config=domain_config,
    )


if __name__ == "__main__":
    main()
