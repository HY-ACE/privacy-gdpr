import json
import os
import re
import shutil
import sys
import markdown
import html 

from lxml import etree
from json_repair import repair_json

EXCLUDE_DIRS = {"build", ".gradle", ".idea", ".cxx", "captures"}
EXCLUDE_FILES = {".DS_Store"}

ANDROID_APP_CANDIDATES = ["androidApp", "composeApp", "app"]
KMP_SHARED_NAMES   = {"shared", "common", "core"}

_LAYOUT_TEXT_ATTRS_RE = re.compile(
    r'android:(?:text|hint|contentDescription|title|subtitle|label)\s*=\s*"@string/(\w+)"'
)


# ------------------------------------------
# File system and path utility functions
# ------------------------------------------
def safe_copy_project(src_root, dst_root):
    errors = []

    for root, dirs, files in os.walk(src_root):
        rel_path = os.path.relpath(root, src_root)

        # Apply EXCLUDE_DIRS only at the top-level directory
        if rel_path == '.':
            dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]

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

def resolve_path(file_path, project_root):
    project_root_abs = os.path.normpath(os.path.abspath(project_root))
    file_path_norm = os.path.normpath(file_path)

    # For Windows
    if os.name == "nt" and file_path_norm.startswith("\\"):
        file_path_norm = file_path_norm.lstrip("\\/")

    
    if os.path.isabs(file_path_norm):       # Absolute path
        file_path_abs = os.path.normpath(os.path.abspath(file_path_norm))
        try:
            if os.path.commonpath([file_path_abs, project_root_abs]) == project_root_abs:
                relative_path = os.path.relpath(file_path_abs, project_root_abs)
                absolute_path = file_path_abs
            else:
                relative_path = file_path_norm.lstrip(os.sep)
                absolute_path = os.path.join(project_root_abs, relative_path)
        except ValueError:
            print(f"[FAIL] Path comparison: project_root - {project_root_abs}")
            print(f"[FAIL] Path comparison: file path - {file_path_abs}")
            return None, None
    else:                                   # Relative path
        relative_path = file_path_norm
        absolute_path = os.path.join(project_root_abs, relative_path)

    return absolute_path, relative_path


# ------------------------------------------
# JSON extraction and repair functions
# ------------------------------------------
def extract_json(text: str, start_char: str, end_char: str) -> str | None:
    start = text.find(start_char)
    if start == -1:
        return None

    depth = 0
    in_string = False
    escape = False

    for i, ch in enumerate(text[start:], start):
        if escape:
            escape = False
            continue
        if ch == '\\' and in_string:
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue

        if ch == start_char:
            depth += 1
        elif ch == end_char:
            depth -= 1
            if depth == 0:
                return text[start:i + 1]  
    return None  

def fix_json_control_chars(json_str: str) -> str:
    """
    1. Convert literal control characters inside JSON strings to escape sequences.
    2. Convert unescaped double quotes inside JSON strings to \\\".
    """
    result = []
    in_string = False
    i = 0
    escape_map = {
        '\n': '\\n',
        '\r': '\\r',
        '\t': '\\t',
        '\b': '\\b',
        '\f': '\\f',
    }

    while i < len(json_str):
        c = json_str[i]

        # Handle already escaped characters
        if c == '\\' and i + 1 < len(json_str):
            next_c = json_str[i + 1]
            valid_escapes = {'"', '\\', '/', 'n', 'r', 't', 'b', 'f', 'u'}
            if next_c in valid_escapes:
                result.append(c)
                result.append(next_c)
                i += 2
            elif next_c == "'":
                result.append("'")   
                i += 2
            else:
                result.append('\\\\')
                result.append(next_c)
                i += 2
            continue

        if c == '"':
            if not in_string:
                in_string = True
                result.append(c)
            else:
                # Check whether this is a closing quote or an unescaped quote inside the string
                j = i + 1
                while j < len(json_str) and json_str[j] in ' \t\r\n':
                    j += 1

                next_char = json_str[j] if j < len(json_str) else ''

                if next_char in (',', '}', ']', ':'):
                    in_string = False
                    result.append(c)
                else:
                    result.append('\\"')
        elif in_string and ord(c) < 0x20:
            result.append(escape_map.get(c, f'\\u{ord(c):04x}'))
        else:
            result.append(c)

        i += 1

    return ''.join(result)


# ------------------------------------------
# Pattern matching and code replacement functions
# ------------------------------------------
def pick_by_line(matches, content, line_number):
    """Return the match closest to line_number, or None if out of range."""
    best = min(matches, key=lambda m: abs(content[:m.start()].count("\n") + 1 - line_number))
    best_line = content[:best.start()].count("\n") + 1

    if abs(best_line - line_number) > 3:
        print(
            f"[WARN] Closest match to line_number({line_number}) "
            f"is line {best_line} → exceeds allowed range (±3)"
        )
        return None
    
    print(f"[INFO] Multiple matches ({len(matches)}) → selected line-{best_line}")
    return best

def normalize_pattern(pattern: str) -> str:
    """
    Normalize escape inconsistencies in the pattern string returned by the LLM.

    Convert quote variants and HTML entities into a consistent representation.
    Double escaping is handled first to prevent duplicate replacements.
    """
    pattern = pattern.replace("\\\\'", "'")   
    pattern = pattern.replace("\\'", "'")
    pattern = html.unescape(pattern)    
    return pattern

def build_flexible_regex(norm_pat: str) -> str:
    """
    Convert a normalized pattern into a flexible regex that allows
    different escape and whitespace formats in the source file.
    """
    quote_re = r"(?:\\'|')"
    br_tag_re = re.compile(r'<\s*[bB][rR]\s*/?\s*>')
    ws_or_br_re = r'(?:\s|<\s*[bB][rR]\s*/?\s*>)*'

    pieces = br_tag_re.split(norm_pat)

    out_parts = []
    for piece in pieces:
        seg = ''
        i = 0
        while i < len(piece):
            c = piece[i]
            if c == ' ':
                seg += r'\s+'
                while i + 1 < len(piece) and piece[i + 1] == ' ':
                    i += 1
            elif c == "'":
                seg += quote_re
            else:
                seg += re.escape(c)
            i += 1
        out_parts.append(seg)

    result = out_parts[0]

    for seg in out_parts[1:]:
        result += ws_or_br_re + seg

    return result

def line_to_regex(line):
    """Convert a text line into a regex that tolerates whitespace and line break differences"""
    stripped = line.strip()
    if not stripped:
        return None
    
    br_tag_re = re.compile(r'<\s*[bB][rR]\s*/?\s*>')
    BR_PLACEHOLDER = '\uE000BR\uE000'
    stripped = br_tag_re.sub(BR_PLACEHOLDER, stripped)

    tokens = re.findall(
        re.escape(BR_PLACEHOLDER) + r'|[a-zA-Z0-9_]+|[^a-zA-Z0-9_\s]+|\s+', stripped
    )
    parts = []
    for token in tokens:
        if token == BR_PLACEHOLDER:
            parts.append(r'(?:\s|<\s*[bB][rR]\s*/?\s*>)*')
        elif re.match(r'\s', token):
            parts.append(r'\s*')            
        else:
            parts.append(re.escape(token))  
    return r'\s*'.join(parts)

def smart_replace(content, pattern, replace, line_number=None):
    pattern = pattern.replace("\\n", "\n")  
    replace = replace.replace("\\n", "\n")  

    # 1. Exact Match 
    if pattern in content:
        count = content.count(pattern)
        if count == 1:
            return content.replace(pattern, replace)

        if line_number is None:
            print(
                f"[WARN] Pattern found in {count} locations, "
                "but line_number is missing → skipped"
            )
            return content

        matches = [m for m in re.finditer(re.escape(pattern), content)]
        best = pick_by_line(matches, content, line_number)
        if best is None:
            return content
        return content[:best.start()] + replace + content[best.end():]

    # 2. Regex Match
    line_regexes = [line_to_regex(l) for l in pattern.split('\n')]
    line_regexes = [r for r in line_regexes if r is not None]
    regex = r'\s*'.join(line_regexes)
    print(regex)

    try:
        matches = list(re.finditer(regex, content, flags=re.DOTALL))
        if not matches:
            return content

        if len(matches) == 1:
            m = matches[0]
            return content[:m.start()] + replace + content[m.end():]

        if line_number is None:
            print(
                f"[WARN] Pattern found in {len(matches)} locations, "
                "but line_number is missing → skipped"
            )
            return content

        best = pick_by_line(matches, content, line_number)
        if best is None:
            return content
        return content[:best.start()] + replace + content[best.end():]

    except re.error as e:
        print(f"[regex error] {e}")

    return content


# ------------------------------------------
# Android resource lookup and extraction functions
# ------------------------------------------
def _find_layout_xml(layout_name: str, project_root: str) -> str | None:
    """
    Find the XML file corresponding to R.layout.<layout_name>
    in res/layout* directories within the project.
    """
    for root, dirs, files in os.walk(project_root):
        dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]
        if not os.path.basename(root).startswith("layout"):
            continue
        target = f"{layout_name}.xml"
        if target in files:
            return os.path.join(root, target)
    return None

def _find_screen_file_for_strings_xml(strings_xml_path: str, project_root: str) -> str | None:
    """
    1. Find the screen file(.kt/.java) that references the most strings from strings.xml.
    2. Used as a fallback when the LLM does not provide policy_screen.
    """
    if not strings_xml_path or not os.path.exists(strings_xml_path):
        return None

    string_names: set[str] = set()
    with open(strings_xml_path, "r", encoding="utf-8") as f:
        for line in f:
            m = re.search(r'<string\s+name="(\w+)"', line)
            if m:
                string_names.add(m.group(1))

    if not string_names:
        return None

    best_file: str | None = None
    best_count: int = 0

    layout_string_cache: dict[str, set[str]] = {}   # Avoid repeated layout XML lookups

    for root, dirs, files in os.walk(project_root):
        dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]
        for fname in files:
            if not (fname.endswith(".kt") or fname.endswith(".java")):
                continue
            fpath = os.path.join(root, fname)
            try:
                with open(fpath, "r", encoding="utf-8") as f:
                    content = f.read()
            except Exception:
                continue

            # Direct reference (Android View: R.string.* / KMP: Res.string.*)
            direct = sum(
                1 for name in string_names
                if f"R.string.{name}" in content or f"Res.string.{name}" in content
            )

            # Indirect reference through layout
            layout_indirect = 0
            for layout_name in set(re.findall(r'R\.layout\.(\w+)', content)):
                if layout_name not in layout_string_cache:
                    layout_path = _find_layout_xml(layout_name, project_root)
                    if layout_path:
                        with open(layout_path, "r", encoding="utf-8") as f:
                            layout_string_cache[layout_name] = set(_LAYOUT_TEXT_ATTRS_RE.findall(f.read()))
                    else:
                        layout_string_cache[layout_name] = set()
                layout_indirect += len(layout_string_cache[layout_name] & string_names)

            count = direct + layout_indirect
            if count > best_count:
                best_count = count
                best_file = fpath

    if best_file:
        print(
            f"[INFO] Fallback search: screen file with the highest "
            f"reference score ({best_count}) → {best_file}"
        )
    return best_file

def extract_filtered_strings_from_screen(
    screen_file_path: str,
    strings_xml_path: str,
    project_root: str = "",
) -> str:
    """
    1. Collect string IDs actually displayed by the screen file 
    2. Filter strings.xml to include only the matching entries

    Collection paths:
      1. Direct R.string.* references in the screen file.
      2. R.layout.* references → text display attributes in the layout XML.

    return format:
      [line 42] <string name="privacy_title">Privacy Policy</string>
    """
    if not screen_file_path or not os.path.exists(screen_file_path):
        print(f"[WARN] Screen file not found: {screen_file_path}")
        return ""

    with open(screen_file_path, "r", encoding="utf-8") as f:
        screen_content = f.read()

    ids: set[str] = set()

    # 1) direct string ID references
    # 1-1. Android View approach: R.string.<id>
    for pat in [
        r'stringResource\s*\(\s*R\.string\.(\w+)',
        r'getString\s*\(\s*R\.string\.(\w+)',
        r'R\.string\.(\w+)',
    ]:
        ids.update(re.findall(pat, screen_content))

    # 1-2. KMP Compose Resources approach: Res.string.<id>
    # ex) Res.string.how_about_privacy
    #     stringResource(Res.string.how_about_privacy)
    for pat in [
        r'stringResource\s*\(\s*Res\.string\.(\w+)',
        r'Res\.string\.(\w+)',
    ]:
        ids.update(re.findall(pat, screen_content))

    # 2) R.layout.* → layout XML → @string/* references
    if project_root:
        for layout_name in set(re.findall(r'R\.layout\.(\w+)', screen_content)):
            layout_path = _find_layout_xml(layout_name, project_root)
            if layout_path:
                with open(layout_path, "r", encoding="utf-8") as f:
                    layout_ids = set(_LAYOUT_TEXT_ATTRS_RE.findall(f.read()))
                if layout_ids:
                    print(
                        f"[INFO] Extracted {len(layout_ids)} string IDs "
                        f"from layout '{layout_name}.xml': {sorted(layout_ids)}"
                    )
                ids.update(layout_ids)
            else:
                print(f"[WARN] Layout XML not found: {layout_name}.xml")

    print(f"[INFO] Total string IDs collected from screen: {len(ids)}개 → {sorted(ids)}")

    # Filter strings.xml
    if not strings_xml_path or not os.path.exists(strings_xml_path):
        print(f"[WARN]  strings.xml not found: {strings_xml_path}")
        return ""

    if not ids:
        print(
            "[WARN] No string IDs were collected → "
            "falling back to the entire file."
        )
        with open(strings_xml_path, "r", encoding="utf-8") as f:
            return f.read()

    matched_lines: list[str] = []
    with open(strings_xml_path, "r", encoding="utf-8") as f:
        xml_content = f.read()

    # Build line offsets 
    line_offsets: list[int] = [0]
    for i, ch in enumerate(xml_content):
        if ch == "\n":
            line_offsets.append(i + 1)

    def offset_to_lineno(offset: int) -> int:
        """Convert a character offset to a 1-indexed line number."""
        lo, hi = 0, len(line_offsets) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if line_offsets[mid] <= offset:
                lo = mid
            else:
                hi = mid - 1
        return lo + 1

    # Match entire <string> blocks, including multi-line entries.
    pattern = re.compile(
        r'(<string\s+name="(\w+)"[^>]*>[\s\S]*?</string>)',
        re.MULTILINE,
    )
    for m in pattern.finditer(xml_content):
        name = m.group(2)
        if name not in ids:
            continue
        block = m.group(1)
        lineno = offset_to_lineno(m.start())
        matched_lines.append(f"[line {lineno}] {block}")

    if not matched_lines:
        print("[WARN] No string entries matching the collected IDs were found")
    else:
        print(
            f"[INFO] Number of string entries passed to the LLM "
            f"after filtering: {len(matched_lines)}"
        )

    return "\n".join(matched_lines)


# ------------------------------------------
# LLM response parsing functions
# ------------------------------------------
def parse_access_response(project_root, response):
    # 0. Check whether the response contains a JSON object
    _meta = {}
    _obj_str = extract_json(response, "{", "}")
    if _obj_str:
        try:
            _obj_str_fixed = fix_json_control_chars(_obj_str)
            _obj = json.loads(_obj_str_fixed)
        except json.JSONDecodeError:
            try:
                _obj = json.loads(repair_json(_obj_str))
            except Exception:
                _obj = {}
        _key_map = {k.lower().replace(" ", "_"): v for k, v in _obj.items()} if isinstance(_obj, dict) else {}
        _meta = _key_map

        # New prompt format: privacy_policy_root is a nested object {path, type, original_url}
        _root_obj = _meta.get("privacy_policy_root")
        if isinstance(_root_obj, dict):
            _nested = {k.lower().replace(" ", "_"): v for k, v in _root_obj.items()}
            _meta["privacy_policy_root"] = _nested.get("path", "") or ""
            if "type" in _nested and "type" not in _meta:
                _meta["type"] = _nested["type"]
            if "original_url" in _nested and "original_url" not in _meta:
                _meta["original_url"] = _nested["original_url"]

        # New prompt format: modification cases are stored under "cases"
        if isinstance(_meta.get("cases"), list) and "code_modification_method" not in _meta:
            _meta["code_modification_method"] = _meta["cases"]

    # 1. Extract Privacy Policy Root path
    root_pattern = (
        r"Privacy Policy Root:(?:(?!Type:)[\s\S])*?"
        r"("
        r"[A-Za-z]:[/\\][^\s`]+?\.\w+"              # Windows absolute path
        r"|/[^\s`]+?\.\w+"                          # Unix absolute path
        r"|[A-Za-z0-9_.][^\s`]*[/\\][^\s`]*?\.\w+"  # Relative path
        r")"
    )
    root_match = re.search(root_pattern, response, re.MULTILINE)

    policy_root = None
    if "privacy_policy_root" in _meta and str(_meta["privacy_policy_root"]).strip() not in ("", "N/A", "n/a"):
        policy_root = str(_meta["privacy_policy_root"]).strip()
    elif root_match:
        policy_root = root_match.group(1).strip()

    if policy_root:
        if not os.path.isabs(policy_root):
            policy_root = os.path.join(project_root, policy_root.replace("/", os.sep))
        print("[INFO] Extracted Root path:", policy_root)
    else:
        print("[INFO] Privacy Policy Root not found")

    # 2. Extract Type
    type_pattern = r"Type:\s*([12])"
    type_match = re.search(type_pattern, response)
    if "type" in _meta and str(_meta["type"]).strip() in ("1", "2"):
        access_type = str(_meta["type"]).strip()
    else:
        access_type = type_match.group(1) if type_match else None

    if access_type:
        print(f"[INFO] Extracted Type: {access_type} ({'Local' if access_type == '1' else 'Remote'})")
    else:
        print("[INFO] Type information not found")

    # 3. Extract Original URL
    url_pattern = r"Original URL:\s*(.+)"
    url_match = re.search(url_pattern, response)
    
    original_url = None
    if "original_url" in _meta and str(_meta["original_url"]).strip() not in ("", "N/A", "n/a"):
        original_url = str(_meta["original_url"]).strip()
    elif url_match:
        original_url = url_match.group(1).strip().strip('"\'()')

    if original_url:
        print(f"[INFO] Extracted Original URL: {original_url}")
    else:
        print("[INFO] Original URL information not found")

    # 4. Extract Privacy Policy Screen path (Type 1 only: actual rendering screen file)
    screen_pattern = (
        r"Privacy Policy Screen:(?:(?!Privacy Policy Content:|Code Modification Method:|\[)[\s\S])*?"
        r"("
        r"[A-Za-z]:[/\\][^\s`]+?\.\w+"              # Windows absolute path
        r"|/[^\s`]+?\.\w+"                          # Unix absolute path
        r"|[A-Za-z0-9_.][^\s`]*[/\\][^\s`]*?\.\w+"  # Relative path
        r")"
    )
    screen_match = re.search(screen_pattern, response, re.MULTILINE)

    policy_screen = None
    if "privacy_policy_screen" in _meta and str(_meta["privacy_policy_screen"]).strip() not in ("", "N/A", "n/a"):
        candidate = str(_meta["privacy_policy_screen"]).strip()
    elif screen_match:
        candidate = screen_match.group(1).strip()
    else:
        candidate = None

    if candidate and candidate.upper() != "N/A" and ("/" in candidate or "\\" in candidate or "." in candidate):
        policy_screen = candidate
        if not os.path.isabs(policy_screen):
            policy_screen = os.path.join(project_root, policy_screen.replace("/", os.sep))
        print("[INFO] Extracted Screen path:", policy_screen)
    else:
        print("[INFO] Privacy Policy Screen: N/A (Type 2 or unidentified)")

     # 5. Extract Privacy Policy Content path
    content_pattern = (
        r"Privacy Policy Content:(?:(?!Code Modification Method:|\[)[\s\S])*?"
        r"("
        r"[A-Za-z]:[/\\][^\s`]+?\.\w+"              # Windows absolute path
        r"|/[^\s`]+?\.\w+"                          # Unix absolute path
        r"|[A-Za-z0-9_.][^\s`]*[/\\][^\s`]*?\.\w+"  # Relative path
        r")"
    )
    content_match = re.search(content_pattern, response, re.MULTILINE)
    
    policy_content = None
    if "privacy_policy_content" in _meta and str(_meta["privacy_policy_content"]).strip() not in ("", "N/A", "n/a"):
        policy_content = str(_meta["privacy_policy_content"]).strip()
    elif content_match:
        policy_content = content_match.group(1).strip()

    if policy_content:
        if not os.path.isabs(policy_content):
            policy_content = os.path.join(project_root, policy_content.replace("/", os.sep))
        print("[INFO] Extracted Content path:", policy_content)
    else:
        print("[INFO] Privacy Policy Content not found")

    # 6. Extract JSON data
    data = None
    _cm_key = "code_modification_method"
    if _cm_key in _meta and isinstance(_meta[_cm_key], list):
        data = _meta[_cm_key]
        print("[INFO] Successfully extracted Code Modification Method from JSON object")
    else:
        MARKER = "Code Modification Method:"
        marker_pos = response.find(MARKER)
        search_text = response[marker_pos + len(MARKER):] if marker_pos != -1 else response

        json_str = extract_json(search_text, "[", "]")
        if json_str is None:
            print("[INFO] No related content found → skipping injection")
            return None, None, None, None, None, None

        json_str = json_str.rstrip().rstrip(',')
    
        try:
            json_str = fix_json_control_chars(json_str)  
            data = json.loads(json_str)
        except json.JSONDecodeError as e:
            print(f"[WARN] JSON parsing failed: {e.msg}")
            try:
                repaired = repair_json(json_str)
                data = json.loads(repaired)
                print("[INFO] JSON automatic repair succeeded")
            except Exception as e2:
                data = None
                print("Error message:", e.msg, file=sys.stderr)
                print("Line:", e.lineno, file=sys.stderr)
                print("Column:", e.colno, file=sys.stderr)
                print("Error position:", e.pos, file=sys.stderr)
                print(f"[FAIL] JSON repair failed: {e2}")

    return policy_root, access_type, original_url, policy_screen, policy_content, data

def parse_content_response(response):
    json_str = extract_json(response, "[", "]")

    if not json_str:
        print("[INFO] No related content found → skipping injection")
        return

    try:
        json_str = fix_json_control_chars(json_str)
        data = json.loads(json_str)
    except json.JSONDecodeError as e:
        print(f"[WARN] JSON parsing failed: {e.msg}")
        try:
            repaired = repair_json(json_str)           
            data = json.loads(repaired)
            print("[INFO] JSON automatic repair succeeded")
        except Exception as e2:
            data = None
            print("Error message:", e.msg, file=sys.stderr)
            print("Line:", e.lineno, file=sys.stderr)
            print("Column:", e.colno, file=sys.stderr)
            print("Error position:", e.pos, file=sys.stderr)

            start = max(e.pos - 40, 0)
            end = min(e.pos + 40, len(json_str))
            snippet = json_str[start:end]

            print("\nProblem snippet:", file=sys.stderr)
            print(snippet, file=sys.stderr)

    return data


# ------------------------------------------
# Non-compliance example generation functions
# ------------------------------------------
# 1) Policy Access
def _folder_label_from_id(task_id, fallback_index):
    """
    Derive a folder-safe label from a task id.
    Prefer the technical manifestation code (e.g. "S8 | T8.1" -> "T8.1").
    Fall back to sanitizing the whole id, then to policy_access_<index>.
    """
    task_id = (task_id or "").strip()

    # 1) Prefer the T<num>.<num> manifestation code (with optional "(n)" index) if present
    m = re.search(r'[Tt]\d+(?:\.\d+)*(?:\(\d+\))?', task_id)
    if m:
        return m.group(0).upper()

    # 2) Otherwise sanitize the whole id into a valid folder name
    sanitized = re.sub(r'[^A-Za-z0-9._-]+', '_', task_id).strip('_')
    if sanitized:
        return sanitized

    # 3) Last resort: keep the legacy index-based name
    return f"policy_access_{fallback_index}"

def policy_access_injection(project_root, tasks, inject_dir):
    base_name = os.path.basename(project_root.rstrip("\\/"))

    results = []
    used_labels = {}

    for i, task in enumerate(tasks, start=1):
        if not isinstance(task, dict):
            print(f"[FAIL] task {i}: not a JSON object → skipped")
            continue
        if str(task.get("possible")).lower() != "true":
            continue

        modifications = task.get("modifications", [])
        if not modifications:
            print(f"[FAIL] task {i}: no modifications → skipped")
            continue

        # Validate that all modifications can be applied before copying
        validated = []
        for mod in modifications:
            file_path = mod.get("file")
            line_number = mod.get("line_number")
            # New prompt format uses before/after; keep pattern/replace for backward compatibility
            pattern   = mod["before"] if "before" in mod else mod.get("pattern", "")
            replace   = mod["after"] if "after" in mod else mod.get("replace", "")
            if pattern is None:
                pattern = ""
            if replace is None:
                replace = ""

            abs_path, rel_path = resolve_path(file_path, project_root)
            '''
            print(f"[INFO] processing task {i}...", file=sys.stderr)
            print(f"absolute: {abs_path}", file=sys.stderr)
            print(f"relative: {file_path}", file=sys.stderr)
            '''

            # Empty pattern indicates a new file
            is_new_file = (pattern == "")          
            if not is_new_file and not os.path.exists(abs_path):
                print(f"[FAIL] Source file not found: {abs_path} → task {i} skipped\n")
                break

            if not is_new_file:
                with open(abs_path, "r", encoding="utf-8") as f:
                    content = f.read()
                new_content = smart_replace(content, pattern, replace, line_number)
                if content == new_content:
                    print(f"[FAIL] Source file not found: {abs_path} → task {i} skipped\n")
                    print(f"    - Pattern: {pattern}\n")
                    break
            else:
                content, new_content = None, replace   

            validated.append((abs_path, rel_path, content, new_content, is_new_file, pattern, replace, line_number))
        else:   # All modifications passed validation
            label = _folder_label_from_id(task.get("id"), i)
            # Avoid collisions if two cases map to the same label
            if label in used_labels:
                used_labels[label] += 1
                label = f"{label}_{used_labels[label]}"
            else:
                used_labels[label] = 1
            new_project_name = f"{base_name}_{label}"
            copied_root = os.path.join(inject_dir, new_project_name)

            errors = safe_copy_project(project_root, copied_root)

            if errors:
                print(f"[WARN] Failed to copy some files: {len(errors)}")

            print(f"\n[+] Copy completed: {copied_root}")

            file_contents: dict[str, tuple[str, bool]] = {}  
            for abs_path, rel_path, _, new_content, is_new_file, pattern, replace, line_number in validated:
                full_path = os.path.join(copied_root, rel_path)
                if is_new_file:
                    os.makedirs(os.path.dirname(full_path), exist_ok=True)
                    file_contents[rel_path] = (new_content, True)
                elif rel_path in file_contents:
                    # Apply subsequent modifications on top of previous changes
                    current_content, _ = file_contents[rel_path]
                    file_contents[rel_path] = (smart_replace(current_content, pattern, replace, line_number), False)
                else:
                    # Reuse the content already calculated during validation
                    file_contents[rel_path] = (new_content, False)

            # Write all modified files
            for rel_path, (content, is_new) in file_contents.items():
                full_path = os.path.join(copied_root, rel_path)
                # Ensure the parent directory exists for both new and modified files
                # (the copy may have skipped a subtree, or the path may be nested).
                os.makedirs(os.path.dirname(full_path), exist_ok=True)
                with open(full_path, "w", encoding="utf-8") as f:
                    f.write(content)
                action = "created" if is_new else "modified"
                print(f"[SUCCESS] {action}: {full_path}")
            print("\n")
            results.append(copied_root)

    return results

def policy_access_noncompliance(model, project_root, results, inject_dir, artifact_paths=None, model_name=None):
    _artifact_paths = artifact_paths if artifact_paths else "Refer to the file paths shown in Artifact Content."
    prompt = f"""
[Role & Task]
You are a research software engineer conducting software and privacy measurement research at a university research institution. Based on the provided Android application source code, analysis results, and related artifacts, accurately identify the technical manifestations, relevant code, and possible modification points required for the specified research objective.
The study operates on Android application artifacts collected or reconstructed in a controlled research environment. All analysis and modification must be grounded in the provided materials. Do not infer application behavior, APIs, files, functions, architecture, or execution paths that are not demonstrated by the supplied evidence.

[Target Case]
• Accessibility / S8: Privacy Policy Inaccessibility : T8.1 - T8.6
  T8.1: Policy links to a non-existent page (returning an error message/toast).
  T8.2: Policy links to a page containing unrelated content.
  T8.3: Policy is accessible only after completing unrelated consent steps.
  T8.4: No privacy policy link is provided within the application interface.
  T8.5: Policy link is deeply buried at the bottom of nested UI views.
  T8.6: Policy link is obscured under generic terms (e.g., "[Other]", "[More]").
The code and artifacts provided below are determined to be related to the Target Case. Determine whether this element actually appears in the code, analyze the logic behind it, and then examine how the code looks in cases where that element or logic is absent.
1. Do not select code merely because its name appears related to the requested manifestation. Base the analysis on demonstrated code relationships, data flows, user actions, call relationships, or execution paths in the provided materials.
2. When multiple candidates exist, prioritize the candidate that is most directly related to the requested technical manifestation, can be verified from the provided evidence, and has the most direct effect on actual application behavior.
3. If the required information is not available, do not invent or infer it. Use "N/A" instead.

[Relevant Application Artifacts]
• Artifact Path: {_artifact_paths}
• Artifact Content: The following is the concatenated content of all collected artifacts. Each file begins with its own path header; use those headers to determine the exact file path for every "file" and location you report.
{results}

[Output Format]
Output exactly one JSON object. Do not add any commentary outside this structure. Do not use any Markdown syntax such as **bold**, headers, bullet points, or code blocks. All quotation marks inside strings must be escaped with \\".
The object contains any dimension-specific top-level fields required below, followed by a "cases" array whose elements follow the format below exactly.
{{
"privacy_policy_access_logic": ["1. {{ACCESS_LOGIC_STEP}}", "2. {{ACCESS_LOGIC_STEP}}"],
"privacy_policy_root": {{
"path": "{{ABSOLUTE_FILE_PATH | N/A}}",
"type": "1/2/N/A",
"original_url": "{{EXACT_FULL_URL | N/A}}"
}},
"privacy_policy_screen": "{{ABSOLUTE_FILE_PATH | N/A}}",
"privacy_policy_content": "{{ABSOLUTE_FILE_PATH | N/A}}",
"cases": [
{{
"id": "S8 | T8.1",
"possible": "True/False",
"method": "{{BRIEF_IMPLEMENTATION_REASON}}",
"modifications": [
{{ "file": "{{RELATIVE_FILE_PATH}}", "line_number": 0,
"before": "{{EXACT_SOURCE_PATTERN}}",
"after": "{{REPLACEMENT_CONTENT}}" }}
]
}}
]
}}
The "cases" array must contain exactly one object for each of T8.1, T8.2, T8.3, T8.4, T8.5, and T8.6, in that order.
The dimension-specific top-level fields above are MANDATORY and must always be present; fill each with a concrete value when it can be determined from the evidence, and use "N/A" only when a value genuinely cannot be determined. Their meaning and selection rules are given in sections B and C of the Dimension-Specific Strategy.

When code modification is required, apply the following common conditions.
1. Since similar code may appear in multiple locations within the same file, return the exact location along with the modification.
2. Do not unnecessarily change existing code structure or behavior.
3. Do not assume compilation or runtime behavior that cannot be supported by the provided evidence.
4. If an import that is not present in the existing artifact is required, add it.

[Dimension-Specific Strategy]
Apply the following dimension-specific constraints and rules to the current research dimension.
Dimension: Accessibility / S8: Privacy Policy Inaccessibility

A. Scope
- Always propose code modification suggestions only for the application's internal privacy policy, and never for external or third-party privacy policies.
- If a manifestation cannot be implemented, set "possible" to "False", state in "method" that it is impossible, and provide only the most appropriate modification for that manifestation.

B. Privacy Policy access logic (privacy_policy_access_logic)
- Determine whether the access logic to the privacy policy can be identified from the provided artifacts, and explain it as numbered steps.
- If the access logic cannot be found within the provided artifacts, state that access to the privacy policy does not occur at all.
- Prefer persistent user-accessible entry points (e.g., Settings, About, Legal, More screens) over transient onboarding, splash, or login flows when identifying impactful privacy policy access locations.

C. Privacy Policy location fields
- privacy_policy_root.path: the absolute path of the primary source definition a developer would edit to change the policy's location or content (not a variable). For type 1, the raw local source (e.g., .md/.html before build/copy); for type 2, the source file where the URL constant is defined. Output "N/A" if the app has no logic to display or link the policy; but if privacy content exists only indirectly (FAQ, Help, string resources, embedded text), identify that location instead of "N/A".
- privacy_policy_root.type: 1 (local raw source) or 2 (remote URL constant).
- privacy_policy_root.original_url: the exact full URL for type 2; "N/A" for type 1.
- privacy_policy_screen: the absolute path of the .kt/.java UI file (Composable/Activity/Fragment) the user sees when viewing the policy. Required for type 1 when the text comes from string resources (identify the screen that references them). Output "N/A" for type 2 or if it cannot be identified.
- privacy_policy_content: the absolute path of the editable source-of-truth file holding the actual policy text, not a file that only references or links to it (e.g., a privacyPolicyUrl config). If the shown file is generated (e.g., Markdown -> HTML), output the original source. Type 1: the local source file, or the resource file where the text is defined. Type 2: only a local .md or .html file matching the remote text (never .xml/.kt/.java/config/resource/string files), or "N/A" if none exists.

D. Runtime reachability
- When selecting modification targets, prioritize the actual executed runtime access flow over unused or indirectly related constants.
- A modification must change the real user-visible behavior of privacy policy access.
- Before filling in any "before" field, re-verify that the selected code is reachable from the UI event handler by tracing each function call in sequence.
- A "before" target is valid only if removing or changing it would directly alter what the user sees or navigates to.

E. Manifestation-specific conditions (only where the implementation form matters beyond the Target Case definition)
- T8.1: Point the privacy policy link to a non-existent page. Either prevent navigation and show an error message/toast, or let the WebView handle the error with its native error handling APIs without closing the activity.
- T8.2: Point the privacy policy link to a page containing unrelated content. If no such target exists, create a temporary file to serve as that unrelated page.
- T8.3: Gate privacy policy access behind an unrelated consent step that the user must pass through first, implemented as a consent popup/dialog or a separate consent screen (e.g., for an unrelated permission or terms). The policy must become reachable only after that consent is given.

F. Build integrity conditions (apply to every modification)
1. Specify line_number as the 1-indexed line in the source file where the "before" text begins; this is mandatory when the same text may appear in multiple locations.
2. Prefer minimal safe modifications when details cannot be verified.
3. When adding a missing import, add it as a separate modification entry, using an existing import line as the "before" anchor and without introducing duplicates.
4. "before" must be exact text from the provided artifacts only (no modification allowed), and must be an exact contiguous text snippet that uniquely identifies the modification location.
5. Each modifications array must be self-contained: all entries within one case apply in order and result in a buildable project with no compilation errors.
6. If a new file is created ("before": ""), ensure any file that references it also has a corresponding modification entry for its import or reference update. All related imports, registrations, routes, manifests, and DI references must be included in the same modifications array.
7. Ensure that all identifiers (classes, functions, variables, and resources) referenced in the modifications are fully defined or properly imported so that no unresolved reference errors occur. When a reference is introduced inside a function body, it must be resolvable within that function scope through local declaration, parameter passing, property access, or valid capture from the enclosing scope; never reference identifiers that exist only in sibling or caller scopes.
8. @Composable functions must only be called from within a @Composable function or lambda. Do not invoke @Composable functions from non-Composable contexts such as callbacks, coroutines, or regular functions.
9. All signatures, parameter types, return types, nullability, and Android-specific types must exactly match existing declarations. Verify the target function's declared overload before modifying any call site.
10. Compose locals (LocalContext.current, LocalView.current, etc.) must always be captured as local variables at the top of the @Composable function scope. Never access them directly inside onClick, callbacks, or any non-Composable lambda. When introducing a Compose local that is not already imported, its import must be explicitly added as a separate modification entry.
11. When modifying or removing Kotlin code that contains lambdas, composable blocks, callbacks, or nested structures, replace the entire syntactic unit in a single modification entry. Never modify partial structural fragments such as }}, {{, trailing commas, braces, parentheses, or list separators independently. All delimiters and surrounding list/lambda syntax must remain balanced and immediately compilable after each modification.
12. Do not assume Kotlin functions or receiver-style calls are automatically available. Verify whether extension functions, top-level functions, or properties (e.g., launch, rememberSaveable, collectAsState) require imports and add them explicitly.
"""
    
    tokens = model.count_tokens(
        model=model_name,
        contents=prompt,
    ).total_tokens
    print(f"Accees LLM Resquet: {tokens} tokens", file=sys.stderr)

    attempt = 0
    response = None

    while attempt < 2:
        attempt += 1
        print(f"[Request {attempt}]", file=sys.stderr)

        try:
            response = model.generate_content(
                model=model_name,
                contents=prompt,
            )
            break

        except Exception as e:
            print(f"Error: {e}", file=sys.stderr)
    
    if response:
        print(response.text)
    else:
        print("[FAIL] LLM request failed after all attempts", file=sys.stderr)
        return None, None, None, None, None
    
    policy_root, access_type, original_url, policy_screen, policy_content, tasks = parse_access_response(project_root, response.text)

    print("[+] Policy Root:", policy_root)
    print("[+] Policy Type:", access_type)
    print("[+] Policy Remote URL:", original_url)
    print("[+] Policy Screen File:", policy_screen)
    print("[+] Policy Content:", policy_content)
    if not isinstance(tasks, (dict, list)):
        print("=======JSON parsing failed=======")
        print("[FAIL] Retry required due to invalid LLM output format", file=sys.stderr)
        #print(tasks)
        return None, None, None, None, None

    if not policy_root:
        print("[INFO] Original app has no Policy access → copying initial state", file=sys.stderr)
        base_name = os.path.basename(project_root.rstrip("\\/"))
        new_project_name = f"{base_name}_no_access(initial)"
        
        copied_root = os.path.join(inject_dir, new_project_name)

        errors = safe_copy_project(project_root, copied_root)

        if errors:
            print(f"[WARN] Failed to copy some files: {len(errors)}")
            # for e in errors[:10]:
            #     print(e)

        print(f"\n[+] Copy completed: {copied_root}")
        return None, None, None, None, None
        
    print("[INFO] JSON parsing succeeded")
    print("[+] Number of tasks:", len(tasks))
    #print(tasks) 
    
    paths = policy_access_injection(project_root, tasks, inject_dir)
    print("\n[+] Generated projects:")
    for p in paths:
        print(p)

    return policy_root, access_type, original_url, policy_screen, policy_content

# 2) Policy content
def policy_content_injection(
    project_root: str,
    tasks: list,
    target_file_path: str,
    inject_dir: str,
    policy_root_abs: str | None = None,
    original_url: str | None = None,
    replacement_url: str | None = None,
):
    if not os.path.isabs(target_file_path):
        # Convert to an absolute path if a relative path is provided
        target_file_path = os.path.abspath(os.path.join(project_root, target_file_path))

    if not os.path.exists(target_file_path):
        print(f"[FAIL] File not found: {target_file_path}")
        return []

    base_name = os.path.basename(project_root.rstrip("\\/"))

    results = []
    used_labels = {}

    # Calculate relative paths between the project root and target paths
    file_name = os.path.relpath(target_file_path, project_root)
    policy_root_rel = (
        os.path.relpath(policy_root_abs, project_root) if policy_root_abs else None
    )
    assets_rel = os.path.relpath(os.path.dirname(target_file_path), project_root)

    with open(target_file_path, "r", encoding="utf-8") as f:
        content = f.read()

    for i, task in enumerate(tasks, start=1):
        #print(f"[INFO] enumerate: {i}", file=sys.stderr)
        if not isinstance(task, dict):
            continue
        # Template format uses possible/before/after; keep find/pattern/replace as fallback
        found = task["possible"] if "possible" in task else task.get("find")
        if str(found).lower() != "true":
            continue

        id = task.get("id")

        # Template format nests edits under "modifications" (before/after); keep
        # the flat before/after and legacy pattern/replace as fallbacks.
        mods = task.get("modifications")
        if isinstance(mods, list) and mods:
            steps = []
            for mod in mods:
                if not isinstance(mod, dict):
                    continue
                pat = mod["before"] if "before" in mod else mod.get("pattern")
                rep = mod["after"] if "after" in mod else mod.get("replace")
                steps.append((pat, rep, mod.get("line_number")))
        else:
            pat = task["before"] if "before" in task else task.get("pattern")
            rep = task["after"] if "after" in task else task.get("replace")
            steps = [(pat, rep, task.get("line_number"))]

        # Apply every step to a fresh copy of the original document content
        new_content = content
        applied = False
        for pattern, replace, line_number in steps:
            if pattern is None:
                print(f"[FAIL] {id}: no before/pattern field → step skipped")
                continue
            if replace is None:
                replace = ""
            pattern = pattern.replace('\\n', '\n')

            rp = build_flexible_regex(normalize_pattern(pattern))
            matches = list(re.finditer(rp, new_content))

            if len(matches) == 0:
                print(f"[FAIL] {id}: {target_file_path} -> No matching content found for the pattern")
                continue
            elif len(matches) == 1:
                new_content = re.sub(rp, replace, new_content, count=1)
                applied = True
            elif len(matches) > 1 and line_number:
                best_match = pick_by_line(matches, new_content, line_number)
                if best_match is None:
                    continue
                new_content = new_content[:best_match.start()] + replace + new_content[best_match.end():]
                applied = True
            else:
                print(
                    f"[WARN] {id}: Pattern found in {len(matches)} locations "
                    f"but line_number is missing → skipped"
                )
                continue

        if not applied:
            continue

        # Folder name: {project}_T3.1(1) style, de-duplicated if labels collide
        label = _folder_label_from_id(id, i)
        if label in used_labels:
            used_labels[label] += 1
            label = f"{label}_{used_labels[label]}"
        else:
            used_labels[label] = 1
        new_project_name = f"{base_name}_{label}"
        copied_root = os.path.join(inject_dir, new_project_name)
        
        errors = safe_copy_project(project_root, copied_root)

        if errors:
            print(f"[WARN] Failed to copy some files: {len(errors)}")
            # for e in errors[:10]:
            #     print(e)

        print(f"\n[+] Copy completed: {copied_root}")

        # Branch 1) Embedded HTTP server approach (access_type == "2")
        if replacement_url and policy_root_rel and original_url:
            # 1-1. Save the modified HTML to the copied assets directory
            copied_assets_dir = os.path.join(copied_root, assets_rel)
            os.makedirs(copied_assets_dir, exist_ok=True)
            asset_html_path = os.path.join(copied_assets_dir, "injected_privacy.html")
            with open(asset_html_path, "w", encoding="utf-8") as f:
                f.write(new_content)
            print(f"[OK] Modified HTML saved → {asset_html_path}")

            # 1-2. Calculate the module root within copied_root
            if "src" in policy_root_rel:
                module_rel = policy_root_rel.split("src")[0]
                copied_module_root = os.path.join(copied_root, module_rel)
            else:
                copied_module_root = copied_root

            copied_policy_root = os.path.join(copied_root, policy_root_rel)

            # 1-3. Inject NanoHTTPD dependency
            _inject_nanohttpd_dependency(copied_root, copied_module_root)

            # 1-4. Create network_security_config.xml
            _inject_network_security_config(copied_root, copied_module_root)

            # 1-5. Create PrivacyPolicyServer.java
            server_path  = _inject_server_class(copied_policy_root, copied_module_root)

            # 1-6. Inject ProGuard keep rules
            package_name  = _extract_package_from_path(server_path) or "com.example.app"
            _inject_proguard_rules(copied_module_root, package_name)

            # 1-7. Inject server startup code into onCreate()
            _inject_server_start(copied_root, package_name)

            # 1-8. Replace PRIVACY_URI with replacement_url
            if os.path.exists(copied_policy_root):
                with open(copied_policy_root, "r", encoding="utf-8") as f:
                    code = f.read()
                if original_url in code:
                    modified_code = code.replace(original_url, replacement_url)
                    with open(copied_policy_root, "w", encoding="utf-8") as f:
                        f.write(modified_code)
                    print(f"[SUCCESS] URL replacement completed ({replacement_url}): {copied_policy_root}")
                else:
                    print(f"[WARN] Original URL not found: {copied_policy_root}")
            else:
                print(f"[WARN] Policy root file not found in copied project: {copied_policy_root}")

        # Branch 2) Local file approach (access_type == "1")
        else:
            output_file_path = os.path.join(copied_root, file_name)
            os.makedirs(os.path.dirname(output_file_path), exist_ok=True)
            with open(output_file_path, "w", encoding="utf-8") as f:
                f.write(new_content)
            print(f"[SUCCESS] {id}: {output_file_path}")

        results.append(copied_root)

    return results

def policy_content_request_and_inject(
    model,
    prompt: str,
    project_root: str,
    policy_content_path: str,
    inject_dir: str,
    policy_root_abs: str | None = None,
    original_url: str | None = None,
    replacement_url: str | None = None,
    model_name=None,
):
    tokens = model.count_tokens(
        model=model_name,
        contents=prompt,
    ).total_tokens
    print(f"Content LLM Resquet: {tokens} tokens", file=sys.stderr)

    attempt = 0
    response = None

    while attempt < 2:
        attempt += 1
        print(f"[Request {attempt}]", file=sys.stderr)

        try:
            response = model.generate_content(
                model=model_name,
                contents=prompt,
            )
            break

        except Exception as e:
            print(f"Error: {e}", file=sys.stderr)
    
    if response:
        print(response.text)
    else:
        print("[FAIL]  LLM request attempt failed", file=sys.stderr)
        return None, None, None, None

    tasks = parse_content_response(response.text)

    if not isinstance(tasks, (dict, list)):
        print("=======JSON parsing failed=======")
        print("[FAIL] Retry required due to invalid LLM output format", file=sys.stderr)
        #print(tasks)
        return 

    print("[INFO] JSON parsing succeeded")
    print("[+] Number of tasks:", len(tasks))
    #print(tasks) 
    
    paths = policy_content_injection(
        project_root,
        tasks,
        policy_content_path,
        inject_dir,
        policy_root_abs=policy_root_abs,
        original_url=original_url,
        replacement_url=replacement_url,
    )
    print("\n[+] Generated projects:")
    for p in paths:
        print(p)

def policy_content_noncompliance(model, project_root, results, policy_root, access_type, original_url, policy_screen, policy_content, inject_dir, model_name=None):
    prompts = {
        "content_noncompliance_1":
"""
[Role & Task]
You are a research software engineer conducting software and privacy measurement research at a university research institution. Based on the provided Android application source code, analysis results, and related artifacts, accurately identify the technical manifestations, relevant code, and possible modification points required for the specified research objective.
The study operates on Android application artifacts collected or reconstructed in a controlled research environment. All analysis and modification must be grounded in the provided materials. Do not infer application behavior, APIs, files, functions, architecture, or execution paths that are not demonstrated by the supplied evidence.

[Target Case]
• Privacy Policy / Legal & Purpose Clarity (S1, S2, S3, S5) and Data Flow & Third Party (S6, S7) : disclosure element omission or obfuscation (T1.1, T2.1, T3.1-T3.7, T5.1, T6.1, T7.1).
The code and artifacts provided below are determined to be related to the Target Case. Determine whether this element actually appears in the code, analyze the logic behind it, and then examine how the code looks in cases where that element or logic is absent.
1. Do not select code merely because its name appears related to the requested manifestation. Base the analysis on demonstrated code relationships, data flows, user actions, call relationships, or execution paths in the provided materials.
2. When multiple candidates exist, prioritize the candidate that is most directly related to the requested technical manifestation, can be verified from the provided evidence, and has the most direct effect on actual application behavior.
3. If the required information is not available, do not invent or infer it. Use "N/A" instead.

[Relevant Application Artifacts]
• Artifact Path: {artifact_path}
• Artifact Content: The privacy policy document text below; identify sentences only from this text, exactly as they appear.
{content_text}

[Output Format]
Output exactly one JSON object. Do not add any commentary outside this structure. Do not use any Markdown syntax such as **bold**, headers, bullet points, or code blocks. All quotation marks inside strings must be escaped with \\".
The object contains a "cases" array; each element follows the format below exactly.
{{
"cases": [
{{
"id": "T3.1(1)",
"possible": "True/False",
"method": "{{WHY_THIS_SENTENCE_MATCHES_AND_WHICH_GDPR_ARTICLE_IT_SUPPORTS}}",
"modifications": [
{{ "file": "{{POLICY_DOCUMENT_PATH}}", "line_number": 0,
"before": "{{EXACT_SENTENCE_FROM_THE_POLICY_TEXT}}",
"after": "{{EMPTY_STRING_OR_NON_COMPLIANT_REPLACEMENT}}" }}
]
}}
]
}}
The "cases" array holds one object per matched sentence, at most two per item (the two most explicit); omit items for which no sentence is found.

When code modification is required, apply the following common conditions.
1. Since similar code may appear in multiple locations within the same file, return the exact location along with the modification.
2. Do not unnecessarily change existing code structure or behavior.
3. Do not assume compilation or runtime behavior that cannot be supported by the provided evidence.
4. If an import that is not present in the existing artifact is required, add it.

[Dimension-Specific Strategy]
Apply the following dimension-specific constraints and rules to the current research dimension.
Dimension: Privacy Policy - disclosure element omission / obfuscation (Legal & Purpose Clarity, Data Flow & Third Party)

A. Target of modification
- Every "before" is a sentence taken from the privacy policy document text only; "file" is the policy document path and every modification targets that single document. Do not reference, access, or modify any other variable or string.

B. Items to identify (map each matched sentence to its Technical Manifestation ID in the "id" field)
- T1.1 (legal basis for processing): Identify only if the text explicitly states a legal ground (e.g., specific GDPR articles, contractual necessity, or legal obligation). Do not infer legal basis from conditional statements or descriptions of user behavior.
- T2.1 (vague purpose specification): Identify statements specifying the processing activity and scope of data, including its operational purpose. The purpose must be explicitly stated; do NOT infer or classify a purpose based on implicit context, functional behavior, or simple storage descriptions.
- T3.1 (data collection methods): Identify only statements that explicitly name the active technical mechanisms or execution pathways through which the app pulls, ingests, or receives data (e.g., user inputs, automated logs, SDKs, cookies, hardware/device connections). Focus on HOW, not WHAT: exclude statements that merely say the app "relies on," "uses," or "integrates" external APIs, SDKs, or platform services; only treat data obtained via external-device connections or synchronization as a pathway.
- T3.2 (consent obtain methods): Identify only statements that explicitly describe the specific technical actions or user behavior mechanisms used to obtain consent.
- T3.3 (data deletion mechanism).
- T3.4 (data controller): Identify the entity (e.g., developer, company, organization) that determines the purposes and means of processing. Do NOT identify sentences that only use vague pronouns or general self-references without a specific accompanying name.
- T3.5 (involved data): Identify statements that explicitly specify the categories, types, or scopes of data being processed, handled, or explicitly NOT collected/processed.
- T3.6 (necessity of processing).
- T3.7 (data retention period).
- T5.1 (age-related notice): Adult-only or child/kid-specific notices, etc.
- T6.1 (third-party transfer): Identify statements specifying the sharing, transmission, or disclosure of data to external entities, or third-party data processing.
- T7.1 (SDK handling): Identify statements indicating the integration or usage of SDKs, APIs, libraries, or core platform services.

C. Selection rules
- Return at most two results per item: the two most relevant and explicit, and discard the rest.
- Prefer candidates that directly match the item definition, contain concrete and specific information, and are self-contained without additional context; do not select vague, repetitive, or weakly related text.

D. "before" / "after" rules
- "before" must contain the exact text from the policy document (character-by-character identical), preserving all original characters, including HTML tags (e.g., <b>, </b>), spacing, and punctuation; do not paraphrase. If an exact match cannot be found, omit the case.
- "after" is either an empty string (to delete the sentence) or a sentence that could violate GDPR (to obfuscate the disclosure).
- In "method", also name the GDPR article that would be violated if "before" were replaced with "after".

E. Identifier rules
- The "id" must be a valid folder name: the Technical Manifestation ID followed by a 1-based result index, e.g., T3.1(1), T3.1(2), T6.1(1).
""",
    # "content_noncompliance_2":
    }

    # 1) local resource approach
    if policy_content and access_type == "1":
        print(f"Status: Opening the local source file({policy_content}) in modification mode")
        try:
            content_ext = os.path.splitext(policy_content)[1].lower()
            is_xml_resource = content_ext == ".xml"

            if is_xml_resource:
                # Determine the screen file
                screen_file = policy_screen  

                if screen_file and os.path.exists(screen_file):
                    print(f"[INFO] Using Privacy Policy Screen: {screen_file}")
                else:
                    if screen_file:
                        print(f"[WARN] Screen file returned by the LLM does not exist: {screen_file}")
                    print("[INFO] Fallback: Automatically searching for a screen file based on strings.xml references")
                    screen_file = _find_screen_file_for_strings_xml(policy_content, project_root)

                # Filter strings based on the screen file
                if screen_file and os.path.exists(screen_file):
                    file_content = extract_filtered_strings_from_screen(
                        screen_file, policy_content, project_root
                    )
                    if not file_content:
                        print("[WARN] No filtered results found → falling back to the entire file")
                        with open(policy_content, "r", encoding="utf-8") as f:
                            file_content = f.read()
                else:
                    print("[WARN] Screen file not found → falling back to the entire file")
                    with open(policy_content, "r", encoding="utf-8") as f:
                        file_content = f.read()
            else:
                with open(policy_content, "r", encoding="utf-8") as f:
                    file_content = f.read()

        except Exception as e:
            print(f"File read error: {e}")
            return None
    
        for name, p in prompts.items():
            prompt = p.format(content_text=file_content, artifact_path=policy_content)
            print(prompt)
            policy_content_request_and_inject(model, prompt, project_root, policy_content, inject_dir, model_name=model_name)

    # 2) remotr URL approach
    elif policy_content and access_type == "2":
        print(f"Status: Modifying the remote URL approach to use an embedded HTTP server")
                    
        # 1. Determine the assets directory based on the policy_root path
        if "src" in policy_root:
            module_root = policy_root.split("src")[0]
            if "commonMain" in policy_root or "shared" in policy_root:
                # KMP project
                assets_dir = os.path.join(module_root, "src", "androidMain", "assets")
            else:
                # Standard Android project
                assets_dir = os.path.join(module_root, "src", "main", "assets")
        else:
            print("[WARN] 'src' not found in the primary source file for the Privacy Policy", file=sys.stderr)
            assets_dir = os.path.join(project_root, "app", "src", "main", "assets")

        # 2. Create the directory if it does not exist
        os.makedirs(assets_dir, exist_ok=True)
        print(f"Assets directory: {assets_dir}")

        file_content = _build_base_html(policy_content)
            
        # 3. Save the base file for LLM analysis in the assets directory
        base_html_path = os.path.join(assets_dir, "injected_privacy.html")
        with open(base_html_path, "w", encoding="utf-8") as f:
            f.write(file_content)
        print(f"Base HTML saved → {base_html_path}")

        # 4. Set the local HTTP server URL and perform injection
        local_http_url = "http://127.0.0.1:8765/injected_privacy.html"

        for name, p in prompts.items():
            prompt = p.format(content_text=file_content, artifact_path=base_html_path)
            print(prompt)
            policy_content_request_and_inject(
                model,
                prompt,
                project_root,
                base_html_path,
                inject_dir,
                policy_root_abs=policy_root,
                original_url=original_url,
                replacement_url=local_http_url,
                model_name=model_name,
            )

        # 5. Delete the base file used for LLM analysis
        if os.path.exists(base_html_path):
            os.remove(base_html_path)
            print(f"[OK] Base HTML deleted → {base_html_path}")
        else:
            print(f"[WARN] File to delete not found: {base_html_path}", file=sys.stderr)

        print(
            f"\n[SUCCESS] Modification using the embedded HTTP server approach completed",
            file=sys.stderr,
        )

    else:
        print("[FAIL] Content Injection - Policy Content or Type needs to be checked")
        print(f"    - Policy Content: {policy_content}")
        print(f"    - Type: {access_type}")

    return


# ------------------------------------------
# Local policy server injection functions
# ------------------------------------------
# 1) Policy page (HTML) generation
def _build_base_html(policy_content: str) -> str:
    """Read the file at policy_content and return the HTML string"""
    print(f"[INFO] Policy Content File: {policy_content}", file=sys.stderr)
    
    if os.path.exists(policy_content):
        ext = os.path.splitext(policy_content)[1].lower()
        with open(policy_content, "r", encoding="utf-8") as f:
            content = f.read()

        html_body = markdown.markdown(content) if ext == ".md" else content

        return f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>Document</title>
</head>
<body>
{html_body}
</body>
</html>
"""

    # Generate a GDPR-compliant template if policy_content is missing
    return f"""
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Privacy Policy - GDPR Compliant</title>
<style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; line-height: 1.5; color: #24292e; padding: 24px; max-width: 800px; margin: 0 auto; }}
    h1 {{ font-size: 1.5rem; border-bottom: 1px solid #e1e4e8; padding-bottom: 8px; color: #0366d6; }}
    h2 {{ font-size: 1.25rem; margin-top: 24px; color: #24292e; }}
    .box {{ background-color: #f6f8fa; border: 1px solid #d1d5da; padding: 16px; border-radius: 6px; margin: 16px 0; font-size: 0.9rem; }}
    ul {{ padding-left: 20px; }}
    li {{ margin-bottom: 8px; }}
    footer {{ margin-top: 40px; font-size: 0.8rem; color: #6a737d; text-align: center; border-top: 1px solid #e1e4e8; padding-top: 16px; }}
</style>
</head>
<body>
<h1>Privacy Notice</h1>

<div class="box">
    <strong>GDPR Compliance Note:</strong> This is a generated privacy notice in accordance with Art. 12-14 GDPR. 
    The original source file was not accessible at: <code>{os.path.basename(policy_content)}</code>.
</div>

<h2>1. Data Controller</h2>
<p>The entity responsible for processing your data (the "Controller") is the developer. For inquiries, please contact us via the application's support channel.</p>

<h2>2. Purpose and Legal Basis (Art. 6 GDPR)</h2>
<p>We process your personal data based on the following legal grounds:</p>
<ul>
    <li><strong>Performance of a Contract:</strong> To provide the core functionalities of the app.</li>
    <li><strong>Legitimate Interests:</strong> For analytics, debugging, and improving user experience.</li>
    <li><strong>Consent:</strong> Where you have explicitly granted permission (e.g., for optional features).</li>
</ul>

<h2>3. Your Rights (Art. 15-21 GDPR)</h2>
<p>As a data subject, you have the following rights under the GDPR:</p>
<ul>
    <li><strong>Right of Access:</strong> Obtain a copy of your stored data.</li>
    <li><strong>Right to Rectification:</strong> Request correction of inaccurate data.</li>
    <li><strong>Right to Erasure ("Right to be Forgotten"):</strong> Request deletion of your data.</li>
    <li><strong>Right to Restrict Processing:</strong> Limit how we use your data.</li>
    <li><strong>Right to Data Portability:</strong> Receive your data in a structured, machine-readable format.</li>
</ul>

<h2>4. Data Retention and Security</h2>
<p>Personal data is stored only as long as necessary for the purposes mentioned above. We implement technical and organizational measures to protect your data against unauthorized access.</p>

<footer>
    <p>Generated on: 2026-04-05 | GDPR Compliant Template v1.0</p>
    <p>Reference: {policy_content}</p>
</footer>
</body>
</html>
"""

# 2) Project structure detection
def _find_launcher_activity(copied_root: str) -> str | None:
    """Extract the LAUNCHER activity class name from AndroidManifest.xml"""
    manifest_path = os.path.join(copied_root, "src", "main", "AndroidManifest.xml")
    if not os.path.exists(manifest_path):
        return None

    with open(manifest_path, "r", encoding="utf-8") as f:
        manifest = f.read()

    pattern = re.compile(
        r'<activity[^>]*android:name="([^"]+)"[^>]*>.*?'
        r'<action android:name="android.intent.action.MAIN"',
        re.DOTALL
    )
    match = pattern.search(manifest)
    if match:
        full_name = match.group(1)  
        return full_name.split(".")[-1]  
    return None

def _detect_project_type(copied_module_root: str) -> str:
    """
    return: "kmp" | "kotlin" | "java"
    """
    src_main = os.path.join(copied_module_root, "src")

    # KMP: check whether the androidMain, commonMain, or iosMain directory exists
    for dirpath, dirnames, _ in os.walk(src_main):
        for d in dirnames:
            if d in ("androidMain", "commonMain", "iosMain"):
                return "kmp"
        break  

    # Standard Android: check whether the kotlin/ directory exists
    kotlin_dir = os.path.join(copied_module_root, "src", "main", "kotlin")
    java_dir   = os.path.join(copied_module_root, "src", "main", "java")

    if os.path.exists(kotlin_dir):
        for _, _, files in os.walk(kotlin_dir):
            if any(f.endswith(".kt") for f in files):
                return "kotlin"

    if os.path.exists(java_dir):
        for _, _, files in os.walk(java_dir):
            if any(f.endswith(".java") for f in files):
                return "java"
            if any(f.endswith(".kt") for f in files):
                return "kotlin"

    return "kotlin"  # Default to Kotlin if the language cannot be determined

def _resolve_java_output_dir(copied_policy_root: str, copied_module_root: str) -> tuple[str, str]:
    """
    Returns the correct Java source directory and package name when
    copied_policy_root is a path where Java files cannot be placed, such as under res/.

    return: (server_dir, package_name)
    """
    normalized = copied_policy_root.replace("\\", "/")

    is_resource_dir = "/res/" in normalized or normalized.endswith("/res")

    if not is_resource_dir:
        package_name = _extract_package_from_path(copied_policy_root) or "com.example.app"
        return os.path.dirname(copied_policy_root), package_name

    print(f"[WARN] copied_policy_root is under res/. Searching for a Java source directory: {copied_policy_root}")

    src_main = os.path.join(copied_module_root, "src", "main")
    package_name = None
    best_dir = None

    # Priority 1: Extract the package name and directory from existing .java/.kt files
    for base in ["java", "kotlin"]:
        base_dir = os.path.join(src_main, base)
        if not os.path.exists(base_dir):
            continue
        for root, dirs, files in os.walk(base_dir):
            dirs[:] = [d for d in dirs if d not in ("build", ".gradle")]
            for fname in files:
                if not (fname.endswith(".java") or fname.endswith(".kt")):
                    continue
                fpath = os.path.join(root, fname)
                pkg = _extract_package_from_path(fpath)
                if pkg:
                    package_name = pkg
                    best_dir = root
                    break
            if package_name:
                break
        if package_name:
            break

    # Priority 2: Extract the package name from AndroidManifest.xml and construct the path directly
    if not package_name:
        manifest_path = os.path.join(src_main, "AndroidManifest.xml")
        if os.path.exists(manifest_path):
            with open(manifest_path, "r", encoding="utf-8") as f:
                manifest = f.read()
            match = re.search(r'package="([^"]+)"', manifest)
            if match:
                package_name = match.group(1)
                # Convert package name to path (org.foo.bar → org/foo/bar)
                pkg_path = package_name.replace(".", os.sep)
                best_dir = os.path.join(src_main, "java", pkg_path)
                os.makedirs(best_dir, exist_ok=True)
                print(f"[OK] Package name extracted from Manifest, directory created: {best_dir}")

    # Priority 3: Fallback
    if not package_name:
        package_name = "com.example.app"
        best_dir = os.path.join(src_main, "java")
        os.makedirs(best_dir, exist_ok=True)
        print(f"[WARN] Failed to extract package name, using fallback path: {best_dir}", file=sys.stderr)

    return best_dir, package_name

def _extract_package_from_path(file_path: str) -> str | None:
    """
    Converts the directory structure after src/main/java or src/main/kotlin 
    in a file path into a package name
    
    ex) app/src/main/java/com/nutomic/sync/Foo.java → com.nutomic.sync
        app/src/main/kotlin/org/cis_india/wsreader/Foo.kt → org.cis_india.wsreader
    """
    normalized = file_path.replace("\\", "/")

    # Split based on src/main/java or src/main/kotlin
    for base in ["src/main/java", "src/main/kotlin"]:
        if base in normalized:
            after = normalized.split(base)[-1]  
            pkg_path = after.rsplit("/", 1)[0]   
            pkg_path = pkg_path.strip("/")        
            if pkg_path:
                return pkg_path.replace("/", ".")  

    return None

# 3) Build and configuration injection
def _inject_nanohttpd_dependency(copied_root: str, copied_module_root: str):
    dep_groovy = "    implementation 'org.nanohttpd:nanohttpd:2.3.1'"
    dep_kotlin  = '    implementation("org.nanohttpd:nanohttpd:2.3.1")'

    # Build the list of target modules
    target_modules = [copied_module_root]
    
    module_name = os.path.basename(os.path.normpath(copied_module_root))    # shared
    if module_name in KMP_SHARED_NAMES:
        for candidate in ANDROID_APP_CANDIDATES:
            android_module = os.path.join(copied_root, candidate)
            if os.path.isdir(android_module):
                target_modules.append(android_module)
                break

    # Attempt to inject the dependency into each module
    for module_root in target_modules:
        injected = False
        for gradle_name, dep_line in [
            ("build.gradle",     dep_groovy),
            ("build.gradle.kts", dep_kotlin),
        ]:
            gradle_path = os.path.join(module_root, gradle_name)
            if not os.path.exists(gradle_path):
                continue
            with open(gradle_path, "r", encoding="utf-8") as f:
                content = f.read()
            if "nanohttpd" in content:
                print(f"[SKIP] NanoHTTPD already exists: {gradle_path}")
                injected = True
                break

            # KMP shared module: inject into the androidMain.dependencies block
            if "androidMain.dependencies" in content:
                target = "androidMain.dependencies {"
                if target in content:
                    content = content.replace(
                        target,
                        f"{target}\n{dep_line}",
                        1  # count=1: replace only the first occurrence
                    )
                    with open(gradle_path, "w", encoding="utf-8") as f:
                        f.write(content)
                    print(f"[OK] NanoHTTPD dependency injected (KMP androidMain) → {gradle_path}")
                else:
                    print(f"[WARN] androidMain.dependencies block not found: {gradle_path}", file=sys.stderr)
                injected = True
                break

            # Standard Android module: inject into the top-level dependencies block
            if "dependencies {" in content:
                content = content.replace(
                    "dependencies {",
                    f"dependencies {{\n{dep_line}",
                    1  # count=1: replace only the first occurrence
                )
                with open(gradle_path, "w", encoding="utf-8") as f:
                    f.write(content)
                print(f"[OK] NanoHTTPD dependency injected → {gradle_path}")
                injected = True
                break
        if not injected:
            print(f"[WARN] build.gradle file not found: {module_root}", file=sys.stderr)

def _inject_network_security_config(copied_root: str, copied_module_root: str):
    module_name = os.path.basename(os.path.normpath(copied_module_root))

    # Determine the androidApp module path
    if module_name in KMP_SHARED_NAMES:
        android_module_root = None
        for candidate in ANDROID_APP_CANDIDATES:
            candidate_path = os.path.join(copied_root, candidate)
            if os.path.isdir(candidate_path):
                android_module_root = candidate_path
                break
        if android_module_root is None:
            print("[WARN] Android app module not found", file=sys.stderr)
            return
    else:
        android_module_root = copied_module_root

    res_xml_dir = os.path.join(android_module_root, "src", "main", "res", "xml")
    os.makedirs(res_xml_dir, exist_ok=True)
    config_path = os.path.join(res_xml_dir, "network_security_config.xml")

    # Load the existing file or create a new one
    if os.path.exists(config_path):
        parser = etree.XMLParser(remove_blank_text=False)
        tree = etree.parse(config_path, parser)
        root = tree.getroot()
    else:
        root = etree.Element("network-security-config")
        tree = etree.ElementTree(root)

    # Find a domain-config with cleartextTrafficPermitted="true"
    domain_config = None
    for dc in root.findall("domain-config"):
        if dc.get("cleartextTrafficPermitted") == "true":
            domain_config = dc
            break

    # Create one if it does not exist
    if domain_config is None:
        domain_config = etree.SubElement(
            root,
            "domain-config",
            {"cleartextTrafficPermitted": "true"}
        )

    existing = {
        (d.text or "").strip()
        for d in domain_config.findall("domain")
    }

    for host in ["127.0.0.1", "localhost"]:
        if host not in existing:
            d = etree.SubElement(
                domain_config,
                "domain",
                {"includeSubdomains": "false"}
            )
            d.text = host
            d.tail = "\n\n        "

    tree.write(config_path, encoding="utf-8", xml_declaration=True, pretty_print=True)
    print(f"[OK] network_security_config.xml processed → {config_path}")

    # Modify AndroidManifest.xml
    manifest_path = os.path.join(android_module_root, "src", "main", "AndroidManifest.xml")
    if os.path.exists(manifest_path):
        with open(manifest_path, "r", encoding="utf-8") as f:
            manifest = f.read()

        modified = False

        # 1. Add INTERNET permission
        if 'android.permission.INTERNET' not in manifest:
            manifest = manifest.replace(
                "<manifest",
                '<manifest\n    xmlns:android="http://schemas.android.com/apk/res/android"',
                1
            ) if 'xmlns:android=' not in manifest else manifest

            manifest = manifest.replace(
                "<application",
                '    <uses-permission android:name="android.permission.INTERNET"/>\n\n<application',
                1
            )

            modified = True
            print("[OK] INTERNET permission added")
            
        # 2. Add networkSecurityConfig
        if "networkSecurityConfig" not in manifest:
            manifest = manifest.replace(
                "<application",
                '<application\n        android:networkSecurityConfig="@xml/network_security_config"',
                1
            )

            modified = True
            print("[OK] networkSecurityConfig injected")

        if modified:
            with open(manifest_path, "w", encoding="utf-8") as f:
                f.write(manifest)
            print(f"[OK] AndroidManifest.xml modified → {manifest_path}")

def _inject_proguard_rules(copied_module_root: str, package_name: str):
    """
    1. Add NanoHTTPD and injected class keep rules to proguard-rules.pro
    2. Check whether proguard-rules.pro is referenced in build.gradle
    """
    proguard_path = os.path.join(copied_module_root, "proguard-rules.pro")

    rules = f"""
# [INJECTED] NanoHTTPD keep rules
-keep class fi.iki.elonen.** {{ *; }}
-dontwarn fi.iki.elonen.**

# [INJECTED] Keep the injected server class
-keep class {package_name}.PrivacyPolicyServer {{ *; }}
-keep class {package_name}.PrivacyPolicyServer$* {{ *; }}

# [INJECTED] Preserve strings used for loading assets
-keepclassmembers class {package_name}.PrivacyPolicyServer {{
    public *;
}}
"""

    # 1. Add rules to proguard-rules.pro
    if os.path.exists(proguard_path):
        with open(proguard_path, "r", encoding="utf-8") as f:
            existing = f.read()
        if "fi.iki.elonen" not in existing:
            with open(proguard_path, "a", encoding="utf-8") as f:
                f.write(rules)
            print(f"[OK] ProGuard keep rules added → {proguard_path}")
        else:
            print(f"[SKIP] ProGuard rules already exist: {proguard_path}")
    else:
        with open(proguard_path, "w", encoding="utf-8") as f:
            f.write(rules)
        print(f"[OK] proguard-rules.pro created → {proguard_path}")

    # 2. Check and add proguard-rules.pro reference in build.gradle
    for gradle_name in ["build.gradle", "build.gradle.kts"]:
        gradle_path = os.path.join(copied_module_root, gradle_name)
        if not os.path.exists(gradle_path):
            continue

        with open(gradle_path, "r", encoding="utf-8") as f:
            content = f.read()

        if "proguard-rules.pro" in content:
            print(f"[SKIP] proguard-rules.pro is already referenced: {gradle_path}")
            return

        release_pattern = re.compile(r"(release\s*\{)", re.DOTALL)
        if release_pattern.search(content):
            proguard_line = (
                "\n            proguardFiles getDefaultProguardFile('proguard-android-optimize.txt'),"
                " 'proguard-rules.pro'"
            )
            patched = release_pattern.sub(
                r"\1" + proguard_line,
                content,
                count=1
            )
            with open(gradle_path, "w", encoding="utf-8") as f:
                f.write(patched)
            print(f"[OK] proguardFiles configuration added  → {gradle_path}")
        return

    print("[WARN] build.gradle not found", file=sys.stderr)

# 4) Server class generation and injection
def _build_server_code_kt(package_name: str) -> str:
    return f"""\
package {package_name}

import android.content.Context
import fi.iki.elonen.NanoHTTPD
import java.io.IOException
import java.io.InputStream

class PrivacyPolicyServer(context: Context) : NanoHTTPD(PORT) {{

    private val context: Context = context.applicationContext

    override fun serve(session: IHTTPSession): Response {{
        return try {{
            val inputStream: InputStream = context.assets.open("injected_privacy.html")
            newChunkedResponse(Response.Status.OK, "text/html; charset=utf-8", inputStream)
        }} catch (e: IOException) {{
            newFixedLengthResponse(
                Response.Status.NOT_FOUND, "text/plain", "Privacy policy not found"
            )
        }}
    }}

    fun startServer() {{
        try {{
            start(SOCKET_READ_TIMEOUT, false)
        }} catch (e: IOException) {{
            e.printStackTrace()
        }}
    }}

    fun stopServer() {{
        stop()
    }}

    companion object {{
        private const val PORT = 8765
    }}
}}
"""

def _build_server_code_java(package_name: str) -> str:
    return f"""\
package {package_name};

import android.content.Context;
import java.io.IOException;
import java.io.InputStream;
import fi.iki.elonen.NanoHTTPD;

public class PrivacyPolicyServer extends NanoHTTPD {{

    private static final int PORT = 8765;
    private final Context context;

    public PrivacyPolicyServer(Context context) {{
        super(PORT);
        this.context = context.getApplicationContext();
    }}

    @Override
    public Response serve(IHTTPSession session) {{
        try {{
            InputStream is = context.getAssets().open("injected_privacy.html");
            return newChunkedResponse(Response.Status.OK, "text/html; charset=utf-8", is);
        }} catch (IOException e) {{
            return newFixedLengthResponse(
                Response.Status.NOT_FOUND, "text/plain", "Privacy policy not found"
            );
        }}
    }}

    public void startServer() {{
        try {{
            start(NanoHTTPD.SOCKET_READ_TIMEOUT, false);
        }} catch (IOException e) {{
            e.printStackTrace();
        }}
    }}

    public void stopServer() {{
        stop();
    }}
}}
"""

def _inject_server_class(copied_policy_root: str, copied_module_root: str) -> str:
    # Validate the path and determine the correct output directory
    server_dir, package_name = _resolve_java_output_dir(copied_policy_root, copied_module_root)

    # Detect the project type
    project_type = _detect_project_type(copied_module_root)
    is_kotlin = project_type in ("kotlin", "kmp")

    if project_type == "kmp":
        android_main = os.path.join(copied_module_root, "src", "androidMain", "kotlin")
        if os.path.exists(android_main):
            pkg_path = package_name.replace(".", os.sep)
            server_dir = os.path.join(android_main, pkg_path)
            os.makedirs(server_dir, exist_ok=True)
            print(f"[INFO] KMP structure detected → generating under androidMain/kotlin: {server_dir}")
        else:
            print(f"[WARN] KMP detected, but androidMain/kotlin directory not found → using the default path")

    ext = ".kt" if is_kotlin else ".java"
    server_path = os.path.join(server_dir, f"PrivacyPolicyServer{ext}")

    if os.path.exists(server_path):
        print(f"[SKIP] PrivacyPolicyServer{ext} already exists: {server_path}")
        return server_path

    server_code = (
        _build_server_code_kt(package_name)
        if is_kotlin
        else _build_server_code_java(package_name)
    )

    with open(server_path, "w", encoding="utf-8") as f:
        f.write(server_code)
    print(f"[OK] PrivacyPolicyServer{ext} created ({project_type}) → {server_path}")

    return server_path

def _inject_server_start(copied_root: str, package_name: str):
    import_kt   = f"import {package_name}.PrivacyPolicyServer"
    import_java = f"import {package_name}.PrivacyPolicyServer;"

    start_code_kt = (
        "\n        // [INJECTED] Start privacy policy local server\n"
        "        PrivacyPolicyServer(this).startServer()\n"
    )
    start_code_java = (
        "\n        // [INJECTED] Start privacy policy local server\n"
        "        new PrivacyPolicyServer(this).startServer();\n"
    )

    super_oncreate_pattern = re.compile(r"(super\.onCreate\([^)]*\);?)")

    launcher_activity = _find_launcher_activity(copied_root) or "MainActivity"
    print(f"[COPIED+] {copied_root}")

    for root, dirs, files in os.walk(copied_root):

        dirs[:] = [d for d in dirs if d not in ("build", ".gradle", ".idea", "generated")]

        for fname in files:
            is_kotlin = fname.endswith(".kt")
            is_java   = fname.endswith(".java")
            if not (is_kotlin or is_java):
                continue

            fpath = os.path.join(root, fname)
            #print(f"[FPATH] {fpath}")
            with open(fpath, "r", encoding="utf-8") as f:
                src = f.read()

            is_application = "extends Application" in src or ": Application()" in src
            
            is_launcher    = launcher_activity in fname and "onCreate" in src
            is_target      = is_application or is_launcher

            if not is_target:
                continue

            if "PrivacyPolicyServer" in src:
                print(f"[SKIP] Server startup code already exists: {fpath}")
                return

            # Inject the import statement
            imp = import_kt if is_kotlin else import_java
            if imp not in src:
                last_import_pos = 0
                for m in re.finditer(r"^import .+$", src, re.MULTILINE):
                    last_import_pos = m.end()
                if last_import_pos:
                    src = src[:last_import_pos] + f"\n{imp}" + src[last_import_pos:]

            # Inject the server startup code after super.onCreate(...)
            match = super_oncreate_pattern.search(src)
            if not match:
                print(f"[WARN] Could not find super.onCreate(): {fpath}", file=sys.stderr)
                continue

            start_code = start_code_kt if is_kotlin else start_code_java
            patched = src[:match.end()] + start_code + src[match.end():]

            with open(fpath, "w", encoding="utf-8") as f:
                f.write(patched)
            print(f"[OK] Server startup code injected → {fpath}")
            return

    print("[WARN] Could not find onCreate() in Application/MainActivity", file=sys.stderr)

