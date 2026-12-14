---
name: windows-desktop-automation
description: Safe Windows desktop inspection and UI automation using semantic UIA controls before raw coordinates.
tags: [desktop, windows, uia, automation, safety]
recommended_packs: [desktop, core]
---

# Windows Desktop Automation

Use the `desktop.*` tools to inspect and interact with Windows applications
through the isolated desktop controller.

## Core workflow

1. **Always inspect first.**
   - Call `desktop.list_windows` or `desktop.get_active_window` to see what is open.
   - Call `desktop.get_ui_elements` (optionally scoped by `window_title`) to
     read the pruned semantic UI Automation tree (`name`, `control_type`,
     `automation_id`, `bbox`, `enabled`) before attempting any interaction.
   - Use `desktop.capture_screen` when visual confirmation is needed; it saves
     a PNG artifact and returns the path and dimensions.

2. **Prefer semantic actions over raw coordinates.**
   - Use `desktop.focus_window` to bring the target window to the foreground.
   - Prefer `desktop.click_element` (matching `name`, `automation_id`, or
     `control_type`) over `desktop.click_mouse(x, y)`.
   - Fall back to `desktop.click_mouse`, `desktop.move_mouse`,
     `desktop.scroll_mouse`, or `desktop.drag_mouse` only when the target
     control does not expose a usable UIA element.

3. **Verify every action.**
   - Every mutating action returns a post-action snapshot (`active_window` and
     `ui_summary`). Inspect it instead of assuming the click or keystroke worked.
   - Call `desktop.wait_for_state` when waiting for a dialog, window, or control
     to appear, and `desktop.capture_screen` when you need visual proof.

4. **Strict safety boundaries.**
   - **Never** interact with admin/UAC elevation dialogs, Windows Security
     prompts, password managers, or credential prompts without explicit user
     confirmation.
   - If the kill-switch (`Ctrl+Alt+F12` or the header **STOP** button) trips,
     stop immediately and report the state to the user.
