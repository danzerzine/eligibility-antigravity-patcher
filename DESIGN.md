---
name: Antigravity Patcher
description: Compact native desktop patching utility with a visible operation journal.
colors:
  success: "#247344"
  warning: "#875900"
  error: "#B12D35"
  missing: "#667080"
  helper: "#596779"
  journal-background: "#FFFFFF"
  journal-text: "#202734"
spacing:
  small: "4px"
  control-gap: "6px"
  group: "8px"
  section-gap: "10px"
  outer: "12px"
components:
  automation-group:
    padding: "{spacing.group}"
  journal-group:
    padding: "{spacing.small}"
  journal:
    backgroundColor: "{colors.journal-background}"
    textColor: "{colors.journal-text}"
---

# Design System: Antigravity Patcher

## Overview

**Creative North Star: "The Compact Native Utility"**

A compact desktop interface built from standard Tk and ttk controls. Its visible
header is agy-manager; its window and packaged application are named Antigravity
Patcher. System controls, concise Russian labels and a visible journal keep the
workflow direct.

The component table, action row, automation settings and journal share one
window. Platform theme and font metrics provide the appearance rather than a
custom branded control layer.

**Key Characteristics:**

- One working window with the journal always visible.
- Standard themed controls and native dialogs.
- Written component states with supporting semantic color.
- Compact spacing and platform-specific options.

## Colors

Window, button, field, table-selection and focus colors come from the active
native ttk theme. There is no application-defined primary accent palette.
The frontmatter contains only colors explicitly set in the source.

- **Success Green:** table rows for patched components.
- **Warning Ochre:** table rows for unpatched components.
- **Error Red:** table rows for unsupported builds and failed checks.
- **Missing Slate:** table rows for components that are not installed.
- **Helper Slate:** selection instructions and open-window watcher explanation.
- **Journal White / Journal Ink:** explicit operation-output background and text.

**The Written State Rule.** Every component has a written state in the table;
color supplements that label. Native selection highlighting can override row
colors without removing the written state.

## Typography

The header uses the named TkHeadingFont. Controls, table text, labels and group
titles retain their Tk/ttk defaults. The journal uses TkFixedFont for compact
monospaced operation output.

These are native named fonts, not fixed family or size tokens. Families, point
sizes and metrics vary by operating system and display scaling. The interface
has no custom display-type ramp.

## Layout

The initial window is 880 × 620 Tk coordinate units; its minimum is 780 × 560.
Outer padding is 12 units. The header places agy-manager on the left and version
information on the right.

The full-width table follows the header. Its columns are Component, State and
Path, with initial widths of 210, 175 and 400 units and minimum column widths
of 100. Only Path stretches with the window. The table requests five visible
rows and has a horizontal scrollbar for long paths.

Five left-aligned action buttons sit directly below the table, separated by
6 units. A helper line explains that no selection means all found components,
and that Ctrl / ⌘ selects multiple rows.

The automation group follows with 8-unit internal padding. Its first row holds
the watcher checkbox, interval spinbox and rules-update button; its second row
contains platform options. A short explanation states that checking runs while
the window remains open.

The journal group has 4-unit internal padding and expands into the remaining
space. Its text area requests eight lines, wraps words and scrolls vertically.
A bottom status line remains visible; determinate download progress appears
there when needed. There are no tabs or separate journal navigation.

## Elevation & Depth

The active native theme supplies control borders, relief, focus and selection
feedback. Labeled frames group automation and the journal. The application
adds no custom shadows or elevation effects; the journal text area uses flat
relief.

## Shapes

Buttons, checkboxes, spinbox, table and scrollbars retain their native theme
shapes. There is no application corner-radius scale, custom control image or
shared rounded-card treatment. Native dialogs retain platform window chrome.

## Components

### Component table

A standard Treeview shows names, written states and complete path values.
Extended row selection supports multiple targets. With no rows selected,
patching and restoration consider all found components. The file-picker action
requires a selected component; double-clicking a row also opens its file picker.
Selection survives status refreshes.

### Action row

Standard ttk buttons provide patch, restore, update, status check and file
selection. Windows offers update-and-patch; macOS opens native-update guidance.
Operation buttons and the rules-update button are disabled while an operation
runs. Hover, pressed, focus and disabled rendering belong to the native theme.

### Automation controls

The watcher uses a standard checkbox and a compact spinbox accepting 1–60
minutes. Windows exposes installer automation and login autostart. macOS exposes
an opt-in Library Validation exception for manual patching with a separate help
dialog; the consent is remembered, covers patch-after-update and auto-patching,
and a signing conflict triggers one retry with the exception. The watcher runs
while the utility is open.

### Journal and feedback

Read-only fixed-width output remains visible below the settings, follows new
messages and bounds retained output. The footer reports scanning, completion or
errors. Installer downloads show determinate progress. File selection, update,
restore and explanatory prompts use native dialogs.

## Do's and Don'ts

### Do:

- **Do** preserve native control appearance and platform font metrics.
- **Do** keep the table, direct actions, settings and journal in one window.
- **Do** pair table state colors with written labels.
- **Do** keep the no-selection behavior visible beside the actions.
- **Do** distinguish Windows updater options from macOS update guidance.

### Don't:

- **Don't** replace standard controls with imitation platform styling.
- **Don't** hide the journal or routine actions behind tabs.
- **Don't** report an unsupported build as patched.
- **Don't** describe the open-window watcher as a hidden service.
