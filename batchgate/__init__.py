"""batchgate: block bad data batches on broken rules, not on ordinary change."""
from .gate import Gate, Verdict, Break

__all__ = ["Gate", "Verdict", "Break"]
__version__ = "0.3.1"
