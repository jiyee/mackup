"""Mackup.

Keep your application settings in sync.
Copyright (C) 2013-2025 Laurent Raufaste <http://glop.org/>

Usage:
  mackup [options] list
  mackup [options] show <application>
  mackup [options] bcomp <application> [--backup-root=<path>]
  mackup [options] bcomp --all [--status=<status>] [--backup-root=<path>]
  mackup [options] backup [--] [<application> ...]
  mackup [options] restore [--] [<application> ...]
  mackup [options] diff [--status=<status>] [--] [<application> ...]
  mackup [options] dedup [--apply]
  mackup [options] rclone
  mackup [options] link install
  mackup [options] link
  mackup [options] link uninstall
  mackup (-h | --help)

Options:
  -h --help                 Show this screen.
  -f --force                Force every question asked to be answered with "Yes".
  --force-no                Force every question asked to be answered with "No".
  -r --root                 Allow mackup to be run as superuser.
  -n --dry-run              Show steps without executing.
  -v --verbose              Show additional details.
  -c --config-file=<path>   Specify custom config file path.
  --all                     Run a command across all managed applications.
  --backup-root=<path>      Override the backup root used by `bcomp`.
  --status=<status>         Filter `diff` rows by status. Defaults to `different`.
  --apply                   Remove verified duplicates after saving recovery copies.
  --version                 Show version.

Modes of action:
 - mackup list: display a list of all supported applications.
 - mackup show: display the details for a supported application.
 - mackup bcomp: launch `bcomp` for one application or one batch diff view.
 - mackup backup: copy local config files in the configured remote folder.
 - mackup restore: copy config files from the configured remote folder locally.
 - mackup diff: compare local config files with the configured remote folder.
   Defaults to rows with `different` status.
 - mackup dedup: inspect numbered backup copies (read-only by default).
 - mackup rclone: run `rclone bisync ~/Mackup oss:mackup`.
 - mackup link install: moves local config files in remote folder, and links them.
 - mackup link: links local config files from the remote folder.
 - mackup link uninstall: removes the links and copy config files from the remote folder locally.

By default, Mackup syncs all application data via
Dropbox, but may be configured to exclude applications or use a different
backend with a .mackup.cfg file.

See https://github.com/lra/mackup/tree/master/doc for more information.

"""

import os
import subprocess
from collections import Counter
from pathlib import Path
from uuid import uuid4
from .backup import backup_lock, dedup
from docopt import docopt
from .appsdb import ApplicationsDatabase
from .application import ApplicationProfile
from .constants import MACKUP_APP_NAME, VERSION
from .mackup import Mackup
from . import utils
import sys
from typing import Dict, Any, List, Optional


class ColorFormatCodes:
    BLUE = "\033[34m"
    BOLD = "\033[1m"
    NORMAL = "\033[0m"


def header(text: str) -> str:
    return ColorFormatCodes.BLUE + text + ColorFormatCodes.NORMAL


def bold(text: str) -> str:
    return ColorFormatCodes.BOLD + text + ColorFormatCodes.NORMAL


def single_application_arg(value: Any) -> str:
    """Normalize a single application argument from docopt."""
    if isinstance(value, list):
        if not value:
            raise ValueError("Expected one application argument.")
        return str(value[0])
    return str(value)


def main() -> None:
    """Main function."""
    # Get the command line arg
    args: Dict[str, Any] = docopt(__doc__, version="Mackup {}".format(VERSION))

    config_file: Optional[str] = args.get("--config-file")
    mckp: Mackup = Mackup(config_file)
    app_db: ApplicationsDatabase = ApplicationsDatabase()

    def printAppHeader(app_name: str) -> None:
        if verbose:
            print(("\n{0} {1} {0}").format(header("---"), bold(app_name)))

    # If we want to answer mackup with "yes" for each question
    if args["--force"]:
        utils.FORCE_YES = True

    # If we want to answer mackup with "no" for each question
    if args["--force-no"]:
        utils.FORCE_NO = True

    # Allow mackup to be run as root
    if args["--root"]:
        utils.CAN_RUN_AS_ROOT = True

    dry_run: bool = args["--dry-run"]

    verbose: bool = args["--verbose"]

    # mackup list
    if args["list"]:
        # Display the list of supported applications
        mckp.check_for_usable_environment()
        output: str = "Supported applications:\n"
        for app_name in sorted(app_db.get_app_names()):
            output += " - {}\n".format(app_name)
        output += "\n"
        output += "{} applications supported in Mackup v{}".format(
            len(app_db.get_app_names()), VERSION
        )
        print(output)

    # mackup show <application>
    elif args["show"]:
        mckp.check_for_usable_environment()
        requested_app_name = single_application_arg(args["<application>"])

        # Make sure the app exists
        if requested_app_name not in app_db.get_app_names():
            sys.exit("Unsupported application: {}".format(requested_app_name))
        print("Name: {}".format(app_db.get_name(requested_app_name)))
        print("Configuration files:")
        for file in app_db.get_files(requested_app_name):
            print(" - {}".format(file))

    # mackup bcomp <application>
    elif args["bcomp"]:
        mckp.check_for_usable_environment()
        backup_root = args.get("--backup-root")

        if args["--all"]:
            status_filter = args.get("--status") or "different"
            resolved_backup_root = utils.resolve_backup_root(
                mckp.mackup_folder, backup_root
            )

            rows: List[Dict[str, str]] = []
            for app_name in sorted(mckp.get_apps_to_backup()):
                app = ApplicationProfile(
                    mckp, app_db.get_files(app_name), dry_run, verbose
                )
                rows.extend(app.get_diff_rows(app_name, backup_root))

            rows = [row for row in rows if row["Status"] == status_filter]

            if rows:
                utils.run_bcomp_on_rows(
                    rows,
                    os.environ["HOME"],
                    resolved_backup_root,
                    dry_run,
                    verbose,
                )
            else:
                print(
                    "No managed configuration paths found for status: {}.".format(
                        status_filter
                    )
                )
            mckp.clean_temp_folder()
            return

        requested_app_name = single_application_arg(args["<application>"])

        if requested_app_name not in app_db.get_app_names():
            sys.exit("Unsupported application: {}".format(requested_app_name))

        app = ApplicationProfile(
            mckp, app_db.get_files(requested_app_name), dry_run, verbose
        )
        printAppHeader(requested_app_name)
        app.bcomp(backup_root)

    # mackup backup
    elif args["backup"]:
        mckp.check_for_usable_environment()

        applications = sorted(mckp.get_apps_to_backup())

        # To allow for specific applications to be backed up, we replace the full list with only the valid ones from the command line
        if args["<application>"]:
            applications = list(set(args["<application>"]) & set(applications))

        with backup_lock():
            for folder in mckp.backup_folders():
                totals: Counter[str] = Counter()
                mckp.mackup_folder = folder
                if not dry_run:
                    mckp.create_mackup_home()
                for app_name in applications:
                    app = ApplicationProfile(
                        mckp, app_db.get_files(app_name), dry_run, verbose
                    )
                    printAppHeader(app_name)
                    app.copy_files_to_mackup_folder()
                    totals.update(app.backup_counts)
                if not dry_run:
                    print(f"{folder}: {dict(totals)}")

    elif args.get("dedup"):
        mckp.check_for_usable_environment()
        recovery = Path.home() / ".mackup-recovery" / uuid4().hex
        with backup_lock():
            dedup(Path(mckp.mackup_folder), recovery, args["--apply"] and not dry_run)

    # mackup restore
    elif args["restore"]:
        mckp.check_for_usable_backup_env()

        # Recover a backup of the files of each application
        app_names = mckp.get_apps_to_backup()
        # To allow for specific applications to be restored up, we replace the full list with only the valid ones from the command line
        if args["<application>"]:
            app_names = set(args["<application>"]) & app_names

        for app_name in app_names:
            app = ApplicationProfile(mckp, app_db.get_files(app_name), dry_run, verbose)
            printAppHeader(app_name)
            app.copy_files_from_mackup_folder()

    # mackup diff
    elif args["diff"]:
        mckp.check_for_usable_environment()

        diff_apps = sorted(mckp.get_apps_to_backup())
        if args["<application>"]:
            diff_apps = sorted(set(args["<application>"]) & set(diff_apps))
        status_filter = args.get("--status") or "different"

        rows = []
        for app_name in diff_apps:
            app = ApplicationProfile(mckp, app_db.get_files(app_name), dry_run, verbose)
            rows.extend(app.get_diff_rows(app_name))

        rows = [row for row in rows if row["Status"] == status_filter]

        if rows:
            print(
                utils.render_table(
                    ["Application", "Path", "Type", "Local", "Backup", "Status"],
                    rows,
                )
            )
        else:
            print(
                "No managed configuration paths found for status: {}.".format(
                    status_filter
                )
            )

    # mackup rclone
    elif args["rclone"]:
        subprocess.run(
            ["bash", "-lc", "rclone bisync ~/Mackup oss:mackup"],
            check=False,
        )

    # mackup link install
    elif args["link"] and args["install"]:
        # Check the env where the command is being run
        mckp.check_for_usable_backup_env()

        # Create a link for each application
        for app_name in sorted(mckp.get_apps_to_backup()):
            app = ApplicationProfile(mckp, app_db.get_files(app_name), dry_run, verbose)
            printAppHeader(app_name)
            app.link_install()

    # mackup link uninstall
    elif args["link"] and args["uninstall"]:
        # Check the env where the command is being run
        mckp.check_for_usable_restore_env()

        if dry_run or (
            utils.confirm(
                "You are going to uninstall Mackup.\n"
                "Every configuration file, setting and dotfile"
                " managed by Mackup will be unlinked and copied back"
                " to their original place, in your home folder.\n"
                "Are you sure?"
            )
        ):
            # Uninstall the apps except Mackup, which we'll uninstall last, to
            # keep the settings as long as possible
            app_names = mckp.get_apps_to_backup()
            app_names.discard(MACKUP_APP_NAME)

            for app_name in sorted(app_names):
                app = ApplicationProfile(
                    mckp, app_db.get_files(app_name), dry_run, verbose
                )
                printAppHeader(app_name)
                app.link_uninstall()

            # Restore the Mackup config before any other config, as we might
            # need it to know about custom settings
            mackup_app = ApplicationProfile(
                mckp, app_db.get_files(MACKUP_APP_NAME), dry_run, verbose
            )
            mackup_app.link_uninstall()

            # Delete the Mackup folder in Dropbox
            # Don't delete this as there might be other Macs that aren't
            # uninstalled yet
            # delete(mckp.mackup_folder)

            print(
                "\n"
                "All your files have been put back into place. You can now"
                " safely uninstall Mackup.\n"
                "\n"
                "Thanks for using Mackup!"
            )

    # mackup link
    elif args["link"]:
        # Check the env where the command is being run
        mckp.check_for_usable_restore_env()

        # Restore the Mackup config before any other config, as we might need
        # it to know about custom settings
        mackup_app = ApplicationProfile(
            mckp, app_db.get_files(MACKUP_APP_NAME), dry_run, verbose
        )
        printAppHeader(MACKUP_APP_NAME)
        mackup_app.link()

        # Initialize again the apps db, as the Mackup config might have changed
        # it
        mckp = Mackup(config_file)
        app_db = ApplicationsDatabase()

        # Restore the rest of the app configs, using the restored Mackup config
        app_names = mckp.get_apps_to_backup()
        # Mackup has already been done
        app_names.discard(MACKUP_APP_NAME)

        for app_name in sorted(app_names):
            app = ApplicationProfile(mckp, app_db.get_files(app_name), dry_run, verbose)
            printAppHeader(app_name)
            app.link()

    # Delete the tmp folder
    mckp.clean_temp_folder()
