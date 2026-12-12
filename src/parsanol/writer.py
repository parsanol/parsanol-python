"""The reverse writer: emission templates keyed by the bound attribute,
rendered over the model's value map by the engine (parsanol >= 1.8.1) -- the
half of GetPut a runtime checks by parsing the result again.

The map's own order is the output's order, which is the order the bindings
produced it in. A value with no template is refused rather than skipped:
writing it would silently drop it.
"""

from __future__ import annotations

import json

from . import _ffi


def render_templates(values, templates) -> str:
    """Render a value map through the emission templates keyed by its
    attributes (`{"attribute": "{field} ..."}`), in the map's own order.

    Raises ParsanolError when a value has no template, or when a template
    names a field the captures do not carry: the writer never drops a value
    silently.
    """
    return _ffi.render_templates(
        json.dumps(values, ensure_ascii=False),
        json.dumps(templates, ensure_ascii=False),
    )
