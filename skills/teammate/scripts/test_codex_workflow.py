# Copyright 2026 yangchenghan2515
# SPDX-License-Identifier: Apache-2.0
"""Tests for scripts/codex_workflow.py.

Works from both layouts (repo skills/teammate/scripts and installed
~/.claude/skills/teammate/scripts): scripts/ sits three levels up either way.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import codex_workflow as cw


def test_no_dispatch_confirmation_gate():
    # Dispatch starts straight away, no dialog (remote control can't click one).
    assert not hasattr(cw, "confirm_codex_dispatch")
