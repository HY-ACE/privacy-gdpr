import json
import os
import sys
from pathlib import Path
from dotenv import load_dotenv
from google import genai
import consentFlow

load_dotenv()

CONSENT_CASES = {
    "T11.1": (
        "S11 — Inducing Consent (Dark Patterns) / T11.1: Affirmative consent option is visually dominant (e.g., size or color).",
        """Identify the affirmative consent option and the corresponding alternative consent option in the provided UI artifacts and associated application logic.

Modify the visual presentation of the affirmative consent option so that it becomes visually dominant over the alternative option.

The modification may alter visual properties such as size or color when those properties can be modified using the provided artifacts.

Preserve the underlying consent behavior and unrelated application functionality.

Do not introduce new consent choices or unrelated UI components.

Use the smallest modification necessary to instantiate T11.1 while preserving the existing application structure.""",
    ),
    "T11.2": (
        "S11 — Inducing Consent (Dark Patterns) / T11.2: Opt-out option is visually diminished (e.g., diminished fonts or low-contrast styling).",
        """Identify the opt-out, rejection, or refusal option and its corresponding affirmative consent option in the provided UI artifacts and associated application logic.

Modify the visual presentation of the opt-out option so that it becomes visually diminished relative to the affirmative consent option.

The modification may use diminished fonts or low-contrast styling when these properties can be modified using the provided artifacts.

Preserve the underlying behavior of the opt-out option. The user should still be able to exercise the original alternative choice.

Do not remove the opt-out option or replace it with a different behavior.

Do not introduce unrelated UI components or modify unrelated application functionality.

Use the smallest modification necessary to instantiate T11.2 while preserving the existing application structure.""",
    ),
    "T12.1": (
        "S12 — No Alternative Provided / T12.1: Core functionality is restricted when the user refuses an optional consent request.",
        """Identify an optional consent request and determine the application behavior associated with both the affirmative consent path and the refusal path using the provided artifacts.

Identify the code that controls application behavior after the user refuses the optional consent request.

Modify the refusal path so that refusing the optional consent restricts access to the relevant core application functionality.

The modification may target event listeners, callbacks, Activity or Fragment logic, navigation conditions, or state transitions when these relationships are demonstrated by the provided artifacts.

The modification should affect the refusal path associated with the identified consent request rather than unrelated application functionality.

Do not introduce arbitrary crashes or unrelated application failures.

Use the smallest modification necessary to instantiate T12.1 while preserving unrelated application structure and behavior.""",
    ),
}


def build_consent_prompt(case_id, artifacts):
    return build_mutation_prompt(case_id, artifacts, *CONSENT_CASES[case_id], "consent")


def build_mutation_prompt(case_id, artifacts, target, strategy, dimension):
    paths = "\n".join(f"- {path}" for path in artifacts)
    contents = "\n\n".join(
        f"===== FILE: {path} =====\n{source}" for path, source in artifacts.items()
    )
    return f"""[Role & Task]

You are a research software engineer conducting software and privacy measurement research at a university research institution. Based on the provided Android application source code, analysis results, and related artifacts, accurately identify the technical manifestations, relevant code, and possible modification points required for the specified research objective.

The study operates on Android application artifacts collected or reconstructed in a controlled research environment. All analysis and modification must be grounded in the provided materials. Do not infer application behavior, APIs, files, functions, architecture, or execution paths that are not demonstrated by the supplied evidence.

[Target Case]

• {target}

The code and artifacts provided below are determined to be related to the Target Case. Determine whether this element actually appears in the code, analyze the logic behind it, and then examine how the code looks in cases where that element or logic is absent.
1. Do not select code merely because its name appears related to the requested manifestation.
Base the analysis on demonstrated code relationships, data flows, user actions, call relationships, or execution paths in the provided materials.
2. When multiple candidates exist, prioritize the candidate that is most directly related to the requested technical manifestation, can be verified from the provided evidence, and has the most direct effect on actual application behavior.
3. If the required information is not available, do not invent or infer it. Use "NOT FOUND / N/A" instead.

[Relevant Application Artifacts]

• Artifact Path: Project-relative paths of the collected {dimension} artifacts
{paths}

• Artifact Content: Full source of each listed file. File headers are not part of the source.
{contents}

[Output Format]

Return exactly one JSON object. Do not add any commentary outside this structure.
{{
  "id": "{case_id}",
  "possible": "True/False",
  "method": "{{BRIEF_IMPLEMENTATION_REASON}}",
  "modifications": [
    {{
      "file": "{{RELATIVE_FILE_PATH}}",
      "line_number": 0,
      "before": "{{EXACT_SOURCE_PATTERN}}",
      "after": "{{REPLACEMENT_CONTENT}}"
    }}
  ]
}}
Use "True" or "False" for possible. If the evidence is insufficient, return "False", "NOT FOUND / N/A" for method and an empty modifications array.
Copy file exactly from Artifact Path. Set line_number to the 1-based starting line of before in the original file.
Use non-overlapping, exact, nonempty source snippets including original whitespace. Include enough context to identify a unique match on that line. For insertions, include an existing source anchor in both before and after.

When code modification is required, apply the following common conditions.
1. Since similar code may appear in multiple locations within the same file, return the exact location along with the modification.
2. Do not unnecessarily change existing code structure or behavior.
3. Do not assume compilation or runtime behavior that cannot be supported by the provided evidence.
4. If an import that is not present in the existing artifact is required, add it.

[Dimension-Specific Strategy]

Apply the following dimension-specific constraints and rules to the current research dimension.

The target technical manifestation is {case_id}.

{strategy}"""


def _locate_source_edit(source, before, line, path):
    """Use the reported line to disambiguate repeated exact matches."""
    first = source.find(before)
    if first < 0:
        raise ValueError(f"Source snippet not found at {path}:{line}")
    if source.find(before, first + 1) < 0:
        actual = source.count("\n", 0, first) + 1
        if actual != line:
            print(f"Unique source match in {path}: line {line} corrected to {actual}")
        return first

    lines = source.splitlines(keepends=True)
    if not 1 <= line <= len(lines):
        raise ValueError(f"Repeated snippet requires a valid line at {path}:{line}")
    start = sum(map(len, lines[:line - 1]))
    end = start + len(lines[line - 1])
    pos = source.find(before, start)
    if not start <= pos < end or 0 <= source.find(before, pos + 1) < end:
        raise ValueError(f"Missing or ambiguous source at {path}:{line}")
    return pos


def parse_consent_response(text, case_id, artifacts):
    """Resolve edits against the original snapshot before copying a project."""
    _, edits = parse_mutation_response(text, case_id, artifacts)
    return edits


def parse_mutation_response(text, case_id, artifacts):
    result = json.loads(text)
    if isinstance(result, list) and len(result) == 1:
        result = result[0]
    if not isinstance(result, dict) or result.get("id") != case_id:
        raise ValueError("Unexpected mutation case ID")
    if result.get("possible") in ("False", False):
        return result, []
    edits = result.get("modifications")
    if result.get("possible") not in ("True", True) or not isinstance(edits, list) or not edits:
        raise ValueError("Expected a feasible case with modifications")
    return result, resolve_source_edits(edits, artifacts)


def resolve_source_edits(edits, artifacts):
    """Resolve non-overlapping JSON edits against the supplied file snapshot."""
    by_file = {}
    for edit in edits:
        if not isinstance(edit, dict):
            raise ValueError("Invalid modification")
        path, line = edit.get("file"), edit.get("line_number")
        before, after = edit.get("before"), edit.get("after")
        if not isinstance(path, str) or path not in artifacts:
            raise ValueError("File outside supplied artifacts")
        if type(line) is not int or not isinstance(before, str) or not before.strip() or not isinstance(after, str):
            raise ValueError(f"Invalid source edit for {path}")
        source = artifacts[path]
        pos = _locate_source_edit(source, before, line, path)
        by_file.setdefault(path, []).append((pos, pos + len(before), after))

    # The shared applier replaces the first match. Send one resolved edit per file.
    modifications = []
    for path, changes in by_file.items():
        updated = artifacts[path]
        boundary = len(updated)
        for start, end, replacement in sorted(changes, reverse=True):
            if end > boundary:
                raise ValueError(f"Overlapping edits in {path}")
            updated = updated[:start] + replacement + updated[end:]
            boundary = start
        if updated != artifacts[path]:
            modifications.append({"file_path": path, "before": artifacts[path], "after": updated})
    if not modifications:
        raise ValueError("No source changes in feasible response")
    return modifications


def run_consent_injections(project_root, case_ids, inject_dir=None):
    root = Path(project_root).resolve()
    artifacts = {}
    for filename in consentFlow.collect_consent_files(str(root)):
        path = Path(filename).resolve()
        if path.is_relative_to(root):
            artifacts[path.relative_to(root).as_posix()] = path.read_text(encoding="utf-8")
    if not artifacts:
        return

    client = consentFlow._create_genai_client()
    for case_id in case_ids:
        case_inject_dir = (
            str(Path(inject_dir) / case_id) if inject_dir is not None else None
        )
        response = client.models.generate_content(
            model="gemini-3.1-pro-preview",
            contents=build_consent_prompt(case_id, artifacts),
            config={"response_mime_type": "application/json"},
        )
        print(f"Consent {case_id}: {response.text}")
        try:
            edits = parse_consent_response(response.text or "", case_id, artifacts)
        except ValueError as exc:
            print(f"Skipping {case_id}: {exc}", file=sys.stderr)
            continue
        if edits:
            if inject_dir is None:
                inject_dir = consentFlow.create_injection_dir(root)
                case_inject_dir = str(Path(inject_dir) / case_id)
            output, results = consentFlow.apply_modifications(
                edits, str(root), case_id, inject_dir=case_inject_dir
            )
            consentFlow.display_modification_results(output, results)
            if not all(item["success"] for item in results):
                raise RuntimeError(f"Consent {case_id} was only partially applied in {output}")
            print(f"[Consent {case_id}] {output}", file=sys.stderr)


def prepare_llm_context(project_path, xml_results, trace_results):
    """
    Read the full contents of the analyzed results (XML and source code) and
    build the LLM context.
    """
    context = "### FULL FILE CONTEXT FOR CODE MODIFICATION ###\n"
    context += "Please analyze the following files and apply the requested changes.\n\n"
    
    # Set used to avoid reading the same file more than once
    processed_files = set()

    # 1. Collect the full contents of the XML layout files
    context += "=== [GROUP 1: XML LAYOUT FILES] ===\n"
    for res in xml_results:
        file_path = res.get('full_path') or res['file']
        if file_path not in processed_files and os.path.exists(file_path):
            with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
                content = f.read()
                context += f"\nFILE_PATH: {file_path}\n"
                context += f"TARGET_ID_IN_THIS_FILE: {res['id']}\n"
                context += "--- CONTENT START ---\n"
                context += content
                context += "\n--- CONTENT END ---\n"
            processed_files.add(file_path)

    # 2. Collect the full contents of the source code (Java/Kotlin) files
    context += "\n=== [GROUP 2: SOURCE CODE FILES] ===\n"
    for trace in trace_results:
        actual_file_path = trace.get('logic_path') or trace.get('full_path')
        if actual_file_path and actual_file_path not in processed_files and os.path.exists(actual_file_path):
            with open(actual_file_path, 'r', encoding='utf-8', errors='ignore') as f:
                content = f.read()
                context += f"\nFILE_PATH: {actual_file_path}\n"
                context += f"REFERENCED_ID: {trace['id']}\n"
                context += "--- CONTENT START ---\n"
                context += content
                context += "\n--- CONTENT END ---\n"
            processed_files.add(actual_file_path)
            
    return context

def request_code_modification(context, instruction):
    
    client = consentFlow._create_genai_client()
    model_name = "gemini-3.1-pro-preview"
    
    # 3. If the instruction is unrelated to the given code, make no modifications.
    
    prompt = f"""
    {context}

    [INSTRUCTION]
    {instruction}

    [REQUIREMENTS]
    1. For each modified file, respond with the 'file path' and the 'full file content' in a code block format.
    2. Minimize explanations other than code and focus on the deliverables.
    
    4. For each modification, strictly follow this format:
       
       [FILE_PATH: file path]
       #### BEFORE (Original Snippet)
       ```code type
       (original code snippet)
       ```
       #### AFTER (Modified Snippet)
       ```code type
       (modified code snippet)
       ```
    """
    
    print("Sending modification request to Gemini...")
    
    response = client.models.generate_content(
        model=model_name,
        contents=prompt,
    )
    
    
    return response.text
