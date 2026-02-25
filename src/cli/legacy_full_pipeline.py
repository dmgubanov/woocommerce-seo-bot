# FILE: src/cli/legacy_full_pipeline.py
# VERSION: 1.0.0
# START_MODULE_CONTRACT
# PURPOSE: Preserve one-shot legacy pipeline execution for compatibility.
# SCOPE: Run export flow and optionally run import flow based on auto-approve flag.
# INPUTS: argv sequence.
# OUTPUTS: integer exit code.
# DEPENDS: M-EXPORT, M-IMPORT.
# LINKS: M-LEGACY.
# END_MODULE_CONTRACT
#
# START_MODULE_MAP
# run_legacy_pipeline - compatibility wrapper for full-cycle execution.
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
from src.core.seo_import_service import SeoImportService


# START_CONTRACT: run_legacy_pipeline
# PURPOSE: Execute export then import workflows in one command.
# INPUTS: optional argv list.
# OUTPUTS: 0 on success, 1 on failure.
# SIDE_EFFECTS: writes export file and can update remote WooCommerce records.
# LINKS: M-LEGACY.
# END_CONTRACT: run_legacy_pipeline
def run_legacy_pipeline(argv: list[str] | None = None) -> int:
    # START_BLOCK_PARSE_ARGS
    parser = argparse.ArgumentParser(description="Legacy full-cycle SEO pipeline.")
    parser.add_argument("--force-import", action="store_true")
    args = parser.parse_args(argv)
    # END_BLOCK_PARSE_ARGS

    # START_BLOCK_RUN_PIPELINE
    export_service = SeoExportService()
    try:
        export_service.run_export()
        should_import = bool(args.force_import or export_service.config.auto_approve)
        if should_import:
            import_service = SeoImportService(woo_gateway=export_service.woo_gateway)
            import_service.run_import()
        else:
            export_service.logger.info(
                "[LegacyFullPipeline][run_legacy_pipeline][RUN_PIPELINE] "
                "Import skipped (AUTO_APPROVE disabled, use --force-import)."
            )
        return 0
    except Exception as exc:
        export_service.logger.error("[LegacyFullPipeline][run_legacy_pipeline][RUN_PIPELINE] %s", exc)
        return 1
    # END_BLOCK_RUN_PIPELINE


def runLegacyPipeline(argv: list[str] | None = None) -> int:
    """Compatibility alias for development-plan export name."""
    return run_legacy_pipeline(argv)


def main(argv: list[str] | None = None) -> int:
    return run_legacy_pipeline(argv)


if __name__ == "__main__":
    raise SystemExit(main())
