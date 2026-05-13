TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "List files in a directory of the repository.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Directory path relative to repo root",
                    },
                    "pattern": {
                        "type": "string",
                        "description": "Optional glob pattern, e.g. '*.py'",
                    },
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read file content. Files over 300 lines are chunked; check has_more.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "start_line": {
                        "type": "integer",
                        "description": "1-indexed start line (default: 1)",
                    },
                    "end_line": {
                        "type": "integer",
                        "description": "1-indexed end line (default: 300)",
                    },
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_code",
            "description": "Search for a string or pattern across all files in the repository using grep.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search term or pattern",
                    },
                    "file_pattern": {
                        "type": "string",
                        "description": "Optional file glob, e.g. '*.py'",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_file_summary",
            "description": (
                "Get an AST-based structural summary of a Python file: classes, functions, "
                "imports. Much cheaper than read_file. Always call this before read_file."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_repo_structure",
            "description": "Get the top-level directory structure of the repository (2 levels deep).",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_prior_findings",
            "description": (
                "Retrieve findings from past research sessions on this repository. "
                "Call this FIRST if prior sessions exist."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "description": "Max findings to return (default: 20)",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_finding",
            "description": "Save a relevant code discovery to the database.",
            "parameters": {
                "type": "object",
                "properties": {
                    "file_path": {"type": "string"},
                    "note": {
                        "type": "string",
                        "description": "Why this location is relevant to the question",
                    },
                    "start_line": {"type": "integer"},
                    "end_line": {"type": "integer"},
                    "function_name": {"type": "string"},
                    "class_name": {"type": "string"},
                    "relevance_score": {
                        "type": "number",
                        "description": "0.0 to 1.0",
                    },
                },
                "required": ["file_path", "note"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_past_sessions",
            "description": "List questions previously asked about this repository.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_visited_files",
            "description": "Get list of files already read in this session to avoid re-reading.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "final_answer",
            "description": (
                "Submit your final answer. This TERMINATES the research session. "
                "Call only when you have enough information to give a complete, accurate answer."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "answer": {
                        "type": "string",
                        "description": "Complete answer to the user's question",
                    },
                    "confidence": {
                        "type": "string",
                        "enum": ["high", "medium", "low"],
                    },
                    "references": {
                        "type": "array",
                        "description": "Key files/functions that support the answer",
                        "items": {
                            "type": "object",
                            "properties": {
                                "file_path": {"type": "string"},
                                "start_line": {"type": "integer"},
                                "end_line": {"type": "integer"},
                                "note": {"type": "string"},
                            },
                        },
                    },
                },
                "required": ["answer", "confidence", "references"],
            },
        },
    },
]
