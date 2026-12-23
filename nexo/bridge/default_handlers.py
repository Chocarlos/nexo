"""Composicion de handlers opcionales y features: un solo registro para Desktop."""

from collections.abc import Mapping

from nexo.bridge.handlers import RequestHandler
from nexo.bridge.handlers.approval_controls import features as approval_control_features
from nexo.bridge.handlers.approval_controls import handlers as approval_control_handlers
from nexo.bridge.handlers.approvals import features as approval_features
from nexo.bridge.handlers.approvals import handlers as approval_handlers
from nexo.bridge.handlers.attachment_extraction import features as attachment_edit_features
from nexo.bridge.handlers.attachment_extraction import handlers as attachment_edit_handlers
from nexo.bridge.handlers.cloud_policy import features as cloud_policy_features
from nexo.bridge.handlers.cloud_policy import handlers as cloud_policy_handlers
from nexo.bridge.handlers.diagnostics import features as diagnostics_view_features
from nexo.bridge.handlers.diagnostics import handlers as diagnostics_view_handlers
from nexo.bridge.handlers.graph import features as graph_features
from nexo.bridge.handlers.graph import handlers as graph_handlers
from nexo.bridge.handlers.history import features as history_view_features
from nexo.bridge.handlers.history import handlers as history_view_handlers
from nexo.bridge.handlers.isolation import features as isolation_features
from nexo.bridge.handlers.isolation import handlers as isolation_handlers
from nexo.bridge.handlers.library import features as library_view_features
from nexo.bridge.handlers.library import handlers as library_view_handlers
from nexo.bridge.handlers.library_actions import features as library_action_features
from nexo.bridge.handlers.library_actions import handlers as library_action_handlers
from nexo.bridge.handlers.memory import features as memory_view_features
from nexo.bridge.handlers.memory import handlers as memory_view_handlers
from nexo.bridge.handlers.memory_actions import features as memory_actions_features
from nexo.bridge.handlers.memory_actions import handlers as memory_actions_handlers
from nexo.bridge.handlers.mission_controls import features as mission_controls_features
from nexo.bridge.handlers.mission_controls import handlers as mission_controls_handlers
from nexo.bridge.handlers.mission_extras import features as mission_extras_features
from nexo.bridge.handlers.mission_extras import handlers as mission_extras_handlers
from nexo.bridge.handlers.missions import features as mission_view_features
from nexo.bridge.handlers.missions import handlers as mission_view_handlers
from nexo.bridge.handlers.model_management import features as model_management_features
from nexo.bridge.handlers.model_management import handlers as model_management_handlers
from nexo.bridge.handlers.observability import features as observability_view_features
from nexo.bridge.handlers.observability import handlers as observability_view_handlers
from nexo.bridge.handlers.release_channel import features as release_channel_features
from nexo.bridge.handlers.release_channel import handlers as release_channel_handlers
from nexo.bridge.handlers.review import features as review_features
from nexo.bridge.handlers.review import handlers as review_handlers
from nexo.bridge.handlers.turn_modes import features as mode_features
from nexo.bridge.handlers.turn_modes import handlers as mode_handlers
from nexo.bridge.protocol import REQ_RECOVERY_DECIDE
from nexo.bridge.recovery import handle_decision


def default_request_handlers() -> dict[str, RequestHandler]:
    result: dict[str, RequestHandler] = {}
    result.update(approval_handlers())
    result.update(approval_control_handlers())
    result.update(attachment_edit_handlers())
    result.update(cloud_policy_handlers())
    result.update(diagnostics_view_handlers())
    result.update(graph_handlers())
    result.update(history_view_handlers())
    result.update(isolation_handlers())
    result.update(library_view_handlers())
    result.update(library_action_handlers())
    result.update(memory_actions_handlers())
    result.update(model_management_handlers())
    result.update(memory_view_handlers())
    result.update(mission_extras_handlers())
    result.update(mission_controls_handlers())
    result.update(mission_view_handlers())
    result.update(observability_view_handlers())
    result.update(release_channel_handlers())
    result.update(review_handlers())
    result[REQ_RECOVERY_DECIDE] = handle_decision
    result.update(mode_handlers())
    return result


def registered_features(registry: Mapping[str, RequestHandler], attachments: object | None) -> dict[str, int]:
    result: dict[str, int] = {}
    result.update(approval_features(registry))
    result.update(approval_control_features(registry))
    result.update(attachment_edit_features(registry, attachments))
    result.update(cloud_policy_features(registry))
    result.update(diagnostics_view_features(registry))
    result.update(graph_features(registry))
    result.update(history_view_features(registry))
    result.update(isolation_features(registry))
    result.update(library_view_features(registry))
    result.update(library_action_features(registry))
    result.update(memory_actions_features(registry))
    result.update(model_management_features(registry))
    result.update(memory_view_features(registry))
    result.update(mission_extras_features(registry))
    result.update(mission_controls_features(registry))
    result.update(mission_view_features(registry))
    result.update(observability_view_features(registry))
    result.update(release_channel_features(registry))
    result.update(review_features(registry))
    result.update(mode_features(registry))
    return result
