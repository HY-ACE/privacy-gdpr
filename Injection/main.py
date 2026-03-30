import sys
import os
from policyFlow import run_scan, print_results

def main():
    if len(sys.argv) < 2:
        print("사용법: python main.py <프로젝트_경로>")
        sys.exit(1)

    project_root = sys.argv[1]

    if not os.path.exists(project_root):
        print(f"경로가 존재하지 않습니다: {project_root}")
        sys.exit(1)

    results = run_scan(project_root)
    print_results(results, project_root)


if __name__ == "__main__":
    main()