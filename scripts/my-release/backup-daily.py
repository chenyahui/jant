#!/usr/bin/env python3
"""Publish daily, independently restorable production snapshots to GitHub."""

from datetime import date, timedelta
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


BRANCH_PREFIX = "refs/heads/production-backup/"
RETENTION_DAYS = 7


def publish(config, backup):
    git = backup.git
    today = date.today()
    branch = BRANCH_PREFIX + today.isoformat()
    oldest = today - timedelta(days=RETENTION_DAYS - 1)
    repository = Path(config["repository"])
    production = Path(config["production"])
    remote = git(config, "remote", "get-url", "origin")
    if remote != config["expected_remote"]:
        raise RuntimeError("Backup repository URL differs from the configured destination")

    with backup.lock(config["lock_file"]) as acquired:
        if not acquired:
            logging.info("Another backup is running; retry at the next scheduled run")
            return
        refs = {}
        for line in git(config, "ls-remote", "--heads", "origin", BRANCH_PREFIX + "*").splitlines():
            oid, ref = line.split()
            suffix = ref.removeprefix(BRANCH_PREFIX)
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", suffix):
                refs[ref] = (oid, date.fromisoformat(suffix))

        if branch not in refs:
            with tempfile.TemporaryDirectory(prefix="jant-production-backup-") as directory:
                work = Path(directory)
                latest = work / "latest"
                latest.mkdir()
                snapshot = latest / "jant.sqlite"
                with backup.lock(config["deployment_lock"], shared=True) as available:
                    if not available:
                        logging.info("Deployment is running; retry at the next scheduled run")
                        return
                    backup.create_snapshot(production / "data/jant.sqlite", snapshot)
                    image = (production / "current-image").read_text().strip()
                    records = backup.copy_media(
                        production / "data/media", latest / "media",
                        backup.required_media(snapshot),
                    )

                manifest = latest / "media-manifest.json"
                backup.write_json(manifest, {"files": records})
                backup.write_json(latest / "metadata.json", {
                    "format_version": 2,
                    "snapshot_at": backup.utc_now(),
                    "image": image,
                    "database_sha256": backup.file_hash(snapshot),
                    "media_manifest_sha256": backup.file_hash(manifest),
                    "media_files": len(records),
                    "media_bytes": sum(record["size"] for record in records),
                })
                (work / "scripts").mkdir()
                for name in ("media.py", "restore.py"):
                    shutil.copyfile(repository / "scripts" / name, work / "scripts" / name)
                (work / "README.md").write_text(
                    "# Jant production backup\n\nInstall Git LFS and run `git lfs pull` "
                    "after checking out this branch. Restore into a new directory with "
                    "`python3 scripts/restore.py --output-dir /path/to/new-directory`.\n"
                )
                (work / ".gitattributes").write_text(
                    "latest/jant.sqlite filter=lfs diff=lfs merge=lfs -text\n"
                    "latest/media/** filter=lfs diff=lfs merge=lfs -text\n"
                )
                git(config, "-C", directory, "init", "--quiet", "--initial-branch=snapshot")
                git(config, "-C", directory, "lfs", "install", "--local")
                git(config, "-C", directory, "remote", "add", "origin", remote)
                git(config, "-C", directory, "add", "--", ".gitattributes", "latest", "scripts", "README.md")
                git(
                    config, "-C", directory, "-c", "user.name=Jant backup",
                    "-c", "user.email=jant-backup@users.noreply.github.com",
                    "-c", "commit.gpgsign=false", "commit", "-m", f"Production backup {today}",
                )
                oid = git(config, "-C", directory, "rev-parse", "HEAD")
                git(config, "-C", directory, "push", "origin", f"HEAD:{branch}", timeout=600)
                if git(config, "ls-remote", "--exit-code", "origin", branch).split()[0] != oid:
                    raise RuntimeError("The remote backup commit could not be verified")
                logging.info("Published %s (%s media files), commit %s", branch, len(records), oid)
        else:
            oid = refs[branch][0]

        # Only expire older recovery points after today's backup is on GitHub.
        # Use leases so a branch updated concurrently cannot be removed.
        for ref, (old_oid, day) in refs.items():
            if day < oldest:
                git(config, "push", f"--force-with-lease={ref}:{old_oid}", "origin", ":" + ref)
                logging.info("Expired %s", ref)

        backup.write_json(Path(config["state_directory"]) / "production-status.json", {
            "last_success_at": backup.utc_now(),
            "backup_date": today.isoformat(),
            "branch": branch,
            "commit": oid,
        })


def main():
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    config = json.loads(Path(sys.argv[1]).read_text())
    sys.path.insert(0, str(Path(config["repository"]) / "scripts"))
    import backup

    try:
        publish(config, backup)
    except subprocess.CalledProcessError as error:
        logging.error("Git command failed: %s", error.stderr.strip())
        raise SystemExit(1)


if __name__ == "__main__":
    main()
