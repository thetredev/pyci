"""Handler registry: user code subscribes to events with the `on` decorator."""

from collections import defaultdict
from collections.abc import Callable

from pyci.context import Context
from pyci.events import Event, EventType

type Handler = Callable[[Context, Event], None]


class Registry:
    def __init__(self) -> None:
        self._handlers: defaultdict[EventType, list[Handler]] = defaultdict(list)

    def on(self, event_type: EventType) -> Callable[[Handler], Handler]:
        def decorator(handler: Handler) -> Handler:
            self._handlers[event_type].append(handler)
            return handler

        return decorator

    def handlers_for(self, event_type: EventType) -> list[Handler]:
        return list(self._handlers[event_type])

    def dispatch(self, context: Context, event: Event) -> int:
        """Run all handlers for the event in registration order; return how many ran."""
        handlers = self.handlers_for(event.type)
        for handler in handlers:
            handler(context, event)
        return len(handlers)


default_registry = Registry()
on = default_registry.on
