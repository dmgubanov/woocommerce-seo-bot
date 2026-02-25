# FILE: src/cli/send_seo_command.py
# VERSION: 1.0.0
# START_MODULE_CONTRACT
# PURPOSE: Provide CLI entrypoint for approved SEO import workflow.
# SCOPE: Initialize import service, apply updates, and return exit code.
# INPUTS: argv sequence.
# OUTPUTS: integer exit code.
# DEPENDS: M-IMPORT.
# LINKS: M-CLI-SEND.
# END_MODULE_CONTRACT
#
# START_MODULE_MAP
# main - CLI entrypoint for SeoImportService.run_import.
# END_MODULE_MAP
#
# START_CHANGE_SUMMARY
# LAST_CHANGE: v1.0.0 - initial GRACE module implementation.
# END_CHANGE_SUMMARY

from __future__ import annotations

import argparse
import pathlib
import sys

if __package__ is None or __package__ == "":
    sys.path.append(str(pathlib.Path(__file__).resolve().parents[2]))

from src.core.seo_import_service import SeoImportService


# START_CONTRACT: main
# PURPOSE: Run import service from command line and return process status code.
# INPUTS: optional argv list.
# OUTPUTS: 0 on success, 1 on failure.
# SIDE_EFFECTS: updates WooCommerce products and export file timestamps.
# LINKS: M-CLI-SEND.
# END_CONTRACT: main
def main(argv: list[str] | None = None) -> int:
    # START_BLOCK_PARSE_ARGS
    parser = argparse.ArgumentParser(description="Apply approved SEO drafts to WooCommerce.")
    parser.add_argument("--export-file", type=str, default=None)
    args = parser.parse_args(argv)
    # END_BLOCK_PARSE_ARGS

    # START_BLOCK_RUN_SERVICE
    service = SeoImportService()
    try:
        service.run_import(export_file=args.export_file)
        return 0
    except Exception as exc:
        service.logger.error("[SendSeoCommand][main][RUN_SERVICE] %s", exc)
        return 1
    # END_BLOCK_RUN_SERVICE


if __name__ == "__main__":
    raise SystemExit(main())

