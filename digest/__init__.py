"""kita-digest — scheduled email digest / notification pipeline.

Four stages, independently testable: collect -> generate -> render -> send.
"""

__version__ = "0.1.0"

from .formatter import EmailFormatter
from .pipeline import DigestGenerator, get_selectors, lambda_handler
from .sections import SectionSelector
from .sender import EmailSender

__all__ = [
    "DigestGenerator",
    "EmailFormatter",
    "EmailSender",
    "SectionSelector",
    "get_selectors",
    "lambda_handler",
    "__version__",
]
