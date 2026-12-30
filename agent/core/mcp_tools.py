"""Shared MCP tool definitions (stdio + Streamable HTTP connector).

Single source of truth so both entrances expose exactly the same 18
tools. Confirmation approval and admin operations are deliberately
absent: approval happens in the control center by the human.
"""

def _schema(props, required=()):
    return {"type": "object", "properties": props, "required": list(required)}

_STR = {"type": "string"}
TOOLS = [
    ("pc_health", "GET", "/health", None,
     "Agent health: version, permission tiers, allowed roots, emergency-stop state.", _schema({})),
    ("pc_selfcheck", "GET", "/selfcheck", None,
     "Self-check of agent and local bridges (FlaUI, Apollo).", _schema({})),
    ("pc_metrics", "GET", "/metrics", None,
     "Action metrics, undo depth, config errors.", _schema({})),
    ("pc_list_files", "GET", "/files/list", "query",
     "List a directory inside the allowed roots.", _schema({"path": _STR})),
    ("pc_read_file", "GET", "/files/read", "query",
     "Read a UTF-8 text file inside the allowed roots.", _schema({"path": _STR}, ["path"])),
    ("pc_write_file", "POST", "/files/write", "body",
     "Write a text file inside the allowed roots. May return pending_confirmation; "
     "the write only happens after the human approves in the control center.",
     _schema({"path": _STR, "content": _STR}, ["path", "content"])),
    ("pc_exec", "POST", "/exec", "body",
     "Run a shell command with cwd inside the allowed roots. May return "
     "pending_confirmation instead of executing.",
     _schema({"cmd": _STR, "cwd": _STR, "timeout": {"type": "integer"}}, ["cmd"])),
    ("pc_screenshot", "GET", "/screenshot", "image",
     "Screenshot of the desktop as JPEG image content. Optional region 'x,y,w,h'.",
     _schema({"width": {"type": "integer"}, "quality": {"type": "integer"}, "region": _STR})),
    ("pc_ui_windows", "POST", "/ui/windows", "body",
     "List desktop windows via UI Automation.", _schema({})),
    ("pc_ui_tree", "POST", "/ui/tree", "body",
     "UI Automation snapshot of a window (structured controls, no screenshot guessing).",
     _schema({"window": _STR})),
    ("pc_ui_click", "POST", "/ui/click", "body",
     "Click a UI element / coordinates. Subject to permission + confirmation policy.",
     _schema({"x": {"type": "integer"}, "y": {"type": "integer"},
              "name": _STR, "window": _STR, "screenshot_id": _STR})),
    ("pc_ui_wait", "POST", "/ui/wait", "body",
     "Wait for a UI element to appear.", _schema({"name": _STR, "timeout": {"type": "integer"}})),
    ("pc_launch", "POST", "/launch", "body",
     "Launch an application (minimized by default).",
     _schema({"app": _STR, "args": _STR, "minimize": {"type": "boolean"}}, ["app"])),
    ("pc_clipboard_get", "POST", "/clipboard/get", "body",
     "Read clipboard text.", _schema({})),
    ("pc_clipboard_set", "POST", "/clipboard/set", "body",
     "Set clipboard text. May return pending_confirmation.", _schema({"text": _STR}, ["text"])),
    ("pc_ocr", "POST", "/ocr", "body",
     "OCR a screen region ('x,y,w,h'), returns text with word boxes.", _schema({"region": _STR})),
    ("pc_confirmations", "GET", "/confirmations", None,
     "List YOUR actions waiting for human confirmation (summary + "
     "id prefix only; approval happens in the control center).",
     _schema({})),
    ("pc_undo", "POST", "/undo", "body",
     "Undo the last reversible action.", _schema({})),
]
