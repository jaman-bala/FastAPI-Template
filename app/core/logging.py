import logging
from typing import Literal

import structlog
from structlog.typing import Processor


def configure_logging(mode: Literal["PROD", "DEV", "test"]) -> None:
    """structlog и stdlib пишут через один форматтер: логи uvicorn и SQLAlchemy в том же формате."""
    shared: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
    ]
    # Traceback без локальных переменных: в них бывают секреты
    renderer_chain: list[Processor]
    if mode == "PROD":
        renderer_chain = [
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ]
    else:
        renderer_chain = [
            structlog.dev.ConsoleRenderer(exception_formatter=structlog.dev.plain_traceback)
        ]

    structlog.configure(
        processors=[*shared, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    handler = logging.StreamHandler()
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=shared,
            processors=[
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                *renderer_chain,
            ],
        )
    )
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(logging.INFO)

    # uvicorn ставит свои обработчики; пусть пишет через корневой
    for name in ("uvicorn", "uvicorn.error"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True
    # Запросы логирует RequestContextMiddleware
    logging.getLogger("uvicorn.access").disabled = True

    # SQL в лог только в DEV. echo=True у engine не используем: он добавляет свой обработчик
    # в другом формате, и строки дублируются
    logging.getLogger("sqlalchemy.engine").setLevel(
        logging.INFO if mode == "DEV" else logging.WARNING
    )
