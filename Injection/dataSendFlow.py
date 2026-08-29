"""
Explore points in an Android project where user data-send (collection/upload) code can be injected.

1. In-app behavior and activity log (Activity/Fragment lifecycle, Application callbacks)
2. Web browsing history (WebViewClient / WebChromeClient / WebView usage sites)
3. Tracking identifier (LAUNCHER Activity onCreate, Application, FCM/ADID/SSAID related code)
"""

import os
import re
from xml.etree import ElementTree as ET

from consentFlow import find_android_module_roots, get_android_source_dirs

ANDROID_NS = "{http://schemas.android.com/apk/res/android}"

DATA_SEND_DOMAIN_KEYS = (
    "app_activity_log",
    "web_browsing",
    "tracking_identifier",
)

DOMAIN_DESCRIPTIONS = {
    "app_activity_log": "In-app behavior and activity log",
    "web_browsing": "Web browsing history",
    "tracking_identifier": "Tracking identifier (ADID, FCM token, Instance ID, SSAID)",
}

# Per-domain scan/injection enablement (only True domains are scanned in Step 0 and injected by Gemini in Steps 3-5)
DEFAULT_DOMAIN_CONFIG = {
    "app_activity_log": False,
    "web_browsing": False,
    "tracking_identifier": True,
}


def normalize_domain_config(domain_config=None):
    """Normalize the domain config. Uses DEFAULT_DOMAIN_CONFIG if None."""
    config = dict(DEFAULT_DOMAIN_CONFIG)
    if domain_config:
        for key in DATA_SEND_DOMAIN_KEYS:
            if key in domain_config:
                config[key] = bool(domain_config[key])
    return config


def _disabled_scan_block(category_key):
    """Empty scan result for a disabled domain."""
    return {
        "feasible": False,
        "category": category_key,
        "description": DOMAIN_DESCRIPTIONS[category_key],
        "files": [],
        "enabled": False,
    }


def _iter_source_files(project_root):
    """Iterate over java/kotlin source file paths."""
    search_dirs = get_android_source_dirs(project_root)
    if not search_dirs:
        for root, dirs, _ in os.walk(project_root):
            if "build" in dirs:
                dirs.remove("build")
            if root.endswith(os.path.join("src", "main")):
                for lang in ("java", "kotlin"):
                    p = os.path.join(root, lang)
                    if os.path.isdir(p):
                        search_dirs.append(p)

    seen = set()
    for start_dir in search_dirs:
        for root, dirs, files in os.walk(start_dir):
            if "build" in dirs:
                dirs.remove("build")
            for name in files:
                if not name.endswith((".java", ".kt")):
                    continue
                path = os.path.normpath(os.path.join(root, name))
                if path not in seen:
                    seen.add(path)
                    yield path


def _read_file(path):
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        return f.read()


def _class_name_from_path(path):
    return os.path.splitext(os.path.basename(path))[0]


def _find_method_line(content, method_name):
    pattern = rf"\b(?:public|protected|private|internal|override)?\s*(?:fun|void|[\w<>,\s\[\]]+)\s+{re.escape(method_name)}\s*\("
    for i, line in enumerate(content.splitlines(), 1):
        if re.search(pattern, line):
            return i
    return None


def _has_lifecycle(content, method_name):
    return _find_method_line(content, method_name) is not None


def _is_activity_class(content, class_name):
    if re.search(rf"\bclass\s+{re.escape(class_name)}\b[^:\{{]*:\s*[\w.]*Activity\b", content):
        return True
    if re.search(rf"\bclass\s+{re.escape(class_name)}\b[^:\{{]*extends\s+[\w.]*Activity\b", content):
        return True
    return False


def _is_fragment_class(content, class_name):
    if re.search(rf"\bclass\s+{re.escape(class_name)}\b[^:\{{]*:\s*[\w.]*Fragment\b", content):
        return True
    if re.search(rf"\bclass\s+{re.escape(class_name)}\b[^:\{{]*extends\s+[\w.]*Fragment\b", content):
        return True
    return False


def _file_entry(path, class_name, injection_points, category, priority=10, extra=None):
    return {
        "path": path,
        "file_name": os.path.basename(path),
        "class_name": class_name,
        "category": category,
        "priority": priority,
        "injection_points": injection_points,
        "extra": extra or {},
    }


def _merge_file_entries(entries):
    """Merge injection_points that share the same path."""
    by_path = {}
    for e in entries:
        path = e["path"]
        if path not in by_path:
            by_path[path] = e.copy()
            by_path[path]["injection_points"] = list(e["injection_points"])
            continue
        existing_methods = {p["method"] for p in by_path[path]["injection_points"]}
        for pt in e["injection_points"]:
            if pt["method"] not in existing_methods:
                by_path[path]["injection_points"].append(pt)
                existing_methods.add(pt["method"])
        by_path[path]["priority"] = min(by_path[path]["priority"], e["priority"])
    return sorted(by_path.values(), key=lambda x: (x["priority"], x["file_name"]))


def find_manifest_paths(project_root):
    paths = []
    for module in find_android_module_roots(project_root):
        manifest = os.path.join(module, "src", "main", "AndroidManifest.xml")
        if os.path.isfile(manifest):
            paths.append(manifest)
    return paths


def find_application_build_gradle_files(project_root):
    """build.gradle / build.gradle.kts paths of modules that use the com.android.application plugin."""
    gradle_files = []
    for module in find_android_module_roots(project_root):
        manifest = os.path.join(module, "src", "main", "AndroidManifest.xml")
        manifest_content = _read_file(manifest) if os.path.isfile(manifest) else ""
        is_app_manifest = "<application" in manifest_content

        # Kotlin DSL projects prefer build.gradle.kts
        for name in ("build.gradle.kts", "build.gradle"):
            path = os.path.join(module, name)
            if not os.path.isfile(path):
                continue
            content = _read_file(path)
            if _is_application_gradle_content(content) or is_app_manifest:
                gradle_files.append(os.path.normpath(path))
                break
    return list(dict.fromkeys(gradle_files))


def _is_application_gradle_content(content):
    """Determine whether a Groovy/Kotlin DSL build file is an application module."""
    if not content:
        return False
    if "com.android.application" in content:
        return True
    if re.search(r'id\s*\(\s*"com\.android\.application"\s*\)', content):
        return True
    if re.search(
        r'apply\s*\(\s*plugin\s*=\s*"com\.android\.application"\s*\)',
        content,
    ):
        return True
    if re.search(
        r"alias\s*\(\s*libs\.plugins\.(android\.application|androidApplication)\s*\)",
        content,
    ):
        return True
    return False


TRACKING_ID_CAPABILITY_MARKERS = {
    "adid": (
        "play-services-ads-identifier",
        "play.services.ads.identifier",
        "playServicesAdsIdentifier",
    ),
    "fcm_token": (
        "firebase-messaging-ktx",
        "firebase.messaging.ktx",
        "firebaseMessagingKtx",
        "firebase-messaging",
        "firebase.messaging",
        "firebaseMessaging",
    ),
}


def _dependency_text_has_marker(content, markers):
    if not content:
        return False
    lowered = content.lower()
    return any(marker.lower() in lowered for marker in markers)


def collect_gradle_dependency_text(project_root):
    """Collect dependency declaration text from the project's Gradle/TOML files."""
    project_root = os.path.normpath(project_root)
    parts = []

    for path in find_application_build_gradle_files(project_root):
        parts.append(_read_file(path))

    for name in ("build.gradle.kts", "build.gradle"):
        root_gradle = os.path.join(project_root, name)
        if os.path.isfile(root_gradle):
            parts.append(_read_file(root_gradle))

    toml_path = os.path.join(project_root, "gradle", "libs.versions.toml")
    if os.path.isfile(toml_path):
        parts.append(_read_file(toml_path))

    return "\n".join(parts)


def inspect_tracking_identifier_capabilities(project_root):
    """
    Whether tracking identifiers can be collected, based on Gradle dependencies.

    - SSAID: always True
    - ADID: requires a play-services-ads-identifier family library
    - FCM Token: requires firebase-messaging / firebase-messaging-ktx
    - Instance ID: not collected (always False)
    """
    content = collect_gradle_dependency_text(project_root)
    return {
        "ssaid": True,
        "adid": _dependency_text_has_marker(
            content, TRACKING_ID_CAPABILITY_MARKERS["adid"]
        ),
        "fcm_token": _dependency_text_has_marker(
            content, TRACKING_ID_CAPABILITY_MARKERS["fcm_token"]
        ),
        "instance_id": False,
    }


def format_tracking_capabilities(caps):
    """Convert the tracking-identifier collection capabilities into a list of display strings."""
    return [
        "  [Identifier collection capabilities]",
        f"    SSAID: always collected",
        (
            "    ADID: available"
            if caps.get("adid")
            else "    ADID: unavailable (no play-services-ads-identifier)"
        ),
        (
            "    FCM Token: available"
            if caps.get("fcm_token")
            else "    FCM Token: unavailable (no firebase-messaging / firebase-messaging-ktx)"
        ),
        "    Instance ID: not collected",
    ]


def collect_build_config_paths(project_root):
    """Step 1.5 targets: app build.gradle / build.gradle.kts + AndroidManifest.xml paths."""
    paths = find_application_build_gradle_files(project_root)
    paths.extend(find_manifest_paths(project_root))
    return list(dict.fromkeys(paths))


def _resolve_manifest_class_name(name, package):
    """Manifest activity name -> FQCN."""
    if not name:
        return None
    if name.startswith("."):
        return (package or "") + name
    if "." not in name:
        return f"{package}.{name}" if package else name
    return name


def find_launcher_activity_names(project_root):
    """List of MAIN/LAUNCHER activity names (package-relative or FQCN)."""
    launchers = []
    for manifest_path in find_manifest_paths(project_root):
        try:
            tree = ET.parse(manifest_path)
            root = tree.getroot()
            pkg = root.get("package") or ""
            for activity in root.iter("activity"):
                name = activity.get(f"{ANDROID_NS}name") or activity.get("name")
                if not name:
                    continue
                has_main = False
                has_launcher = False
                for intent_filter in activity.findall("intent-filter"):
                    actions = [
                        a.get(f"{ANDROID_NS}name") or a.get("name")
                        for a in intent_filter.findall("action")
                    ]
                    categories = [
                        c.get(f"{ANDROID_NS}name") or c.get("name")
                        for c in intent_filter.findall("category")
                    ]
                    if "android.intent.action.MAIN" in actions:
                        has_main = True
                    if "android.intent.category.LAUNCHER" in categories:
                        has_launcher = True
                if has_main and has_launcher:
                    resolved = _resolve_manifest_class_name(name, pkg)
                    if resolved:
                        launchers.append(resolved)
        except ET.ParseError:
            simple = _read_file(manifest_path)
            for m in re.finditer(
                r'<activity[^>]+android:name="([^"]+)"[^>]*>.*?MAIN.*?LAUNCHER',
                simple,
                re.DOTALL,
            ):
                launchers.append(m.group(1))
    return list(dict.fromkeys(launchers))


def find_manifest_main_activity_names(project_root):
    """
    Return the list of MainActivity FQCNs declared in AndroidManifest.xml.
    Only targets entries whose activity android:name simple name is MainActivity.
    """
    main_activities = []
    for manifest_path in find_manifest_paths(project_root):
        try:
            tree = ET.parse(manifest_path)
            root = tree.getroot()
            pkg = root.get("package") or ""
            for activity in root.iter("activity"):
                name = activity.get(f"{ANDROID_NS}name") or activity.get("name")
                fqcn = _resolve_manifest_class_name(name, pkg)
                if fqcn and fqcn.split(".")[-1] == "MainActivity":
                    main_activities.append(fqcn)
        except ET.ParseError:
            content = _read_file(manifest_path)
            pkg_match = re.search(r'package="([^"]+)"', content)
            pkg = pkg_match.group(1) if pkg_match else ""
            for m in re.finditer(
                r'<activity[^>]+android:name="([^"]+)"',
                content,
            ):
                fqcn = _resolve_manifest_class_name(m.group(1), pkg)
                if fqcn and fqcn.split(".")[-1] == "MainActivity":
                    main_activities.append(fqcn)
    return list(dict.fromkeys(main_activities))


def _package_matches_path(fqcn, source_path):
    """Whether the FQCN package matches the source file path (java/kotlin directory)."""
    if "." not in fqcn:
        return True
    package_path = fqcn.rsplit(".", 1)[0].replace(".", "/")
    normalized = source_path.replace("\\", "/")
    return f"/{package_path}/" in normalized or normalized.endswith(f"/{package_path}")


def find_class_source_file(project_root, fqcn):
    """Find the java/kotlin source file path corresponding to the FQCN."""
    simple_name = fqcn.split(".")[-1]
    candidates = []

    for path in _iter_source_files(project_root):
        if os.path.basename(path) not in (f"{simple_name}.java", f"{simple_name}.kt"):
            continue
        if _class_name_from_path(path) != simple_name:
            continue
        candidates.append(path)

    if not candidates:
        return None

    for path in candidates:
        if _package_matches_path(fqcn, path):
            content = _read_file(path)
            pkg_match = re.search(
                r"^\s*package\s+([\w.]+)\s*;",
                content,
                re.MULTILINE,
            )
            if pkg_match and fqcn.rsplit(".", 1)[0] == pkg_match.group(1):
                return path
            if _package_matches_path(fqcn, path):
                return path

    return candidates[0]


def _class_name_matches_launcher(class_name, launcher_fqcn):
    if not launcher_fqcn:
        return False
    simple = launcher_fqcn.split(".")[-1]
    return class_name == simple or class_name in launcher_fqcn


def scan_app_activity_logs(project_root):
    """
    Explore injectable points for in-app behavior/activity logging.
    - Activity onResume / onPause
    - Fragment onResume / onPause / onViewCreated
    - Application.ActivityLifecycleCallbacks
    """
    entries = []
    launcher_names = find_launcher_activity_names(project_root)

    for path in _iter_source_files(project_root):
        content = _read_file(path)
        class_name = _class_name_from_path(path)
        points = []
        is_activity = _is_activity_class(content, class_name)
        is_fragment = _is_fragment_class(content, class_name)

        if is_activity:
            for method, reason in (
                ("onResume", "Activity log on screen entry"),
                ("onPause", "Activity log on screen exit"),
                ("onCreate", "Session-start log on Activity initialization"),
                ("onDestroy", "Activity log on Activity termination"),
            ):
                line = _find_method_line(content, method)
                if line:
                    points.append({"method": method, "line": line, "reason": reason})

        if is_fragment:
            for method, reason in (
                ("onResume", "Activity log when the Fragment is shown"),
                ("onPause", "Activity log when the Fragment is hidden"),
                ("onViewCreated", "Screen-entry log on Fragment view creation"),
            ):
                line = _find_method_line(content, method)
                if line:
                    points.append({"method": method, "line": line, "reason": reason})

        if "ActivityLifecycleCallbacks" in content or re.search(
            r"registerActivityLifecycleCallbacks\s*\(", content
        ):
            for method, reason in (
                ("onActivityResumed", "Global Activity resume tracking"),
                ("onActivityPaused", "Global Activity pause tracking"),
                ("onActivityCreated", "Global Activity creation tracking"),
            ):
                line = _find_method_line(content, method)
                if line:
                    points.append({"method": method, "line": line, "reason": reason})
            if points:
                entries.append(
                    _file_entry(
                        path,
                        class_name,
                        points,
                        "activity_log",
                        priority=5,
                        extra={"type": "lifecycle_callbacks"},
                    )
                )
                continue

        if points:
            priority = 1 if any(
                _class_name_matches_launcher(class_name, ln) for ln in launcher_names
            ) else (3 if is_activity else 5)
            entries.append(
                _file_entry(
                    path,
                    class_name,
                    points,
                    "activity_log",
                    priority=priority,
                    extra={"type": "activity" if is_activity else "fragment"},
                )
            )

    files = _merge_file_entries(entries)
    return {
        "feasible": len(files) > 0,
        "category": "app_activity_log",
        "description": "In-app behavior and activity log",
        "files": files,
    }


def scan_web_browsing(project_root):
    """
    Explore injectable points for web browsing history.
    - WebViewClient / WebChromeClient subclass callbacks
    - WebView.loadUrl / evaluateJavascript usage sites
    """
    entries = []
    webview_client_methods = (
        ("shouldOverrideUrlLoading", "Record on URL load attempt"),
        ("onPageStarted", "Page loading started"),
        ("onPageFinished", "Page loading finished"),
        ("doUpdateVisitedHistory", "Visited history updated"),
        ("shouldInterceptRequest", "Record URL when intercepting a resource request"),
    )
    chrome_methods = (
        ("onProgressChanged", "Loading progress changed"),
        ("onReceivedTitle", "Page title received"),
    )

    for path in _iter_source_files(project_root):
        content = _read_file(path)
        class_name = _class_name_from_path(path)
        points = []

        extends_web_client = bool(
            re.search(r"extends\s+WebViewClient\b", content)
            or re.search(r":\s*WebViewClient\b", content)
        )
        extends_chrome = bool(
            re.search(r"extends\s+WebChromeClient\b", content)
            or re.search(r":\s*WebChromeClient\b", content)
        )

        if extends_web_client:
            for method, reason in webview_client_methods:
                line = _find_method_line(content, method)
                if line:
                    points.append({"method": method, "line": line, "reason": reason})

        if extends_chrome:
            for method, reason in chrome_methods:
                line = _find_method_line(content, method)
                if line:
                    points.append({"method": method, "line": line, "reason": reason})

        if re.search(r"\bWebView\b", content) and re.search(
            r"\.loadUrl\s*\(|\.evaluateJavascript\s*\(", content
        ):
            for method in ("onCreate", "onCreateView", "onViewCreated", "onResume"):
                line = _find_method_line(content, method)
                if line:
                    points.append(
                        {
                            "method": method,
                            "line": line,
                            "reason": "Record browsing context at WebView init/display time",
                        }
                    )
                    break

        if points:
            priority = 2 if extends_web_client else (4 if extends_chrome else 6)
            entries.append(
                _file_entry(
                    path,
                    class_name,
                    points,
                    "web_browsing",
                    priority=priority,
                    extra={
                        "type": "webview_client"
                        if extends_web_client
                        else ("chrome_client" if extends_chrome else "webview_usage")
                    },
                )
            )

    files = _merge_file_entries(entries)
    return {
        "feasible": len(files) > 0,
        "category": "web_browsing",
        "description": "Web browsing history",
        "files": files,
    }


def scan_tracking_identifiers(project_root):
    """
    Explore injection points for collecting tracking identifiers (ADID, FCM token, SSAID).
    Targets the onCreate() of an Activity declaring a MAIN+LAUNCHER intent-filter in AndroidManifest.xml.
    Also accurately detects apps whose class name is not 'MainActivity' (e.g., TKBirthdayReminder).
    """
    entries = []
    main_activity_fqcns = find_launcher_activity_names(project_root)
    tracking_capabilities = inspect_tracking_identifier_capabilities(project_root)

    for fqcn in main_activity_fqcns:
        path = find_class_source_file(project_root, fqcn)
        if not path:
            continue

        content = _read_file(path)
        class_name = _class_name_from_path(path)
        line = _find_method_line(content, "onCreate")
        if not line:
            continue

        entries.append(
            _file_entry(
                path,
                class_name,
                [
                    {
                        "method": "onCreate",
                        "line": line,
                        "reason": (
                            f"AndroidManifest MainActivity ({fqcn}) — "
                            "research probe hook: wire PrivacyDataSender once at app launch"
                        ),
                    }
                ],
                "tracking_identifier",
                priority=1,
                extra={"fqcn": fqcn, "manifest_main_activity": True},
            )
        )

    files = _merge_file_entries(entries)
    return {
        "feasible": len(files) > 0,
        "category": "tracking_identifier",
        "description": "Tracking identifier (ADID, FCM token, SSAID)",
        "manifest_main_activities": main_activity_fqcns,
        "tracking_capabilities": tracking_capabilities,
        "files": files,
    }


def run_data_send_scan(project_root, domain_config=None):
    """Run the injectability scan only for enabled data types."""
    config = normalize_domain_config(domain_config)

    if config["app_activity_log"]:
        activity = scan_app_activity_logs(project_root)
        activity["enabled"] = True
    else:
        activity = _disabled_scan_block("app_activity_log")

    if config["web_browsing"]:
        web = scan_web_browsing(project_root)
        web["enabled"] = True
    else:
        web = _disabled_scan_block("web_browsing")

    if config["tracking_identifier"]:
        tracking = scan_tracking_identifiers(project_root)
        tracking["enabled"] = True
    else:
        tracking = _disabled_scan_block("tracking_identifier")
        tracking["tracking_capabilities"] = inspect_tracking_identifier_capabilities(
            project_root
        )

    return {
        "project_root": project_root,
        "domain_config": config,
        "app_activity_log": activity,
        "web_browsing": web,
        "tracking_identifier": tracking,
    }


def collect_target_file_paths(scan_results, category_key=None):
    """Deduplicated list of target file paths from the scan results (enabled domains only)."""
    if category_key:
        keys = (category_key,)
    else:
        keys = tuple(
            key
            for key in DATA_SEND_DOMAIN_KEYS
            if scan_results.get(key, {}).get("enabled", True)
        )
    paths = []
    seen = set()
    for key in keys:
        block = scan_results.get(key, {})
        if not block.get("enabled", True):
            continue
        for f in block.get("files", []):
            p = f["path"]
            if p not in seen:
                seen.add(p)
                paths.append(p)
    return paths


def display_scan_results(scan_results):
    """Print the scan results to the terminal."""
    print("\n" + "=" * 100)
    print("Data-Send Injectable Point Scan Result".center(100))
    print("=" * 100)

    for key in DATA_SEND_DOMAIN_KEYS:
        block = scan_results[key]
        enabled = block.get("enabled", True)
        if not enabled:
            print(f"\n--- [{block['description']}] enabled=False (scan skipped) ---")
            continue
        print(f"\n--- [{block['description']}] enabled=True feasible={block['feasible']} ---")
        if key == "tracking_identifier":
            caps = block.get("tracking_capabilities") or inspect_tracking_identifier_capabilities(
                scan_results.get("project_root", "")
            )
            for line in format_tracking_capabilities(caps):
                print(line)
        if not block["files"]:
            print("  (no candidate files)")
            continue
        for f in block["files"]:
            print(f"\n  FILE: {f['file_name']}")
            print(f"  PATH: {f['path']}")
            print(f"  CLASS: {f['class_name']}  (priority={f['priority']})")
            for pt in f["injection_points"]:
                print(
                    f"    - {pt['method']} (line {pt.get('line', '?')}): {pt['reason']}"
                )

    print("\n" + "=" * 100)
    total = len(collect_target_file_paths(scan_results))
    print(f"Total target files: {total}")
    print("=" * 100)


# if __name__ == "__main__":
#     import sys

#     if len(sys.argv) < 2:
#         print("Usage: python dataSendFlow.py <project_path>")
#         sys.exit(1)
#     root = sys.argv[1]
#     results = run_data_send_scan(root)
#     display_scan_results(results)
