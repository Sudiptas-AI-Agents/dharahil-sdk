from .client import DharaHILClient
from .context import DisplayHints, ToolContext
from .errors import Denied, NotApproved, NotExecutable, Rejected
from .interceptor import ToolExecutionInterceptor, InterceptorResult

# Backward compatibility
DharaClient = DharaHILClient

__all__ = [
    "DharaHILClient",
    "DharaClient",
    "DisplayHints",
    "ToolContext",
    "ToolExecutionInterceptor",
    "InterceptorResult",
    "NotApproved",
    "Rejected",
    "Denied",
    "NotExecutable",
]

