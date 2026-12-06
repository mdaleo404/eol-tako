"""Public entry point for the web interface.

The implementation lives in :mod:`eol_tako.webapp`; this module keeps the
long-standing ``eol_tako.web:create_app`` import path working.
"""

from .webapp import create_app

__all__ = ["create_app"]
