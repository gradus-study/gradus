"""Standalone HTTP service for the teaching pipeline."""

from .app import create_app

__all__ = ["create_app"]
