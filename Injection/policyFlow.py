import os
import re


PROJECT_ROOT = ""                                   # Project path to scan (set in run_scan)

KEYWORDS = ["privacy", "policy", "gdpr"]            # Detection keywords
SKIP_DIRS = ["build", ".git", ".gradle", ".idea"]   # Directories to exclude from scanning


# Result storage structure
results = {
    "xml_intents": [],   # XML-based entry points
    "activities": [],    # Activity-related results
    "file_loads": [],    # HTML loading code
    "gradle": [],        # Gradle processing
    "docs": []           # Document files
}


# -----------------------------------------
# File scanning and preprocessing functions
# ----------------------------------------- 
def should_skip_dir(root):
    parts = root.split(os.path.sep)
    return any(d in parts for d in SKIP_DIRS)

def is_allowed_path(root, file):
    path = os.path.join(root, file).replace("\\", "/")

    if not file.endswith((
        ".java",
        ".kt",
        ".xml",
        ".gradle",
        ".gradle.kts",
        ".kts",
        ".md",
        ".html"
    )):
        return False

    skip_keywords = [
        "/build/",
        "/generated/",
        "/intermediates/",
        "/externalNativeBuild/",
        "/.gradle/",
        "/.kotlin/",
        "/node_modules/",
    ]
    if any(k in path for k in skip_keywords):
        return False

    if file.endswith((".gradle", ".gradle.kts", ".kts")):
        return True

    # Allow all files outside the app directory
    if "/app/" not in path:
        return True

    # Allow only actual source sets inside the app directory
    allowed_keywords = [
        "/src/main/",
        "/src/commonMain/",
        "/src/androidMain/",
        "/src/iosMain/",
    ]

    return any(k in path for k in allowed_keywords)

def walk_files():
    for root, dirs, files in os.walk(PROJECT_ROOT):
        root_norm = root.replace("\\", "/")

        # Exclude values-* folders -> check only the default values/ directory
        if "/values-" in root_norm:
            continue

        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]

        if should_skip_dir(root):
            #print("[SKIP DIR]", root)
            continue

        for f in files:
            if not is_allowed_path(root, f):
                continue

            yield root, f

def read_file(path):
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            return f.read()
    except:
        return ""

def is_excluded_line(content, index):
    """Filter import / package lines"""
    line_start = content.rfind("\n", 0, index) + 1
    line_end = content.find("\n", index)

    if line_end == -1:
        line_end = len(content)

    line = content[line_start:line_end].strip()

    return (
        line.startswith("import ") or
        line.startswith("package ")
    )

def remove_comments_safe(content):
    # 1. Extract strings first (", ', """, etc.)
    string_pattern = r'(\".*?\"|\'.*?\')'
    strings = []

    def save_string(m):
        strings.append(m.group())
        return f"__STR{len(strings)-1}__"

    content_tmp = re.sub(string_pattern, save_string, content, flags=re.DOTALL)

    # 2. Remove comments
    comment_pattern = r'(//.*?$|/\*.*?\*/)'
    content_tmp = re.sub(
        comment_pattern,
        lambda m: ' ' * len(m.group()),
        content_tmp,
        flags=re.MULTILINE | re.DOTALL
    )

    # 3. Restore strings
    def restore_string(m):
        idx = int(m.group(1))
        return strings[idx]

    content_clean = re.sub(r'__STR(\d+)__', restore_string, content_tmp)

    return content_clean


# -----------------------------------------
# Code parsing and extraction functions
# ----------------------------------------- 
def build_global_var_map():
    var_map = {}

    for root, f in walk_files():
        if not f.endswith((".java", ".kt")):
            continue

        path = os.path.join(root, f)
        content = read_file(path)

        class_name = extract_class_name(content)

        for m in re.finditer(
            r'\bString\s+(\w+)\s*=\s*["\'](.*?)["\']',
            content
        ):
            var_name = m.group(1)
            value = m.group(2)

            key = f"{class_name}.{var_name}"
            var_map[key] = {
                "value": value,
                "path": path
            }

    return var_map

def build_local_var_map(content):
    var_map = {}

    # Java local/field variables
    pattern_java = r'\b(?:String|Uri|URL|CharSequence)\s+(\w+)\s*=\s*"([^"]*)"'
    for m in re.finditer(pattern_java, content):
        name, value = m.group(1), m.group(2)
        if name not in var_map:         # Prioritize the first declaration
            var_map[name] = {
                "value": value,
                "path": None,   
                "index": m.start()
            }

    # Kotlin val/var 
    pattern_kt = r'\b(?:val|var)\s+(\w+)\s*(?::\s*[\w<>?,\s]+)?\s*=\s*"([^"]*)"'
    for m in re.finditer(pattern_kt, content):
        name, value = m.group(1), m.group(2)
        if name not in var_map:
            var_map[name] = {
                "value": value,
                "path": None,
                "index": m.start()
            }

    return var_map
 
def extract_snippet_index(content, index, context_lines=5):
    """
    Extract N lines above and below the given index containing a keyword
    """
    lines = content.splitlines(keepends=True)
    current_pos = 0

    for i, line in enumerate(lines):
        line_len = len(line)
        
        if current_pos <= index < current_pos + line_len:
            start = max(0, i - context_lines)
            end = min(len(lines), i + context_lines + 1)
            return "".join(lines[start:end]).strip()

        current_pos += line_len

    return ""

def extract_class_name(content):
    # Java / Kotlin class
    m = re.search(r'\bclass\s+(\w+)', content)
    if m:
        return m.group(1)

    # Kotlin object 
    m = re.search(r'\bobject\s+(\w+)', content)
    if m:
        return m.group(1)

    return "Unknown"

def extract_blocks(content):
    blocks = []
    pattern = re.finditer(r'(tasks\.register\s*\(|task\s+\w+\s*\{)', content)

    for m in pattern:
        start = m.start()
        brace_count = 0
        i = content.find('{', start)

        if i == -1:
            continue

        for j in range(i, len(content)):
            if content[j] == '{':
                brace_count += 1
            elif content[j] == '}':
                brace_count -= 1
                if brace_count == 0:
                    blocks.append(content[start:j+1])
                    break

    return blocks

def extract_args(content, start_idx):
    """
    Extract the content from the '(' position to the matching ')'
    """
    stack = 0
    i = start_idx
    length = len(content)

    args = []
    in_string = False
    string_char = None
    escape = False

    while i < length:
        c = content[i]

        # String handling
        if in_string:
            args.append(c)
            if escape:
                escape = False
            elif c == '\\':
                escape = True
            elif c == string_char:
                in_string = False
            i += 1
            continue

        # String start
        if c in ('"', "'"):
            in_string = True
            string_char = c
            args.append(c)
            i += 1
            continue

        # Parenthesis handling
        if c == '(':
            stack += 1
            if stack > 1:
                args.append(c)

        elif c == ')':
            stack -= 1
            if stack == 0:
                break
            args.append(c)

        else:
            if stack >= 1:
                args.append(c)

        i += 1

    return ''.join(args)

def split_args(arg_str):
    args = []
    current = []
    stack = 0
    in_string = False
    string_char = None
    escape = False

    for c in arg_str:
        if in_string:
            current.append(c)
            if escape:
                escape = False
            elif c == '\\':
                escape = True
            elif c == string_char:
                in_string = False
            continue

        if c in ('"', "'"):
            in_string = True
            string_char = c
            current.append(c)
            continue

        if c == '(':
            stack += 1
        elif c == ')':
            stack -= 1

        if c == ',' and stack == 0:
            args.append(''.join(current).strip())
            current = []
        else:
            current.append(c)

    if current:
        args.append(''.join(current).strip())

    return args


# -----------------------------------------
# Software artifact analysis and processing functions
# ----------------------------------------- 
def is_string_resource_file(content):
    return bool(
        re.search(r'<resources', content) and
        re.search(r'<string\s', content)
    )

def process_strings_xml_and_refs_layout(xml_path, xml_content, string_names, layout_path, layout_content, seen):
    """
    Process strings.xml and layout @string references
    """
    for name in string_names:
        pattern = rf'<string[^>]*name="{name}"[^>]*>(.*?)</string>'
        for m in re.finditer(pattern, xml_content, re.DOTALL):
            block = m.group(0)
            index = m.start()
            block_lower = block.lower()
            matched_keywords = [k for k in KEYWORDS if k.lower() in block_lower]
            if not matched_keywords:
                continue

           # strings.xml
            key_xml = (xml_path, name, index)
            if key_xml not in seen:
                seen.add(key_xml)
                results["docs"].append({
                    "path": xml_path,
                    "reason": f"String '{name}' contains keywords {matched_keywords}",
                    "snippet": block
                })

            # layout
            for lm in re.finditer(rf'@string/{name}', layout_content):
                layout_index = lm.start()
                key_layout = (layout_path, name, layout_index)
                if key_layout in seen:
                    continue
                seen.add(key_layout)
                results["docs"].append({
                    "path": layout_path,
                    "reason": f"Layout uses @string '{name}' containing keywords {matched_keywords}",
                    "snippet": extract_snippet_index(layout_content, layout_index)
                })

def process_strings_xml_and_refs_code(xml_path, xml_content, string_names, code_path, seen):
    """
    Process strings.xml and R.string references in code files
    """
    for name in string_names:
        pattern = rf'<string[^>]*name="{name}"[^>]*>(.*?)</string>'
        for m in re.finditer(pattern, xml_content, re.DOTALL):
            block = m.group(0)
            index = m.start()
            block_lower = block.lower()
            matched_keywords = [k for k in KEYWORDS if k.lower() in block_lower]
            if not matched_keywords:
                continue

            # strings.xml 
            key_xml = (xml_path, name, index)
            if key_xml not in seen:
                seen.add(key_xml)
                results["docs"].append({
                    "path": xml_path,
                    "reason": f"String '{name}' contains keywords {matched_keywords}",
                    "snippet": block
                })

            # Code
            code_content = read_file(code_path)
            for cm in re.finditer(rf'\bR\.string\.{name}\b', code_content):
                code_index = cm.start()
                key_code = (code_path, name, code_index)
                if key_code in seen:
                    continue
                seen.add(key_code)
                results["docs"].append({
                    "path": code_path,
                    "reason": f"Code references R.string.{name} containing keywords {matched_keywords}",
                    "snippet": extract_snippet_index(code_content, code_index)
                })


# -----------------------------------------
# Artifact-specific detection functions
# ----------------------------------------- 
# 1) XML-related
def scan_xml_intents():
    """
    Detect privacy-related entry points in XML
    - Intent-based Activity navigation
    - Menu/preference item-based UI entry points
    """
    for root, f in walk_files():
        if not f.endswith(".xml"):
            continue

        path = os.path.join(root, f)
        content = read_file(path)

        # Locate intents, items, and keywords
        intent_matches = list(re.finditer(r'<intent[^>]*>', content, re.IGNORECASE))
        item_matches = list(re.finditer(r'<item[^>]*>', content, re.IGNORECASE))
        matched_keywords = []
        for k in KEYWORDS:
            for m in re.finditer(re.escape(k), content, re.IGNORECASE):
                matched_keywords.append((k, m.start()))

        # Store results (deduplication + keyword aggregation)
        intent_map = {}
        item_map = {}

        # Consider intents/items that are too far apart based on distance as unrelated code
        DIST = 200

        for k, k_index in matched_keywords:

            # Check whether it is near an intent
            for im in intent_matches:
                if abs(im.start() - k_index) < DIST: 

                    key = (path, im.start())

                    if key not in intent_map:
                        intent_map[key] = {
                            "keywords": set(),
                            "index": k_index
                        }
                    intent_map[key]["keywords"].add(k)
            # Check whether it is near an item
            for im in item_matches:
                if abs(im.start() - k_index) < DIST:
                    key = (path, im.start())

                    if key not in item_map:
                        item_map[key] = {
                            "keywords": set(),
                            "index": k_index
                        }
                    item_map[key]["keywords"].add(k)

        for (path_key, pos), data in intent_map.items():
            results["xml_intents"].append({
                "path": path_key,
                "reason": f"Intent near keywords {list(data['keywords'])}",
                "snippet": extract_snippet_index(content, data["index"])
            })
        for (path_key, pos), data in item_map.items():
            results["xml_intents"].append({
                "path": path_key,
                "reason": f"Menu/Preference near keywords {list(data['keywords'])}",
                "snippet": extract_snippet_index(content, data["index"])
            })

def scan_layout_strings():
    """
    Detect string-based privacy expressions in XML
    """
    for root, f in walk_files():
        if f.endswith(".xml"):
            path = os.path.join(root, f)
            content = read_file(path)
            content_lower = content.lower()

            if not any(k in content_lower for k in KEYWORDS):
                continue

            matches = re.finditer(r'@string/[\w_]+', content)

            for m in matches:
                index = m.start()
                match_str = m.group()

                if not any(k in match_str.lower() for k in KEYWORDS):
                    continue

                results["docs"].append({
                    "path": path,
                    "reason": f"XML string reference '{match_str}' contains keyword",
                    "snippet": extract_snippet_index(content, index)
                })

def scan_string_references_layout():
    """
    Trace references from layouts to strings.xml
    """
    layout_to_strings = {}
    layout_contents = {}

    seen = set()

    # Collect @string references from layouts
    for root, f in walk_files():
        if f.endswith(".xml"):
            path = os.path.join(root, f)
            content = read_file(path)

            matches = list(re.finditer(r'@string/(\w+)', content))

            if matches:
                layout_to_strings[path] = set(m.group(1) for m in matches)
                layout_contents[path] = content

    # Analyze strings.xml
    for root, f in walk_files():
        if not f.endswith(".xml"):
            continue
        path = os.path.join(root, f)
        content = read_file(path)

        if not is_string_resource_file(content):
            continue

        for layout_path, string_names in layout_to_strings.items():
            process_strings_xml_and_refs_layout(
                path, content, string_names, layout_path,
                layout_contents[layout_path], seen
            )

def scan_string_references_code():
    """
    Trace references from .kt/.java files to strings.xml
    """
    code_to_strings = {}

    seen = set()

    # Collect R.string.xxx references from code
    for root, f in walk_files():
        if f.endswith((".java", ".kt")):
            path = os.path.join(root, f)
            content = read_file(path)

            matches = list(re.finditer(r'(?:R|Res)\.string\.(\w+)', content))

            if matches:
                code_to_strings[path] = set(m.group(1) for m in matches)

    # Analyze strings.xml
    for root, f in walk_files():
        if not f.endswith(".xml"):
            continue
        path = os.path.join(root, f)
        content = read_file(path)
        if not is_string_resource_file(content):
            continue

        for code_path, string_names in code_to_strings.items():
            process_strings_xml_and_refs_code(
                path, content, string_names, code_path, seen
            )

# 2) Activity-related
def scan_activities():
    """
    Detect privacy-related Activity classes based on class names
    """
    for root, f in walk_files():
        if f.endswith((".java", ".kt")):
            path = os.path.join(root, f)
            content = read_file(path)

            pattern = (
                r'(class|object|data\s+class)\s+(\w*(?:'
                + '|'.join(KEYWORDS) +
                r')\w*)'
            )

            matches = re.finditer(pattern, content, re.IGNORECASE)

            for m in matches:
                class_name = m.group(2)    
                index = m.start(2)         

                results["activities"].append({
                    "path": path,
                    "reason": f"Class/Object '{class_name}' contains privacy-related keyword",
                    "snippet": extract_snippet_index(content, index)
                })

def scan_activity_navigation():
    """
    Detect privacy-related screen navigation code (Intent-based)
    """
    for root, f in walk_files():
        if not f.endswith((".java", ".kt")):
            continue

        path = os.path.join(root, f)
        content = read_file(path)
        content_lower = content.lower()

        # Check whether Activity A contains privacy-related code
        if any(k in content_lower for k in ["legal", "privacy"]):

            # Extract Activity B launched via Intent
            matches = re.finditer(
                r'new\s+Intent\s*\(.*?,\s*(\w+)\.class',
                content
            )

            for m in matches:
                target = m.group(1)
                index = m.start()

                # Find the Activity B file
                for root2, f2 in walk_files():
                    if f2.endswith((".java", ".kt")) and target in f2:

                        b_path = os.path.join(root2, f2)
                        b_content = read_file(b_path)
                        b_lower = b_content.lower()

                        # If Activity B is privacy-related
                        if any(k in b_lower for k in ["legal", "privacy"]):
                            # Store the path of Activity A
                            results["activities"].append({
                                "path": path,  
                                "reason": f"Navigated to privacy-related Activity ({b_path})",
                                "snippet": "\t(Activity Navigation)"  # extract_snippet_index(content, index)
                            })

                            # Store the path of Activity B
                            results["activities"].append({
                                "path": b_path,  
                                "reason": f"Navigated from privacy-related Activity ({path})",
                                "snippet": "\t(Activity Navigation)"  
                            })

def scan_variable_keywords():
    """
    Detect privacy-related keywords in variable values, function parameters, and identifiers
    """
    seen = set()

    for root, f in walk_files():
        if f.endswith((".kt", ".java")):
            path = os.path.join(root, f)
            content = read_file(path)

            is_java = f.endswith(".java") 

            # Java-specific patterns 
            if is_java:
                # String url = "...";  
                pattern_java = r'\b(?:String|Uri|URL|CharSequence)\s+(\w+)\s*=\s*"([^"]*)"'
                for m in re.finditer(pattern_java, content, re.IGNORECASE):
                    var_name  = m.group(1)
                    var_value = m.group(2)
                    index     = m.start()

                    matched_keywords = [k for k in KEYWORDS if k.lower() in var_value.lower()]
                    if not matched_keywords:
                        continue

                    key = (path, var_name, index)
                    if key in seen:
                        continue
                    seen.add(key)

                    results["activities"].append({
                        "path": path,
                        "reason": f"Java String '{var_name}' contains keywords {matched_keywords}",
                        "snippet": extract_snippet_index(content, index)
                    })
                continue

            # Case 1. val/var variable declarations
            # ex) val pp = "Privacy Policy 내용"
            pattern_1 = re.compile(
                r'\b(?:override\s+|private\s+|public\s+|internal\s+|protected\s+|const\s+)*(val|var)\s+(\w+)\s*(?::\s*[^=]+)?\s*=\s*(?:"""(.*?)"""|\'\'\'(.*?)\'\'\'|"(.*?)"|\'(.*?)\')',
                re.DOTALL | re.IGNORECASE
            )
            matches_1 = pattern_1.finditer(content)

            for m in matches_1:
                var_type = m.group(1)
                var_name = m.group(2)

                var_value = next((g for g in m.groups()[2:] if g), "")

                index = m.start()

                # Check whether the variable value contains keywords
                matched_keywords = [k for k in KEYWORDS if k.lower() in var_value.lower()]
                if not matched_keywords:
                    continue

                key = (path, var_name, index)
                if key in seen:
                    continue
                seen.add(key)

                results["activities"].append({
                    "path": path,
                    "reason": f"{var_type} '{var_name}' contains keywords {matched_keywords}",
                    "snippet": extract_snippet_index(content, index)
                })
            
            # Case 2. Function parameter strings (excluding val/var variable declarations)
            # ex) title = "Privacy Policy"
            pattern_2 = r'(?<!\bval\s)(?<!\bvar\s)(\w+)\s*=\s*(?:"(.*?)"|\'(.*?)\')'
            matches_2 = re.finditer(pattern_2, content, re.DOTALL | re.IGNORECASE)

            for m in matches_2:
                param_name = m.group(1)
                param_value = m.group(2)

                if not param_value:
                    continue
                
                index = m.start()
                
                matched_keywords = [k for k in KEYWORDS if k.lower() in param_value.lower()]
                if not matched_keywords:
                    continue

                key = (path, param_name, index)
                if key in seen:
                    continue
                seen.add(key)

                results["activities"].append({
                    "path": path,
                    "reason": f"Parameter '{param_name}' contains keywords {matched_keywords}",
                    "snippet": extract_snippet_index(content, index)
                })

            # Case 3. Identifiers
            # ex) SettingAction.PrivacyPolicyClick
            content_no_strings = re.sub(
                r'(""".*?"""|\'\'\'.*?\'\'\'|".*?"|\'.*?\')',
                lambda m: ' ' * len(m.group()),
                content,
                flags=re.DOTALL
            )  

            pattern_3 = r'\b[A-Za-z_]\w*\b'
            matches_3 = re.finditer(pattern_3, content_no_strings, re.IGNORECASE)
            
            for m in matches_3:
                match = m.group()

                index = m.start()
                
                if is_excluded_line(content, index):
                    continue

                matched_keywords = [k for k in KEYWORDS if k.lower() in match.lower()]
                if not matched_keywords:
                    continue

                key = (path, match, index)
                if key in seen:
                    continue
                seen.add(key)

                results["activities"].append({
                    "path": path,
                    "reason": f"Identifier '{match}' contains keywords {matched_keywords}",
                    "snippet": extract_snippet_index(content, index)
                })               

# 3) HTML / file loading
def scan_file_loading():
    """
    Detect HTML file loading code(WebView, openFile, loadUrl, etc.)
    """
    global_var_map = build_global_var_map()

    wrapper_pattern = re.compile(
        r'(\b(\w+)\.(loadUrl|openFile|view|openUri|launchUrl)\s*\()|(Intent\s*\([^)]*ACTION_VIEW)',
        re.IGNORECASE
    )

    uri_parse_pattern = re.compile(
        r'Uri\.parse\s*\(\s*([^)]+?)\s*\)',
        re.IGNORECASE
    )

    for root, f in walk_files():
        if not f.endswith((".java", ".kt")):
            continue

        path = os.path.join(root, f)
        content = read_file(path)

        local_var_map = build_local_var_map(content)
        for entry in local_var_map.values():
            entry["path"] = path         
        merged_var_map = {**global_var_map, **local_var_map}

        for m in wrapper_pattern.finditer(content):
            obj = m.group(1)
            func = m.group(2)

            start = m.end() - 1
            arg = extract_args(content, start)

            args_list = split_args(arg)

            values_to_check = []

            for a in args_list:
                value_to_check = None
                value_source = None

                # Candidate 1. Direct string passing
                # ex) loadUrl("privacy.html")
                str_match = re.match(r'["\'](.*?)["\']', a)
                if str_match:
                    value_path = path
                    value_to_check = str_match.group(1)
                    value_source = a

                # Candidate 2. Simple variables
                # ex) String PRIVACY_URI = "privacy.html";
                #     loadUrl(PRIVACY_URI);
                elif a in merged_var_map:
                    value_path = merged_var_map[a]["path"]
                    value_to_check = merged_var_map[a]["value"]
                    value_source = a

                # Candidate 3. Class variables
                # ex) public static final String PRIVACY_URI = "privacy.html";
                #     loadUrl(Const.PRIVACY_URI);
                else:
                    member_match = re.match(r'(\w+)\.(\w+)', a)
                    if member_match:
                        var_name = member_match.group(2)
                        if var_name in merged_var_map:
                            value_path = merged_var_map[var_name]["path"]
                            value_to_check = merged_var_map[var_name]["value"]
                            value_source = a

                # Candidate 4. Uri.parse(...)
                # ex) Helper.view(ctx, Uri.parse(Const.PRIVACY_URI), false)
                #     loadUrl(Uri.parse(...))
                uri_match = re.search(r'Uri\.parse\(\s*([^)]+)\s*\)', a)

                if uri_match:
                    inner = uri_match.group(1).strip()

                    # ex) Uri.parse("privacy.html")
                    str_match = re.match(r'["\'](.*?)["\']', inner)
                    if str_match:
                        value_path = path
                        value_to_check = str_match.group(1)
                        value_source = inner

                    # ex) Uri.parse(PRIVACY_URI)
                    elif inner in merged_var_map:
                        value_path = merged_var_map[inner]["path"]
                        value_to_check = merged_var_map[inner]["value"]
                        value_source = inner

                    # ex) Uri.parse(Const.PRIVACY_URI)
                    else:
                        member_match = re.match(r'(\w+)\.(\w+)', inner)
                        if member_match:
                            var_name = member_match.group(2)
                            if var_name in merged_var_map:
                                value_path = merged_var_map[var_name]["path"]
                                value_to_check = merged_var_map[var_name]["value"]
                                value_source = inner

                if value_to_check:
                    values_to_check.append((value_path, value_source, value_to_check))

            # Final filtering
            for path, src, v in values_to_check:
                v_lower = v.lower()

                if "privacy" in v_lower and (
                    v_lower.startswith("http") or ".html" in v_lower or "/" in v_lower
                ):
                    results["file_loads"].append({
                        "path": path,
                        "reason": f"{func} -> {path} - {src} ({v})",
                        "snippet": extract_snippet_index(content, m.start())
                    })

        # Additional check for Uri.parse()
        for m in uri_parse_pattern.finditer(content):
            arg = m.group(1).strip()
            value_to_check = None
            value_path = path

            # Candidate 1. String literal
            # Uri.parse("https://briarproject.org/privacy-policy/")
            str_match = re.match(r'["\']([^"\']*)["\']', arg)
            if str_match:
                value_to_check = str_match.group(1)

            # Candidate 2. Simple variables (including local variables)
            # Uri.parse(url)  ← 람다 안의 String url = "..."
            elif arg in merged_var_map:
                value_path = merged_var_map[arg]["path"] or path
                value_to_check = merged_var_map[arg]["value"]

            # Candidate 3. Class variables
            # Uri.parse(Const.PRIVACY_URL)
            else:
                member_match = re.match(r'(\w+)\.(\w+)', arg)
                if member_match:
                    var_name = member_match.group(2)
                    if var_name in merged_var_map:
                        value_path = merged_var_map[var_name]["path"] or path
                        value_to_check = merged_var_map[var_name]["value"]

            if not value_to_check:
                continue

            v_lower = value_to_check.lower()
            if "privacy" in v_lower and (
                v_lower.startswith("http") or ".html" in v_lower or "/" in v_lower
            ):
                # Prevent duplicates with existing results (same path + value combination)
                already = any(
                    r["path"] == value_path and value_to_check in r["reason"]
                    for r in results["file_loads"]
                )
                if not already:
                    results["file_loads"].append({
                        "path": value_path,
                        "reason": f"Uri.parse → {value_to_check}",
                        "snippet": extract_snippet_index(content, m.start())
                    })

# 4) Gradle-related
def scan_gradle():
    """
    1. Detect relevant variables in buildConfigField for constants used in app code
    2. Detect Markdown-to-HTML conversion logic in Gradle
    """
    for root, f in walk_files():
        if not f.endswith(".gradle"):
            continue

        path = os.path.join(root, f)
        content = read_file(path)

        content_clean = remove_comments_safe(content)

        seen = set()

        # 1.
        lines = content_clean.splitlines(keepends=True)
        for i, line in enumerate(lines):
            line_lower = line.lower()
            if "buildconfigfield" in line_lower and ("privacy" in line_lower or "policy" in line_lower):
                index = sum(len(l) for l in lines[:i])  
                snippet = extract_snippet_index(content, index, context_lines=2)
                results["gradle"].append({
                    "path": path,
                    "reason": "Build config: privacy policy or markdown url",
                    "snippet": snippet
                })

        # 2.
        blocks = extract_blocks(content_clean)

        for block in blocks:
            block_lower = block.lower()

            if re.search(r'\b(implementation|api|compile|classpath)\b', block_lower):
                continue

            if (
                ("markdown" in block_lower or re.search(r'\.md\b', block_lower))
                and
                ("html" in block_lower or re.search(r'\.html\b', block_lower))
            ):
                snippet = block

                if snippet in seen:
                    continue

                seen.add(snippet)

                results["gradle"].append({
                    "path": path,
                    "reason": "markdown → html transformation",
                    "snippet": snippet
                })

# 5) Document files 
def scan_docs():
    """
    Detect actual privacy policy document files(.md, .html, .txt)
    """
    for root, f in walk_files():
        if f.lower().endswith((".md", ".html", ".txt")):
            if any(k in f.lower() for k in KEYWORDS):
                results["docs"].append({
                    "path": os.path.join(root, f),
                    "reason": "privacy keyword in filename",
                    "snippet": "\t(File Name Matching)"
                })


# -----------------------------------------
# Result processing and reporting functions
# ----------------------------------------- 
def is_html_based():
    return len(results["file_loads"]) > 0

def print_results(results, project_root):
    seen = set()
    unique_results = []

    for key in results:
        for item in results[key]:
            identifier = (item["path"], item["reason"], item["snippet"])
            if identifier not in seen:
                seen.add(identifier)
                unique_results.append((key, item))
    '''
    print(f"\n=== Privacy Policy Detection Result ({project_root}) ===\n")

    for key, item in unique_results:
        print(f" - {item['path']}")
        print(f"   → type:{key}")
        print(f"   → reason: {item['reason']}")
        print("   → snippet: ")
        print(item['snippet'])
        print("\n")
    '''

    unique_paths = set(item["path"] for _, item in unique_results)
    print(f"\n=== Path-Based Deduplication Result({len(unique_paths)} files) ===\n")

    for path in sorted(unique_paths):
        print(" -", path)
    
    contents = []

    for path in unique_paths:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.readlines()
        width = len(str(len(lines)))
        numbered = "".join(
            f"{str(i).zfill(width)} | {line}"
            for i, line in enumerate(lines, start=1)
        )
        contents.append(f"\n===== FILE: {path} =====\n")
        contents.append(numbered)

    all_file_contents = "".join(contents)

    return unique_results, all_file_contents





def run_scan(project_root):
    global PROJECT_ROOT
    PROJECT_ROOT = project_root

    for k in results:
        results[k] = []

    scan_xml_intents()
    scan_activities()
    scan_file_loading()
    scan_gradle()
    scan_docs()

    scan_variable_keywords()

    scan_string_references_code()

    # Skip additional scan if HTML-based
    if is_html_based():
        print("\n[INFO] HTML-based privacy policy detected → skipping additional scan")
    else:
        scan_activity_navigation()
        scan_layout_strings()
        scan_string_references_layout()

    return results