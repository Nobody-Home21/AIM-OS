# AIM OS 0.5.12 — Non-Disruptive Background Sync

## Problem

The Control Center polling timer called the same refresh path as the manual Refresh button. That path re-rendered the current panel with `innerHTML`, destroying browser interaction state every polling cycle.

## New behavior

- Background polling fetches `/aim/v05/overview` every 5 seconds only while the page is visible.
- It updates the health/sync indicators and safe Overview metrics in place.
- When Jobs is active, job state, progress and JSON/log content are patched into keyed rows without rebuilding the table or closing `<details>`.
- Other active pages are never automatically re-rendered.
- `Refresh view` is the explicit full-panel refresh operation.
- Navigation renders the destination page once with fresh API data.
- Queuing runtime, worker or interface/agent jobs no longer schedules a delayed panel re-render.
- The active tab is retained in `sessionStorage`.

This behavior applies to both Windows-hosted Vagrant deployments and native Linux because the Control Center is part of the shared core.
