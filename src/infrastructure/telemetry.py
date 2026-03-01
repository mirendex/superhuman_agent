import time
import functools
import uuid
from contextvars import ContextVar
from typing import Callable

from src.utils.logger import logger

# Context for Trace ID
_trace_id_ctx: ContextVar[str | None] = ContextVar("trace_id", default=None)

def get_trace_id():
    return _trace_id_ctx.get()

def set_trace_id(tid):
    _trace_id_ctx.set(tid)

def trace_span(op_name: str):
    """Decorator for creating tracing spans."""
    def decorator(func: Callable):
        @functools.wraps(func)
        async def wrapper(*args, **kwargs):
            start_time = time.time()
            current_trace = get_trace_id() or str(uuid.uuid4())
            set_trace_id(current_trace)

            logger.debug(f"▶ span_start | op={op_name} | trace={current_trace[:8]}")

            try:
                result = await func(*args, **kwargs)
                duration = round((time.time() - start_time) * 1000, 2)
                logger.debug(f"✓ span_end   | op={op_name} | {duration}ms | trace={current_trace[:8]}")
                return result
            except Exception as e:
                duration = round((time.time() - start_time) * 1000, 2)
                logger.error(f"✗ span_error | op={op_name} | {duration}ms | {e} | trace={current_trace[:8]}")
                raise

        return wrapper
    return decorator
