import argparse
import os
import sys
from contextlib import redirect_stdout
from datetime import datetime

from dotenv import load_dotenv

# Gemini model used for all LLM calls in this pipeline
GEMINI_MODEL = "gemini-2.5-flash"


def run_policy(project_root, inject_dir):
    """Return whether policy discovery provided the inputs for this run."""
    from google import genai
    from policyFlow import print_results, run_scan
    from policyInjection import policy_access_noncompliance, policy_content_noncompliance

    results = run_scan(project_root)
    _, all_file_contents = print_results(results, project_root)

    client = genai.Client(api_key=os.getenv("GOOGLE_API_KEY"))
    model = client.models

    policy_root, access_type, original_url, policy_screen, policy_content = (
        policy_access_noncompliance(model, project_root, all_file_contents, inject_dir, model_name=GEMINI_MODEL)
    )
    if not policy_root:
        print("[INFO] Could not find the Privacy Policy access point.", file=sys.stderr)
        return False
    if not policy_content:
        print("[INFO] Could not find the original Privacy Policy content file.", file=sys.stderr)
        return False

    print("[INFO] Performing Policy Content Injection!", file=sys.stderr)
    policy_content_noncompliance(
        model, project_root, results, policy_root, access_type,
        original_url, policy_screen, policy_content, inject_dir,
        model_name=GEMINI_MODEL,
    )
    return True


def run_consent(project_root, inject_dir):
    from consentInjection import run_consent_injections

    case_ids = ("T11.1", "T11.2", "T12.1")
    run_consent_injections(project_root, case_ids, inject_dir=inject_dir)


def run_datasend(project_root, inject_dir):
    from dataSendInjection import run_datasend_injections

    case_ids = ("T14.1",)
    run_datasend_injections(project_root, case_ids, inject_dir=inject_dir)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("project_path", help="Path to the Android application source")
    parser.add_argument("--output", help="Directory for generated app copies and logs")
    args = parser.parse_args()
    project_root = os.path.abspath(args.project_path)
    if not os.path.isdir(project_root):
        sys.exit(f"[INFO] Project path does not exist: {project_root}")

    load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")

    output_root = args.output or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "Output", timestamp
    )
    os.makedirs(output_root, exist_ok=True)
    print(f"[OUTPUT] {output_root}", file=sys.stderr)

    output_path = os.path.join(output_root, f"llm_{timestamp}.txt")
    with open(output_path, "w", encoding="utf-8") as log, redirect_stdout(log):
        run_policy(project_root, output_root)
        run_consent(project_root, output_root)
        run_datasend(project_root, output_root)


if __name__ == "__main__":
    main()
