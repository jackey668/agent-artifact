"""Command-line entry point. All machine-readable results go to stdout."""
import argparse
import sys

from .core import ArtifactError, create_manifest, diff_manifests, pretty, read_manifest, verify_manifest


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="agent-artifact",
        description="Create, verify and compare deterministic local artifact manifests.")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="hash explicitly selected relative files")
    create.add_argument("--root", required=True)
    create.add_argument("--label")
    create.add_argument("--parent", help="previous manifest ID (optional, not authentication)")
    create.add_argument("files", nargs="+")
    verify = commands.add_parser("verify", help="verify declared files against a manifest")
    verify.add_argument("--root", required=True)
    verify.add_argument("manifest")
    diff = commands.add_parser("diff", help="compare two valid manifests")
    diff.add_argument("old")
    diff.add_argument("new")
    args = parser.parse_args(argv)
    try:
        if args.command == "create":
            result = create_manifest(args.root, args.files, label=args.label, parent=args.parent)
        elif args.command == "verify":
            result = verify_manifest(args.root, read_manifest(args.manifest))
        else:
            result = diff_manifests(read_manifest(args.old), read_manifest(args.new))
        print(pretty(result))
        return 1 if args.command == "verify" and not result["verified"] else 0
    except ArtifactError as exc:
        print(f"agent-artifact: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
