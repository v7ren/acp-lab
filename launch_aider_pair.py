"""Starts the shared core with the Aider driver. Same command shape as gen/aider_adapter.py:
    <python with Aider> launch_aider_pair.py"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "core"))
import acp_core  # noqa: E402

acp_core.serve([sys.executable, os.path.join(HERE, "drivers", "aider_driver.py")], "aider-acp", "Aider")
