"""Pure path classifiers for test files, test support files, and non-code files."""

from __future__ import annotations

import posixpath
import re

TEST_PATH_RE = re.compile(
    r"(?:^|/)(?:tests?|__tests__)/"
    r"|\.(?:test|spec)\.[^/]+$"
    r"|(?:^|/)test_[^/]+\.py$"
    r"|_test\.(?:py|go|rs)$",
    re.IGNORECASE,
)

TEST_SUPPORT_RE = re.compile(
    r"(?:^|/)conftest\.py$"
    r"|(?:^|/)(?:__mocks__|__fixtures__|__snapshots__|fixtures)/",
    re.IGNORECASE,
)

NON_CODE_DIR_RE = re.compile(r"(?:^|/)docs/", re.IGNORECASE)

NON_CODE_EXTS: frozenset[str] = frozenset({
    ".md",
    ".mdx",
    ".txt",
    ".rst",
    ".adoc",
    ".svg",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".ico",
    ".pdf",
    ".woff",
    ".woff2",
})

NON_CODE_BASENAMES: frozenset[str] = frozenset({
    "LICENSE",
    "NOTICE",
    "CHANGELOG",
    "AUTHORS",
    ".gitignore",
    ".gitattributes",
    ".editorconfig",
    ".dockerignore",
    ".nvmrc",
    ".python-version",
})

NON_CODE_BASENAME_PREFIXES: tuple[str, ...] = (
    "LICENSE.",
    "CHANGELOG.",
    ".prettierrc",
)


def norm_path(path: str) -> str:
    """Normalize a repo-relative path without leading './' or '/'."""
    s = path.strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s.lstrip("/")


def is_test_file(path: str) -> bool:
    """Return True when path looks like a test file."""
    return bool(TEST_PATH_RE.search(norm_path(path)))


def is_test_support_file(path: str) -> bool:
    """Return True when path is shared test support/fixture/snapshot code."""
    return bool(TEST_SUPPORT_RE.search(norm_path(path)))


def is_non_code_file(path: str) -> bool:
    """Return True when path is documentation, image/font asset, or repo metadata."""
    norm = norm_path(path)
    if NON_CODE_DIR_RE.search(norm):
        return True
    base = posixpath.basename(norm)
    if base in NON_CODE_BASENAMES or base.startswith(NON_CODE_BASENAME_PREFIXES):
        return True
    _, ext = posixpath.splitext(base)
    return ext.lower() in NON_CODE_EXTS


def requires_red_test(path: str) -> bool:
    """Return True when editing path requires a prior red test on builder/implement."""
    return not is_test_file(path) and not is_test_support_file(path) and not is_non_code_file(path)
