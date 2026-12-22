"""SWISS Dispatch version + release identity.

``__version__`` is the source default (bump it for local/dev builds). The release
workflow (or ``scripts/build_exe.py --version X.Y.Z --repo owner/name``) writes
``app/_build_info.py`` (git-ignored) with the tag version and the GitHub repository
so the packaged exe knows where to fetch its updates.
"""
from __future__ import annotations

__version__ = "0.15.14"

try:  # generated for release builds only
    from ._build_info import BUILD_REPO, BUILD_VERSION  # type: ignore[attr-defined]
except Exception:  # noqa: BLE001 - plain source checkout / dev build
    BUILD_REPO, BUILD_VERSION = "", ""


def app_version() -> str:
    """Version reported by this build (release tag version, else the source version)."""
    return str(BUILD_VERSION or __version__).strip().lstrip("vV")


def build_repo() -> str:
    """GitHub ``owner/repo`` baked into a release build (empty for dev builds)."""
    return str(BUILD_REPO or "").strip().strip("/")
