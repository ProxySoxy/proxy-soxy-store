"""Proxy Soxy Embed. The merchant SDK has no third-party dependencies."""

from .client import APIError, Client

__all__ = ("Client", "APIError")
__version__ = "2.0.0"
