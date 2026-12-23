"""Portable, declarative skills for Nexo.

Skills describe reusable agent instructions and the tools they may request.  The
catalogue path is intentionally static: discovering a skill never imports or
executes third-party code.
"""

from nexo.skills.catalog import discover_skill_catalog
from nexo.skills.installer import SkillInstaller
from nexo.skills.loader import SkillLoadResult, discover_skills, load_skill
from nexo.skills.manifest import SkillManifest
from nexo.skills.runtime import SkillRuntime, SkillRuntimeResult
from nexo.skills.state import SkillStateStore

__all__ = [
    "SkillLoadResult",
    "SkillManifest",
    "SkillRuntime",
    "SkillRuntimeResult",
    "SkillStateStore",
    "SkillInstaller",
    "discover_skill_catalog",
    "discover_skills",
    "load_skill",
]
