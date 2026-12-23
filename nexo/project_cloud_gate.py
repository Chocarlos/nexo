"""Politica del proyecto activo, subordinada a la configuracion global."""

from __future__ import annotations

import logging

from nexo.config import Settings
from nexo.conversation_scope import ConversationScope
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.project_cloud_policy import ProjectCloudPolicyStore

LOGGER = logging.getLogger(__name__)


def project_cloud_allowed(settings: Settings, resolver: FilesystemScopeResolver | None) -> bool:
    """El proyecto solo puede RESTRINGIR la nube; nunca la habilita por si solo.

    Sin proyecto, sin root privado o sin politica guardada se hereda la decision
    global (allow_cloud_fallback/privacy_mode/ask_before_cloud), que sigue
    aplicandose aparte. Una politica guardada deshabilitada o con consentimiento
    obsoleto bloquea; una politica ilegible falla cerrado y queda en el log.
    """
    if resolver is None:
        return True
    scope = resolver.conversation_scope
    if not isinstance(scope, ConversationScope) or not scope.has_project:
        return True
    if not ProjectCloudPolicyStore.supports_project_id(scope.project_id):
        return True
    root = getattr(resolver, "conversation_data_root", None) or settings.project_cloud_data_root
    if root is None:
        return True
    try:
        policy = ProjectCloudPolicyStore(root).load(scope)
    except (OSError, TypeError, ValueError) as exc:
        LOGGER.warning("Politica cloud del proyecto ilegible; cloud bloqueado: %s", exc)
        return False
    if not policy.configured:
        return True
    return policy.enabled and not policy.requires_reconsent
