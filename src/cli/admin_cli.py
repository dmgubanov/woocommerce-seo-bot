# FILE: src/cli/admin_cli.py
# VERSION: 1.0.0
# START_MODULE_CONTRACT
# PURPOSE: Provide interactive CLI for SEO pipeline operations.
# SCOPE: Show status, run export/import commands, and maintain state DB.
# INPUTS: terminal input choices.
# OUTPUTS: menu-driven command execution results.
# DEPENDS: M-EXPORT, M-IMPORT, M-STATE.
# LINKS: M-CLI-ADMIN.
# END_MODULE_CONTRACT
#
# START_MODULE_MAP
# main_menu - interactive menu loop for operator actions.
# show_status - report runtime status from env/state/export data.
# END_MODULE_MAP
#
# START_CHANGE_SUMMARY
# LAST_CHANGE: v1.0.0 - initial GRACE module implementation.
# END_CHANGE_SUMMARY

from __future__ import annotations

import json
import pathlib
import sys

if __package__ is None or __package__ == "":
    sys.path.append(str(pathlib.Path(__file__).resolve().parents[2]))

from src.core.seo_export_service import SeoExportService
from src.core.seo_import_service import SeoImportService
from src.data.state_repository import StateRepository
from src.integrations.woocommerce_gateway import WooCommerceGateway


# START_CONTRACT: show_status
# PURPOSE: Display current runtime configuration and processing summaries.
# INPUTS: None.
# OUTPUTS: None.
# SIDE_EFFECTS: prints to stdout.
# LINKS: M-CLI-ADMIN.
# END_CONTRACT: show_status
def show_status() -> None:
    # START_BLOCK_COLLECT_STATUS
    gateway = WooCommerceGateway()
    config = gateway.config
    state = StateRepository(db_path=config.state_db_path)
    stats = state.get_stats()
    # END_BLOCK_COLLECT_STATUS

    # START_BLOCK_PRINT_STATUS
    print("\n" + "=" * 64)
    print("WP-WOOCOMMERCE GRACE STATUS")
    print("=" * 64)
    print(f"WOO_URL: {config.woo_url}")
    print(f"LLM_MODEL: {config.llm_model}")
    print(f"SEO_PLUGIN: {config.seo_plugin}")
    print(f"DRY_RUN: {config.dry_run}")
    print(f"EXPORT_FILE: {config.export_file}")
    print(f"REQUEST_DELAY_SECONDS: {config.request_delay_seconds}")
    print(f"STATE_DB_PATH: {config.state_db_path}")
    print(f"STATE_STATS: {stats}")
    if pathlib.Path(config.export_file).exists():
        with open(config.export_file, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
        approved = sum(1 for item in payload.get("products", []) if item.get("approved") is True)
        print(f"EXPORT_PRODUCTS: {payload.get('total_products', 0)} (approved={approved})")
    else:
        print("EXPORT_PRODUCTS: file not found")
    print("=" * 64 + "\n")
    # END_BLOCK_PRINT_STATUS


def showStatus() -> None:
    """Compatibility alias for development-plan export name."""
    show_status()


def _reset_completed() -> None:
    gateway = WooCommerceGateway()
    state = StateRepository(db_path=gateway.config.state_db_path)
    deleted = state.clear_completed()
    print(f"Deleted completed rows: {deleted}")


def _reset_all() -> None:
    gateway = WooCommerceGateway()
    state = StateRepository(db_path=gateway.config.state_db_path)
    deleted = state.clear_all()
    print(f"Deleted all rows: {deleted}")


# START_CONTRACT: main_menu
# PURPOSE: Run operator menu loop for status, export, import, and state maintenance.
# INPUTS: None.
# OUTPUTS: None.
# SIDE_EFFECTS: executes CLI commands and mutates runtime data.
# LINKS: M-CLI-ADMIN.
# END_CONTRACT: main_menu
def main_menu() -> None:
    # START_BLOCK_MENU_LOOP
    while True:
        print("1. Show status")
        print("2. Run export (get)")
        print("3. Run import (send)")
        print("4. Clear completed state rows")
        print("5. Clear all state rows")
        print("0. Exit")
        choice = input("Select option: ").strip()
        if choice == "0":
            print("Exit")
            return
        if choice == "1":
            show_status()
        elif choice == "2":
            try:
                SeoExportService().run_export()
                print("Export completed")
            except Exception as exc:
                print(f"Export failed: {exc}")
        elif choice == "3":
            try:
                stats = SeoImportService().run_import()
                print(f"Import completed: {stats}")
            except Exception as exc:
                print(f"Import failed: {exc}")
        elif choice == "4":
            _reset_completed()
        elif choice == "5":
            _reset_all()
        else:
            print("Invalid option")
    # END_BLOCK_MENU_LOOP


def mainMenu() -> None:
    """Compatibility alias for development-plan export name."""
    main_menu()


if __name__ == "__main__":
    main_menu()
