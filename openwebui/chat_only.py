"""
title: Chat only
description: Sends the model nothing but the chat: no tools, skills, memories, files or web search, even if they are switched on in the chat.
version: 1.1
"""


class Filter:
    def inlet(self, body: dict) -> dict:
        """The capabilities of a model entry don't stop tools that the user picks in the chat, and their descriptions alone can fill a small context."""
        for key in ('tools', 'tool_choice', 'tool_ids', 'skill_ids', 'machine_id', 'terminal_id', 'features', 'files'):
            body.pop(key, None)
        return body

    def request(self, body: dict) -> dict:
        """The chat inside Notes adds its own tools after `inlet`."""
        for key in ('tools', 'tool_choice'):
            body.pop(key, None)
        return body
