"""Logging setup condiviso. Su Vercel stdout/stderr finiscono nei Runtime Logs,
quindi basta configurare logging standard una sola volta e usare
get_logger(__name__) in ogni modulo per poter risalire al problema dai log."""

import logging
import os

_CONFIGURED = False


def _configure():
    global _CONFIGURED
    if _CONFIGURED:
        return
    level = os.environ.get("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    _CONFIGURED = True


def get_logger(name):
    _configure()
    return logging.getLogger(name)
