"""Core backup functionality for AutoBackUp."""

import errno
import os
import shutil
import datetime
import json
import logging
import stat
from pathlib import Path
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)


class BackupError(Exception):
    """Custom exception for backup errors."""
    pass


def notify(title: str, message: str):
    """Send desktop notification using notify-send."""
    try:
        import subprocess
        subprocess.run(
            ["notify-send", "-i", "drive-harddisk", title, message],
            check=False,
            timeout=5
        )
    except Exception as e:
        logger.warning(f"Failed to send notification: {e}")


def load_config(config_path: Optional[Path] = None) -> Dict:
    """Load configuration from JSON file."""
    if config_path is None:
        # Try XDG config location first, fall back to current directory
        xdg_config = Path.home() / ".config" / "autobackup" / "config.json"
        local_config = Path("config.json")
        old_config = Path("config.txt")

        if xdg_config.exists():
            config_path = xdg_config
        elif local_config.exists():
            config_path = local_config
        elif old_config.exists():
            config_path = old_config
        else:
            raise BackupError(f"Config file not found. Expected at {xdg_config}")

    logger.info(f"Loading config from {config_path}")

    try:
        with open(config_path, 'r') as f:
            return json.load(f)
    except json.JSONDecodeError as e:
        raise BackupError(f"Invalid JSON in config file: {e}")
    except Exception as e:
        raise BackupError(f"Failed to load config: {e}")


def validate_config(config: Dict) -> List[str]:
    """
    Validate configuration and return list of errors.
    Returns empty list if valid.
    """
    errors = []

    # Check sources
    if 'sources' not in config and 'lists' not in config:
        errors.append("Config must have 'sources' or 'lists'")
        return errors

    sources = config.get('sources', [])
    lists = config.get('lists', [])

    # Validate source paths
    for source in sources:
        source_path = Path(source).expanduser()
        if not source_path.exists():
            errors.append(f"Source path doesn't exist: {source}")
        elif not source_path.is_dir():
            errors.append(f"Source path is not a directory: {source}")

    # Validate list paths
    for list_path in lists:
        list_path_obj = Path(list_path).expanduser()
        if not list_path_obj.exists():
            errors.append(f"List path doesn't exist: {list_path}")
        elif not list_path_obj.is_dir():
            errors.append(f"List path is not a directory: {list_path}")

    # Check destination
    if 'destination' not in config:
        errors.append("Missing 'destination' in config")
    else:
        dest = Path(config['destination']).expanduser()
        if not dest.exists():
            errors.append(f"Destination path doesn't exist: {config['destination']}")
        elif not dest.is_dir():
            errors.append(f"Destination is not a directory: {config['destination']}")

    # Check destination_format
    if 'destination_format' not in config:
        errors.append("Missing 'destination_format' in config")
    else:
        try:
            datetime.datetime.now().strftime(config['destination_format'])
        except Exception:
            errors.append(f"Invalid destination_format: {config['destination_format']}")

    # Check repeat
    if 'repeat' in config and not isinstance(config['repeat'], bool):
        errors.append("'repeat' must be true or false")

    # Check time_format if repeat is enabled
    if config.get('repeat', False):
        if 'time_format' not in config:
            errors.append("Missing 'time_format' (required when repeat=true)")
        else:
            try:
                datetime.datetime.now().strftime(config['time_format'])
            except Exception:
                errors.append(f"Invalid time_format: {config['time_format']}")

        if 'time_value' not in config:
            errors.append("Missing 'time_value' (required when repeat=true)")

        if 'sleep' not in config:
            errors.append("Missing 'sleep' (required when repeat=true)")
        elif not isinstance(config['sleep'], int):
            errors.append("'sleep' must be an integer")

    # Check keep_copies
    if 'keep_copies' not in config:
        errors.append("Missing 'keep_copies' in config")
    elif not isinstance(config['keep_copies'], int) or config['keep_copies'] < 1:
        errors.append("'keep_copies' must be an integer >= 1")

    # Check min_free_gb (optional)
    min_free = config.get('min_free_gb', 0)
    if isinstance(min_free, bool) or not isinstance(min_free, (int, float)) or min_free < 0:
        errors.append("'min_free_gb' must be a number >= 0")

    return errors


PARTIAL_PREFIX = ".partial-"


def list_backups(destination_dir: Path) -> List[Path]:
    """Return the finished backups, oldest first."""
    if not destination_dir.exists():
        return []
    backups = [item for item in destination_dir.iterdir()
               if item.is_dir() and not item.name.startswith(PARTIAL_PREFIX)]
    return sorted(backups, key=lambda item: item.stat().st_mtime)


def remove_backup(path: Path, reason: str) -> bool:
    """Delete one backup folder. Files shared with other backups survive there."""
    logger.info(f"Removing {reason}: {path}")
    try:
        shutil.rmtree(path)
        return True
    except Exception as e:
        logger.error(f"Failed to remove {path}: {e}")
        return False


def cleanup_old_backups(destination_dir: Path, keep_copies: int):
    """Remove the oldest backups, keeping the newest keep_copies."""
    for old_backup in list_backups(destination_dir)[:-keep_copies]:
        remove_backup(old_backup, "old backup")


def free_space(destination_dir: Path, min_free_gb: float):
    """Remove the oldest backups until min_free_gb is free. Never removes the newest."""
    backups = list_backups(destination_dir)
    while len(backups) > 1 and shutil.disk_usage(destination_dir).free < min_free_gb * 1e9:
        if not remove_backup(backups.pop(0), f"old backup (under {min_free_gb} GB free)"):
            break


class IncrementalCopier:
    """
    copy_function for shutil.copytree. A file whose size and modification time
    match the previous backup is hard-linked to it; anything else is copied.
    """

    def __init__(self, source: Path, destination: Path, previous: Optional[Path]):
        self.source = str(source)
        self.destination = str(destination)
        self.previous = str(previous) if previous else None
        self.linked = self.copied = self.copied_bytes = 0

    def __call__(self, src, dst):
        before = os.stat(src)
        if self.previous and self._link(before, dst):
            self.linked += 1
            return dst
        try:
            shutil.copyfile(src, dst)
            shutil.copystat(src, dst)
        except OSError as e:
            if e.errno == errno.ENOSPC:
                # Not an OSError, so copytree stops instead of failing file by file
                raise BackupError("No space left on the backup drive")
            # Don't leave a truncated file behind for the next backup to link to
            try:
                os.unlink(dst)
            except OSError:
                pass
            raise
        # Use the time from before the copy: if the file changed meanwhile, the
        # next backup sees a mismatch and copies it again.
        os.utime(dst, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.copied += 1
        self.copied_bytes += before.st_size
        return dst

    def _link(self, current, dst) -> bool:
        old = self.previous + dst[len(self.destination):]
        try:
            old_stat = os.lstat(old)
            if (not stat.S_ISREG(old_stat.st_mode)
                    or old_stat.st_size != current.st_size
                    # NTFS stores times in 100 ns steps
                    or abs(old_stat.st_mtime_ns - current.st_mtime_ns) >= 1000):
                return False
            os.link(old, dst)
            return True
        except OSError:
            return False  # not in the previous backup, or can't be linked: copy it


def create_listing_file(destination: Path, list_paths: List[str]):
    """Create separate listing files for each directory in a listings directory."""
    listings_dir = destination / "listings"

    try:
        # Create the listings directory
        listings_dir.mkdir(parents=True, exist_ok=True)

        for list_path in list_paths:
            list_path_obj = Path(list_path).expanduser()

            # Create a sanitized filename from the path
            # Replace path separators and problematic characters with underscores
            sanitized_name = str(list_path_obj).replace(os.sep, '_').replace(':', '_').replace('~', 'home')
            if sanitized_name.startswith('_'):
                sanitized_name = sanitized_name[1:]
            listing_file = listings_dir / f"{sanitized_name}.txt"

            with open(listing_file, 'w') as f:
                f.write(f"{list_path}\n\n")
                if list_path_obj.exists() and list_path_obj.is_dir():
                    contents = sorted(os.listdir(list_path_obj))
                    f.write("\n".join(contents))
                    f.write("\n")

            logger.info(f"Created listing file: {listing_file}")
    except Exception as e:
        logger.error(f"Failed to create listing files: {e}")
        raise BackupError(f"Failed to create listing files: {e}")


def perform_backup(config: Dict) -> bool:
    """
    Perform backup based on configuration.
    Returns True if successful, False otherwise.
    """
    sources = config.get('sources', [])
    lists = config.get('lists', [])
    destination_raw = Path(config['destination']).expanduser()
    dest_format = config['destination_format']
    keep_copies = config['keep_copies']

    # Create timestamped backup directory
    timestamp = datetime.datetime.now().strftime(dest_format)
    final_destination = destination_raw / timestamp
    # Built under a temporary name, so an interrupted run never looks finished
    destination = destination_raw / (PARTIAL_PREFIX + timestamp)

    # Check for duplicate (same timestamp)
    if final_destination.exists():
        msg = f"Backup already exists: {final_destination}"
        logger.warning(msg)
        notify("Backup Already Exists", msg)
        return False

    logger.info(f"Starting backup to {final_destination}")
    notify("AutoBackup", "Starting backup...")

    # Clear leftovers of interrupted runs, then make room if needed
    for leftover in destination_raw.glob(PARTIAL_PREFIX + "*"):
        remove_backup(leftover, "unfinished backup")
    if destination.exists():
        notify("Backup Error", f"Can't remove {destination}")
        return False
    free_space(destination_raw, config.get('min_free_gb', 0))

    backups = list_backups(destination_raw)
    previous = backups[-1] if backups else None
    logger.info(f"Linking unchanged files to: {previous}" if previous
                else "No previous backup, copying everything")

    # Create backup directory
    try:
        destination.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        logger.error(f"Failed to create backup directory: {e}")
        notify("Backup Error", f"Failed to create directory: {e}")
        return False

    # Create listing file if list paths specified
    if lists:
        try:
            create_listing_file(destination, lists)
        except BackupError as e:
            notify("Backup Error", str(e))
            return False

    # Custom ignore function that can check full paths
    def ignore_function(directory, names):
        """Custom ignore function that handles both patterns and path-based exclusions."""
        ignored = set()

        # Pattern-based ignores
        pattern_ignore = shutil.ignore_patterns(
            "*.ini", "My *",
            # Cache directories
            ".cache", "Cache", "cache", "cache2", "CachedData",
            # Package managers
            "node_modules", ".npm", ".yarn", ".pnpm-store",
            ".gradle", ".m2", ".cargo",
            # Python
            "__pycache__", "*.pyc", "*.pyo",
            # Thumbnails and trash
            ".thumbnails", ".Trash", ".Trash-*",
            # IDE caches
            ".vscode", ".idea",
            # Browser specific
            "cache2",  # Firefox cache
            # Logs
            "*.log",
            # Special files that can't be copied
            "*Socket", "*Lock", "*Cookie", "*.pipe",
            # Transient/temporary files that disappear during backup
            "*.backup.*", "*.tmp", "*~"
        )
        ignored.update(pattern_ignore(directory, names))

        # Path-based ignores - check if we're in specific subdirectories
        dir_path = Path(directory)
        for name in names:
            full_path = dir_path / name
            # Ignore .local/share directory
            if full_path.match("*/.local/share"):
                ignored.add(name)
            # Ignore .steam directories (huge runtime environments)
            elif full_path.match("*/.steam"):
                ignored.add(name)
            # Ignore .var (flatpak app data)
            elif full_path.match("*/.var"):
                ignored.add(name)
            # Ignore Apps directory (AppImages and installed apps)
            elif full_path.match("*/Apps"):
                ignored.add(name)
            # Skip special files (sockets, pipes, devices) by checking file type
            elif full_path.exists():
                try:
                    file_stat = full_path.stat()
                    # Check if it's a socket, pipe, character device, or block device
                    if (stat.S_ISSOCK(file_stat.st_mode) or
                        stat.S_ISFIFO(file_stat.st_mode) or
                        stat.S_ISCHR(file_stat.st_mode) or
                        stat.S_ISBLK(file_stat.st_mode)):
                        ignored.add(name)
                        logger.debug(f"Ignoring special file: {full_path}")
                except (OSError, PermissionError):
                    # If we can't stat the file, let copytree handle it
                    pass

        return ignored

    # Copy source directories
    errors = []
    for source in sources:
        source_path = Path(source).expanduser()
        dest_path = destination / source_path.name
        copier = IncrementalCopier(
            source_path, dest_path, previous / source_path.name if previous else None)

        try:
            logger.info(f"Copying {source_path} -> {dest_path}")
            shutil.copytree(
                source_path,
                dest_path,
                ignore=ignore_function,
                copy_function=copier,
                symlinks=True,  # Copy symlinks as symlinks, don't follow them
                ignore_dangling_symlinks=True,  # Ignore broken symlinks
                dirs_exist_ok=True
            )
        except shutil.Error as e:
            # shutil.Error contains list of (src, dst, error) tuples
            permission_errors = 0
            special_file_errors = 0
            vanished = 0
            other_errors = 0

            for src, dst, error in e.args[0]:
                if "Permission denied" in str(error):
                    permission_errors += 1
                    if permission_errors <= 3:  # Only log first 3
                        logger.warning(f"Permission denied: {src}")
                elif "No such device or address" in str(error):
                    special_file_errors += 1
                    if special_file_errors <= 3:  # Only log first 3
                        logger.info(f"Skipped special file: {src}")
                elif "[Errno 2]" in str(error) and not os.path.lexists(src):
                    vanished += 1  # deleted while the backup was running
                else:
                    other_errors += 1
                    if other_errors <= 3:  # Only log first 3
                        logger.warning(f"Copy error: {src} - {error}")

            # Summarize errors
            summary = []
            if permission_errors > 0:
                summary.append(f"{permission_errors} permission denied")
            if special_file_errors > 0:
                summary.append(f"{special_file_errors} special files skipped")
            if vanished > 0:
                summary.append(f"{vanished} deleted during backup")
            if other_errors > 0:
                summary.append(f"{other_errors} other errors")
                errors.append(f"Failed to copy some files in {source}")

            if summary:
                logger.info(f"Copy of {source} completed with: {', '.join(summary)}")
        except BackupError as e:
            logger.error(f"Backup stopped: {e}")
            notify("Backup Error", str(e))
            remove_backup(destination, "unfinished backup")
            return False
        except Exception as e:
            # Unexpected errors
            error_str = str(e)
            if len(error_str) > 500:
                error_str = error_str[:500] + "..."
            logger.error(f"Unexpected error copying {source}: {error_str}")
            notify("Backup Error", f"Failed to copy {source}")
            remove_backup(destination, "unfinished backup")
            return False

        logger.info(f"{source}: {copier.linked} files unchanged, "
                    f"{copier.copied} copied ({copier.copied_bytes / 1e9:.2f} GB)")

    # Flush to disk before the backup counts as finished
    os.sync()
    destination.rename(final_destination)

    # Report results. Old backups are only rotated out after a clean run.
    if errors:
        notify("Backup Completed with Errors", f"{len(errors)} errors occurred")
        return False
    else:
        cleanup_old_backups(destination_raw, keep_copies)
        logger.info("Backup completed successfully")
        notify("AutoBackup", "Backup completed successfully!")
        return True
