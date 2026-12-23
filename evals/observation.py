"""Observe full model inputs in memory, only during the evaluated operation."""
import copy
import time
from contextvars import ContextVar

from x_claw.models.client import ModelRegistry


evaluating = ContextVar("evaluating", default=False)


class ObservedRegistry(ModelRegistry):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.calls = []

    async def chat(self, model, messages, tools=None, **kwargs):
        if not evaluating.get():
            return await super().chat(model, messages, tools, **kwargs)
        call = {"messages": copy.deepcopy(messages), "answer": None, "error": None}
        self.calls.append(call)
        started = time.perf_counter()
        try:
            call["answer"] = await super().chat(model, messages, tools, **kwargs)
            return call["answer"]
        except BaseException as exc:
            call["error"] = type(exc).__name__
            raise
        finally:
            call["duration_ms"] = round((time.perf_counter() - started) * 1000, 3)
