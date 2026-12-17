"""Explain .gitignore decisions and flag patterns that don't do what
their author probably meant."""

from .cli import (Explanation, Finding, ParsedFile, Pattern,
                  explain_path, lint, main, matches, parse_text)

__version__ = "0.1.0"
__all__ = ["parse_text", "explain_path", "lint", "matches", "main",
           "Pattern", "Finding", "ParsedFile", "Explanation",
           "__version__"]
