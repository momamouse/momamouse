"""Test setup, uses a temp CONFIG_DIR"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("CONFIG_DIR", tempfile.mkdtemp(prefix="momamouse-test-config-"))
os.chdir(ROOT)  # schema paths are relative to the working directory
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import pytest


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Stops tests making real requests"""
    import requests

    def refuse(*args, **kwargs):
        raise AssertionError(f"Tests must not make real HTTP requests: {args[:2]}")

    monkeypatch.setattr(requests, "request", refuse)
    monkeypatch.setattr(requests.Session, "request", refuse)
