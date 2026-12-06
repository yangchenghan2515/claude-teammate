# Copyright 2026 yangchenghan2515
# SPDX-License-Identifier: Apache-2.0
from parallel_scheduler import _normalize_msys_path


def test_normalize_msys_path_preserves_posix_absolute_path():
    assert _normalize_msys_path("/Users/alice/out.md") == "/Users/alice/out.md"


def test_normalize_msys_path_converts_backslash_posix_path():
    assert _normalize_msys_path("\\Users\\alice\\out.md") == "/Users/alice/out.md"


def test_normalize_msys_path_converts_msys_drive_path():
    assert _normalize_msys_path("/c/Users/alice") == "C:\\Users\\alice"
