# Product

<!-- impeccable:product-schema 1 -->

## Platform
adaptive

## Product Purpose
A portable desktop front end for the existing Antigravity patcher and updater.
Users can inspect component state, apply patches, restore backups, and reapply
patches after application updates without using a terminal.

## Stack
Existing Python standard-library patch engine and Tk desktop UI. Package Python
and Tk with the application; the end user does not install Python.

## Capabilities and Constraints
Deliver Windows .exe and macOS .app. Preserve standalone manager.py, signature
uniqueness checks, architecture routing, backups, verification and rollback.
Official installer updates are available on Windows. macOS uses the native
Antigravity updater followed by reapplying the patch.
No required runtime dependency may be introduced without explicit approval.

## Brand Commitments
Compact native desktop utility following the original agy-manager workflow.
One window with a component table, actions, automation settings and visible log.
Preserve familiar system controls; no imitation Apple design or decorative UI.
Russian interface with clear action labels and visible progress/errors.

## Evidence on Hand
agy_gui.py implements patch/restore, Windows installer updates, a watcher and
signature updates. tests/test_manager.py covers the patch engine.
