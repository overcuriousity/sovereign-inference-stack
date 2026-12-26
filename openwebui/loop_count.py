"""
title: Loop count
description: Lets the slider next to the message box choose how many loops the model runs. Used only by the models it is switched on for.
version: 1.0
"""


class Filter:
    def inlet(self, body: dict, __model__: dict = None) -> dict:
        """The control sends `loops`. The number is fixed when the model loads, so each one is a model of its own: `<name>:<loops>`."""
        loops = body.pop('loops', None)
        base = ((__model__ or {}).get('info') or {}).get('base_model_id') or ''
        if loops is not None and ':' in base:
            # Only in this body: `__request__` is shared with other models that answer the same message.
            # A system prompt set on the entry itself is not applied this way.
            body['model'] = f'{base.rpartition(":")[0]}:{int(loops)}'
        return body
