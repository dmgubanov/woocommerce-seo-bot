# FILE: src/common/logging_setup.py
# VERSION: 1.0.0
# START_MODULE_CONTRACT
# PURPOSE: Create consistent rotating logger instances for all runtime flows.
# SCOPE: Build file and stream handlers with stable formatting and levels.
# INPUTS: logger_name, log_file, optional log level.
# OUTPUTS: configured logging.Logger object.
# DEPENDS: M-CONFIG (parse_feature_flags), logging stdlib.
# LINKS: M-LOGGING, M-STATE, M-WOO, M-LLM, M-EXPORT, M-IMPORT.
# END_MODULE_CONTRACT
#
# START_MODULE_MAP
# build_logger - configure rotating file + console handlers once per logger.
# END_MODULE_MAP
#
# START_CHANGE_SUMMARY
# LAST_CHANGE: v1.0.0 - initial GRACE module implementation.
# END_CHANGE_SUMMARY

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler

from src.config.config_provider import parse_feature_flags


# START_CONTRACT: build_logger
# PURPOSE: Build or return a configured logger with rotating file support.
# INPUTS: logger_name, log_file, level.
# OUTPUTS: logger instance.
# SIDE_EFFECTS: Creates log files and attaches handlers.
# LINKS: M-LOGGING.
# END_CONTRACT: build_logger
def build_logger(
    logger_name: str,
    log_file: str,
    level: int = logging.INFO,
) -> logging.Logger:
    # START_BLOCK_GET_OR_CREATE_LOGGER
    logger = logging.getLogger(logger_name)
    logger.setLevel(level)
    if logger.handlers:
        return logger
    # END_BLOCK_GET_OR_CREATE_LOGGER

    # START_BLOCK_BUILD_HANDLERS
    flags = parse_feature_flags()
    max_bytes = int(flags.get("log_max_mb", 5)) * 1024 * 1024
    backup_count = int(flags.get("log_backup_count", 3))

    formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    # END_BLOCK_BUILD_HANDLERS

    # START_BLOCK_ATTACH_HANDLERS
    logger.addHandler(file_handler)
    logger.addHandler(stream_handler)
    # END_BLOCK_ATTACH_HANDLERS
    return logger


def buildLogger(logger_name: str, log_file: str, level: int = logging.INFO) -> logging.Logger:
    """Compatibility alias for development-plan export name."""
    return build_logger(logger_name=logger_name, log_file=log_file, level=level)
