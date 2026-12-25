# agent/tools/__init__.py
from . import files, shell, web, memory, office, admin, skills  # noqa: F401
from . import parallel, automation, agentic, vision, interact, browser, computer  # noqa: F401
try:
    from . import mcp_bridge  # noqa: F401
except Exception:
    pass
from .registry import (schemas, call, TOOLS, register_external, set_cancel, get_cancel,  # noqa: F401
                       capture_context, apply_context, get_run, set_run)
