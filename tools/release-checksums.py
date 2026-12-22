#!/usr/bin/env python3
"""Write the SHA256SUMS file to attach to a release, or check one that is already published.

    tools/release-checksums.py v0.1.0-beta.221                    write ./SHA256SUMS for that tag
    tools/release-checksums.py v0.1.0-beta.221 --output FILE      write it somewhere else
    tools/release-checksums.py v0.1.0-beta.221 --check FILE       compare a downloaded one with the tag

It reads the tagged commit from git, never the working files, and uses no network. It writes nothing when the
tagged aiov2_ctl does not start, since every updater would refuse that release.
"""
import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from aio_controller.release_check import (  # noqa: E402
    CHECKSUMS_NAME, _git_bytes, checksum_problem, commit_checksums, format_checksums, new_version_problem,
    parse_checksums
)

RELEASE_TAG = re.compile(r"v(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}(?:-beta\.(?:0|[1-9][0-9]*))?", re.ASCII)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("tag", help="the release tag, which has to exist in this checkout")
    parser.add_argument("--repo", default=ROOT, help="the checkout to read (default: this one)")
    where = parser.add_mutually_exclusive_group()
    where.add_argument("--output", default=CHECKSUMS_NAME, help="the file to write (default: %(default)s)")
    where.add_argument("--check", metavar="FILE", help="compare FILE with the tag and write nothing")
    args = parser.parse_args(argv)
    if not RELEASE_TAG.fullmatch(args.tag):
        parser.error("the tag has to look like v1.2.3 or v1.2.3-beta.4")
    try:
        commit = _git_bytes(args.repo, "rev-parse", "--verify", f"refs/tags/{args.tag}^{{commit}}").decode().strip()
    except OSError:
        print(f"There is no tag {args.tag} in this checkout.", file=sys.stderr)
        return 1
    try:
        sums = commit_checksums(args.repo, commit)
        if args.check:
            problem = checksum_problem(args.tag, commit, sums, parse_checksums(Path(args.check).read_bytes()))
        else:
            problem = new_version_problem(args.repo, commit)
        if problem:
            print(problem, file=sys.stderr)
            return 1
        if not args.check:
            Path(args.output).write_text(format_checksums(args.tag, commit, sums), encoding="utf-8")
    except (OSError, ValueError) as exc:
        print(f"Could not finish: {exc}", file=sys.stderr)
        return 1
    done = f"{args.check} matches" if args.check else f"Wrote {args.output} for"
    print(f"{done} {args.tag}, commit {commit[:12]}, {len(sums)} files.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
