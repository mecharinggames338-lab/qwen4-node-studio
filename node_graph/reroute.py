# SPDX-License-Identifier: GPL-3.0-or-later
"""
Qwen4 Comfy & Node Studio — NodeReroute (wire bend-point) resolution.

``NodeReroute`` nodes are pure wire-routing helpers: they carry no data of
their own and have **no** ``execute()`` method. A link whose source (or
target) is a reroute does not describe the real data flow — the real source
is whatever feeds the reroute's input, possibly through further reroutes.

This module provides the resolvers shared by the executor, the graph cache,
the static audit and the workflow serializer, so reroute "bend points" on
wires are transparently skipped:

* :func:`resolve_reroute_source` walks *upstream* (reroute input link → ...)
  until it reaches a link whose source is a real node, and returns that
  link's ``from_socket``.
* :func:`resolve_reroute_target` walks *downstream* symmetrically and returns
  the real ``to_socket``.
* :func:`is_reroute` is a cheap predicate for the execution loops.

The helpers are deliberately bpy-free (they only read attributes of the
node/link objects handed to them), which keeps them unit-testable.
"""

REROUTE_BL_IDNAME = "NodeReroute"
"""bl_idname of Blender's built-in reroute node."""

_MAX_REROUTE_DEPTH = 100
"""Safety cap for reroute-chain walking (guards pathological graphs)."""


def is_reroute(node):
    """True when *node* is a built-in ``NodeReroute`` bend point."""
    return (
        node is not None
        and getattr(node, "bl_idname", "") == REROUTE_BL_IDNAME
    )


def _first_socket_link(socket_collection):
    """Return the first link of the collection's first socket, or None.

    Reroute nodes expose exactly one input / one output socket, so the first
    socket is the one that carries the (single) wire.
    """
    try:
        if len(socket_collection) == 0:
            return None
        first = socket_collection[0]
        if first.links:
            return first.links[0]
    except (TypeError, IndexError, AttributeError):
        pass
    return None


def resolve_reroute_source(link):
    """Resolve *link* through NodeReroute chains to the real source socket.

    A link whose ``from_node`` is a ``NodeReroute`` does not carry data of its
    own — the reroute merely bends the wire. This helper walks upstream
    (``reroute input link`` → ``reroute output link`` → ...) until it reaches
    a link whose source is a real node, and returns that link's
    ``from_socket``.

    Returns the original ``link.from_socket`` when no reroute is involved. For
    a broken reroute (its input is unlinked) the reroute's own output socket is
    returned, so callers always receive a usable socket. Returns ``None`` only
    when *link* itself is ``None``.
    """
    if link is None:
        return None
    from_socket = link.from_socket
    current = link
    for _ in range(_MAX_REROUTE_DEPTH):
        from_node = getattr(current, "from_node", None)
        if not is_reroute(from_node):
            return from_socket
        upstream = _first_socket_link(from_node.inputs)
        if upstream is None:
            # Broken reroute: nothing upstream to resolve to.
            return from_socket
        current = upstream
        from_socket = current.from_socket
    return from_socket


def resolve_reroute_target(link):
    """Resolve *link* through NodeReroute chains to the real target socket.

    Mirror image of :func:`resolve_reroute_source`: walks downstream while the
    link's ``to_node`` is a ``NodeReroute`` and returns the real ``to_socket``.
    Used by the static audit to compare the true source/target socket types
    across a reroute chain (reroute sockets report a generic type and would
    otherwise produce false type-mismatch errors).
    """
    if link is None:
        return None
    to_socket = link.to_socket
    current = link
    for _ in range(_MAX_REROUTE_DEPTH):
        to_node = getattr(current, "to_node", None)
        if not is_reroute(to_node):
            return to_socket
        downstream = _first_socket_link(to_node.outputs)
        if downstream is None:
            # Broken reroute: nothing downstream to resolve to.
            return to_socket
        current = downstream
        to_socket = current.to_socket
    return to_socket