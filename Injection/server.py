import sys
import os
import atexit
from policyInjection import PolicyHTTPServer

if len(sys.argv) < 2:
    print("사용법: python ./Injection/server.py <inject_dir 경로>")
    print("예시:   python ./Injection/server.py ./injection_20260412_153000")
    sys.exit(1)

inject_dir = sys.argv[1]
serve_dir = os.path.join(inject_dir, "http_serve")

if not os.path.exists(serve_dir):
    print(f"[FAIL] 해당 경로가 없습니다: {serve_dir}")
    sys.exit(1)

port = int(sys.argv[2]) if len(sys.argv) > 2 else 8765

http_server = PolicyHTTPServer(port=port, serve_dir=serve_dir)
http_server.start()
atexit.register(http_server.stop)

print(f"\n서빙 중인 파일 목록:")
for app_name in os.listdir(serve_dir):
    app_path = os.path.join(serve_dir, app_name)
    if not os.path.isdir(app_path):
        continue
    for task_id in os.listdir(app_path):
        task_path = os.path.join(app_path, task_id)
        if os.path.isdir(task_path):
            print(f"  http://10.0.2.2:{port}/{app_name}/{task_id}/injected_privacy.html")

print(f"\n종료하려면 Enter 를 누르세요...")
input()
http_server.stop()