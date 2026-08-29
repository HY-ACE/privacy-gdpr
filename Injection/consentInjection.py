import os
from dotenv import load_dotenv
from google import genai
import consentFlow

load_dotenv()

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