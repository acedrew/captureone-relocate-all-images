# c1-relocate

CLI tool to bulk-relink images in a Capture One catalog to a date-based folder layout via AppleScript.

## Problem

When images are moved on disk to a `/<year>/<year>-<month>/<year>-<month>-<day>/` folder structure outside of Capture One, the catalog still references the old paths. Capture One's `relink` AppleScript command updates the catalog pointer to the new file location without re-importing.

## How it works

1. **Reads** image names and EXIF capture dates from a Capture One catalog folder collection using bulk AppleScript property access (avoids per-image iteration which crashes on offline files).
2. **Computes** the expected new path for each image based on its capture date: `<base-dir>/<year>/<year>-<month>/<year>-<month>-<day>/<filename>`.
3. **Verifies** the file exists at the new path on disk.
4. **Relinks** each image one at a time via Capture One's AppleScript `relink` command with a configurable delay between calls.

### Reliability

Capture One periodically becomes unresponsive during bulk relink operations (catalog saves, indexing). The tool handles this by:

- Sending one `relink` call per image with a delay between each (default 0.25s).
- Detecting "busy" errors (connection invalid, document unavailable, timeouts).
- On busy: waiting for C1 to recover, then retrying the **previous** image (which may not have completed before the crash) and the current one.
- Tracking confirmed completions — an image is confirmed when the *next* call succeeds (proving C1 was still alive).

The tool is **idempotent**: successfully relinked images leave the source collection, so re-running picks up where it left off.

## Installation

Requires macOS with Capture One Pro installed and a [uv](https://docs.astral.sh/uv/) Python environment.

```bash
uv sync
uv pip install -e .
```

## Usage

Open your catalog in Capture One first.

### Preview

See which images would be relinked and whether the target files exist on disk:

```bash
c1-relocate preview <collection-name>
```

### Relocate

Relink all images in the collection to their date-based paths:

```bash
c1-relocate relocate <collection-name>
```

Options:

| Flag | Default | Description |
|------|---------|-------------|
| `--base-dir` | `/Users/acedrew/.mounty/Media/Photos` | Root directory containing the date folder tree |
| `--page-size` | `500` | Images to fetch per AppleScript bulk read |
| `--delay` | `0.25` | Seconds between relink calls |
| `--dry-run` | off | Show plan without making changes |

### Examples

```bash
# Preview what would happen
c1-relocate preview a

# Dry run
c1-relocate relocate a --dry-run

# Run with slower rate to reduce C1 crashes
c1-relocate relocate a --delay 1.0

# Use a different base directory
c1-relocate relocate a --base-dir /Volumes/Photos
```
