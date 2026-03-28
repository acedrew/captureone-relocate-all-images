import re
import subprocess
import time
from pathlib import Path

import click

COUNT_SCRIPT = '''
tell application "Capture One"
    tell front document
        set aFolder to (first collection whose name is "{collection}" and kind is catalog folder)
        return count of images of aFolder
    end tell
end tell
'''

NAMES_SCRIPT = '''
tell application "Capture One"
    tell front document
        set aFolder to (first collection whose name is "{collection}" and kind is catalog folder)
        return name of images {start} thru {end_} of aFolder
    end tell
end tell
'''

DATES_SCRIPT = '''
tell application "Capture One"
    tell front document
        set aFolder to (first collection whose name is "{collection}" and kind is catalog folder)
        return EXIF capture date of images {start} thru {end_} of aFolder
    end tell
end tell
'''

RELINK_SCRIPT = '''
tell application "Capture One"
    tell front document
        set aFolder to (first collection whose name is "{collection}" and kind is catalog folder)
        relink (first image of aFolder whose name is "{filename}") to path "{new_path}"
    end tell
end tell
'''

DATE_PATTERN = re.compile(
    r"date \w+, (\w+) (\d+), (\d{4}) at (\d+):(\d+):(\d+)\s*(AM|PM)"
)
MONTHS = {
    "January": 1, "February": 2, "March": 3, "April": 4,
    "May": 5, "June": 6, "July": 7, "August": 8,
    "September": 9, "October": 10, "November": 11, "December": 12,
}


def parse_applescript_date(s: str) -> str | None:
    cleaned = re.sub(r'[^\x00-\x7F]', '', s.strip())
    m = DATE_PATTERN.match(cleaned)
    if not m:
        return None
    month_name, day, year = m.group(1), int(m.group(2)), int(m.group(3))
    month = MONTHS.get(month_name, 0)
    if not month:
        return None
    return f"{year:04d}-{month:02d}-{day:02d}"


def parse_name_list(output: str) -> list[str]:
    output = output.strip()
    if not output:
        return []
    return [s.strip() for s in output.split(", ")]


def parse_date_list(output: str) -> list[str | None]:
    output = output.strip()
    if not output:
        return []
    results: list[str | None] = []
    tokens = re.split(r',\s*(?=date |missing value)', output)
    for token in tokens:
        token = token.strip()
        if token == "missing value":
            results.append(None)
        else:
            results.append(parse_applescript_date(token))
    return results


def run_applescript(script: str, timeout: int = 300) -> str:
    result = subprocess.run(
        ["osascript", "-e", script],
        capture_output=True, text=True, timeout=timeout,
    )
    if result.returncode != 0:
        raise RuntimeError(f"AppleScript error: {result.stderr.strip()}")
    return result.stdout.strip()


def build_new_path(base_dir: str, date_str: str, filename: str) -> str:
    parts = date_str.split("-")
    year = parts[0]
    month = f"{parts[0]}-{parts[1]}"
    return f"{base_dir}/{year}/{month}/{date_str}/{filename}"


def gather_images(collection_name: str, page_size: int) -> list[tuple[str, str | None]]:
    total = int(run_applescript(COUNT_SCRIPT.format(collection=collection_name)))
    click.echo(f"Collection '{collection_name}': {total} images")

    all_names: list[str] = []
    all_dates: list[str | None] = []

    for start in range(1, total + 1, page_size):
        end = min(start + page_size - 1, total)
        click.echo(f"  Reading images {start}-{end}...")

        names_out = run_applescript(
            NAMES_SCRIPT.format(collection=collection_name, start=start, end_=end),
            timeout=120,
        )
        dates_out = run_applescript(
            DATES_SCRIPT.format(collection=collection_name, start=start, end_=end),
            timeout=120,
        )

        all_names.extend(parse_name_list(names_out))
        all_dates.extend(parse_date_list(dates_out))

    while len(all_dates) < len(all_names):
        all_dates.append(None)

    return list(zip(all_names, all_dates))


def wait_for_c1(max_wait: int = 60) -> bool:
    check = 'tell application "Capture One" to return count of documents'
    for _ in range(max_wait // 3):
        time.sleep(3)
        try:
            result = run_applescript(check, timeout=10)
            if int(result) > 0:
                return True
        except Exception:
            pass
    return False


def is_c1_busy_error(err: Exception) -> bool:
    msg = str(err)
    return any(s in msg for s in [
        "Can't get document",
        "Connection is invalid",
        "timed out",
        "not running",
        "-600", "-609", "-1719",
    ])


@click.group()
def cli():
    """Capture One catalog image relocation tool (via AppleScript)."""


@cli.command()
@click.argument("collection_name")
@click.option("--base-dir", default="/Users/acedrew/.mounty/Media/Photos")
@click.option("--page-size", default=500)
def preview(collection_name: str, base_dir: str, page_size: int):
    """Preview which images in COLLECTION_NAME would be relinked."""
    images = gather_images(collection_name, page_size)

    folders: dict[str, list[str]] = {}
    no_date = []
    for filename, date_str in images:
        if date_str is None:
            no_date.append(filename)
            continue
        new_path = build_new_path(base_dir, date_str, filename)
        day_folder = str(Path(new_path).parent)
        folders.setdefault(day_folder, []).append(filename)

    click.echo(f"\nImages to relink: {sum(len(v) for v in folders.values())}")
    for folder in sorted(folders):
        count = len(folders[folder])
        exists = Path(folder).is_dir()
        status = "OK" if exists else "MISSING on disk!"
        click.echo(f"  {folder}  →  {count} images ({status})")

    if no_date:
        click.echo(f"\n  WARNING: {len(no_date)} images have no EXIF capture date and will be skipped")


@cli.command()
@click.argument("collection_name")
@click.option("--base-dir", default="/Users/acedrew/.mounty/Media/Photos")
@click.option("--page-size", default=500)
@click.option("--delay", default=0.25, help="Seconds to wait between relink calls.")
@click.option("--dry-run", is_flag=True)
def relocate(collection_name: str, base_dir: str, page_size: int, delay: float, dry_run: bool):
    """Relink images in COLLECTION_NAME to date-folder paths via AppleScript."""
    images = gather_images(collection_name, page_size)

    relink_pairs: list[tuple[str, str]] = []
    no_date = 0
    missing_on_disk = 0

    for filename, date_str in images:
        if date_str is None:
            no_date += 1
            continue
        new_path = build_new_path(base_dir, date_str, filename)
        if not Path(new_path).exists():
            click.echo(f"  WARNING: not on disk: {new_path}")
            missing_on_disk += 1
            continue
        relink_pairs.append((filename, new_path))

    click.echo(f"\nSummary:")
    click.echo(f"  To relink: {len(relink_pairs)}")
    click.echo(f"  No capture date: {no_date}")
    if missing_on_disk:
        click.echo(f"  Missing on disk: {missing_on_disk}")

    if dry_run:
        for filename, new_path in relink_pairs[:10]:
            click.echo(f"  {filename} → {new_path}")
        if len(relink_pairs) > 10:
            click.echo(f"  ... and {len(relink_pairs) - 10} more")
        click.echo("\nDry run complete.")
        return

    if not relink_pairs:
        click.echo("Nothing to do.")
        return

    click.echo(f"  Delay: {delay}s between calls")

    def do_relink(filename: str, new_path: str) -> bool:
        """Attempt a single relink call. Returns True if no error."""
        escaped_name = filename.replace('"', '\\"')
        escaped_path = new_path.replace('"', '\\"')
        script = RELINK_SCRIPT.format(
            collection=collection_name,
            filename=escaped_name,
            new_path=escaped_path,
        )
        run_applescript(script, timeout=60)
        return True

    confirmed = set()  # indices we're confident completed
    errors = 0
    total = len(relink_pairs)
    i = 0
    while i < total:
        filename, new_path = relink_pairs[i]
        time.sleep(delay)
        try:
            do_relink(filename, new_path)
            # Previous call succeeded (C1 is still responsive)
            if i > 0:
                confirmed.add(i - 1)
            confirmed.add(i)
            i += 1
        except Exception as ex:
            if is_c1_busy_error(ex):
                # C1 went down — the current call failed, and the previous
                # one may not have completed either
                click.echo(f"    C1 busy at {filename}, waiting for recovery...")
                wait_for_c1()
                # Retry previous if it wasn't already confirmed by a later success
                if i > 0 and (i - 1) not in confirmed:
                    prev_name, prev_path = relink_pairs[i - 1]
                    click.echo(f"    Retrying previous: {prev_name}")
                    try:
                        do_relink(prev_name, prev_path)
                        confirmed.add(i - 1)
                    except Exception:
                        click.echo(f"    Waiting again...")
                        wait_for_c1()
                        try:
                            do_relink(prev_name, prev_path)
                            confirmed.add(i - 1)
                        except Exception as ex2:
                            click.echo(f"  ERROR (prev): {prev_name}: {ex2}")
                            errors += 1
                            confirmed.add(i - 1)  # mark to not retry again
                # Retry current
                continue
            else:
                click.echo(f"  ERROR: {filename}: {ex}")
                errors += 1
                i += 1

        if i % 25 == 0 or i == total:
            click.echo(f"  Progress: {i}/{total} ({len(confirmed)} confirmed, {errors} err)")

    click.echo(f"\nDone: {len(confirmed)} confirmed, {errors} errors.")


if __name__ == "__main__":
    cli()
