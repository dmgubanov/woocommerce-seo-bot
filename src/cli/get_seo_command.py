# FILE: src/cli/get_seo_command.py
# VERSION: 1.0.0
# START_MODULE_CONTRACT
# PURPOSE: Provide CLI entrypoint for SEO export generation workflow.
# SCOPE: Initialize export service, execute run, and return process exit code.
# INPUTS: argv sequence.
# OUTPUTS: integer exit code.
# DEPENDS: M-EXPORT.
# LINKS: M-CLI-GET.
# END_MODULE_CONTRACT
#
# START_MODULE_MAP
# main - CLI entrypoint for SeoExportService.run_export.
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

from src.core.seo_export_service import SeoExportService


# START_CONTRACT: main
# PURPOSE: Run export service from command line and return process status code.
# INPUTS: optional argv list.
# OUTPUTS: 0 on success, 1 on failure.
# SIDE_EFFECTS: generates export file and logs messages.
# LINKS: M-CLI-GET.
# END_CONTRACT: main
def main(argv: list[str] | None = None) -> int:
    # START_BLOCK_PARSE_ARGS
    parser = argparse.ArgumentParser(description="Generate SEO drafts from WooCommerce products.")
    parser.add_argument("--target-products", type=int, default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--export-file", type=str, default=None)
    args = parser.parse_args(argv)
    # END_BLOCK_PARSE_ARGS

    # START_BLOCK_RUN_SERVICE
    options = {}
    if args.target_products is not None:
        options["target_products"] = args.target_products
    if args.dry_run:
        options["dry_run"] = True
    if args.export_file:
        options["export_file"] = args.export_file

    service = SeoExportService()
    try:
        service.run_export(run_options=options)
        return 0
    except Exception as exc:
        service.logger.error("[GetSeoCommand][main][RUN_SERVICE] %s", exc)
        return 1
    # END_BLOCK_RUN_SERVICE


if __name__ == "__main__":
    raise SystemExit(main())

