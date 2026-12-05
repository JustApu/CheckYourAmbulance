"""Authorized, target-bound channel-group membership for view-as WebSockets (TEN-15)."""


def _authorized(scope, group):
    from cya.view_as.context import current_frame, guard_effect

    frame = current_frame()
    scope_context = scope.get("cya_view_as_context")
    if frame is None:
        if scope_context is not None:
            raise RuntimeError("view-as WebSocket context is not bound")
        return False
    groups = scope.get("cya_view_as_groups", ())
    if scope_context != frame.context or not isinstance(groups, (set, frozenset, tuple, list)):
        guard_effect("CHANNEL_LAYER_WRITE")
    if group not in groups:
        guard_effect("CHANNEL_LAYER_WRITE")
    return True


async def subscribe(scope, channel_layer, group, channel):
    """Join a group the trusted #417 resolver placed in the target's allowed group set."""
    _authorized(scope, group)
    return await channel_layer.group_add(group, channel)


async def unsubscribe(scope, channel_layer, group, channel):
    """Leave a group only if it was authorized for this view-as connection."""
    _authorized(scope, group)
    return await channel_layer.group_discard(group, channel)
