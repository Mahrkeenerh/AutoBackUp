# AutoBackUp - Agent Context

## Overview

AutoBackUp is a user-level backup daemon that periodically saves directories to timestamped backup folders. Backups are incremental: files unchanged since the previous backup are hard-linked to it, so every folder looks like a full copy but only changes take up space. It runs as a systemd user service, triggered by a timer, and can also generate file listings without copying.

## Quick Commands

```bash
# Start/stop/restart
systemctl --user start autobackup.service
systemctl --user stop autobackup.service
systemctl --user restart autobackup.service

# Enable/disable timer (auto-start)
systemctl --user enable autobackup.timer
systemctl --user disable autobackup.timer

# View logs
journalctl --user -u autobackup.service -f
journalctl --user -u autobackup.service -n 100

# Check status
systemctl --user status autobackup.service
systemctl --user status autobackup.timer

# Manual backup run
autobackup --verbose
```

## Configuration

**Config file:** `~/.config/autobackup/config.json`

**Key settings:**
| Setting | Description |
|---------|-------------|
| `sources` | Directories to backup (recursive copy) |
| `lists` | Directories to list only (no copy, creates .txt inventory) |
| `destination` | Where backups are stored |
| `destination_format` | Folder naming (strftime, e.g., `%Y-%m-%d`) |
| `time_format` | Schedule unit (`%H`=hour, `%d`=day, `%w`=weekday) |
| `time_value` | When to run (e.g., `19` for 7 PM if time_format is `%H`) |
| `keep_copies` | Number of backups to retain (older ones deleted) |
| `min_free_gb` | Optional. Before a backup, delete the oldest ones until this much is free (never the newest) |

**Example config:**
```json
{
  "sources": ["~/Documents", "~/Pictures"],
  "lists": ["~/.config"],
  "destination": "~/Backups",
  "destination_format": "%Y-%m-%d",
  "repeat": true,
  "time_format": "%H",
  "time_value": "19",
  "sleep": 3600,
  "keep_copies": 7
}
```

## Troubleshooting

### Service won't start

1. Check logs: `journalctl --user -u autobackup.service -n 50`
2. Verify config syntax: `python3 -m json.tool ~/.config/autobackup/config.json`
3. Test manually: `autobackup --verbose`
4. Check venv exists: `ls -la /path/to/repo/venv/`

### Backup not running at expected time

1. Check timer status: `systemctl --user list-timers`
2. Verify config `time_format` and `time_value` match your schedule
3. The daemon checks time every 60 seconds; slight delays are normal

### Permission denied errors

1. Check source directories exist and are readable
2. Check destination directory is writable
3. AutoBackUp skips special files (sockets, pipes, devices) automatically

### Disk space issues

1. Reduce `keep_copies` in config to retain fewer backups
2. Check destination disk space: `df -h ~/Backups`
3. Raise `min_free_gb` to make room before each run
4. Old backups are auto-deleted after a clean run

### How incremental backups behave (since Dec 2026)

- **Unchanged = same size and modification time** as in the newest backup. Those files are
  hard-linked, everything else is copied (`IncrementalCopier` in `backup.py`).
- **Never edit files inside a backup folder**: linked files are shared, so an edit shows up
  in every backup that has the file. Copy them out instead. Deleting a folder is safe.
- **All backups share one physical copy of an unchanged file**, on one drive. This gives
  history, not a second copy; an external backup is still needed.
- **Runs are built in `.partial-<date>`** and renamed when finished. Leftovers of
  interrupted runs are deleted at the next start and never count as a backup.
- **Old backups are deleted after a clean run**, except when `min_free_gb` needs the space.
- **Disk full** stops the run and discards the partial. **Other copy errors** keep the backup
  but skip the deletion of old ones, and show a notification.
- Real config backs up the whole `~` to `/mnt/Echo/PopBackups`.
- Echo is NTFS and must stay on **ntfs-3g**: the in-kernel `ntfs3` driver (kernel 7.1)
  hit `kernel BUG at fs/iomap/buffered-io.c:1061` during the copy (sendfile) and the
  kernel killed the daemon (`status=11/SEGV`) on 5 of 5 runs. See
  `~/Data/Programs/Hibernate/README.md`, NTFS section.

**Decision (Dec 2026):** incremental via hard links, replacing the Oct 2026 choice of plain
full copies. Reason: daily full copies had written most of the Echo SSD's 147 TB. Still plain
`shutil.copytree` with a custom copy function, no rsync, to keep the system simple.

### Tests

```bash
PYTHONPATH=src python3 -m unittest discover tests
```

The service runs the copy in `venv/`, so after changing `src/`:

```bash
cp src/autobackup/*.py venv/lib/python3*/site-packages/autobackup/
systemctl --user restart autobackup.service
```

### No desktop notifications

1. Install libnotify: `sudo apt install libnotify-bin`
2. Verify: `notify-send "Test" "Message"`
3. Notifications require a running desktop session

## Excluded Patterns

The backup automatically excludes:
- Cache directories (`.cache`, `node_modules`, `__pycache__`)
- Package manager caches (`.npm`, `.yarn`, `.cargo`, `.gradle`)
- IDE directories (`.vscode`, `.idea`)
- System directories (`.local/share`, `.steam`, `.var`)
- Log files (`*.log`)
- Special files (sockets, pipes, device files)

## File Locations

| File | Path |
|------|------|
| Config | `~/.config/autobackup/config.json` |
| Logs | `journalctl --user -u autobackup` |
| Log file | `~/.local/share/autobackup/autobackup.log` |
| Service | `~/.config/systemd/user/autobackup.service` (symlink) |
| Timer | `~/.config/systemd/user/autobackup.timer` (symlink) |
| CLI | `~/.local/bin/autobackup` (wrapper script) |
