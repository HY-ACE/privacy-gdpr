import re
import os
import shutil
import certifi
from lxml import etree
import google.genai as genai
from dotenv import load_dotenv

ANDROID_NS = "http://schemas.android.com/apk/res/android"

_MIME_BY_EXT = {
    ".xml": "text/plain",
    ".java": "text/plain",
    ".kt": "text/plain",
    ".txt": "text/plain",
}


def _sanitize_ssl_env():
    """Correct cases where Git Bash conda activate sets an invalid SSL_CERT_FILE."""
    ssl_cert_file = os.environ.get("SSL_CERT_FILE")
    if ssl_cert_file and not os.path.isfile(ssl_cert_file):
        conda_prefix = os.environ.get("CONDA_PREFIX")
        if conda_prefix:
            fallback = os.path.join(conda_prefix, "Library", "ssl", "cacert.pem")
            if os.path.isfile(fallback):
                os.environ["SSL_CERT_FILE"] = fallback
            else:
                os.environ.pop("SSL_CERT_FILE", None)
        else:
            os.environ.pop("SSL_CERT_FILE", None)

    if not os.environ.get("SSL_CERT_FILE"):
        os.environ["SSL_CERT_FILE"] = certifi.where()

    ssl_cert_dir = os.environ.get("SSL_CERT_DIR")
    if ssl_cert_dir and not os.path.isdir(ssl_cert_dir):
        os.environ.pop("SSL_CERT_DIR", None)


def _mime_type_for(file_path):
    ext = os.path.splitext(file_path)[1].lower()
    return _MIME_BY_EXT.get(ext, "text/plain")


def _code_lang_for(file_path):
    ext = os.path.splitext(file_path)[1].lower().lstrip(".")
    return {"java": "java", "kt": "kotlin", "xml": "xml"}.get(ext, "text")


def _build_inline_files_context(file_paths, max_bytes_per_file=512_000):
    """
    Include file contents directly in the prompt instead of uploading via the File API.
    (Avoids File API instability such as resumable upload termination / 503 errors.)
    """
    blocks = ["\n=== [ATTACHED FILE CONTENTS] ===\n"]
    for path in file_paths:
        try:
            size = os.path.getsize(path)
            if size > max_bytes_per_file:
                blocks.append(
                    f"\n### FILE: {path}\n(skipped: {size} bytes exceeds {max_bytes_per_file} limit)\n"
                )
                continue
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
            lang = _code_lang_for(path)
            blocks.append(f"\n### FILE: {path}\n```{lang}\n{content}\n```\n")
        except Exception as e:
            blocks.append(f"\n### FILE: {path}\n(read error: {e})\n")
    return "".join(blocks)


def _create_genai_client():
    _sanitize_ssl_env()
    return genai.Client(api_key=os.getenv("GOOGLE_API_KEY"))


KEYWORDS = ['agree', 'accept', 'consent']

# "yes", "agree", "ok", "continue", "consent", "confirm", "understand", "start", "okay", "enable", "got it", "go", "join", "next", "understood", "play", "allow"

def find_android_module_roots(project_root):
    """Find Android module roots. Removes hardcoding of app/."""
    module_roots = []

    try:
        candidates = [project_root] + [os.path.join(project_root, name) for name in os.listdir(project_root)]
    except FileNotFoundError:
        return []

    for candidate in candidates:
        if os.path.isdir(os.path.join(candidate, 'src', 'main')):
            module_roots.append(candidate)

    if not module_roots:
        for root, dirs, _ in os.walk(project_root):
            if os.path.isdir(os.path.join(root, 'src', 'main')):
                module_roots.append(root)

    # Priority: sort so that the root path comes first
    return sorted(set(module_roots), key=lambda p: (p != project_root, p))


def get_layout_files(project_root):
    """Return a list of all layout XML files under the project path."""
    module_roots = find_android_module_roots(project_root)

    xml_files = []
    search_roots = module_roots or [project_root]

    for module_root in search_roots:
        layout_path = os.path.join(module_root, 'src', 'main', 'res', 'layout')
        if not os.path.isdir(layout_path):
            continue

        for root, dirs, files in os.walk(layout_path):
            if 'build' in dirs:
                dirs.remove('build')

            for file in files:
                if file.endswith('.xml'):
                    xml_files.append(os.path.join(root, file))

    if not xml_files and os.path.isdir(project_root):
        for root, dirs, files in os.walk(project_root):
            if 'build' in dirs:
                dirs.remove('build')
            for file in files:
                if file.endswith('.xml'):
                    xml_files.append(os.path.join(root, file))

    return xml_files


def find_consent_elements(file_path):
    results = []
    try:
        parser = etree.XMLParser(recover=True)
        tree = etree.parse(file_path, parser=parser)
        
        for element in tree.iter():
            # Tag, has button?
            full_tag_name = str(element.tag)
            tag_name = full_tag_name.split('}')[-1]
            
            # # Filter only buttons
            # if 'Button' not in tag_name:
            #     continue

            raw_text = element.get(f"{{{ANDROID_NS}}}text")
            raw_id = element.get(f"{{{ANDROID_NS}}}id")
            
            text_val = raw_text.lower() if raw_text else ""
            id_val = raw_id.lower() if raw_id else ""
            
            # keyword matching
            if any(kw in text_val for kw in KEYWORDS) or any(kw in id_val for kw in KEYWORDS):

                # exception processing
                if "calendar" in os.path.basename(file_path):
                    continue

                if id_val:
                    clean_id = id_val.split('/')[-1]
                    tag_name = element.tag.split('}')[-1]
                    results.append({
                        'file': os.path.basename(file_path),
                        'tag': tag_name,
                        'id': clean_id,
                        'text': text_val,
                        'full_path' : file_path
                    })
    except Exception as e:
        print(f"Error parsing {file_path}: {e}")
    return results


def scan_consent(project_path):
    """
    Find and analyze layout files and return the results.
    Returns None if the path is invalid, or an empty list if there are no results.
    """
    xml_files = get_layout_files(project_path)

    if xml_files is None:
        return None

    all_findings = []
    for file in xml_files:
        findings = find_consent_elements(file)
        all_findings.extend(findings)
        
    return all_findings


def display_results(results):
    print(f"Found {len(results)} related elements.\n")
    
    # Header setup
    header = f"{'FILE_NAME':<40} | {'TAG':<25} | {'RESOURCE ID':<30} | {'TEXT'}"
    print(header)
    print("-" * len(header))
    
    # Print data
    for item in results:
        # If text is too long, strip whitespace to prevent line breaks (optional slicing)
        text_content = item['text'].replace('\n', ' ').strip()
        print(f"{item['file']:<40} | {item['tag']:<25} | {item['id']:<30} | {text_content}")
        # print(f"path : {item['full_path']}\n")


# def trace_ids_in_code(project_path, found_elements):
    
#     search_dirs = []
#     for root, dirs, _ in os.walk(project_path):
#         # Do not descend into build folders at all (performance optimization)
#         if 'build' in dirs:
#             dirs.remove('build')
            
#         # Check whether the current path is src/main
#         if root.endswith(os.path.join('src', 'main')):
#             for lang in ['java', 'kotlin']:
#                 lang_path = os.path.join(root, lang)
#                 if os.path.exists(lang_path):
#                     search_dirs.append(lang_path)

#     if not search_dirs:
#         print("Error: Could not find source code path (java or kotlin).")
#         return []


#     trace_results = []
#     # Remove duplicates and collect the target IDs to search
#     for start_dir in search_dirs:
#             for root, _, files in os.walk(start_dir):
#                 for file in files:
#                     if file.endswith(('.kt', '.java')):
#                         file_full_path = os.path.join(root, file)
#                         try:
#                             with open(file_full_path, 'r', encoding='utf-8', errors='ignore') as f:
#                                 content = f.read()
                                
#                                 for element in found_elements:
#                                     tid = element['id']
#                                     # Pure XML file name without extension (e.g., fragment_privacy)
#                                     xml_name = os.path.splitext(element['file'])[0]
                                    
#                                     # Key filter:
#                                     # Does this source code use this XML as its layout?
#                                     layout_reference = f"R.layout.{xml_name}"
                                    
#                                     if layout_reference in content:
#                                         # Search for the ID (tid) only within files that use this layout
#                                         # Extract the exact line via regex
#                                         lines = content.splitlines()
#                                         for line_num, line in enumerate(lines, 1):
#                                             # Consider R.id.tid or ViewBinding/DataBinding patterns
#                                             pattern = rf"R\.id\.{tid}\b"
#                                             if re.search(pattern, line, re.IGNORECASE):
#                                                 trace_results.append({
#                                                     'id': tid,
#                                                     'xml_source': element['file'],
#                                                     'file': file,
#                                                     'full_path': file_full_path,
#                                                     'line': line_num,
#                                                     'content': line.strip()
#                                                 })
#                         except Exception as e:
#                             print(f"File read error ({file}): {e}")

#     return trace_results


################################################################################

def get_android_source_dirs(project_root):
    """Return the list of Android source (java/kotlin) directories."""
    source_dirs = []
    for module_root in find_android_module_roots(project_root):
        for lang in ['java', 'kotlin']:
            src_dir = os.path.join(module_root, 'src', 'main', lang)
            if os.path.isdir(src_dir):
                source_dirs.append(src_dir)
    return source_dirs


def _to_binding_class_name(xml_name):
    """
    layout xml name (activity_main) -> ViewBinding class name (ActivityMainBinding)
    """
    parts = [p for p in xml_name.split('_') if p]
    return ''.join(p[:1].upper() + p[1:] for p in parts) + "Binding"


def _source_references_layout(content, xml_name):
    """
    Determine whether the source code references a specific XML layout.
    - Traditional: R.layout.activity_main
    - View/Data Binding: ActivityMainBinding.inflate/bind, etc.
    """
    if f"R.layout.{xml_name}" in content:
        return True

    binding_class = _to_binding_class_name(xml_name)
    binding_patterns = [
        rf"\b{re.escape(binding_class)}\b",
        rf"\b{re.escape(binding_class)}\s*\.\s*(?:inflate|bind)\s*\(",
    ]
    return any(re.search(pattern, content) for pattern in binding_patterns)


def trace_ids_in_code(project_path, found_elements):
    # 1. Collect source directories
    search_dirs = get_android_source_dirs(project_path)
    if not search_dirs:
        for root, dirs, _ in os.walk(project_path):
            if 'build' in dirs: dirs.remove('build')
            if root.endswith(os.path.join('src', 'main')):
                for lang in ['java', 'kotlin']:
                    p = os.path.join(root, lang)
                    if os.path.exists(p):
                        search_dirs.append(p)

    trace_results = []
    
    # 2. Scan source files
    for start_dir in search_dirs:
        for root, _, files in os.walk(start_dir):
            for file in files:
                if not file.endswith(('.kt', '.java')): continue
                file_full_path = os.path.join(root, file)
                
                try:
                    with open(file_full_path, 'r', encoding='utf-8', errors='ignore') as f:
                        content = f.read()
                        
                        for element in found_elements:
                            xml_name = os.path.splitext(element['file'])[0]
                            # Check whether this source file references the XML
                            # - Traditional: R.layout.xxx
                            # - View/Data Binding: XxxBinding
                            if _source_references_layout(content, xml_name):
                                tid = element['id']
                                pattern = rf"R\.id\.{tid}\b"
                                
                                if re.search(pattern, content, re.IGNORECASE):
                                    # Store the matched basic info
                                    res = {
                                        'id': tid,
                                        'xml_source': element['file'],
                                        'logic_file': file,
                                        'logic_path': file_full_path,
                                        'is_list': element.get('is_list', False),
                                        'related_adapter': None,
                                        'custom_views': [],
                                        'reason': f"References the {xml_name} layout and R.id.{tid} matched in the source file"
                                    }
                                    
                                    # [Key] If it is a list element, extract the adapter class name
                                    if res['is_list']:
                                        # Match .adapter = XxxAdapter() or setAdapter(new XxxAdapter())
                                        adapter_match = re.search(r"(?:set_?Adapter|adapter\s*=)\s*\(?(?:new\s+)?([\w\.]+)", content)
                                        if adapter_match:
                                            res['related_adapter'] = adapter_match.group(1).split('.')[-1] # extract class name only
                                    
                                    # Extract custom view classes (inheritance such as extends View/ViewGroup)
                                    custom_view_patterns = [
                                        r'class\s+(\w+)\s*\(\s*context\s*:\s*Context[^)]*\)\s*:\s*View',  # Kotlin
                                        r'class\s+(\w+)\s*extends\s+(?:View|ViewGroup|FrameLayout|LinearLayout|RecyclerView)',  # Java
                                    ]
                                    for pattern in custom_view_patterns:
                                        matches = re.findall(pattern, content, re.IGNORECASE)
                                        res['custom_views'].extend(matches)
                                    res['custom_views'] = list(set(res['custom_views']))  # remove duplicates
                                    
                                    trace_results.append(res)
                except Exception as e:
                    print(f"Error reading {file}: {e}")

    # 3. Extra step: if an adapter class name was extracted, find its file path
    for res in trace_results:
        if res['related_adapter']:
            res['adapter_path'] = find_class_file(search_dirs, res['related_adapter'])

    return trace_results

def find_class_file(search_dirs, class_name):
    """Return the actual file path based on the class name."""
    for start_dir in search_dirs:
        for root, _, files in os.walk(start_dir):
            for file in files:
                if file == f"{class_name}.java" or file == f"{class_name}.kt":
                    return os.path.join(root, file)
    return None

################################################################################

def get_strings_xml_path(project_root):
    """Find the strings.xml file path in the project."""
    for module_root in find_android_module_roots(project_root):
        strings_path = os.path.join(module_root, 'src', 'main', 'res', 'values', 'strings.xml')
        if os.path.exists(strings_path):
            return strings_path

    fallback_paths = [
        os.path.join(project_root, 'res', 'values', 'strings.xml'),
        os.path.join(project_root, 'values', 'strings.xml')
    ]
    for path in fallback_paths:
        if os.path.exists(path):
            return path

    return None

def find_related_strings_from_logic(trace_results, strings_path):
    """Find the string resources referenced by the found logic files in strings.xml."""
    if not strings_path or not os.path.exists(strings_path):
        return []
    
    related_strings = []
    try:
        with open(strings_path, 'r', encoding='utf-8', errors='ignore') as f:
            strings_content = f.read()
        
        # Extract string references from the found logic files
        logic_file_strings = set()
        for trace in trace_results:
            logic_path = trace.get('logic_path')
            if logic_path and os.path.exists(logic_path):
                with open(logic_path, 'r', encoding='utf-8', errors='ignore') as lf:
                    logic_content = lf.read()
                    # Find R.string.xxx or getString(R.string.xxx) patterns
                    refs = re.findall(r'R\.string\.(\w+)', logic_content)
                    logic_file_strings.update(refs)
        
        # Extract the strings found in strings.xml
        for ref in logic_file_strings:
            pattern = f'<string name="{ref}"[^>]*>(.*?)</string>'
            match = re.search(pattern, strings_content, re.DOTALL)
            if match:
                related_strings.append({
                    'name': ref,
                    'value': match.group(1).strip()
                })
    except Exception as e:
        print(f"Error reading strings.xml: {e}")
    
    return related_strings

# ──────────────────────────────────────────────────────────────────────────────
# Shared LLM prompt template
# Builder that lets consentFlow (policy UI modification) and dataSendInjection
# (data-send instrumentation) share the same skeleton, unifying the final prompt
# structure of both pipelines.
#
#   [ROLE]            (optional, role_framing)
#   [INSTRUCTION]
#   <CONTEXT BLOCK>   (attached files / injection context, built by the caller)
#   [RULES]           (optional, extra_rules)
#   [OUTPUT FORMAT REQUIREMENTS]
#   <CLOSING>         (optional)
# ──────────────────────────────────────────────────────────────────────────────

PROMPT_OUTPUT_FORMAT = """[OUTPUT FORMAT REQUIREMENTS]
Please provide your response in the following structured format for each file modification:

### FILE: <full_file_path>
#### BEFORE (Original Code Snippet)
```language
<exact_original_code_snippet>
```
#### AFTER (Modified Code Snippet)
```language
<exact_modified_code_snippet>
```

- If no modifications are needed, state "NO MODIFICATIONS REQUIRED"
- The ### FILE: path MUST be copied exactly from the context above (full absolute path)
- For NEW files, leave the BEFORE code block empty
- Include sufficient context (3-5 lines before and after) in the code snippets
- Specify the programming language (java, kotlin, xml) in the code blocks
- Only include files that actually need modifications"""


def build_llm_prompt(
    instruction,
    context_block,
    *,
    role_framing=None,
    extra_rules=None,
    extra_output_notes=None,
    closing=None,
):
    """Assemble the unified LLM prompt skeleton shared by both pipelines.

    Args:
        instruction (str): Body of the [INSTRUCTION] section.
        context_block (str): The entire context section (attached files / injection context, etc.).
        role_framing (str, optional): Role/background framing at the very top of the prompt.
        extra_rules (str, optional): Additional rules block placed before OUTPUT FORMAT.
        extra_output_notes (list[str], optional): Bullet notes to append to OUTPUT FORMAT.
        closing (str, optional): Final closing sentence of the prompt.

    Returns:
        str: The assembled final prompt.
    """
    sections = []
    if role_framing:
        sections.append(role_framing.strip())
    sections.append(f"[INSTRUCTION]\n{instruction.strip()}")
    sections.append(context_block.strip())
    if extra_rules:
        sections.append(extra_rules.strip())

    output_format = PROMPT_OUTPUT_FORMAT
    if extra_output_notes:
        output_format += "\n" + "\n".join(f"- {note}" for note in extra_output_notes)
    sections.append(output_format)

    if closing:
        sections.append(closing.strip())

    return "\n\n".join(sections)


def query_with_gemini(project_root, instruction):
    """
    Take an Android project root as input, find policy-agree related files,
    and query the Gemini API together with the instruction.
    
    Args:
        project_root (str): Android project root path
        instruction (str): Instruction to send to Gemini
    
    Returns:
        str: Gemini's response
    """
    load_dotenv()
    
    print("=== [STEP 1] Finding policy-agree related XML layout files ===")
    # 1. Find policy-agree related XML layout files
    xml_results = scan_consent(project_root)
    if not xml_results:
        print("No policy agree related XML files found.")
        return "No policy agree related XML files found."
    display_results(xml_results)
    
    print("\n=== [STEP 2] Finding related Java/Kotlin logic files ===")
    # 2. Find related Java/Kotlin logic files
    trace_results = trace_ids_in_code(project_root, xml_results)
    display_trace_results(trace_results)
    
    if not trace_results:
        print("No related logic files found.")
        return "No related logic files found."
    
    print("\n=== [STEP 3] Finding string.xml references from logic files ===")
    # 3. Find related string.xml for the found logic files
    strings_path = get_strings_xml_path(project_root)
    related_strings = find_related_strings_from_logic(trace_results, strings_path) if strings_path else []
    print(f"strings.xml path: {strings_path}")
    display_related_strings(related_strings)
    
    print("\n=== [STEP 4] Collecting file contents to build context ===")
    # 4. Collect file contents to build context
    context = "### FULL FILE CONTEXT FOR ANALYSIS ###\n"
    context += "Please analyze the following files related to policy agreement.\n\n"
    
    processed_files = set()
    
    # XML layout files
    context += "=== [XML LAYOUT FILES] ===\n"
    for res in xml_results:
        file_path = res['full_path']
        if file_path not in processed_files and os.path.exists(file_path):
            with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
                content = f.read()
                context += f"\nFILE_PATH: {file_path}\n"
                context += "--- CONTENT START ---\n"
                context += content
                context += "\n--- CONTENT END ---\n"
            processed_files.add(file_path)
    
    # strings.xml
    if strings_path and os.path.exists(strings_path):
        context += "\n=== [STRINGS.XML] ===\n"
        with open(strings_path, 'r', encoding='utf-8', errors='ignore') as f:
            content = f.read()
            context += f"\nFILE_PATH: {strings_path}\n"
            context += "--- CONTENT START ---\n"
            context += content
            context += "\n--- CONTENT END ---\n"
    
    # Java/Kotlin files
    context += "\n=== [SOURCE CODE FILES] ===\n"
    for trace in trace_results:
        file_path = trace['logic_path']
        if file_path not in processed_files and os.path.exists(file_path):
            with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
                content = f.read()
                context += f"\nFILE_PATH: {file_path}\n"
                context += f"REFERENCED_ID: {trace['id']}\n"
                context += "--- CONTENT START ---\n"
                context += content
                context += "\n--- CONTENT END ---\n"
            processed_files.add(file_path)
        
        # Custom view files
        for custom_view in trace.get('custom_views', []):
            custom_view_path = find_class_file(get_android_source_dirs(project_root), custom_view)
            if custom_view_path and custom_view_path not in processed_files and os.path.exists(custom_view_path):
                with open(custom_view_path, 'r', encoding='utf-8', errors='ignore') as f:
                    content = f.read()
                    context += f"\nFILE_PATH: {custom_view_path}\n"
                    context += f"CUSTOM_VIEW: {custom_view}\n"
                    context += "--- CONTENT START ---\n"
                    context += content
                    context += "\n--- CONTENT END ---\n"
                processed_files.add(custom_view_path)
    
    display_context_summary(context)
    
    # print("\n=== [STEP 5] Calling Gemini API ===")
    # # Call Gemini API
    # genai.configure(api_key=os.getenv("GOOGLE_API_KEY"))
    # model = genai.GenerativeModel("gemini-3.1-pro-preview")
    
    # prompt = f"""
    # {context}

    # [INSTRUCTION]
    # {instruction}

    # [OUTPUT FORMAT REQUIREMENTS]
    # Please provide your response in the following structured format for each file modification:

    # ### FILE: <full_file_path>
    # #### BEFORE (Original Code Snippet)
    # ```language
    # <exact_original_code_snippet>
    # ```
    # #### AFTER (Modified Code Snippet)
    # ```language
    # <exact_modified_code_snippet>
    # ```

    # - Use the exact file path as shown in the context
    # - Include sufficient context (3-5 lines before and after) in the code snippets
    # - Specify the programming language (java, kotlin, xml) in the code blocks
    # - Only include files that actually need modifications
    # - If no modifications are needed, state "NO MODIFICATIONS REQUIRED"

    # Please analyze the provided Android project files related to policy agreement and provide specific code modifications.
    # """
    
    # print("Sending query to Gemini...")
    # response = model.generate_content(prompt)
    
    # print("\n=== [STEP 6] Gemini response ===")
    # print(response.text)
    
    # print("\n=== [STEP 7] Parsing response and applying code ===")
    # modifications = parse_gemini_response(response.text)
    # print(f"Parsed modifications: {len(modifications)}")
    
    # if modifications:
    #     modified_project_path, apply_results = apply_modifications(modifications, project_root, instruction)
    #     display_modification_results(modified_project_path, apply_results)
    # else:
    #     print("No modifications to apply.")
    
    # return response.text

def query_with_gemini2(project_root, instruction):
    """
    Take an Android project root as input, find policy-agree related files,
    and query the Gemini API together with the instruction as attached files.
    
    Args:
        project_root (str): Android project root path
        instruction (str): Instruction to send to Gemini
    
    Returns:
        str: Gemini's response
    """
    load_dotenv()
    
    print("=== [STEP 1] Finding policy-agree related XML layout files ===")
    # 1. Find policy-agree related XML layout files
    xml_results = scan_consent(project_root)
    if not xml_results:
        print("No policy agree related XML files found.")
        return "No policy agree related XML files found."
    display_results(xml_results)
    
    print("\n=== [STEP 2] Finding related Java/Kotlin logic files ===")
    # 2. Find related Java/Kotlin logic files
    trace_results = trace_ids_in_code(project_root, xml_results)
    display_trace_results(trace_results)
    
    if not trace_results:
        print("No related logic files found.")
        # return "No related logic files found."
    
    print("\n=== [STEP 3] Finding string.xml references from logic files ===")
    # 3. Find related string.xml for the found logic files
    strings_path = get_strings_xml_path(project_root)
    related_strings = find_related_strings_from_logic(trace_results, strings_path) if strings_path else []
    print(f"strings.xml path: {strings_path}")
    display_related_strings(related_strings)
    
    print("\n=== [STEP 4] Collecting files to build the attachment list ===")
    # 4. Collect file paths to build the list for the API request
    processed_files = set()
    files_to_upload = []
    
    # XML layout files
    for res in xml_results:
        file_path = res['full_path']
        if file_path not in processed_files and os.path.exists(file_path):
            files_to_upload.append(file_path)
            processed_files.add(file_path)
    
    # strings.xml
    if strings_path and os.path.exists(strings_path) and strings_path not in processed_files:
        files_to_upload.append(strings_path)
        processed_files.add(strings_path)
    
    # Java/Kotlin files
    for trace in trace_results:
        file_path = trace['logic_path']
        if file_path not in processed_files and os.path.exists(file_path):
            files_to_upload.append(file_path)
            processed_files.add(file_path)
        
        # Custom view files
        for custom_view in trace.get('custom_views', []):
            custom_view_path = find_class_file(get_android_source_dirs(project_root), custom_view)
            if custom_view_path and custom_view_path not in processed_files and os.path.exists(custom_view_path):
                files_to_upload.append(custom_view_path)
                processed_files.add(custom_view_path)
    
    print(f"Uploading {len(files_to_upload)} files as context.")
    for f in files_to_upload:
        print(f" - {f}")
    
    print("\n=== [STEP 5] Calling Gemini API ===")
    client = _create_genai_client()
    model_name = "gemini-3.1-pro-preview"

    print("Embedding file contents into the prompt... (skipping File API upload)")
    inline_files_context = _build_inline_files_context(files_to_upload)
    uploaded_paths_list = "\n".join(f"- {p}" for p in files_to_upload)

    context_block = (
        "[ATTACHED FILES - you MUST use one of these EXACT paths in each ### FILE: line]\n"
        f"{uploaded_paths_list}\n"
        f"{inline_files_context}"
    )
    prompt_text = build_llm_prompt(
        instruction,
        context_block,
        extra_output_notes=[
            'If privacy policy is not related, state "NO PRIVACY POLICY RELATED"',
        ],
        closing=(
            "Please analyze the attached Android project files related to "
            "policy agreement and provide specific code modifications."
        ),
    )

    print("Sending query to Gemini...")
    response = client.models.generate_content(
        model=model_name,
        contents=prompt_text,
    )

    print("\n=== [STEP 6] Gemini response ===")
    print(response.text)

    print("\n=== [STEP 7] Parsing response and applying code ===")
    modifications = parse_gemini_response(response.text)
    print(f"Parsed modifications: {len(modifications)}")

    if modifications:
        modified_project_path, apply_results = apply_modifications(
            modifications, project_root, instruction, known_file_paths=files_to_upload
        )
        display_modification_results(modified_project_path, apply_results)
    else:
        print("No modifications to apply.")

    return response.text


def display_trace_results(trace_results):
    """
    Print ID references within the source code and the associated adapter info.
    """
    print("\n" + "=" * 120)
    print(f"{'Android Source Code and Logic Trace Analysis Result':^120}")
    print("=" * 120)
    
    if not trace_results:
        print("  [!] No search results. Check the layout IDs or source code references.")
        return

    # Header definition
    header = f"{'TYPE':<10} | {'RESOURCE ID':<20} | {'SOURCE FILE / ADAPTER':<40} | {'XML SOURCE':<25}"
    print(header)
    print("-" * 120)
    
    for res in trace_results:
        # 1. Print basic UI/Logic info
        # Use res['logic_file'] or the existing 'file' key (adjust to the defined key)
        file_name = res.get('logic_file', os.path.basename(res.get('file', 'Unknown')))
        tag_type = f"[{res.get('tag', 'UI')}]"
        
        print(f"{tag_type:<10} | {res['id']:<20} | {file_name:<40} | {res['xml_source']:<25}")
        if res.get('reason'):
            print(f"   reason: {res['reason']}")
        if res.get('custom_views'):
            print(f"   custom views: {', '.join(res['custom_views'])}")
        # print(res['logic_path'])

        # 2. For list items, additionally print adapter info
        if res.get('is_list') and res.get('related_adapter'):
            adapter_info = f"   ㄴ 🔗 Linked Adapter: {res['related_adapter']}"
            if res.get('adapter_path'):
                adapter_file = os.path.basename(res['adapter_path'])
                print(f"{'':<10} | {'':<20} | {adapter_info:<40} ({adapter_file}) | {'':<25}")
            else:
                print(f"{'':<10} | {'':<20} | {adapter_info:<40} (File Not Found) | {'':<25}")
        
        print("-" * 120)

    total_ui = len([r for r in trace_results if not r.get('is_list')])
    total_list = len([r for r in trace_results if r.get('is_list')])
    print(f"  [Analysis Summary] Found {len(trace_results)} related points (normal UI: {total_ui}, list/adapter: {total_list})")
    print("=" * 120)

################################################################################


        
def extract_event_logic(project_path, trace_results):
    """
    Extract the logic inside click event handlers based on the locations found in trace_results.
    """
    logic_results = []
    
    for trace in trace_results:
        # Reconstruct the full path of the source file
        file_path = ""
        for module_root in find_android_module_roots(project_path):
            for lang in ['java', 'kotlin']:
                temp_path = os.path.join(module_root, 'src', 'main', lang)
                if not os.path.isdir(temp_path):
                    continue
                # Find the actual path including the file name (considering package structure)
                for root, _, files in os.walk(temp_path):
                    if trace['logic_file'] in files:
                        file_path = os.path.join(root, trace['logic_file'])
                        break
                if file_path:
                    break
            if file_path:
                break

        if not file_path:
            continue

        try:
            with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
                lines = f.readlines()
                start_index = trace['line'] - 1 # 0-based index
                
                # Starting from that line, scan downward to find the setOnClickListener block
                captured_logic = []
                brace_count = 0
                started = False
                
                # Analysis range: scan about 20 lines below the ID reference point
                for i in range(start_index, min(start_index + 20, len(lines))):
                    line = lines[i]
                    captured_logic.append(line.strip())
                    
                    if "setOnClickListener" in line:
                        started = True
                    
                    if started:
                        brace_count += line.count('{')
                        brace_count -= line.count('}')
                        # Stop extraction when the block closes
                        if brace_count == 0 and "{" in "".join(captured_logic):
                            break
                
                if started:
                    logic_results.append({
                        'id': trace['id'],
                        'file': trace['logic_file'],
                        'logic': "\n".join(captured_logic)
                    })
        except Exception as e:
            print(f"Error during logic extraction ({trace['logic_file']}): {e}")

    return logic_results

def display_related_strings(related_strings):
    """Print the related string resource results."""
    print("\n" + "="*80)
    print("Related String Resource Analysis Result")
    print("="*80)
    
    if not related_strings:
        print("No related string resources.")
        return

    header = f"{'STRING NAME':<30} | {'VALUE'}"
    print(header)
    print("-" * len(header))
    
    for string_info in related_strings:
        value = string_info['value'].replace('\n', ' ').strip()
        print(f"{string_info['name']:<30} | {value}")
    print("="*80)

def display_context_summary(context):
    """Print a summary of the context."""
    print("\n" + "="*80)
    print("Generated Context Summary")
    print("="*80)
    print(f"Context length: {len(context)} chars")
    print("Context content (first 500 chars):")
    print(context[:500] + "..." if len(context) > 500 else context)
    print("="*80)

def _extract_before_after_pairs(section_text):
    """
    Extract BEFORE/AFTER code pairs from a Gemini response section.
    Example header formats:
      - #### BEFORE (Original Code Snippet)
      - #### BEFORE
      - #### AFTER (Modified Code Snippet)
      - #### AFTER
    """
    pair_pattern = re.compile(
        r"####\s+BEFORE(?:\s*\([^)]*\))?\s*\n```[^\n]*\n(.*?)\n```\s*\n"
        r"####\s+AFTER(?:\s*\([^)]*\))?\s*\n```[^\n]*\n(.*?)\n```",
        re.DOTALL | re.IGNORECASE,
    )
    pairs = []
    for before_code, after_code in pair_pattern.findall(section_text):
        pairs.append((before_code.strip(), after_code.strip()))
    return pairs


def parse_gemini_response(response_text):
    """
    Parse a Gemini response and extract file modifications.
    
    Returns:
        list: each item is of the form {'file_path': str, 'before': str, 'after': str}
    """
    modifications = []
    
    # Split by file using the ### FILE: <path> pattern
    file_pattern = r"###\s+FILE:\s*(.+?)\s*\n"
    file_matches = list(re.finditer(file_pattern, response_text, re.IGNORECASE))
    
    for i, match in enumerate(file_matches):
        file_path = match.group(1).strip()
        
        # Extract content up to the next file start or the end
        start_pos = match.end()
        end_pos = file_matches[i + 1].start() if i + 1 < len(file_matches) else len(response_text)
        file_content = response_text[start_pos:end_pos]

        if re.search(r"NO\s+MODIFICATIONS\s+REQUIRED", file_content, re.IGNORECASE):
            continue
        if re.search(r"NO\s+PRIVACY\s+POLICY\s+RELATED", file_content, re.IGNORECASE):
            continue

        for before_code, after_code in _extract_before_after_pairs(file_content):
            modifications.append({
                "file_path": file_path,
                "before": before_code,
                "after": after_code,
            })
    
    return modifications


def _is_new_file_modification(before, after):
    """Treat it as a new file creation if BEFORE is empty and AFTER has content."""
    return not (before or "").strip() and bool((after or "").strip())


def _is_subpath(parent, child):
    """Check whether child is a path under parent (prevents prefix mismatches)."""
    parent = os.path.normpath(parent)
    child = os.path.normpath(child)
    if parent == child:
        return True
    try:
        return os.path.commonpath([parent, child]) == parent
    except ValueError:
        return False


def _map_to_modified_project_path(gemini_path, project_root, modified_project_path):
    """Convert the path given by Gemini to an output path within the modified project (including nonexistent files)."""
    gemini_path = gemini_path.strip()
    project_root = os.path.normpath(project_root)
    modified_project_path = os.path.normpath(modified_project_path)
    normalized = os.path.normpath(gemini_path)

    # If it is already a modified-project path, use it as-is (prevents duplicate Instruction suffix)
    if _is_subpath(modified_project_path, normalized):
        return normalized

    if _is_subpath(project_root, normalized):
        rel = os.path.relpath(normalized, project_root)
        return os.path.normpath(os.path.join(modified_project_path, rel))

    return os.path.normpath(os.path.join(modified_project_path, gemini_path))


def _normalize_path_for_compare(path):
    return os.path.normpath(path).replace("\\", "/").lower()


def resolve_file_path(gemini_path, project_root, modified_project_path, known_file_paths=None):
    """
    Resolve the file path returned by Gemini to the actual file path within the modified project.
    Returns a project-based path even if the file does not exist yet (new creation).
    """
    gemini_path = gemini_path.strip()
    project_root = os.path.normpath(project_root)
    modified_project_path = os.path.normpath(modified_project_path)
    gemini_compare = _normalize_path_for_compare(gemini_path)

    mapped = _map_to_modified_project_path(gemini_path, project_root, modified_project_path)
    if os.path.exists(mapped):
        return mapped

    if os.path.isabs(gemini_path):
        normalized = os.path.normpath(gemini_path)
        if _is_subpath(modified_project_path, normalized):
            return normalized
        if _is_subpath(project_root, normalized):
            return _map_to_modified_project_path(normalized, project_root, modified_project_path)
        if os.path.exists(normalized):
            return normalized
        return mapped

    # Direct join relative to the project root
    direct = os.path.normpath(os.path.join(modified_project_path, gemini_path))
    if os.path.exists(direct):
        return direct

    # Match against the paths collected in STEP 4 (suffix / basename)
    if known_file_paths:
        best_match = None
        best_score = -1
        gemini_basename = os.path.basename(gemini_compare)

        for known in known_file_paths:
            known_abs = os.path.normpath(known)
            rel = os.path.relpath(known_abs, project_root)
            rel_compare = _normalize_path_for_compare(rel)

            if rel_compare == gemini_compare:
                score = 1000 + len(rel_compare)
            elif rel_compare.endswith("/" + gemini_compare) or rel_compare.endswith(gemini_compare):
                score = len(gemini_compare)
            elif os.path.basename(rel_compare) == gemini_basename:
                score = len(gemini_basename)
            else:
                continue

            if score > best_score:
                best_score = score
                best_match = known_abs

        if best_match:
            return _map_to_modified_project_path(
                best_match, project_root, modified_project_path
            )

    # Search the whole project by file name (only when unique)
    basename = os.path.basename(gemini_path)
    matches = []
    for root, _, files in os.walk(modified_project_path):
        if basename in files:
            matches.append(os.path.join(root, basename))
    if len(matches) == 1:
        return matches[0]

    return mapped


def parse_instruction_name(instruction):
    """
    Extract the Instruction prefix from the instruction to use as a folder name.

    Treats everything before the first ". " (period + space) as the Instruction title.
    e.g., "Instruction 11-1(v1). Policy ..." -> "Instruction 11-1(v1)"
          "Instruction 1. Policy ..." -> "Instruction 1"

    Args:
        instruction (str): A string starting with "Instruction" as shown above

    Returns:
        str: The Instruction title (keeps spaces, parentheses, hyphens); "Instruction_Unknown" if parsing fails
    """
    import re

    s = instruction.strip()
    # Up to "Instruction … . " (the description sentence starts after the period + space)
    match = re.match(r"^\s*(Instruction\s+.+?)(?=\.\s)", s)
    if match:
        return match.group(1).strip()

    # Case where the body comes right after the period with no space: "Instruction 1.xxx", etc.
    match = re.match(r"^\s*(Instruction\s+[^\s.]+)", s)
    if match:
        return match.group(1).strip()

    return "Instruction_Unknown"


def init_modified_project(project_root, instruction):
    """Copy the original project into a new folder suffixed with the instruction name."""
    project_root = os.path.normpath(project_root)
    instruction_name = parse_instruction_name(instruction)
    base_name = os.path.basename(project_root.rstrip(os.sep))
    suffix = f"_{instruction_name}"

    # Prevent duplication when the input folder already has the instruction suffix
    if base_name.endswith(suffix):
        modified_dir_name = base_name
    else:
        modified_dir_name = f"{base_name}{suffix}"

    modified_project_path = os.path.join(os.path.dirname(project_root), modified_dir_name)

    if os.path.exists(modified_project_path):
        shutil.rmtree(modified_project_path)

    print(f"Copying original project to {modified_project_path}...")
    shutil.copytree(project_root, modified_project_path)
    return modified_project_path


def _execute_modifications(modifications, project_root, modified_project_path, known_file_paths=None):
    """Apply patches to the modified project path."""
    results = []

    for mod in modifications:
        original_file_path = mod["file_path"]
        before = mod["before"]
        after = mod["after"]

        modified_file_path = resolve_file_path(
            original_file_path, project_root, modified_project_path, known_file_paths
        )

        try:
            if _is_new_file_modification(before, after):
                parent_dir = os.path.dirname(modified_file_path)
                if parent_dir:
                    os.makedirs(parent_dir, exist_ok=True)
                with open(modified_file_path, "w", encoding="utf-8") as f:
                    f.write(after)
                results.append({
                    "file_path": modified_file_path,
                    "success": True,
                    "error": None,
                    "created": True,
                })
                continue

            if not os.path.exists(modified_file_path):
                results.append({
                    "file_path": modified_file_path,
                    "success": False,
                    "error": (
                        f"File not found in modified project: {modified_file_path} "
                        f"(Gemini path: {original_file_path})"
                    ),
                })
                continue

            with open(modified_file_path, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()

            if before not in content:
                results.append({
                    "file_path": modified_file_path,
                    "success": False,
                    "error": f"Original code snippet not found in file: {modified_file_path}",
                })
                continue

            new_content = content.replace(before, after, 1)
            with open(modified_file_path, "w", encoding="utf-8") as f:
                f.write(new_content)

            results.append({
                "file_path": modified_file_path,
                "success": True,
                "error": None,
                "created": False,
            })

        except Exception as e:
            results.append({
                "file_path": modified_file_path,
                "success": False,
                "error": str(e),
            })

    return results


def apply_modifications_incremental(
    modifications, project_root, modified_project_path, known_file_paths=None
):
    """Apply additional patches to an already-created modified project folder."""
    return _execute_modifications(
        modifications, project_root, modified_project_path, known_file_paths
    )


def apply_modifications(modifications, project_root, instruction, known_file_paths=None):
    """
    Apply the parsed modifications to the project copied into a new folder.
    
    Args:
        modifications (list): return value of parse_gemini_response
        project_root (str): original project root path
        instruction (str): the applied instruction text
        known_file_paths (list, optional): list of original file absolute paths collected in STEP 4
    
    Returns:
        tuple: (modified_project_path, results) - the modified project path and the list of apply results
    """
    modified_project_path = init_modified_project(project_root, instruction)
    results = _execute_modifications(
        modifications, project_root, modified_project_path, known_file_paths
    )
    return modified_project_path, results


def display_modification_results(modified_project_path, results):
    """Print the modification apply results."""
    print("\n" + "="*80)
    print("Code Modification Apply Result")
    print("="*80)
    print(f"Modified project path: {modified_project_path}")
    
    success_count = sum(1 for r in results if r['success'])
    created_count = sum(1 for r in results if r.get('created'))
    total_count = len(results)
    
    print(f"Attempted to modify {total_count} files, {success_count} succeeded (newly created {created_count})")
    
    for result in results:
        if result['success'] and result.get('created'):
            status = "[NEW] created"
        elif result['success']:
            status = "[OK] success"
        else:
            status = "[FAIL] failed"
        print(f"{status}: {result['file_path']}")
        if result['error']:
            print(f"  error: {result['error']}")
    
    print("="*80)

if __name__ == "__main__":
    # Test code
    pass
        