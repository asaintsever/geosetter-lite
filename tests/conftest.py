"""Shared pytest fixtures for GeoSetter Lite tests."""
import os
from pathlib import Path

# Headless Qt platform for widget smoke tests (must be set before any
# QApplication/QGuiApplication instance is created).
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

FIXTURES_DIR = Path(__file__).parent / "fixtures"