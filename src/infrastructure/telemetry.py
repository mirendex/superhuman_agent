import json
import time
import functools
import logging
import uuid
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any, Callable

# Настройка структурного логгера
class JsonFormatter(logging.Formatter):
    def format(self, record):
        log_obj = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "message": record.getMessage(),
            "module": record.module,
            "funcName": record.funcName,
            "trace_id": getattr(record, "trace_id", None)
        }
        if hasattr(record, "props"):
            log_obj.update(record.props)
        return json.dumps(log_obj, ensure_ascii=False)

logger = logging.getLogger("LifeOS")
handler = logging.StreamHandler()
handler.setFormatter(JsonFormatter())
logger.addHandler(handler)
logger.setLevel(logging.INFO)

# Контекст для Trace ID
_trace_id_ctx: ContextVar[str | None] = ContextVar("trace_id", default=None)

def get_trace_id():
    return _trace_id_ctx.get()

def set_trace_id(tid):
    _trace_id_ctx.set(tid)

def trace_span(op_name: str):
    """Декоратор для создания спанов трейсинга [cite: 545]"""
    def decorator(func: Callable):
        @functools.wraps(func)
        async def wrapper(*args, **kwargs):
            start_time = time.time()
            # Если trace_id еще нет, создаем новый (начало цепочки)
            current_trace = get_trace_id() or str(uuid.uuid4())
            set_trace_id(current_trace)
            
            # Лог входа (Start Span)
            logger.info(f"Start: {op_name}", extra={"props": {
                "event": "span_start", 
                "operation": op_name,
                "trace_id": current_trace,
                "inputs": str(args)[:200] # Обрезаем для краткости
            }})
            
            try:
                result = await func(*args, **kwargs)
                duration = round((time.time() - start_time) * 1000, 2)
                
                # Лог успеха (End Span)
                logger.info(f"End: {op_name}", extra={"props": {
                    "event": "span_end",
                    "operation": op_name,
                    "trace_id": current_trace,
                    "duration_ms": duration,
                    "status": "success"
                }})
                return result
            except Exception as e:
                duration = round((time.time() - start_time) * 1000, 2)
                # Лог ошибки
                logger.error(f"Error in {op_name}: {str(e)}", extra={"props": {
                    "event": "span_error",
                    "operation": op_name,
                    "trace_id": current_trace,
                    "duration_ms": duration,
                    "error": str(e)
                }})
                raise e
        return wrapper
    return decorator