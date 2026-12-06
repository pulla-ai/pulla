"""Minimal HTTP API for Pulla, including the admin-only template assistant."""

from pulla.server.app import create_app

__all__ = ["create_app"]
